#!/usr/bin/env python3
from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import secrets
import shlex
import socket
import subprocess
import time
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

DEFAULT_HOST = "remarkable"
DEFAULT_USER = "root"
DEFAULT_TIMEOUT = 30
STATE_ROOT = "/home/root/.local/share/remarkable-doc-links"
BACKUP_ROOT = f"{STATE_ROOT}/backups"
STATE_DIR = f"{STATE_ROOT}/state"
LOCK_DIR = f"{STATE_DIR}/writer.lock"
RECOVERY_LOCK_DIR = f"{STATE_DIR}/recovery.lock"
BASELINE_DIR = f"{STATE_DIR}/baseline"
STAGING_ROOT = f"{STATE_DIR}/staging"
TRANSACTION_PATH = f"{STATE_DIR}/transaction.json"
INSTALLED_STATE_PATH = f"{STATE_DIR}/installed.json"
REMOTE_QMD_DIR = "/home/root/xovi/exthome/qt-resource-rebuilder"
REMOTE_EXT_DIR = "/home/root/xovi/extensions.d"
REMOTE_START_CMD = "/home/root/xovi/start"
REMOTE_BETTERTOC = f"{REMOTE_QMD_DIR}/betterToc.qmd"
REMOTE_BROKER = f"{REMOTE_EXT_DIR}/xovi-message-broker.so"
REMOTE_LIBRARIAN = f"{REMOTE_EXT_DIR}/librarian-aarch64.so"
MIN_HOME_AVAIL_KB = 10240
INSTALL_LOCK_OPERATIONS = frozenset({"install", "resume", "rollback"})
UNINSTALL_LOCK_OPERATIONS = frozenset({"uninstall", "uninstall-resume"})

SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
PCT_RE = re.compile(r"^([0-9]+)%$")
POS_INT_RE = re.compile(r"^[1-9][0-9]*$")
NON_NEG_INT_RE = re.compile(r"^[0-9]+$")


class InstallStage(str, Enum):
    PREFLIGHT = "PREFLIGHT"
    LOCKED = "LOCKED"
    STAGING = "STAGING"
    STAGED = "STAGED"
    BACKING_UP = "BACKING_UP"
    BACKED_UP = "BACKED_UP"
    APPLYING = "APPLYING"
    APPLIED = "APPLIED"
    ACTIVATING = "ACTIVATING"
    VERIFIED = "VERIFIED"


class UninstallStage(str, Enum):
    PREFLIGHT = "PREFLIGHT"
    LOCKED = "LOCKED"
    RESTORING = "RESTORING"
    RESTORED = "RESTORED"
    ACTIVATING = "ACTIVATING"
    VERIFIED = "VERIFIED"


class TabletError(RuntimeError):
    pass


class PreflightError(TabletError):
    pass


class LockError(TabletError):
    pass


class AmbiguousRemoteError(TabletError):
    pass


class ActivationError(TabletError):
    pass


@dataclass(frozen=True)
class RemoteResult:
    stdout: str
    stderr: str
    returncode: int


@dataclass(frozen=True)
class LocalPayload:
    name: str
    local_path: Path
    remote_path: str
    sha256: str
    size_bytes: int


@dataclass(frozen=True)
class TabletHealth:
    firmware: str
    architecture: str
    rootfs_use_pct: int
    home_use_pct: int
    home_avail_kb: int
    xovi_start_executable: bool
    qmd_dir_exists: bool
    xochitl_active: bool
    xochitl_pid: int
    xovi_state: str
    xovi_mb_pipe: bool
    unsafe_qmds_present: tuple[str, ...]
    broker_present: bool
    librarian_present: bool


