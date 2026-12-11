#!/usr/bin/env python3
from __future__ import annotations

import fnmatch
import hashlib
import json
import re
import secrets
import shlex
import subprocess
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
REMOTE_QMD_DIR = "/home/root/xovi/exthome/qt-resource-rebuilder"
REMOTE_EXT_DIR = "/home/root/xovi/extensions.d"
REMOTE_START_CMD = "/home/root/xovi/start"
REMOTE_BETTERTOC = f"{REMOTE_QMD_DIR}/betterToc.qmd"
REMOTE_BROKER = f"{REMOTE_EXT_DIR}/xovi-message-broker.so"
REMOTE_LIBRARIAN = f"{REMOTE_EXT_DIR}/librarian-aarch64.so"
MIN_HOME_AVAIL_KB = 10240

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
                text=True,
                capture_output=True,
                timeout=eff_timeout,
            )
        except FileNotFoundError as exc:
            raise TabletError(f"{self.transport}: command not found") from exc
        except subprocess.TimeoutExpired as exc:
            raise AmbiguousRemoteError(
                f"{self.transport}: mutating command timed out after {eff_timeout}s; "
                "remote state is ambiguous, inspect and run --resume or --rollback"
            ) from exc

        if completed.returncode == 255:
            detail = (completed.stderr or completed.stdout or "exit 255").strip()
            raise AmbiguousRemoteError(
                f"{self.transport}: connection dropped during mutating command ({detail}); "
                "remote state is ambiguous, inspect and run --resume or --rollback"
            )

        found, cleaned = _strip_sentinel(completed.stdout, marker)
        if completed.returncode != 0:
            if found:
                raise AmbiguousRemoteError(
                    f"{self.transport}: mutating command emitted completion sentinel but exited {completed.returncode}; "
                    "remote state is ambiguous, inspect and run --resume or --rollback"
                )
            detail = (completed.stderr or completed.stdout or f"exit {completed.returncode}").strip()
            raise TabletError(f"{self.transport}: {detail}")

        if not found:
            raise AmbiguousRemoteError(
                f"{self.transport}: mutating command exited 0 without completion sentinel; "
                "remote state is ambiguous, inspect and run --resume or --rollback"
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
                "remote state is ambiguous, inspect and run --resume or --rollback"
            ) from exc

        stdout = _decode_stream(completed.stdout)
        stderr = _decode_stream(completed.stderr)
        if completed.returncode == 255:
            detail = (stderr or stdout or "exit 255").strip()
            raise AmbiguousRemoteError(
                f"{self.transport}: connection dropped during write to {remote_path} ({detail}); "
                "remote state is ambiguous, inspect and run --resume or --rollback"
            )

        found, _ = _strip_sentinel(stdout, marker)
        if completed.returncode != 0:
            if found:
                raise AmbiguousRemoteError(
                    f"{self.transport}: write to {remote_path} emitted completion sentinel but exited {completed.returncode}"
                )
            detail = (stderr or stdout or f"exit {completed.returncode}").strip()
            raise TabletError(f"{self.transport}: remote write failed for {remote_path}: {detail}")

        if not found:
            raise AmbiguousRemoteError(
                f"{self.transport}: write to {remote_path} exited 0 without completion sentinel; "
                "remote state is ambiguous, inspect and run --resume or --rollback"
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
        session = RemoteSession(host=host, user=user, transport=transport, timeout=timeout)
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
    if not backup_name or backup_name.startswith("/") or ".." in Path(backup_name).parts:
        raise PreflightError(f"Invalid backup_name in manifest: {backup_name!r}")
    if backup_name.startswith("files/"):
        return f"{backup_dir}/{backup_name}"
    return f"{backup_dir}/files/{backup_name}"


def verify_backup_dir(
    session: RemoteSession,
    backup_dir: str,
    *,
    required_paths: set[str] | frozenset[str] | None = None,
    expected_entries: dict[str, tuple[bool, str | None]] | None = None,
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

    files = manifest.get("files")
    if not isinstance(files, list) or not files:
        raise PreflightError(f"Backup manifest at {manifest_path} is missing a non-empty files list")

    by_remote_path: dict[str, tuple[bool, str | None]] = {}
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
        if not isinstance(backup_name, str) or not backup_name:
            raise PreflightError(f"Backup manifest entry missing backup_name in {manifest_path}")
        if not isinstance(existed, bool):
            raise PreflightError(f"Backup manifest entry has non-boolean existed flag in {manifest_path}")
        if existed:
            expected_sha = str(entry.get("sha256", "")).lower()
            if not SHA256_RE.match(expected_sha):
                raise PreflightError(
                    f"Backup manifest entry for {remote_path} missing valid sha256 in {manifest_path}"
                )
            bpath = backup_entry_path(backup_dir, backup_name)
            actual_sha = session.sha256_file(bpath)
            if actual_sha is None:
                raise PreflightError(f"Backup file missing on tablet: {bpath}")
            if actual_sha != expected_sha:
                raise PreflightError(
                    f"Backup file checksum mismatch at {bpath}: got {actual_sha}, expected {expected_sha}"
                )
            by_remote_path[remote_path] = (True, expected_sha)
        else:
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

    return manifest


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