@dataclass(frozen=True)
class ReleaseInventory:
    root: Path
    package: str
    firmware: str
    supported_firmwares: tuple[str, ...]
    supported_architectures: tuple[str, ...]
    unsafe_qmds: tuple[str, ...]
    owned_qmds: dict[str, dict[str, str]]
    legacy_files: dict[str, str]
    recognized_legacy_sha256: dict[str, frozenset[str]]
    pinned_bettertoc: dict[str, str]
    recognized_legacy_bettertoc_sha256: frozenset[str]
    forbidden_bundle_entries: tuple[str, ...]

    @classmethod
    def load(cls, root: Path) -> ReleaseInventory:
        inputs_path = root / "inputs.json"
        if not inputs_path.is_file():
            raise PreflightError(f"Declared inputs manifest missing: {inputs_path}")
        try:
            data = json.loads(inputs_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise PreflightError(f"Invalid JSON in {inputs_path}: {exc}") from exc
        if not isinstance(data, dict):
            raise PreflightError(f"Declared inputs manifest must be a JSON object: {inputs_path}")

        owned_raw = data.get("owned_qmds")
        legacy_raw = data.get("legacy_files")
        pinned_raw = data.get("pinned_upstream", {}).get("betterToc.qmd", {})
        if not isinstance(owned_raw, dict) or not owned_raw:
            raise PreflightError("inputs.json missing non-empty owned_qmds")
        if not isinstance(legacy_raw, dict):
            raise PreflightError("inputs.json missing legacy_files")
        if not isinstance(pinned_raw, dict):
            raise PreflightError("inputs.json missing pinned_upstream['betterToc.qmd']")

        supported_fw = tuple(str(x) for x in data.get("supported_firmwares", [data.get("firmware", "")]) if str(x))
        supported_arch = tuple(str(x) for x in data.get("supported_architectures", []) if str(x))
        unsafe_qmds = tuple(str(x) for x in data.get("unsafe_qmds", []) if str(x))
        if not supported_fw:
            raise PreflightError("inputs.json missing supported_firmwares")
        if not supported_arch:
            raise PreflightError("inputs.json missing supported_architectures")
        if not {"openDocumentListener.qmd", "floating.qmd"} <= set(unsafe_qmds):
            raise PreflightError("inputs.json unsafe_qmds must include openDocumentListener.qmd and floating.qmd")

        bt_sha = str(pinned_raw.get("sha256", "")).lower()
        if not SHA256_RE.match(bt_sha):
            raise PreflightError("inputs.json pinned_upstream['betterToc.qmd'].sha256 is invalid")

        bt_legacy_hashes: set[str] = set()
        for h in pinned_raw.get("recognized_legacy_sha256", []):
            norm = str(h).lower()
            if not SHA256_RE.match(norm):
                raise PreflightError(f"Invalid sha256 in betterToc.qmd recognized_legacy_sha256: {h!r}")
            bt_legacy_hashes.add(norm)

        rec_legacy_raw = data.get("recognized_legacy_sha256", {})
        if not isinstance(rec_legacy_raw, dict):
            raise PreflightError("inputs.json recognized_legacy_sha256 must be an object")
        rec_legacy: dict[str, frozenset[str]] = {}
        for name in legacy_raw:
            hashes: set[str] = set()
            for h in rec_legacy_raw.get(name, []):
                norm = str(h).lower()
                if not SHA256_RE.match(norm):
                    raise PreflightError(f"Invalid sha256 in recognized_legacy_sha256[{name}]: {h!r}")
                hashes.add(norm)
            rec_legacy[str(name)] = frozenset(hashes)

        owned_qmds: dict[str, dict[str, str]] = {}
        for name, meta in owned_raw.items():
            if not isinstance(meta, dict) or not meta.get("path") or not meta.get("remote_path"):
                raise PreflightError(f"Invalid owned_qmds entry: {name}")
            owned_qmds[str(name)] = {
                "path": str(meta["path"]),
                "remote_path": str(meta["remote_path"]),
            }

        legacy_files = {str(k): str(v) for k, v in legacy_raw.items()}
        forbidden = tuple(str(x) for x in data.get("forbidden_bundle_entries", []))

        pinned_bt = {
            "sha256": bt_sha,
            "commit": str(pinned_raw.get("commit", "")),
            "repo": str(pinned_raw.get("repo", "")),
            "upstream_path": str(pinned_raw.get("upstream_path", "3.26/betterToc.qmd")),
        }

        return cls(
            root=root,
            package=str(data.get("package", "remarkable-doc-links")),
            firmware=str(data.get("firmware", supported_fw[0])),
            supported_firmwares=supported_fw,
            supported_architectures=supported_arch,
            unsafe_qmds=unsafe_qmds,
            owned_qmds=owned_qmds,
            legacy_files=legacy_files,
            recognized_legacy_sha256=rec_legacy,
            pinned_bettertoc=pinned_bt,
            recognized_legacy_bettertoc_sha256=frozenset(bt_legacy_hashes),
            forbidden_bundle_entries=forbidden,
        )

    def _matches_forbidden(self, rel_path: str) -> str | None:
        name = Path(rel_path).name
        for pat in self.forbidden_bundle_entries:
            if fnmatch.fnmatch(name, pat) or fnmatch.fnmatch(rel_path, pat):
                return pat
        return None

    def verify_local_bundle(self) -> dict[str, LocalPayload]:
        payloads: dict[str, LocalPayload] = {}
        files_dir = self.root / "files"
        if not files_dir.is_dir():
            raise PreflightError(f"Missing payload directory: {files_dir}")

        for p in sorted(files_dir.iterdir()):
            if not p.is_file():
                continue
            hit = self._matches_forbidden(f"files/{p.name}")
            if hit:
                raise PreflightError(f"Forbidden file present in local files/: {p.name} (matched {hit})")

        for name, meta in self.owned_qmds.items():
            rel = meta["path"]
            hit = self._matches_forbidden(rel)
            if hit:
                raise PreflightError(f"Owned QMD matches forbidden pattern: {rel} (matched {hit})")
            src = self.root / rel
            if not src.is_file():
                raise PreflightError(f"Missing local payload file: {src}")
            raw = src.read_bytes()
            payloads[name] = LocalPayload(
                name=name,
                local_path=src,
                remote_path=meta["remote_path"],
                sha256=hashlib.sha256(raw).hexdigest(),
                size_bytes=len(raw),
            )

        sums_path = self.root / "SHA256SUMS"
        if sums_path.is_file():
            for line in sums_path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                parts = line.split("  ", 1)
                if len(parts) != 2 or not SHA256_RE.match(parts[0]):
                    raise PreflightError(f"Malformed SHA256SUMS line: {line!r}")
                expected_sha, rel = parts
                target = self.root / rel
                if not target.is_file():
                    raise PreflightError(f"SHA256SUMS references missing file: {rel}")
                actual_sha = sha256_local_file(target)
                if actual_sha != expected_sha:
                    raise PreflightError(
                        f"Local bundle checksum mismatch for {rel}: got {actual_sha}, expected {expected_sha}"
                    )

        manifest_path = self.root / "release-manifest.json"
        if manifest_path.is_file():
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                raise PreflightError(f"Invalid release-manifest.json: {exc}") from exc
            files_map = manifest.get("files")
            if not isinstance(files_map, dict) or not files_map:
                raise PreflightError("release-manifest.json missing valid files map")
            for rel, expected_sha in files_map.items():
                if not SHA256_RE.match(str(expected_sha)):
                    raise PreflightError(f"Invalid sha256 in release-manifest.json for {rel}")
                target = self.root / str(rel)
                if not target.is_file():
                    raise PreflightError(f"release-manifest.json references missing file: {rel}")
                actual_sha = sha256_local_file(target)
                if actual_sha != str(expected_sha):
                    raise PreflightError(
                        f"Local release-manifest checksum mismatch for {rel}: got {actual_sha}, expected {expected_sha}"
                    )

        return payloads


def sha256_local_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def remote_target(host: str, user: str) -> str:
    return host if "@" in host else f"{user}@{host}"


def remote_shell(command: str) -> str:
    return f"sh -lc {shlex.quote(command)}"


def _decode_stream(stream: str | bytes | None) -> str:
    if stream is None:
        return ""
    if isinstance(stream, bytes):
        return stream.decode("utf-8", errors="replace")
    return stream


def _strip_sentinel(stdout: str, marker: str) -> tuple[bool, str]:
    lines = stdout.splitlines()
    while lines and lines[-1] == "":
        lines.pop()
    if lines and lines[-1] == marker:
        lines.pop()
        return True, "\n".join(lines)
    return False, stdout


@dataclass(frozen=True)
class RemoteSession:
    host: str
    user: str
    transport: str
    timeout: int = DEFAULT_TIMEOUT
    recovery_hint: str = "inspect and run --resume or --rollback"

    @property
    def target(self) -> str:
        return remote_target(self.host, self.user)

    def _argv(self, remote_command: str) -> list[str]:
        if self.transport == "ssh":
            return ["ssh", "-o", "BatchMode=yes", self.target, remote_command]
        if self.transport == "tailscale-ssh":
            return ["tailscale", "ssh", self.target, remote_command]
        raise PreflightError(f"Unsupported transport: {self.transport}")

    def run(self, command: str, *, timeout: int | None = None, check: bool = True) -> RemoteResult:
        eff_timeout = self.timeout if timeout is None else timeout
        argv = self._argv(remote_shell(command))
        try:
            completed = subprocess.run(
                argv,
                stdin=subprocess.DEVNULL,
                text=True,
                capture_output=True,
                timeout=eff_timeout,
            )
        except FileNotFoundError as exc:
            raise TabletError(f"{self.transport}: command not found") from exc
        except subprocess.TimeoutExpired as exc:
            raise TabletError(f"{self.transport}: timed out after {eff_timeout}s") from exc

        result = RemoteResult(
            stdout=completed.stdout,
            stderr=completed.stderr,
            returncode=completed.returncode,
        )
        if check and result.returncode != 0:
            detail = (result.stderr or result.stdout or f"exit {result.returncode}").strip()
            raise TabletError(f"{self.transport}: {detail}")
        return result

    def run_mutating(self, command: str, *, timeout: int | None = None) -> str:
        eff_timeout = self.timeout if timeout is None else timeout
        marker = f"__DOCLINKS_OK__:{secrets.token_hex(12)}"
        wrapped = f"set -e\n{command}\nprintf '\\n{marker}\\n'"
        argv = self._argv(remote_shell(wrapped))
        try:
            completed = subprocess.run(
                argv,
                stdin=subprocess.DEVNULL,
                text=True,
                capture_output=True,
                timeout=eff_timeout,
            )
        except FileNotFoundError as exc:
            raise TabletError(f"{self.transport}: command not found") from exc
        except subprocess.TimeoutExpired as exc:
            raise AmbiguousRemoteError(
                f"{self.transport}: mutating command timed out after {eff_timeout}s; "
                f"remote state is ambiguous, {self.recovery_hint}"
            ) from exc

        if completed.returncode == 255:
            detail = (completed.stderr or completed.stdout or "exit 255").strip()
            raise AmbiguousRemoteError(
                f"{self.transport}: connection dropped during mutating command ({detail}); "
                f"remote state is ambiguous, {self.recovery_hint}"
            )

        found, cleaned = _strip_sentinel(completed.stdout, marker)
        if completed.returncode != 0:
            if found:
                raise AmbiguousRemoteError(
                    f"{self.transport}: mutating command emitted completion sentinel but exited {completed.returncode}; "
                    f"remote state is ambiguous, {self.recovery_hint}"
                )
            detail = (completed.stderr or completed.stdout or f"exit {completed.returncode}").strip()
            raise TabletError(f"{self.transport}: {detail}")

        if not found:
            raise AmbiguousRemoteError(
                f"{self.transport}: mutating command exited 0 without completion sentinel; "
                f"remote state is ambiguous, {self.recovery_hint}"
            )
        return cleaned

    def write_bytes(self, remote_path: str, content: bytes, *, timeout: int | None = None) -> None:
        eff_timeout = self.timeout if timeout is None else timeout
        marker = f"__DOCLINKS_OK__:{secrets.token_hex(12)}"
        parent = str(Path(remote_path).parent)
        command = (
            "umask 077\n"
            f"mkdir -p {shlex.quote(parent)}\n"
            f"tmp=$(mktemp {shlex.quote(remote_path)}.tmp.XXXXXX)\n"
            f'if cat >"$tmp" && mv "$tmp" {shlex.quote(remote_path)}; then\n'
            f"  printf '\\n{marker}\\n'\n"
            "else\n"
            "  rc=$?\n"
            '  rm -f "$tmp"\n'
            '  exit "$rc"\n'
            "fi"
        )
        argv = self._argv(remote_shell(command))
        try:
            completed = subprocess.run(
                argv,
                input=content,
                capture_output=True,
                timeout=eff_timeout,
            )
        except FileNotFoundError as exc:
            raise TabletError(f"{self.transport}: command not found") from exc
        except subprocess.TimeoutExpired as exc:
            raise AmbiguousRemoteError(
                f"{self.transport}: remote write timed out after {eff_timeout}s for {remote_path}; "
                f"remote state is ambiguous, {self.recovery_hint}"
            ) from exc

        stdout = _decode_stream(completed.stdout)
        stderr = _decode_stream(completed.stderr)
        if completed.returncode == 255:
            detail = (stderr or stdout or "exit 255").strip()
            raise AmbiguousRemoteError(
                f"{self.transport}: connection dropped during write to {remote_path} ({detail}); "
                f"remote state is ambiguous, {self.recovery_hint}"
            )

        found, _ = _strip_sentinel(stdout, marker)
        if completed.returncode != 0:
            if found:
                raise AmbiguousRemoteError(
                    f"{self.transport}: write to {remote_path} emitted completion sentinel but exited {completed.returncode}; "
                    f"remote state is ambiguous, {self.recovery_hint}"
                )
            detail = (stderr or stdout or f"exit {completed.returncode}").strip()
            raise TabletError(f"{self.transport}: remote write failed for {remote_path}: {detail}")

        if not found:
            raise AmbiguousRemoteError(
                f"{self.transport}: write to {remote_path} exited 0 without completion sentinel; "
                f"remote state is ambiguous, {self.recovery_hint}"
            )

    def write_text(self, remote_path: str, content: str, *, timeout: int | None = None) -> None:
        self.write_bytes(remote_path, content.encode("utf-8"), timeout=timeout)

    def read_text(self, remote_path: str, *, timeout: int | None = None) -> str:
        res = self.run(f"cat {shlex.quote(remote_path)}", timeout=timeout)
        return res.stdout

    def exists(self, remote_path: str) -> bool:
        res = self.run(
            f"if [ -e {shlex.quote(remote_path)} ] || [ -L {shlex.quote(remote_path)} ]; then printf '__EXISTS__=yes\\n'; else printf '__EXISTS__=no\\n'; fi"
        )
        out = res.stdout.strip()
        if out == "__EXISTS__=yes":
            return True
        if out == "__EXISTS__=no":
            return False
        raise TabletError(f"Unreadable existence check for {remote_path}: {out!r}")

    def is_dir(self, remote_path: str) -> bool:
        res = self.run(
            f"if [ -d {shlex.quote(remote_path)} ]; then printf '__ISDIR__=yes\\n'; else printf '__ISDIR__=no\\n'; fi"
        )
        out = res.stdout.strip()
        if out == "__ISDIR__=yes":
            return True
        if out == "__ISDIR__=no":
            return False
        raise TabletError(f"Unreadable directory check for {remote_path}: {out!r}")

    def sha256_file(self, remote_path: str) -> str | None:
        res = self.run(
            f"if [ -e {shlex.quote(remote_path)} ] || [ -L {shlex.quote(remote_path)} ]; then "
            f"if [ -f {shlex.quote(remote_path)} ]; then sha256sum {shlex.quote(remote_path)}; "
            f"else printf '__NOT_REGULAR__\\n'; fi; "
            f"else printf '__MISSING__\\n'; fi"
        )
        out = res.stdout.strip()
        if out == "__MISSING__":
            return None
        if out == "__NOT_REGULAR__":
            raise PreflightError(f"Expected regular file at {remote_path}")
        first = out.split()[0].lower() if out.split() else ""
        if not SHA256_RE.match(first):
            raise TabletError(f"Unreadable sha256sum for {remote_path}: {out!r}")
        return first


def select_transport(
    host: str,
    user: str,
    transport_pref: str,
    timeout: int = DEFAULT_TIMEOUT,
    *,
    recovery_hint: str = "inspect and run --resume or --rollback",
) -> RemoteSession:
    if transport_pref == "ssh":
        candidates = ["ssh"]
    elif transport_pref == "tailscale-ssh":
        candidates = ["tailscale-ssh"]
    elif transport_pref == "auto":
        candidates = ["tailscale-ssh", "ssh"]
    else:
        raise PreflightError(f"Unsupported transport: {transport_pref}")

    errors: list[str] = []
    probe_token = f"__DOCLINKS_PROBE__:{secrets.token_hex(8)}"
    for transport in candidates:
        session = RemoteSession(
            host=host,
            user=user,
            transport=transport,
            timeout=timeout,
            recovery_hint=recovery_hint,
        )
        try:
            res = session.run(f"printf '{probe_token}\\n'", timeout=timeout)
            if res.stdout.strip() == probe_token:
                return session
            errors.append(f"{transport}: unexpected probe reply {res.stdout.strip()!r}")
        except TabletError as exc:
            errors.append(str(exc))
    raise PreflightError("Tablet unreachable before mutation: " + " | ".join(errors))


def _parse_kv_lines(text: str) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for line in text.splitlines():
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        parsed[key.strip()] = val.strip()
    return parsed


def _parse_df_line(line: str, label: str) -> tuple[int, int]:
    parts = line.split()
    if len(parts) < 5:
        raise PreflightError(f"{label} df output unreadable: {line!r}")
    avail_raw = parts[3]
    pct_raw = parts[4]
    if not NON_NEG_INT_RE.match(avail_raw):
        raise PreflightError(f"{label} available KB unreadable: {line!r}")
    m = PCT_RE.match(pct_raw)
    if not m:
        raise PreflightError(f"{label} usage percentage unreadable: {line!r}")
    return int(m.group(1)), int(avail_raw)


def _require_yes_no(kv: dict[str, str], key: str) -> bool:
    val = kv.get(key)
    if val == "yes":
        return True
    if val == "no":
        return False
    raise PreflightError(f"Tablet health field {key} unreadable: {val!r}")


def inspect_tablet_health(session: RemoteSession, inventory: ReleaseInventory) -> TabletHealth:
    lines = [
        "fw=$(. /etc/os-release 2>/dev/null && printf '%s' \"$IMG_VERSION\" || true)",
        "printf 'FIRMWARE=%s\\n' \"$fw\"",
        "arch=$(uname -m 2>/dev/null || true)",
        "printf 'ARCH=%s\\n' \"$arch\"",
        "root_df=$(df -Pk / 2>/dev/null | sed -n 2p || true)",
        "printf 'ROOT_DF=%s\\n' \"$root_df\"",
        "home_df=$(df -Pk /home/root 2>/dev/null | sed -n 2p || true)",
        "printf 'HOME_DF=%s\\n' \"$home_df\"",
        f"if [ -x {shlex.quote(REMOTE_START_CMD)} ]; then printf 'XOVI_START=yes\\n'; else printf 'XOVI_START=no\\n'; fi",
        f"if [ -d {shlex.quote(REMOTE_QMD_DIR)} ]; then printf 'QMD_DIR=yes\\n'; else printf 'QMD_DIR=no\\n'; fi",
        "xa=$(systemctl is-active xochitl 2>/dev/null || true)",
        "printf 'XOCHITL_ACTIVE=%s\\n' \"$xa\"",
        "xp=$(systemctl show xochitl -p MainPID --value 2>/dev/null || true)",
        "printf 'XOCHITL_PID=%s\\n' \"$xp\"",
        'case "$xp" in',
        "  ''|*[!0-9]*|0) printf 'XOVI_STATE=unreadable\\n' ;;",
        '  *) m="/proc/$xp/maps"; '
        'if grep -q /home/root/xovi/xovi.so "$m" 2>/dev/null; then printf \'XOVI_STATE=injected\\n\'; '
        'elif [ -r "$m" ]; then printf \'XOVI_STATE=stock\\n\'; '
        "else printf 'XOVI_STATE=unreadable\\n'; fi ;;",
        "esac",
        "if [ -p /run/xovi-mb ]; then printf 'XOVI_MB_PIPE=yes\\n'; else printf 'XOVI_MB_PIPE=no\\n'; fi",
        f"if [ -f {shlex.quote(REMOTE_BROKER)} ]; then printf 'BROKER=yes\\n'; else printf 'BROKER=no\\n'; fi",
        f"if [ -f {shlex.quote(REMOTE_LIBRARIAN)} ]; then printf 'LIBRARIAN=yes\\n'; else printf 'LIBRARIAN=no\\n'; fi",
    ]
    for qmd in inventory.unsafe_qmds:
        qpath = f"{REMOTE_QMD_DIR}/{qmd}"
        lines.append(
            f"if [ -e {shlex.quote(qpath)} ] || [ -L {shlex.quote(qpath)} ]; then printf 'UNSAFE:{qmd}=present\\n'; else printf 'UNSAFE:{qmd}=absent\\n'; fi"
        )
    lines.append("printf '__HEALTH_END__=1\\n'")

    res = session.run("\n".join(lines))
    kv = _parse_kv_lines(res.stdout)
    if kv.get("__HEALTH_END__") != "1":
        raise PreflightError("Tablet health inspection output truncated or unreadable")

    firmware = kv.get("FIRMWARE", "")
    if not firmware:
        raise PreflightError("Tablet firmware version unreadable from /etc/os-release")
    arch = kv.get("ARCH", "")
    if not arch:
        raise PreflightError("Tablet architecture unreadable from uname -m")

    rootfs_use_pct, _ = _parse_df_line(kv.get("ROOT_DF", ""), "rootfs")
    home_use_pct, home_avail_kb = _parse_df_line(kv.get("HOME_DF", ""), "/home/root")

    xovi_start_exec = _require_yes_no(kv, "XOVI_START")
    qmd_dir_exists = _require_yes_no(kv, "QMD_DIR")
    xochitl_active = kv.get("XOCHITL_ACTIVE") == "active"

    pid_raw = kv.get("XOCHITL_PID", "")
    xochitl_pid = int(pid_raw) if POS_INT_RE.match(pid_raw) else 0

    xovi_state = kv.get("XOVI_STATE", "")
    if xovi_state not in ("injected", "stock", "unreadable"):
        raise PreflightError(f"Tablet XOVI state unreadable: {xovi_state!r}")

    xovi_mb_pipe = _require_yes_no(kv, "XOVI_MB_PIPE")
    broker_present = _require_yes_no(kv, "BROKER")
    librarian_present = _require_yes_no(kv, "LIBRARIAN")

    unsafe_present: list[str] = []
    for qmd in inventory.unsafe_qmds:
        state = kv.get(f"UNSAFE:{qmd}")
        if state == "present":
            unsafe_present.append(qmd)
        elif state != "absent":
            raise PreflightError(f"Unsafe QMD check for {qmd} unreadable: {state!r}")

    return TabletHealth(
        firmware=firmware,
        architecture=arch,
        rootfs_use_pct=rootfs_use_pct,
        home_use_pct=home_use_pct,
        home_avail_kb=home_avail_kb,
        xovi_start_executable=xovi_start_exec,
        qmd_dir_exists=qmd_dir_exists,
        xochitl_active=xochitl_active,
        xochitl_pid=xochitl_pid,
        xovi_state=xovi_state,
        xovi_mb_pipe=xovi_mb_pipe,
        unsafe_qmds_present=tuple(unsafe_present),
        broker_present=broker_present,
        librarian_present=librarian_present,
    )


def wait_for_broker_pipe_ready(
    session: RemoteSession,
    inventory: ReleaseInventory,
    health: TabletHealth,
    *,
    timeout_s: float | None = None,
    poll_interval_s: float = 0.5,
) -> TabletHealth:
    if timeout_s is None:
        raw = os.environ.get("DOC_LINKS_PIPE_WAIT_S", "10").strip()
        try:
            timeout_s = max(0.0, float(raw))
        except ValueError:
            timeout_s = 10.0

    deadline = time.monotonic() + timeout_s
    while (
        health.xochitl_active
        and health.xochitl_pid > 0
        and health.xovi_state == "injected"
        and health.broker_present
        and not health.xovi_mb_pipe
        and not health.unsafe_qmds_present
        and time.monotonic() < deadline
    ):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(poll_interval_s, remaining))
        health = inspect_tablet_health(session, inventory)
    return health


def check_unsafe_qmds_absent(
    session: RemoteSession,
    unsafe_qmds: tuple[str, ...],
    *,
    error_cls: type[TabletError] = PreflightError,
) -> None:
    lines: list[str] = []
    for qmd in unsafe_qmds:
        qpath = f"{REMOTE_QMD_DIR}/{qmd}"
        lines.append(
            f"if [ -e {shlex.quote(qpath)} ] || [ -L {shlex.quote(qpath)} ]; then printf 'UNSAFE:{qmd}=present\\n'; else printf 'UNSAFE:{qmd}=absent\\n'; fi"
        )
    lines.append("printf '__UNSAFE_END__=1\\n'")

    try:
        res = session.run("\n".join(lines))
    except TabletError as exc:
        raise error_cls(f"Unsafe QMD check failed: {exc}") from exc

    kv = _parse_kv_lines(res.stdout)
    if kv.get("__UNSAFE_END__") != "1":
        raise error_cls("Unsafe QMD check output truncated; treating unsafe QMDs as present")

    present: list[str] = []
    for qmd in unsafe_qmds:
        state = kv.get(f"UNSAFE:{qmd}")
        if state == "present":
            present.append(qmd)
        elif state != "absent":
            raise error_cls(f"Unsafe QMD check for {qmd} returned {state!r}; treating as present")

    if present:
        raise error_cls(
            f"Refusing to proceed while unsafe QMD(s) are live in {REMOTE_QMD_DIR}: {', '.join(present)}"
        )


def backup_entry_path(backup_dir: str, backup_name: str) -> str:
    if (
        not backup_name
        or backup_name.startswith("/")
        or "\\" in backup_name
        or ".." in Path(backup_name).parts
        or Path(backup_name).name in ("", ".", "..")
    ):
        raise PreflightError(f"Invalid backup_name in manifest: {backup_name!r}")
    if backup_name.startswith("files/"):
        rel = backup_name[len("files/"):]
        if not rel or rel.startswith("/"):
            raise PreflightError(f"Invalid backup_name in manifest: {backup_name!r}")
        return f"{backup_dir}/{backup_name}"
    return f"{backup_dir}/files/{backup_name}"


def _verify_no_unreferenced_backup_files(
    session: RemoteSession,
    backup_dir: str,
    referenced_backup_paths: set[str],
) -> None:
    files_dir = f"{backup_dir}/files"
    cmd = (
        f"d={shlex.quote(files_dir)}\n"
        'if [ -L "$d" ]; then\n'
        "  printf '__FILES_NOT_DIR__\\n'\n"
        'elif [ -d "$d" ]; then\n'
        '  cd "$d" && find . -print\n'
        'elif [ -e "$d" ]; then\n'
        "  printf '__FILES_NOT_DIR__\\n'\n"
        "fi\n"
        "printf '__FILES_END__\\n'"
    )
    res = session.run(cmd)
    lines = res.stdout.splitlines()
    if not lines or lines[-1].strip() != "__FILES_END__":
        raise PreflightError(f"Could not inspect backup files directory under {backup_dir}")
    body = lines[:-1]
    if "__FILES_NOT_DIR__" in body:
        raise PreflightError(f"Backup files path is not a directory: {files_dir}")

    unreferenced: list[str] = []
    for raw in body:
        entry = raw.strip()
        if not entry or entry == ".":
            continue
        rel = entry[2:] if entry.startswith("./") else entry
        full = f"{files_dir}/{rel}"
        if full not in referenced_backup_paths:
            unreferenced.append(rel)
    if unreferenced:
        raise PreflightError(
            f"Backup directory {backup_dir} contains unreferenced file(s) not declared in manifest.json: "
            + ", ".join(sorted(unreferenced))
        )


def verify_backup_dir(
    session: RemoteSession,
    backup_dir: str,
    *,
    required_paths: set[str] | frozenset[str] | None = None,
    expected_entries: dict[str, tuple[bool, str | None]] | None = None,
    expected_package: str | None = None,
    require_baseline: bool = False,
    allowed_remote_paths: set[str] | frozenset[str] | None = None,
    unsafe_qmds: tuple[str, ...] = ("openDocumentListener.qmd", "floating.qmd"),
    check_unreferenced_files: bool = True,
) -> dict[str, Any]:
    manifest_path = f"{backup_dir}/manifest.json"
    try:
        raw = session.read_text(manifest_path)
    except TabletError as exc:
        raise PreflightError(f"Backup manifest unreadable at {manifest_path}: {exc}") from exc

    try:
        manifest = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise PreflightError(f"Backup manifest is invalid JSON at {manifest_path}: {exc}") from exc

    if not isinstance(manifest, dict):
        raise PreflightError(f"Backup manifest must be a JSON object: {manifest_path}")
    if manifest.get("schema_version") != 1:
        raise PreflightError(
            f"Backup manifest at {manifest_path} has unsupported schema_version: {manifest.get('schema_version')!r}"
        )
    if expected_package is not None and manifest.get("package") != expected_package:
        raise PreflightError(
            f"Backup manifest at {manifest_path} has unexpected package: {manifest.get('package')!r} "
            f"(expected {expected_package!r})"
        )
    if require_baseline and manifest.get("baseline") is not True:
        raise PreflightError(f"Backup manifest at {manifest_path} is not marked as baseline=true")

    files = manifest.get("files")
    if not isinstance(files, list) or not files:
        raise PreflightError(f"Backup manifest at {manifest_path} is missing a non-empty files list")

    unsafe_names = set(unsafe_qmds)
    by_remote_path: dict[str, tuple[bool, str | None]] = {}
    referenced_backup_paths: set[str] = set()
    for entry in files:
        if not isinstance(entry, dict):
            raise PreflightError(f"Backup manifest at {manifest_path} contains a non-object entry")
        remote_path = entry.get("remote_path")
        backup_name = entry.get("backup_name")
        existed = entry.get("existed")
        if not isinstance(remote_path, str) or not remote_path:
            raise PreflightError(f"Backup manifest entry missing remote_path in {manifest_path}")
        if remote_path in by_remote_path:
            raise PreflightError(f"Backup manifest contains duplicate remote_path {remote_path} in {manifest_path}")
        if allowed_remote_paths is not None:
            if Path(remote_path).name in unsafe_names:
                raise PreflightError(
                    f"Backup manifest at {manifest_path} references unsafe QMD path: {remote_path}"
                )
            if remote_path not in allowed_remote_paths:
                raise PreflightError(
                    f"Backup manifest at {manifest_path} references out-of-scope path: {remote_path}"
                )
        if not isinstance(backup_name, str) or not backup_name:
            raise PreflightError(f"Backup manifest entry missing backup_name in {manifest_path}")
        bpath = backup_entry_path(backup_dir, backup_name)
        if not isinstance(existed, bool):
            raise PreflightError(f"Backup manifest entry has non-boolean existed flag in {manifest_path}")
        if existed:
            expected_sha = str(entry.get("sha256", "")).lower()
            if not SHA256_RE.match(expected_sha):
                raise PreflightError(
                    f"Backup manifest entry for {remote_path} missing valid sha256 in {manifest_path}"
                )
            actual_sha = session.sha256_file(bpath)
            if actual_sha is None:
                raise PreflightError(f"Backup file missing on tablet: {bpath}")
            if actual_sha != expected_sha:
                raise PreflightError(
                    f"Backup file checksum mismatch at {bpath}: got {actual_sha}, expected {expected_sha}"
                )
            by_remote_path[remote_path] = (True, expected_sha)
            referenced_backup_paths.add(bpath)
        else:
            if entry.get("sha256") is not None:
                raise PreflightError(
                    f"Backup manifest entry for absent {remote_path} must have sha256=null in {manifest_path}"
                )
            by_remote_path[remote_path] = (False, None)

    if required_paths is not None:
        missing = sorted(p for p in required_paths if p not in by_remote_path)
        if missing:
            raise PreflightError(
                f"Backup manifest at {manifest_path} is incomplete; missing target(s): {', '.join(missing)}"
            )

    if expected_entries is not None:
        for remote_path, (want_existed, want_sha) in sorted(expected_entries.items()):
            if remote_path not in by_remote_path:
                raise PreflightError(
                    f"Backup manifest at {manifest_path} is incomplete; missing target {remote_path}"
                )
            got_existed, got_sha = by_remote_path[remote_path]
            if got_existed != want_existed or got_sha != want_sha:
                raise PreflightError(
                    f"Backup manifest entry mismatch for {remote_path} in {manifest_path}: "
                    f"got existed={got_existed} sha256={got_sha}, expected existed={want_existed} sha256={want_sha}"
                )

    if check_unreferenced_files:
        _verify_no_unreferenced_backup_files(session, backup_dir, referenced_backup_paths)

    return manifest


def resolve_doctor_cmd(script_root: Path, explicit: Path | None) -> Path | None:
    if explicit is not None:
        return explicit.resolve()
    candidate = script_root.parent.parent / "bin" / "doctor"
    return candidate if candidate.is_file() else None


def required_baseline_paths(inventory: ReleaseInventory) -> frozenset[str]:
    return frozenset(meta["remote_path"] for meta in inventory.owned_qmds.values())


def allowed_managed_paths(inventory: ReleaseInventory) -> frozenset[str]:
    unsafe = set(inventory.unsafe_qmds)
    candidates = {
        *(meta["remote_path"] for meta in inventory.owned_qmds.values()),
        *inventory.legacy_files.values(),
        REMOTE_BETTERTOC,
    }
    return frozenset(p for p in candidates if Path(p).name not in unsafe)


def save_transaction(session: RemoteSession, tx: dict[str, Any]) -> None:
    session.write_text(TRANSACTION_PATH, json.dumps(tx, indent=2, sort_keys=True) + "\n")


def _validate_uninstall_targets(targets: Any) -> None:
    if not isinstance(targets, list) or not targets:
        raise PreflightError("Uninstall transaction targets must be a non-empty list")
    for target in targets:
        if not isinstance(target, dict):
            raise PreflightError("Uninstall transaction target must be an object")
        for key in ("remote_path", "backup_name"):
            val = target.get(key)
            if not isinstance(val, str) or not val:
                raise PreflightError(f"Uninstall transaction target missing valid {key}")
        existed = target.get("baseline_existed")
        if not isinstance(existed, bool):
            raise PreflightError("Uninstall transaction target has non-boolean baseline_existed")
        base_sha = target.get("baseline_sha256")
        if existed:
            if not isinstance(base_sha, str) or not SHA256_RE.match(base_sha):
                raise PreflightError(f"Uninstall transaction target missing valid baseline_sha256 for {target['remote_path']}")
        elif base_sha is not None:
            raise PreflightError(f"Uninstall transaction target for absent {target['remote_path']} must have baseline_sha256=null")
        installed_known = target.get("installed_known")
        if not isinstance(installed_known, bool):
            raise PreflightError("Uninstall transaction target has non-boolean installed_known")
        inst_sha = target.get("installed_sha256")
        if inst_sha is not None and (not isinstance(inst_sha, str) or not SHA256_RE.match(inst_sha)):
            raise PreflightError(f"Uninstall transaction target has invalid installed_sha256 for {target['remote_path']}")


def load_transaction(
    session: RemoteSession,
    *,
    expected_operation: str | None = None,
) -> dict[str, Any]:
    if not session.exists(TRANSACTION_PATH):
        raise PreflightError(f"No active transaction found at {TRANSACTION_PATH}")
    try:
        raw = session.read_text(TRANSACTION_PATH)
        tx = json.loads(raw)
    except (TabletError, json.JSONDecodeError) as exc:
        raise PreflightError(f"Could not read transaction state at {TRANSACTION_PATH}: {exc}") from exc
    if not isinstance(tx, dict) or tx.get("schema_version") != 1:
        raise PreflightError(f"Unsupported or invalid transaction state at {TRANSACTION_PATH}")

    operation = tx.get("operation", "install")
    if operation not in ("install", "uninstall"):
        raise PreflightError(f"Unknown transaction operation: {operation!r}")
    if expected_operation is not None and operation != expected_operation:
        if operation == "uninstall":
            raise PreflightError(
                f"Active transaction at {TRANSACTION_PATH} is an uninstall (run_id={tx.get('run_id')}); "
                "run uninstall.py --resume to finish recovery."
            )
        raise PreflightError(
            f"Active transaction at {TRANSACTION_PATH} is an install (run_id={tx.get('run_id')}); "
            "run install.py --resume or install.py --rollback."
        )

    stage = tx.get("stage")
    if operation == "install":
        if stage not in {s.value for s in InstallStage}:
            raise PreflightError(f"Unknown transaction stage: {stage!r}")
        for key in ("run_id", "staging_dir", "backup_dir", "baseline_dir", "writes", "removals"):
            if key not in tx:
                raise PreflightError(f"Transaction missing required field: {key}")
        if not isinstance(tx["writes"], list) or not isinstance(tx["removals"], list):
            raise PreflightError("Transaction writes/removals must be lists")
    else:
        if stage not in {s.value for s in UninstallStage}:
            raise PreflightError(f"Unknown uninstall transaction stage: {stage!r}")
        for key in ("run_id", "manifest_dir", "is_baseline", "targets"):
            if key not in tx:
                raise PreflightError(f"Uninstall transaction missing required field: {key}")
        if not isinstance(tx["manifest_dir"], str) or not tx["manifest_dir"]:
            raise PreflightError("Uninstall transaction manifest_dir must be a non-empty string")
        if not isinstance(tx["is_baseline"], bool):
            raise PreflightError("Uninstall transaction is_baseline must be a boolean")
        _validate_uninstall_targets(tx["targets"])

    return tx


def peek_active_operation(session: RemoteSession) -> str | None:
    if session.exists(TRANSACTION_PATH):
        try:
            parsed = json.loads(session.read_text(TRANSACTION_PATH))
            if isinstance(parsed, dict):
                op = parsed.get("operation", "install")
                if op in ("install", "uninstall"):
                    return op
        except (TabletError, json.JSONDecodeError):
            pass
    owner_path = f"{LOCK_DIR}/owner.json"
    if session.exists(owner_path):
        try:
            owner = json.loads(session.read_text(owner_path))
            if isinstance(owner, dict):
                op = owner.get("operation")
                if op in UNINSTALL_LOCK_OPERATIONS:
                    return "uninstall"
                if op in INSTALL_LOCK_OPERATIONS:
                    return "install"
        except (TabletError, json.JSONDecodeError):
            pass
    return None


def _pid_is_alive(pid: Any) -> bool:
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def make_lock_owner(
    session: RemoteSession,
    *,
    writer_id: str,
    operation: str,
    run_id: str,
    created_at: str,
) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "writer_id": writer_id,
        "operation": operation,
        "run_id": run_id,
        "created_at": created_at,
        "host": session.host,
        "user": session.user,
        "transport": session.transport,
        "local_host": socket.gethostname(),
        "pid": os.getpid(),
    }


def acquire_lock(
    session: RemoteSession,
    *,
    writer_id: str,
    operation: str,
    run_id: str,
    created_at: str,
) -> None:
    owner_json = json.dumps(
        make_lock_owner(
            session,
            writer_id=writer_id,
            operation=operation,
            run_id=run_id,
            created_at=created_at,
        ),
        indent=2,
        sort_keys=True,
    )
    owner_path = f"{LOCK_DIR}/owner.json"
    cmd = (
        "umask 077\n"
        f"mkdir -p {shlex.quote(STATE_DIR)}\n"
        f"if ! mkdir {shlex.quote(LOCK_DIR)} 2>/dev/null; then\n"
        "  echo 'writer lock already held' >&2\n"
        "  exit 17\n"
        "fi\n"
        f"printf '%s\\n' {shlex.quote(owner_json)} > {shlex.quote(owner_path)}"
    )
    try:
        session.run_mutating(cmd)
    except AmbiguousRemoteError:
        raise
    except TabletError as exc:
        raise LockError(f"Could not acquire single-writer lock {LOCK_DIR}: {exc}") from exc


def release_writer_lock(session: RemoteSession, writer_id: str) -> None:
    owner_path = f"{LOCK_DIR}/owner.json"
    cmd = (
        f"if [ -f {shlex.quote(owner_path)} ] && grep -q {shlex.quote(writer_id)} {shlex.quote(owner_path)} 2>/dev/null; then\n"
        f"  rm -rf {shlex.quote(LOCK_DIR)}\n"
        "fi"
    )
    session.run_mutating(cmd)


def _acquire_recovery_lock(
    session: RemoteSession,
    *,
    writer_id: str,
    operation: str,
    run_id: str,
    created_at: str,
    break_stale_lock: bool,
) -> None:
    rec_owner_path = f"{RECOVERY_LOCK_DIR}/owner.json"
    rec_owner_json = json.dumps(
        make_lock_owner(
            session,
            writer_id=writer_id,
            operation=f"{operation}:recovery",
            run_id=run_id,
            created_at=created_at,
        ),
        indent=2,
        sort_keys=True,
    )
    create_cmd = (
        "umask 077\n"
        f"mkdir -p {shlex.quote(STATE_DIR)}\n"
        f"if ! mkdir {shlex.quote(RECOVERY_LOCK_DIR)} 2>/dev/null; then\n"
        "  echo 'concurrent recovery already holds recovery lock' >&2\n"
        "  exit 17\n"
        "fi\n"
        f"printf '%s\\n' {shlex.quote(rec_owner_json)} > {shlex.quote(rec_owner_path)}"
    )
    try:
        session.run_mutating(create_cmd)
        return
    except AmbiguousRemoteError:
        raise
    except TabletError:
        pass

    if not session.exists(RECOVERY_LOCK_DIR):
        try:
            session.run_mutating(create_cmd)
            return
        except AmbiguousRemoteError:
            raise
        except TabletError as exc:
            raise LockError(f"Another recovery process is already active ({RECOVERY_LOCK_DIR}): {exc}") from exc

    if not session.is_dir(RECOVERY_LOCK_DIR):
        raise LockError(f"Recovery lock path {RECOVERY_LOCK_DIR} is not a directory")

    rec_owner: dict[str, Any] | None = None
    has_owner_file = session.exists(rec_owner_path)
    if has_owner_file:
        try:
            parsed = json.loads(session.read_text(rec_owner_path))
            if isinstance(parsed, dict):
                rec_owner = parsed
        except (TabletError, json.JSONDecodeError):
            rec_owner = None

    local_host = socket.gethostname()
    rec_stale_confirmed = False
    if rec_owner is not None and rec_owner.get("local_host") == local_host and isinstance(rec_owner.get("pid"), int):
        if _pid_is_alive(rec_owner["pid"]):
            raise LockError(
                f"Another recovery process is active ({RECOVERY_LOCK_DIR}, "
                f"pid={rec_owner['pid']}, operation={rec_owner.get('operation')})"
            )
        rec_stale_confirmed = True

    if not rec_stale_confirmed and not break_stale_lock:
        detail = (
            f"host={rec_owner.get('local_host')!r} pid={rec_owner.get('pid')!r}"
            if rec_owner is not None
            else "missing/unreadable owner.json"
        )
        raise LockError(
            f"Recovery lock {RECOVERY_LOCK_DIR} cannot be verified stale ({detail}). "
            "Confirm no other recovery process is running and re-run with --break-stale-lock."
        )

    stale_tmp = f"{RECOVERY_LOCK_DIR}.stale.{writer_id}"
    old_writer_id = rec_owner.get("writer_id") if rec_owner is not None else None
    guard_lines: list[str] = []
    if isinstance(old_writer_id, str) and old_writer_id:
        guard_lines.append(
            f"if [ ! -f {shlex.quote(rec_owner_path)} ] || ! grep -q {shlex.quote(old_writer_id)} {shlex.quote(rec_owner_path)} 2>/dev/null; then\n"
            "  echo 'recovery lock owner changed concurrently' >&2\n"
            "  exit 17\n"
            "fi"
        )
    elif not has_owner_file:
        guard_lines.append(
            f"if [ -e {shlex.quote(rec_owner_path)} ] || [ -L {shlex.quote(rec_owner_path)} ]; then\n"
            "  echo 'recovery lock owner appeared concurrently' >&2\n"
            "  exit 17\n"
            "fi"
        )

    reclaim_cmd = "\n".join(
        [
            "umask 077",
            *guard_lines,
            f"rm -rf {shlex.quote(stale_tmp)}",
            f"if ! mv {shlex.quote(RECOVERY_LOCK_DIR)} {shlex.quote(stale_tmp)} 2>/dev/null; then",
            "  echo 'recovery lock changed concurrently' >&2",
            "  exit 17",
            "fi",
            f"rm -rf {shlex.quote(stale_tmp)}",
            f"if ! mkdir {shlex.quote(RECOVERY_LOCK_DIR)} 2>/dev/null; then",
            "  echo 'concurrent recovery acquired recovery lock' >&2",
            "  exit 17",
            "fi",
            f"printf '%s\\n' {shlex.quote(rec_owner_json)} > {shlex.quote(rec_owner_path)}",
        ]
    )
    try:
        session.run_mutating(reclaim_cmd)
    except AmbiguousRemoteError:
        raise
    except TabletError as exc:
        raise LockError(f"Could not reclaim stale recovery lock {RECOVERY_LOCK_DIR}: {exc}") from exc


def _release_recovery_lock(session: RemoteSession, writer_id: str) -> None:
    rec_owner_path = f"{RECOVERY_LOCK_DIR}/owner.json"
    session.run_mutating(
        f"if [ -f {shlex.quote(rec_owner_path)} ] && grep -q {shlex.quote(writer_id)} {shlex.quote(rec_owner_path)} 2>/dev/null; then\n"
        f"  rm -rf {shlex.quote(RECOVERY_LOCK_DIR)}\n"
        "fi"
    )


def acquire_lock_for_recovery(
    session: RemoteSession,
    *,
    writer_id: str,
    operation: str,
    run_id: str,
    created_at: str,
    break_stale_lock: bool,
    allowed_stale_operations: frozenset[str] | None = None,
) -> tuple[bool, dict[str, Any] | None]:
    try:
        acquire_lock(
            session,
            writer_id=writer_id,
            operation=operation,
            run_id=run_id,
            created_at=created_at,
        )
        return False, None
    except LockError:
        pass

    _acquire_recovery_lock(
        session,
        writer_id=writer_id,
        operation=operation,
        run_id=run_id,
        created_at=created_at,
        break_stale_lock=break_stale_lock,
    )

    try:
        if not session.exists(LOCK_DIR):
            acquire_lock(
                session,
                writer_id=writer_id,
                operation=operation,
                run_id=run_id,
                created_at=created_at,
            )
            return False, None

        if not session.is_dir(LOCK_DIR):
            raise LockError(f"Writer lock path {LOCK_DIR} is not a directory")

        owner_path = f"{LOCK_DIR}/owner.json"
        owner: dict[str, Any] | None = None
        if session.exists(owner_path):
            try:
                parsed = json.loads(session.read_text(owner_path))
                if isinstance(parsed, dict):
                    owner = parsed
            except (TabletError, json.JSONDecodeError):
                owner = None

        local_host = socket.gethostname()
        stale_confirmed = False
        if owner is not None and owner.get("local_host") == local_host and isinstance(owner.get("pid"), int):
            if _pid_is_alive(owner["pid"]):
                raise LockError(
                    f"Writer lock {LOCK_DIR} is held by live local process "
                    f"pid={owner['pid']} (operation={owner.get('operation')}, run_id={owner.get('run_id')})"
                )
            stale_confirmed = True

        if owner is not None and allowed_stale_operations is not None:
            owner_op = owner.get("operation")
            if isinstance(owner_op, str) and owner_op not in allowed_stale_operations:
                if owner_op in UNINSTALL_LOCK_OPERATIONS:
                    hint = "run uninstall.py --resume"
                elif owner_op in INSTALL_LOCK_OPERATIONS:
                    hint = "run install.py --resume or install.py --rollback"
                else:
                    hint = "inspect writer.lock/owner.json before continuing"
                raise LockError(
                    f"Writer lock {LOCK_DIR} belongs to operation {owner_op!r} (run_id={owner.get('run_id')}); "
                    f"refusing cross-operation takeover ({hint})."
                )

        if not stale_confirmed and not break_stale_lock:
            detail = (
                f"host={owner.get('local_host')!r} pid={owner.get('pid')!r}"
                if owner is not None
                else "missing/unreadable owner.json"
            )
            raise LockError(
                f"Writer lock {LOCK_DIR} cannot be verified stale ({detail}). "
                "Confirm no other writer is running and re-run with --break-stale-lock."
            )

        new_owner = make_lock_owner(
            session,
            writer_id=writer_id,
            operation=operation,
            run_id=run_id,
            created_at=created_at,
        )
        session.write_text(owner_path, json.dumps(new_owner, indent=2, sort_keys=True) + "\n")
        return True, owner
    finally:
        try:
            _release_recovery_lock(session, writer_id)
        except TabletError:
            pass


def check_no_start_in_flight(session: RemoteSession) -> None:
    res = session.run("ps 2>/dev/null | grep '[x]ovi/start' || true")
    if res.stdout.strip():
        raise ActivationError(
            f"{REMOTE_START_CMD} appears to still be running on the tablet; refusing to start a second copy"
        )


def validate_health_for_preflight(
    health: TabletHealth,
    inventory: ReleaseInventory,
    required_payload_bytes: int,
) -> list[str]:
    if health.firmware not in inventory.supported_firmwares:
        raise PreflightError(
            f"Unsupported tablet firmware {health.firmware!r} "
            f"(supported: {', '.join(inventory.supported_firmwares)})"
        )
    if health.architecture not in inventory.supported_architectures:
        raise PreflightError(
            f"Unsupported tablet architecture {health.architecture!r} "
            f"(supported: {', '.join(inventory.supported_architectures)})"
        )
    if health.rootfs_use_pct >= 95:
        raise PreflightError(f"Insufficient rootfs space: / is {health.rootfs_use_pct}% full")
    if health.home_use_pct >= 95:
        raise PreflightError(f"Insufficient /home/root space: /home/root is {health.home_use_pct}% full")
    required_kb = MIN_HOME_AVAIL_KB + max(64, (required_payload_bytes * 4 + 1023) // 1024)
    if health.home_avail_kb < required_kb:
        raise PreflightError(
            f"Insufficient free space on /home/root: {health.home_avail_kb} KB available, need at least {required_kb} KB"
        )
    if not health.xovi_start_executable:
        raise PreflightError(f"XOVI start script missing or not executable: {REMOTE_START_CMD}")
    if not health.qmd_dir_exists:
        raise PreflightError(f"qt-resource-rebuilder QMD directory missing: {REMOTE_QMD_DIR}")
    if not health.xochitl_active or health.xochitl_pid <= 0:
        raise PreflightError(
            f"xochitl must be active with a valid MainPID "
            f"(active={health.xochitl_active}, pid={health.xochitl_pid})"
        )
    if health.unsafe_qmds_present:
        raise PreflightError(
            f"Unsafe QMD(s) live in {REMOTE_QMD_DIR}: {', '.join(health.unsafe_qmds_present)}. "
            "Remove them before modifying files or restarting XOVI."
        )

    warnings: list[str] = []
    if not health.librarian_present or not health.broker_present:
        missing = []
        if not health.broker_present:
            missing.append("xovi-message-broker.so")
        if not health.librarian_present:
            missing.append("librarian-aarch64.so")
        warnings.append(
            f"optional {', '.join(missing)} missing; Create linked note unavailable, ordinary links work"
        )
    return warnings


def restore_file_atomically(
    session: RemoteSession,
    backup_file: str,
    remote_path: str,
    expected_sha: str,
    tmp_path: str,
) -> None:
    parent = str(Path(remote_path).parent)
    session.run_mutating(
        f"mkdir -p {shlex.quote(parent)}\n"
        f"rm -f {shlex.quote(tmp_path)}\n"
        f"cp -p {shlex.quote(backup_file)} {shlex.quote(tmp_path)}"
    )
    tmp_sha = session.sha256_file(tmp_path)
    if tmp_sha != expected_sha:
        session.run_mutating(f"rm -f {shlex.quote(tmp_path)}")
        raise TabletError(
            f"Restore copy verification failed for {tmp_path}: got {tmp_sha}, expected {expected_sha}"
        )
    session.run_mutating(f"mv {shlex.quote(tmp_path)} {shlex.quote(remote_path)}")
    live_after = session.sha256_file(remote_path)
    if live_after != expected_sha:
        raise TabletError(
            f"Post-restore verification failed for {remote_path}: got {live_after}, expected {expected_sha}"
        )


def remove_file_verified(session: RemoteSession, remote_path: str) -> None:
    session.run_mutating(f"rm -f {shlex.quote(remote_path)}")
    if session.sha256_file(remote_path) is not None:
        raise TabletError(f"Failed to remove file: {remote_path}")


def load_installed_state(session: RemoteSession) -> dict[str, Any] | None:
    if not session.exists(INSTALLED_STATE_PATH):
        return None
    session.sha256_file(INSTALLED_STATE_PATH)
    try:
        raw = session.read_text(INSTALLED_STATE_PATH)
        data = json.loads(raw)
    except (TabletError, json.JSONDecodeError) as exc:
        raise PreflightError(f"Installed state manifest unreadable at {INSTALLED_STATE_PATH}: {exc}") from exc

    if not isinstance(data, dict):
        raise PreflightError(f"Installed state manifest must be a JSON object: {INSTALLED_STATE_PATH}")
    if data.get("schema_version") != 1:
        raise PreflightError(
            f"Installed state manifest at {INSTALLED_STATE_PATH} has unsupported schema_version: "
            f"{data.get('schema_version')!r}"
        )
    baseline_run_id = data.get("baseline_run_id")
    if baseline_run_id is not None and (not isinstance(baseline_run_id, str) or not baseline_run_id):
        raise PreflightError(f"Installed state manifest has invalid baseline_run_id in {INSTALLED_STATE_PATH}")
    baseline_manifest_sha256 = data.get("baseline_manifest_sha256")
    if baseline_manifest_sha256 is not None and (
        not isinstance(baseline_manifest_sha256, str) or not SHA256_RE.match(baseline_manifest_sha256)
    ):
        raise PreflightError(
            f"Installed state manifest has invalid baseline_manifest_sha256 in {INSTALLED_STATE_PATH}"
        )

    files = data.get("files")
    if not isinstance(files, dict) or not files:
        raise PreflightError(f"Installed state manifest at {INSTALLED_STATE_PATH} missing valid files map")
    for remote_path, digest in files.items():
        if not isinstance(remote_path, str) or not remote_path.startswith("/"):
            raise PreflightError(
                f"Installed state manifest contains invalid path {remote_path!r} in {INSTALLED_STATE_PATH}"
            )
        if digest is not None and (not isinstance(digest, str) or not SHA256_RE.match(digest)):
            raise PreflightError(
                f"Installed state manifest has invalid sha256 for {remote_path} in {INSTALLED_STATE_PATH}"
            )
    return data


def record_installed_state(
    session: RemoteSession,
    *,
    package: str,
    version: str,
    run_id: str,
    baseline_run_id: str | None,
    baseline_manifest_sha256: str | None = None,
    updates: dict[str, str | None],
    reset: bool = False,
) -> None:
    existing = None if reset else load_installed_state(session)
    files: dict[str, str | None] = dict(existing["files"]) if existing is not None else {}
    for remote_path, digest in updates.items():
        if digest is not None and not SHA256_RE.match(digest):
            raise PreflightError(f"Invalid sha256 while recording installed state for {remote_path}: {digest!r}")
        files[remote_path] = digest

    kept_baseline_run_id = (
        existing.get("baseline_run_id")
        if existing is not None and existing.get("baseline_run_id")
        else baseline_run_id
    )
    kept_baseline_manifest_sha = (
        existing.get("baseline_manifest_sha256")
        if existing is not None and existing.get("baseline_manifest_sha256")
        else baseline_manifest_sha256
    )
    payload: dict[str, Any] = {
        "schema_version": 1,
        "package": package,
        "version": version,
        "run_id": run_id,
        "baseline_run_id": kept_baseline_run_id,
        "baseline_manifest_sha256": kept_baseline_manifest_sha,
        "files": files,
    }
    session.write_text(INSTALLED_STATE_PATH, json.dumps(payload, indent=2, sort_keys=True) + "\n")


def run_builtin_doctor(
    session: RemoteSession,
    inventory: ReleaseInventory,
    *,
    preflight: bool,
    local_payloads: dict[str, LocalPayload] | None = None,
) -> TabletHealth:
    error_cls = PreflightError if preflight else ActivationError
    phase = "pre-install preflight" if preflight else "post-install"
    health = inspect_tablet_health(session, inventory)
    failures: list[str] = []

    if health.firmware not in inventory.supported_firmwares:
        failures.append(
            f"firmware {health.firmware} unsupported (expected {', '.join(inventory.supported_firmwares)})"
        )
    if health.architecture not in inventory.supported_architectures:
        failures.append(
            f"architecture {health.architecture} unsupported (expected {', '.join(inventory.supported_architectures)})"
        )
    if health.rootfs_use_pct >= 95:
        failures.append(f"rootfs {health.rootfs_use_pct}% full")
    if health.home_use_pct >= 95:
        failures.append(f"/home/root {health.home_use_pct}% full")
    if not health.xochitl_active or health.xochitl_pid <= 0:
        failures.append(f"xochitl not active with valid PID (active={health.xochitl_active}, pid={health.xochitl_pid})")
    if health.unsafe_qmds_present:
        failures.append(f"unsafe QMD(s) live: {', '.join(health.unsafe_qmds_present)}")
    if health.xovi_state == "unreadable":
        failures.append("XOVI state unreadable")
    elif not preflight and health.xovi_state != "injected":
        failures.append(f"XOVI not injected ({health.xovi_state})")
    if health.xovi_state == "injected" and health.broker_present and not health.xovi_mb_pipe:
        failures.append("/run/xovi-mb is not a pipe")

    if not preflight:
        bt_sha = session.sha256_file(REMOTE_BETTERTOC)
        if bt_sha != inventory.pinned_bettertoc["sha256"]:
            failures.append(
                f"betterToc.qmd sha256 mismatch (got {bt_sha}, expected {inventory.pinned_bettertoc['sha256']})"
            )
        payloads = local_payloads if local_payloads is not None else inventory.verify_local_bundle()
        for name, payload in payloads.items():
            have_sha = session.sha256_file(payload.remote_path)
            if have_sha != payload.sha256:
                failures.append(f"{name} sha256 mismatch on tablet (got {have_sha}, expected {payload.sha256})")

    if failures:
        raise error_cls(f"{phase} built-in doctor check failed: " + "; ".join(failures))
    return health


def run_doctor(
    doctor_cmd: Path | None,
    *,
    session: RemoteSession,
    inventory: ReleaseInventory,
    preflight: bool,
    local_payloads: dict[str, LocalPayload] | None = None,
) -> None:
    if doctor_cmd is None:
        run_builtin_doctor(session, inventory, preflight=preflight, local_payloads=local_payloads)
        return
    error_cls = PreflightError if preflight else ActivationError
    if not doctor_cmd.is_file():
        raise error_cls(f"Doctor script not found: {doctor_cmd}")

    target = remote_target(session.host, session.user)
    argv = [str(doctor_cmd)]
    if preflight:
        argv.append("--preflight")
    argv.extend(["--transport", session.transport, target])

    try:
        completed = subprocess.run(
            argv,
            text=True,
            capture_output=True,
            timeout=60,
        )
    except OSError as exc:
        raise error_cls(f"Could not execute doctor script {doctor_cmd}: {exc}") from exc
    except subprocess.TimeoutExpired as exc:
        raise error_cls(f"Doctor script timed out: {doctor_cmd}") from exc

    if completed.returncode != 0:
        detail = (completed.stdout + "\n" + completed.stderr).strip()
        phase = "pre-install preflight" if preflight else "post-install"
        raise error_cls(f"{phase} doctor check failed (exit {completed.returncode}):\n{detail}")
