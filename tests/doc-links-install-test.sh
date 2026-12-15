#!/usr/bin/env bash
set -euo pipefail

repo=$(cd "$(dirname "$0")/.." && pwd)
exec python3 - "$repo" <<'PY'
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO = Path(sys.argv[1]).resolve()
PLUGIN_DIR = REPO
INSTALL_PY = PLUGIN_DIR / "install.py"
UPSTREAM_BT = REPO / "tests/fixtures/doc-links/upstream/betterToc.qmd"
DOC_LINKS_QMD = PLUGIN_DIR / "files/docLinks.qmd"
SELECTION_QMD = PLUGIN_DIR / "files/linkToDocumentFromSelection.qmd"

sys.path.insert(0, str(PLUGIN_DIR))
import doc_links_tablet as tablet_mod  # noqa: E402

LEGACY_BT_PATH = REPO / "tests/fixtures/doc-links/legacy/betterToc.qmd"
LEGACY_LBG_PATH = REPO / "tests/fixtures/doc-links/legacy/linkBackGesture.qmd"
LEGACY_BT_SHA = "daad8a9008fa8c83232954ea026d8d4109f9dcd5560ed74359e8204839f6d0a6"
LEGACY_LBG_SHA = "f7d2ec8f9afacff6c6ebbceaa247dfb4735df064bcafb219337cd6300cf0a646"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


LEGACY_BT_BYTES = LEGACY_BT_PATH.read_bytes()
LEGACY_LBG_BYTES = LEGACY_LBG_PATH.read_bytes()
assert sha256_bytes(LEGACY_BT_BYTES) == LEGACY_BT_SHA
assert sha256_bytes(LEGACY_LBG_BYTES) == LEGACY_LBG_SHA

UPSTREAM_BT_BYTES = UPSTREAM_BT.read_bytes()
UPSTREAM_BT_SHA = sha256_bytes(UPSTREAM_BT_BYTES)
DOC_LINKS_BYTES = DOC_LINKS_QMD.read_bytes()
DOC_LINKS_SHA = sha256_bytes(DOC_LINKS_BYTES)
SELECTION_BYTES = SELECTION_QMD.read_bytes()
SELECTION_SHA = sha256_bytes(SELECTION_BYTES)


class FakeTabletEnv:
    def __init__(self, base: Path, name: str) -> None:
        self.root = base / name
        self.tablet = self.root / "tablet"
        self.host_bin = self.root / "host-bin"
        self.tablet_bin = self.root / "tablet-bin"
        self.state_file = self.root / "state.json"
        self.cmd_log = self.root / "commands.jsonl"
        self.start_log = self.root / "start.log"

        for d in (
            self.host_bin,
            self.tablet_bin,
            self.tablet / "home/root/xovi/exthome/qt-resource-rebuilder",
            self.tablet / "home/root/xovi/extensions.d",
            self.tablet / "home/root/xovi/apps/koreader",
            self.tablet / "home/root/.local/share/remarkable/xochitl",
            self.tablet / "home/root/.local/share/remarkable-doc-links/backups/defuse-20260903",
            self.tablet / "etc/systemd/system",
            self.tablet / "proc/1000",
            self.tablet / "run",
        ):
            d.mkdir(parents=True, exist_ok=True)

        os.mkfifo(self.tablet / "run/xovi-mb")

        self.write_tablet_file("etc/os-release", "IMG_VERSION=3.26.0.68\n")
        self.write_tablet_file("etc/systemd/system/xochitl.service", "[Service]\nExecStart=/usr/bin/xochitl\n")
        self.write_tablet_file("home/root/xovi/exthome/qt-resource-rebuilder/betterToc.qmd", UPSTREAM_BT_BYTES)
        self.write_tablet_file("home/root/xovi/exthome/qt-resource-rebuilder/hide-dev-mode-icon.qmd", b"; unrelated qmd\n")
        self.write_tablet_file("home/root/xovi/extensions.d/xovi-message-broker.so", b"ELF-BROKER-V1")
        self.write_tablet_file("home/root/xovi/extensions.d/librarian-aarch64.so", b"ELF-LIBRARIAN-V031")
        self.write_tablet_file("home/root/xovi/apps/koreader/koreader.sh", b"#!/bin/sh\necho koreader\n")
        self.write_tablet_file("home/root/.local/share/remarkable/xochitl/note-1.metadata", b'{"visibleName":"Notes"}\n')
        self.write_tablet_file(
            "home/root/.local/share/remarkable-doc-links/backups/defuse-20260903/openDocumentListener.qmd",
            b"; parked landmine backup\n",
        )

        self.state: dict[str, Any] = {
            "firmware": "3.26.0.68",
            "arch": "aarch64",
            "root_df": "/dev/root 524288 460000 64288 88% /",
            "home_df": "/dev/mapper/home 2097152 1048576 1048576 50% /home/root",
            "xochitl_active": "active",
            "xochitl_pid": 1000,
            "xovi_state": "injected",
            "start_behavior": "ok",
            "start_in_flight": False,
            "transports": {
                "ssh": "ok",
                "tailscale-ssh": "ok",
            },
            "faults": [],
        }
        self._sync_proc_maps(1000, "injected")
        self.save_state()
        self._install_scripts()

    def write_tablet_file(self, rel: str, content: bytes | str) -> Path:
        p = self.tablet / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, str):
            p.write_text(content, encoding="utf-8")
        else:
            p.write_bytes(content)
        return p

    def tablet_path(self, rel: str) -> Path:
        return self.tablet / rel

    def _sync_proc_maps(self, pid: int, xovi_state: str) -> None:
        proc_dir = self.tablet / "proc" / str(pid)
        proc_dir.mkdir(parents=True, exist_ok=True)
        maps_file = proc_dir / "maps"
        if xovi_state == "injected":
            maps_file.write_text(
                f"7f000000-7f001000 r-xp 00000000 00:00 0 /home/root/xovi/xovi.so\n"
                f"7f001000-7f002000 r-xp 00000000 00:00 0 {self.tablet}/home/root/xovi/xovi.so\n",
                encoding="utf-8",
            )
            maps_file.chmod(0o644)
        elif xovi_state == "stock":
            maps_file.write_text("7f000000-7f001000 r-xp 00000000 00:00 0 /usr/bin/xochitl\n", encoding="utf-8")
            maps_file.chmod(0o644)
        else:
            if maps_file.exists():
                maps_file.unlink()

    def save_state(self) -> None:
        self.write_tablet_file("etc/os-release", f"IMG_VERSION={self.state['firmware']}\n")
        self._sync_proc_maps(int(self.state["xochitl_pid"]), str(self.state["xovi_state"]))
        self.state_file.write_text(json.dumps(self.state, indent=2) + "\n", encoding="utf-8")

    def reload_state(self) -> dict[str, Any]:
        self.state = json.loads(self.state_file.read_text(encoding="utf-8"))
        return self.state

    def _install_scripts(self) -> None:
        start_script = self.tablet / "home/root/xovi/start"
        start_script.write_text(
            f"""#!{sys.executable}
import json, os, sys
from pathlib import Path

state_file = Path({str(self.state_file)!r})
tablet = Path({str(self.tablet)!r})
start_log = Path({str(self.start_log)!r})
state = json.loads(state_file.read_text(encoding="utf-8"))
behavior = state.get("start_behavior", "ok")
with start_log.open("a", encoding="utf-8") as fh:
    fh.write(f"start behavior={{behavior}} prev_pid={{state['xochitl_pid']}}\\n")

if behavior == "fail_nonzero":
    print("simulated xovi/start failure", file=sys.stderr)
    raise SystemExit(1)

if behavior == "keep_old_pid":
    raise SystemExit(0)

new_pid = int(state["xochitl_pid"]) + 100
state["xochitl_pid"] = new_pid
state["xochitl_active"] = "active"
if behavior == "start_stock":
    state["xovi_state"] = "stock"
else:
    state["xovi_state"] = "injected"

proc_dir = tablet / "proc" / str(new_pid)
proc_dir.mkdir(parents=True, exist_ok=True)
maps_file = proc_dir / "maps"
if state["xovi_state"] == "injected":
    maps_file.write_text(
        f"7f000000-7f001000 r-xp 00000000 00:00 0 /home/root/xovi/xovi.so\\n"
        f"7f001000-7f002000 r-xp 00000000 00:00 0 {{tablet}}/home/root/xovi/xovi.so\\n",
        encoding="utf-8",
    )
else:
    maps_file.write_text("7f000000-7f001000 r-xp 00000000 00:00 0 /usr/bin/xochitl\\n", encoding="utf-8")

if behavior == "post_doctor_fail":
    pipe = tablet / "run/xovi-mb"
    if pipe.exists():
        pipe.unlink()
    pipe.write_text("not a pipe", encoding="utf-8")

state_file.write_text(json.dumps(state, indent=2) + "\\n", encoding="utf-8")
""",
            encoding="utf-8",
        )
        start_script.chmod(0o755)

        (self.tablet_bin / "uname").write_text(
            f"""#!{sys.executable}
import json
from pathlib import Path
state = json.loads(Path({str(self.state_file)!r}).read_text(encoding="utf-8"))
print(state["arch"])
""",
            encoding="utf-8",
        )
        (self.tablet_bin / "uname").chmod(0o755)

        (self.tablet_bin / "df").write_text(
            f"""#!{sys.executable}
import json, sys
from pathlib import Path
state = json.loads(Path({str(self.state_file)!r}).read_text(encoding="utf-8"))
target = sys.argv[-1] if len(sys.argv) > 1 else "/"
print("Filesystem 1024-blocks Used Available Capacity Mounted on")
if target == "/":
    print(state["root_df"])
else:
    print(state["home_df"])
""",
            encoding="utf-8",
        )
        (self.tablet_bin / "df").chmod(0o755)

        (self.tablet_bin / "systemctl").write_text(
            f"""#!{sys.executable}
import json, sys
from pathlib import Path
state = json.loads(Path({str(self.state_file)!r}).read_text(encoding="utf-8"))
args = sys.argv[1:]
if args[:2] == ["is-active", "xochitl"]:
    print(state["xochitl_active"])
    raise SystemExit(0 if state["xochitl_active"] == "active" else 3)
if args[:2] == ["show", "xochitl"]:
    print(state["xochitl_pid"])
    raise SystemExit(0)
raise SystemExit(1)
""",
            encoding="utf-8",
        )
        (self.tablet_bin / "systemctl").chmod(0o755)

        (self.tablet_bin / "ps").write_text(
            f"""#!{sys.executable}
import json
from pathlib import Path
state = json.loads(Path({str(self.state_file)!r}).read_text(encoding="utf-8"))
print("  PID USER       VSZ STAT COMMAND")
if state.get("start_in_flight"):
    print(" 9999 root      2048 S    /bin/sh /home/root/xovi/start")
""",
            encoding="utf-8",
        )
        (self.tablet_bin / "ps").chmod(0o755)

        dispatcher = self.host_bin / "dispatch.py"
        dispatcher.write_text(
            f"""#!{sys.executable}
import json, os, subprocess, sys, time
from pathlib import Path

transport = sys.argv[1]
target = sys.argv[2]
cmd = sys.argv[3]
state_file = Path({str(self.state_file)!r})
cmd_log = Path({str(self.cmd_log)!r})
tablet = Path({str(self.tablet)!r})
tablet_bin = Path({str(self.tablet_bin)!r})

state = json.loads(state_file.read_text(encoding="utf-8"))

def log_cmd(rc: int, action: str = "exec") -> None:
    with cmd_log.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({{"transport": transport, "target": target, "cmd": cmd, "rc": rc, "action": action}}) + "\\n")

if state.get("transports", {{}}).get(transport, "ok") != "ok":
    log_cmd(255, "transport_down")
    sys.stderr.write(f"{{transport}} unavailable\\n")
    raise SystemExit(255)

matched_fault = None
for fault in state.get("faults", []):
    if fault.get("done"):
        continue
    if fault.get("transport") and fault["transport"] != transport:
        continue
    if fault.get("match") and fault["match"] not in cmd:
        continue
    if fault.get("match_all") and not all(tok in cmd for tok in fault["match_all"]):
        continue
    if fault.get("skip_if") and fault["skip_if"] in cmd:
        continue
    skip_hits = int(fault.get("skip_hits", 0))
    if skip_hits > 0:
        fault["skip_hits"] = skip_hits - 1
        state_file.write_text(json.dumps(state, indent=2) + "\\n", encoding="utf-8")
        continue
    matched_fault = fault
    if fault.get("once", True):
        fault["done"] = True
        state_file.write_text(json.dumps(state, indent=2) + "\\n", encoding="utf-8")
    break

stdin_data = sys.stdin.buffer.read()

if matched_fault and matched_fault["action"] == "exit_before":
    rc = int(matched_fault.get("code", 1))
    log_cmd(rc, "fault_exit_before")
    sys.stderr.write(matched_fault.get("stderr", "simulated fault before exec") + "\\n")
    raise SystemExit(rc)

if matched_fault and matched_fault["action"] == "sleep_before":
    time.sleep(float(matched_fault.get("seconds", 1.0)))

rewritten = (
    cmd.replace("/home/root", "./home/root")
    .replace("/etc/os-release", "./etc/os-release")
    .replace("/proc/", "./proc/")
    .replace("/run/xovi-mb", "./run/xovi-mb")
)

env = dict(os.environ)
env["PATH"] = f"{{tablet_bin}}:{{env['PATH']}}"
proc = subprocess.run(["/bin/sh", "-c", rewritten], input=stdin_data, capture_output=True, env=env, cwd=str(tablet))
stdout = proc.stdout
stderr = proc.stderr
rc = proc.returncode

if matched_fault:
    act = matched_fault["action"]
    if act == "exit_after":
        rc = int(matched_fault.get("code", 255))
        stdout = b""
        stderr = matched_fault.get("stderr", "simulated disconnect after exec").encode("utf-8")
        log_cmd(rc, "fault_exit_after")
    elif act == "truncate_after":
        lines = [ln for ln in stdout.decode("utf-8", errors="replace").splitlines() if not ln.startswith("__DOCLINKS_OK__:")]
        stdout = ("\\n".join(lines) + "\\n").encode("utf-8")
        rc = 0
        log_cmd(rc, "fault_truncate_after")
    elif act == "corrupt_backup_after":
        target_glob = matched_fault["corrupt_file"]
        for hit in (tablet / "home/root/.local/share/remarkable-doc-links/backups").rglob(target_glob):
            hit.write_bytes(b"CORRUPTED-BACKUP-BYTES")
        log_cmd(rc, "fault_corrupt_backup_after")
    else:
        log_cmd(rc, f"fault_{{act}}")
else:
    log_cmd(rc, "exec")

sys.stdout.buffer.write(stdout)
sys.stderr.buffer.write(stderr)
raise SystemExit(rc)
""",
            encoding="utf-8",
        )
        dispatcher.chmod(0o755)

        (self.host_bin / "ssh").write_text(
            f"""#!/usr/bin/env bash
set -euo pipefail
target=""
while [[ $# -gt 0 ]]; do
  case $1 in
    -o) shift 2 ;;
    *) target=$1; shift; break ;;
  esac
done
exec {shlex.quote(sys.executable)} {shlex.quote(str(dispatcher))} ssh "$target" "$*"
""",
            encoding="utf-8",
        )
        (self.host_bin / "ssh").chmod(0o755)

        (self.host_bin / "tailscale").write_text(
            f"""#!/usr/bin/env bash
set -euo pipefail
if [[ ${{1-}} != ssh ]]; then
  echo "unexpected tailscale command: $*" >&2
  exit 98
fi
shift
target=$1
shift
exec {shlex.quote(sys.executable)} {shlex.quote(str(dispatcher))} tailscale-ssh "$target" "$*"
""",
            encoding="utf-8",
        )
        (self.host_bin / "tailscale").chmod(0o755)

    def run_install(self, *args: str, doctor_cmd: Path | None = None) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ)
        env["PATH"] = f"{self.host_bin}:{env['PATH']}"
        env.setdefault("DOC_LINKS_PIPE_WAIT_S", "0")
        cmd = [sys.executable, str(INSTALL_PY), "--host", "remarkable"]
        if doctor_cmd is not None:
            cmd.extend(["--doctor-cmd", str(doctor_cmd)])
        cmd.extend(args)
        return subprocess.run(cmd, env=env, capture_output=True, text=True)

    def commands(self) -> list[dict[str, Any]]:
        if not self.cmd_log.is_file():
            return []
        return [json.loads(line) for line in self.cmd_log.read_text(encoding="utf-8").splitlines() if line.strip()]

    def clear_logs(self) -> None:
        if self.cmd_log.exists():
            self.cmd_log.unlink()
        if self.start_log.exists():
            self.start_log.unlink()

    def start_count(self) -> int:
        if not self.start_log.is_file():
            return 0
        return len([ln for ln in self.start_log.read_text(encoding="utf-8").splitlines() if ln.strip()])

    def snapshot_untouched_paths(self) -> dict[str, bytes]:
        rels = [
            "home/root/xovi/exthome/qt-resource-rebuilder/hide-dev-mode-icon.qmd",
            "home/root/xovi/extensions.d/xovi-message-broker.so",
            "home/root/xovi/extensions.d/librarian-aarch64.so",
            "home/root/xovi/apps/koreader/koreader.sh",
            "home/root/.local/share/remarkable/xochitl/note-1.metadata",
            "home/root/.local/share/remarkable-doc-links/backups/defuse-20260903/openDocumentListener.qmd",
            "etc/systemd/system/xochitl.service",
        ]
        return {rel: (self.tablet / rel).read_bytes() for rel in rels if (self.tablet / rel).exists()}

    def assert_untouched(self, snap: dict[str, bytes]) -> None:
        for rel, expected in snap.items():
            p = self.tablet / rel
            assert p.is_file(), f"Unrelated file disappeared: {rel}"
            assert p.read_bytes() == expected, f"Unrelated file modified: {rel}"


def assert_live_unmodified(env: FakeTabletEnv, before_qmds: dict[str, bytes | None]) -> None:
    for rel, content in before_qmds.items():
        p = env.tablet_path(rel)
        if content is None:
            assert not p.exists(), f"Expected {rel} to remain absent"
        else:
            assert p.is_file() and p.read_bytes() == content, f"Expected {rel} to remain unchanged"
    assert env.start_count() == 0, f"Expected zero xovi/start calls, got {env.start_count()}"


def test_preflight_denials(base: Path) -> None:

    denial_cases = [
        ("unsupported_firmware", lambda e: (e.state.__setitem__("firmware", "3.27.0.1"), e.save_state()), [], "firmware"),
        ("unsupported_arch", lambda e: (e.state.__setitem__("arch", "armv7l"), e.save_state()), [], "architecture"),
        ("landmine_present", lambda e: e.write_tablet_file("home/root/xovi/exthome/qt-resource-rebuilder/openDocumentListener.qmd", b"; boom\n"), [], "openDocumentListener.qmd"),
        ("landmine_broken_symlink", lambda e: os.symlink("/nonexistent/landmine.qmd", e.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/openDocumentListener.qmd")), [], "openDocumentListener.qmd"),
        ("floating_present", lambda e: e.write_tablet_file("home/root/xovi/exthome/qt-resource-rebuilder/floating.qmd", b"; bad\n"), [], "floating.qmd"),
        ("rootfs_full", lambda e: (e.state.__setitem__("root_df", "/dev/root 524288 500000 24288 95% /"), e.save_state()), [], "rootfs"),
        ("home_full_pct", lambda e: (e.state.__setitem__("home_df", "/dev/mapper/home 2097152 2000000 97152 95% /home/root"), e.save_state()), [], "/home/root"),
        ("home_low_kb", lambda e: (e.state.__setitem__("home_df", "/dev/mapper/home 2097152 2096000 1024 50% /home/root"), e.save_state()), [], "Insufficient free space"),
        ("changed_linkBackGesture", lambda e: e.write_tablet_file("home/root/xovi/exthome/qt-resource-rebuilder/linkBackGesture.qmd", b"; user customized\n"), [], "Unrecognized or changed legacy file"),
        ("unrecognized_native_so", lambda e: e.write_tablet_file("home/root/xovi/extensions.d/remarkable-xovi-native.so", b"UNKNOWN-SO-BYTES"), [], "Unrecognized or changed legacy file"),
        ("custom_bettertoc_no_flag", lambda e: e.write_tablet_file("home/root/xovi/exthome/qt-resource-rebuilder/betterToc.qmd", b"; custom fork\n"), [], "Incompatible or customized"),
        ("custom_bettertoc_with_flag", lambda e: e.write_tablet_file("home/root/xovi/exthome/qt-resource-rebuilder/betterToc.qmd", b"; custom fork\n"), ["--upstream-bettertoc", str(UPSTREAM_BT)], "Incompatible or customized"),
    ]

    for name, mutate, extra_args, want_msg in denial_cases:
        env = FakeTabletEnv(base, f"ac1-{name}")
        mutate(env)
        before_live = {
            "home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd": None,
            "home/root/xovi/exthome/qt-resource-rebuilder/linkToDocumentFromSelection.qmd": None,
            "home/root/xovi/exthome/qt-resource-rebuilder/betterToc.qmd": env.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/betterToc.qmd").read_bytes(),
        }
        snap = env.snapshot_untouched_paths()
        res = env.run_install("--transport", "ssh", *extra_args)
        assert res.returncode != 0, f"{name}: expected failure, got 0\n{res.stdout}\n{res.stderr}"
        assert want_msg in res.stderr, f"{name}: expected {want_msg!r} in stderr:\n{res.stderr}"
        assert_live_unmodified(env, before_live)
        env.assert_untouched(snap)
        assert not env.tablet_path("home/root/.local/share/remarkable-doc-links/state/writer.lock").exists()
        print(f"ok    AC1 denial: {name}")

    env = FakeTabletEnv(base, "ac1-corrupt-baseline")
    env.write_tablet_file(
        "home/root/.local/share/remarkable-doc-links/state/baseline/manifest.json",
        json.dumps({
            "schema_version": 1,
            "files": [{
                "local_name": "docLinks.qmd",
                "remote_path": "/home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd",
                "backup_name": "files/docLinks.qmd",
                "existed": True,
                "sha256": DOC_LINKS_SHA,
            }],
        }),
    )
    res = env.run_install("--transport", "ssh")
    assert res.returncode != 0 and "Backup file missing" in res.stderr, res.stderr
    assert env.start_count() == 0
    assert not env.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd").exists()
    print("ok    AC1 denial: incomplete/corrupt existing state/baseline")

    env = FakeTabletEnv(base, "ac1-corrupt-backup-copy")
    env.write_tablet_file("home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd", b"; old v1 docLinks\n")
    env.state["faults"] = [{"match": "cp -p", "corrupt_file": "docLinks.qmd", "action": "corrupt_backup_after", "once": True}]
    env.save_state()
    res = env.run_install("--transport", "ssh")
    assert res.returncode != 0 and "Backup copy checksum mismatch" in res.stderr, res.stderr
    assert env.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd").read_bytes() == b"; old v1 docLinks\n"
    assert env.start_count() == 0
    print("ok    AC1 denial: corrupted backup copy aborts before any live write")

    env = FakeTabletEnv(base, "ac1-active-lock")
    env.write_tablet_file("home/root/.local/share/remarkable-doc-links/state/writer.lock/owner.json", '{"run_id":"other"}\n')
    res = env.run_install("--transport", "ssh")
    assert res.returncode != 0 and "writer lock" in res.stderr.lower(), res.stderr
    assert env.start_count() == 0
    assert not env.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd").exists()
    print("ok    AC1 denial: active writer.lock denies concurrent install")

    env = FakeTabletEnv(base, "ac1-missing-librarian")
    env.tablet_path("home/root/xovi/extensions.d/librarian-aarch64.so").unlink()
    res = env.run_install("--transport", "ssh")
    assert res.returncode == 0, f"expected install to succeed without librarian:\n{res.stdout}\n{res.stderr}"
    assert "WARNING:" in res.stderr and "librarian-aarch64.so" in res.stderr, res.stderr
    assert not env.tablet_path("home/root/xovi/extensions.d/librarian-aarch64.so").exists()
    print("ok    AC1: missing optional librarian-aarch64.so warns and does not block")


def test_interruptions_and_baseline(base: Path) -> None:
    env = FakeTabletEnv(base, "ac2-staging-resume")
    env.state["faults"] = [{
        "match": "linkToDocumentFromSelection.qmd.tmp.",
        "action": "exit_before",
        "code": 1,
        "once": True,
    }]
    env.save_state()
    res1 = env.run_install("--transport", "ssh")
    assert res1.returncode != 0
    assert env.start_count() == 0
    assert not env.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd").exists()
    tx = json.loads(env.tablet_path("home/root/.local/share/remarkable-doc-links/state/transaction.json").read_text())
    assert tx["stage"] == "STAGING"
    env.clear_logs()
    res2 = env.run_install("--transport", "ssh", "--resume")
    assert res2.returncode == 0, f"resume from STAGING failed:\n{res2.stdout}\n{res2.stderr}"
    resume_writes = [c["cmd"] for c in env.commands() if "cat >\"$tmp\"" in c["cmd"]]
    assert not any("files/docLinks.qmd" in c for c in resume_writes), "resume re-transferred already staged docLinks.qmd!"
    assert any("files/linkToDocumentFromSelection.qmd" in c for c in resume_writes)
    print("ok    AC2: STAGING interrupt -> --resume skips already-verified staged file")

    env = FakeTabletEnv(base, "ac2-staging-rollback")
    env.state["faults"] = [{"match": "linkToDocumentFromSelection.qmd.tmp.", "action": "exit_before", "code": 1, "once": True}]
    env.save_state()
    assert env.run_install("--transport", "ssh").returncode != 0
    res_rb = env.run_install("--transport", "ssh", "--rollback")
    assert res_rb.returncode == 0, res_rb.stderr
    assert not env.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd").exists()
    assert not env.tablet_path("home/root/.local/share/remarkable-doc-links/state/writer.lock").exists()
    assert not env.tablet_path("home/root/.local/share/remarkable-doc-links/state/transaction.json").exists()
    assert env.start_count() == 0
    print("ok    AC2: STAGING interrupt -> --rollback cleans up without touching live files")

    for mode in ("resume", "rollback"):
        env = FakeTabletEnv(base, f"ac2-backup-{mode}")
        env.write_tablet_file("home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd", b"; prior v1\n")
        env.state["faults"] = [{"match": "manifest.json.tmp.", "action": "exit_before", "code": 1, "once": True}]
        env.save_state()
        assert env.run_install("--transport", "ssh").returncode != 0
        assert env.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd").read_bytes() == b"; prior v1\n"
        res = env.run_install("--transport", "ssh", f"--{mode}")
        assert res.returncode == 0, f"BACKING_UP --{mode} failed: {res.stderr}"
        if mode == "resume":
            assert env.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd").read_bytes() == DOC_LINKS_BYTES
        else:
            assert env.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd").read_bytes() == b"; prior v1\n"
            assert env.start_count() == 0
    print("ok    AC2: BACKING_UP interrupt -> --resume and --rollback both behave cleanly")

    for mode in ("resume", "rollback"):
        env = FakeTabletEnv(base, f"ac2-apply-{mode}")
        env.write_tablet_file("home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd", b"; prior v1\n")
        env.state["faults"] = [{
            "match": "linkToDocumentFromSelection.qmd.doclinks-new.",
            "action": "exit_before",
            "code": 1,
            "once": True,
        }]
        env.save_state()
        assert env.run_install("--transport", "ssh").returncode != 0
        assert env.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd").read_bytes() == DOC_LINKS_BYTES
        assert not env.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/linkToDocumentFromSelection.qmd").exists()
        env.clear_logs()
        res = env.run_install("--transport", "ssh", f"--{mode}")
        assert res.returncode == 0, f"APPLYING --{mode} failed: {res.stderr}"
        if mode == "resume":
            cmds = [c["cmd"] for c in env.commands()]
            assert not any("docLinks.qmd.doclinks-new." in c and "mv " in c for c in cmds), "resume rewrote already-applied docLinks.qmd!"
            assert env.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/linkToDocumentFromSelection.qmd").read_bytes() == SELECTION_BYTES
            assert env.start_count() == 1
        else:
            assert env.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd").read_bytes() == b"; prior v1\n"
            assert not env.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/linkToDocumentFromSelection.qmd").exists()
            assert env.start_count() == 0
    print("ok    AC2: APPLYING interrupt -> --resume skips applied file, --rollback restores pre-run files")

    env = FakeTabletEnv(base, "ac2-apply-ambiguous")
    env.state["faults"] = [{
        "match_all": ["mv ", "docLinks.qmd.doclinks-new."],
        "action": "exit_after",
        "code": 255,
        "once": True,
    }]
    env.save_state()
    res1 = env.run_install("--transport", "ssh")
    assert res1.returncode != 0 and "ambiguous" in res1.stderr.lower(), res1.stderr
    assert env.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd").read_bytes() == DOC_LINKS_BYTES
    assert env.start_count() == 0
    env.clear_logs()
    res2 = env.run_install("--transport", "ssh", "--resume")
    assert res2.returncode == 0, res2.stderr
    cmds = [c["cmd"] for c in env.commands()]
    assert not any("docLinks.qmd.doclinks-new." in c and ("cp -p" in c or "mv " in c) for c in cmds), "resume replayed already-landed rename!"
    print("ok    AC2: ambiguous exit 255 after rename -> halts cleanly, --resume skips replay")

    env = FakeTabletEnv(base, "ac2-truncated-sentinel")
    env.state["faults"] = [{
        "match_all": ["mv ", "docLinks.qmd.doclinks-new."],
        "action": "truncate_after",
        "once": True,
    }]
    env.save_state()
    res_trunc = env.run_install("--transport", "ssh")
    assert res_trunc.returncode != 0 and "without completion sentinel" in res_trunc.stderr, res_trunc.stderr
    assert env.start_count() == 0
    timeout_bin = base / "timeout-bin"
    timeout_bin.mkdir()
    (timeout_bin / "ssh").write_text("#!/usr/bin/env bash\nsleep 3\n", encoding="utf-8")
    (timeout_bin / "ssh").chmod(0o755)
    old_path = os.environ["PATH"]
    try:
        os.environ["PATH"] = f"{timeout_bin}:{old_path}"
        sess = tablet_mod.RemoteSession(host="remarkable", user="root", transport="ssh", timeout=1)
        try:
            sess.run_mutating("true", timeout=1)
        except tablet_mod.AmbiguousRemoteError:
            pass
        else:
            raise AssertionError("Expected AmbiguousRemoteError on timeout")
    finally:
        os.environ["PATH"] = old_path
    print("ok    AC2: truncated sentinel and timeout raise AmbiguousRemoteError")

    env = FakeTabletEnv(base, "ac2-activate-ambiguous-succeeded")
    env.state["faults"] = [{
        "match_all": ["/home/root/xovi/start", "__DOCLINKS_OK__"],
        "action": "exit_after",
        "code": 255,
        "once": True,
    }]
    env.save_state()
    res1 = env.run_install("--transport", "ssh")
    assert res1.returncode != 0 and "ambiguous" in res1.stderr.lower(), res1.stderr
    assert env.start_count() == 1
    assert env.reload_state()["xochitl_pid"] == 1100
    env.clear_logs()
    res2 = env.run_install("--transport", "ssh", "--resume")
    assert res2.returncode == 0, res2.stderr
    assert env.start_count() == 0, f"resume replayed xovi/start! count={env.start_count()}"
    assert not env.tablet_path("home/root/.local/share/remarkable-doc-links/state/writer.lock").exists()
    print("ok    AC2: ambiguous ACTIVATING after successful start -> --resume converges with ZERO extra restarts")

    env = FakeTabletEnv(base, "ac2-activate-ambiguous-not-started")
    env.state["faults"] = [{
        "match_all": ["/home/root/xovi/start", "__DOCLINKS_OK__"],
        "action": "exit_before",
        "code": 255,
        "once": True,
    }]
    env.save_state()
    res1 = env.run_install("--transport", "ssh")
    assert res1.returncode != 0 and "ambiguous" in res1.stderr.lower(), res1.stderr
    assert env.start_count() == 0
    res_blind = env.run_install("--transport", "ssh", "--resume")
    assert res_blind.returncode != 0 and "--retry-activate" in res_blind.stderr, res_blind.stderr
    assert env.start_count() == 0
    res_retry = env.run_install("--transport", "ssh", "--resume", "--retry-activate")
    assert res_retry.returncode == 0, res_retry.stderr
    assert env.start_count() == 1

    env_rb = FakeTabletEnv(base, "ac2-activate-ambiguous-rollback")
    env_rb.write_tablet_file("home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd", b"; old v1\n")
    env_rb.state["faults"] = [{
        "match_all": ["/home/root/xovi/start", "__DOCLINKS_OK__"],
        "action": "exit_before",
        "code": 255,
        "once": True,
    }]
    env_rb.save_state()
    assert env_rb.run_install("--transport", "ssh").returncode != 0
    res_rb = env_rb.run_install("--transport", "ssh", "--rollback")
    assert res_rb.returncode == 0, res_rb.stderr
    assert env_rb.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd").read_bytes() == b"; old v1\n"
    assert env_rb.start_count() == 0
    print("ok    AC2: ambiguous ACTIVATING with old PID -> --resume refuses blind restart, --retry-activate & --rollback work")

    env = FakeTabletEnv(base, "ac2-baseline-preservation")
    assert env.run_install("--transport", "ssh").returncode == 0
    baseline_manifest_path = env.tablet_path("home/root/.local/share/remarkable-doc-links/state/baseline/manifest.json")
    orig_baseline_bytes = baseline_manifest_path.read_bytes()
    orig_baseline = json.loads(orig_baseline_bytes)
    assert all(entry["existed"] is False for entry in orig_baseline["files"])
    env.write_tablet_file("home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd", b"; edited between installs\n")
    assert env.run_install("--transport", "ssh").returncode == 0
    assert baseline_manifest_path.read_bytes() == orig_baseline_bytes, "reinstall mutated state/baseline!"
    env.write_tablet_file("home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd", b"; v2 live\n")
    assert env.run_install("--transport", "ssh", "--no-activate").returncode == 0
    assert env.run_install("--transport", "ssh", "--rollback").returncode == 0
    assert baseline_manifest_path.read_bytes() == orig_baseline_bytes, "reinstall rollback deleted or mutated state/baseline!"
    assert env.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd").read_bytes() == b"; v2 live\n"

    env_first_rb = FakeTabletEnv(base, "ac2-first-rollback-cleans-baseline")
    assert env_first_rb.run_install("--transport", "ssh", "--no-activate").returncode == 0
    assert env_first_rb.tablet_path("home/root/.local/share/remarkable-doc-links/state/baseline/manifest.json").is_file()
    assert env_first_rb.run_install("--transport", "ssh", "--rollback").returncode == 0
    assert not env_first_rb.tablet_path("home/root/.local/share/remarkable-doc-links/state/baseline").exists()
    print("ok    AC2: state/baseline preserved across reinstalls & reinstall rollbacks, cleaned on first-install rollback")


def test_migration_and_preservation(base: Path) -> None:
    env_ts = FakeTabletEnv(base, "ac3-auto-locks-tailscale")
    env_ts.state["faults"] = [{"match": "docLinks.qmd.tmp.", "action": "exit_before", "code": 255, "once": True}]
    env_ts.save_state()
    res_ts = env_ts.run_install("--transport", "auto")
    assert res_ts.returncode != 0
    transports_used = {c["transport"] for c in env_ts.commands()}
    assert transports_used == {"tailscale-ssh"}, f"expected locked tailscale-ssh only, got {transports_used}"

    env_ssh = FakeTabletEnv(base, "ac3-auto-locks-ssh")
    env_ssh.state["transports"]["tailscale-ssh"] = "fail"
    env_ssh.save_state()
    res_ssh = env_ssh.run_install("--transport", "auto")
    assert res_ssh.returncode == 0, res_ssh.stderr
    mutating_transports = {c["transport"] for c in env_ssh.commands() if c["action"] == "exec"}
    assert mutating_transports == {"ssh"}, f"expected ssh only after fallback probe, got {mutating_transports}"
    print("ok    AC3: auto transport selects once before mutation and never switches mid-run")

    env_mig = FakeTabletEnv(base, "ac3-legacy-migration")
    snap = env_mig.snapshot_untouched_paths()
    env_mig.write_tablet_file("home/root/xovi/exthome/qt-resource-rebuilder/betterToc.qmd", LEGACY_BT_BYTES)
    env_mig.write_tablet_file("home/root/xovi/exthome/qt-resource-rebuilder/linkBackGesture.qmd", LEGACY_LBG_BYTES)
    native_bytes = b"RECOGNIZED-OLD-NATIVE-SO"
    native_sha = sha256_bytes(native_bytes)
    env_mig.write_tablet_file("home/root/xovi/extensions.d/remarkable-xovi-native.so", native_bytes)

    res_no_bt = env_mig.run_install(
        "--transport", "ssh",
        "--recognize-legacy-sha256", f"remarkable-xovi-native.so={native_sha}",
    )
    assert res_no_bt.returncode != 0 and "--upstream-bettertoc" in res_no_bt.stderr, res_no_bt.stderr
    assert env_mig.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/betterToc.qmd").read_bytes() == LEGACY_BT_BYTES
    assert env_mig.start_count() == 0

    res_mig = env_mig.run_install(
        "--transport", "ssh",
        "--upstream-bettertoc", str(UPSTREAM_BT),
        "--recognize-legacy-sha256", f"remarkable-xovi-native.so={native_sha}",
    )
    assert res_mig.returncode == 0, f"legacy migration failed:\n{res_mig.stdout}\n{res_mig.stderr}"
    assert env_mig.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/betterToc.qmd").read_bytes() == UPSTREAM_BT_BYTES
    assert not env_mig.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/linkBackGesture.qmd").exists()
    assert not env_mig.tablet_path("home/root/xovi/extensions.d/remarkable-xovi-native.so").exists()
    assert env_mig.tablet_path("home/root/.local/share/remarkable-doc-links/state/baseline/files/betterToc.qmd").read_bytes() == LEGACY_BT_BYTES
    assert env_mig.tablet_path("home/root/.local/share/remarkable-doc-links/state/baseline/files/linkBackGesture.qmd").read_bytes() == LEGACY_LBG_BYTES
    assert env_mig.tablet_path("home/root/.local/share/remarkable-doc-links/state/baseline/files/remarkable-xovi-native.so").read_bytes() == native_bytes
    env_mig.assert_untouched(snap)
    print("ok    AC3: legacy forked betterToc.qmd + linkBackGesture.qmd + recognized .so migrated with baseline preserved")

    env_keep = FakeTabletEnv(base, "ac3-keep-upstream-bt")
    snap = env_keep.snapshot_untouched_paths()
    res_keep = env_keep.run_install("--transport", "ssh")
    assert res_keep.returncode == 0, res_keep.stderr
    write_cmds = [c["cmd"] for c in env_keep.commands() if "betterToc.qmd" in c["cmd"] and ("mv " in c["cmd"] or "cat >" in c["cmd"])]
    assert not write_cmds, f"installer unexpectedly wrote betterToc.qmd: {write_cmds}"
    assert env_keep.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/betterToc.qmd").read_bytes() == UPSTREAM_BT_BYTES
    env_keep.assert_untouched(snap)
    print("ok    AC3: untouched pinned betterToc.qmd never written and unrelated tablet files preserved byte-for-byte")


def test_activation_and_doctor(base: Path) -> None:
    env_land = FakeTabletEnv(base, "ac4-landmine-before-activate")
    res_na = env_land.run_install("--transport", "ssh", "--no-activate")
    assert res_na.returncode == 0, res_na.stderr
    assert env_land.start_count() == 0
    env_land.write_tablet_file("home/root/xovi/exthome/qt-resource-rebuilder/openDocumentListener.qmd", b"; sneaked in\n")
    res_act = env_land.run_install("--transport", "ssh", "--resume")
    assert res_act.returncode != 0 and "openDocumentListener.qmd" in res_act.stderr, res_act.stderr
    assert env_land.start_count() == 0, "xovi/start must not run when landmine is present!"
    print("ok    AC4: --no-activate skips start; landmine before activation blocks before xovi/start")

    env_sf = FakeTabletEnv(base, "ac4-start-fail")
    env_sf.write_tablet_file("home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd", b"; before\n")
    assert env_sf.run_install("--transport", "ssh", "--no-activate").returncode == 0
    env_sf.state["start_behavior"] = "fail_nonzero"
    env_sf.save_state()
    env_sf.clear_logs()
    res_sf = env_sf.run_install("--transport", "ssh", "--resume")
    assert res_sf.returncode != 0, "expected activation failure on non-zero xovi/start"
    assert env_sf.start_count() == 1
    assert not any("cat >\"$tmp\"" in c["cmd"] and "files/docLinks.qmd" in c["cmd"] for c in env_sf.commands())
    assert env_sf.run_install("--transport", "ssh", "--rollback").returncode == 0
    assert env_sf.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd").read_bytes() == b"; before\n"
    print("ok    AC4: non-zero xovi/start fails activation cleanly and --rollback restores")

    env_oldpid = FakeTabletEnv(base, "ac4-old-pid")
    assert env_oldpid.run_install("--transport", "ssh", "--no-activate").returncode == 0
    env_oldpid.state["start_behavior"] = "keep_old_pid"
    env_oldpid.save_state()
    res_op = env_oldpid.run_install("--transport", "ssh", "--resume")
    assert res_op.returncode != 0 and "PID did not change" in res_op.stderr, res_op.stderr
    print("ok    AC4: unchanged xochitl PID fails activation")

    env_stock = FakeTabletEnv(base, "ac4-stock-after-start")
    assert env_stock.run_install("--transport", "ssh", "--no-activate").returncode == 0
    env_stock.state["start_behavior"] = "start_stock"
    env_stock.save_state()
    res_st = env_stock.run_install("--transport", "ssh", "--resume")
    assert res_st.returncode != 0 and "XOVI is not injected" in res_st.stderr, res_st.stderr
    env_stock.state["start_behavior"] = "ok"
    env_stock.save_state()
    res_st_rb = env_stock.run_install("--transport", "ssh", "--rollback")
    assert res_st_rb.returncode == 0, res_st_rb.stderr
    assert env_stock.reload_state()["xovi_state"] == "injected"
    print("ok    AC4: stock UI after start fails activation and --rollback restores healthy XOVI")

    env_doc = FakeTabletEnv(base, "ac4-post-doctor-fail")
    assert env_doc.run_install("--transport", "ssh", "--no-activate").returncode == 0
    env_doc.state["start_behavior"] = "post_doctor_fail"
    env_doc.save_state()
    res_df = env_doc.run_install("--transport", "ssh", "--resume")
    assert res_df.returncode != 0 and "/run/xovi-mb" in res_df.stderr, res_df.stderr
    print("ok    AC4: post-install /run/xovi-mb pipe failure fails activation")

    env_doc_cmd = FakeTabletEnv(base, "ac4-post-doctor-cmd-fail")
    assert env_doc_cmd.run_install("--transport", "ssh", "--no-activate").returncode == 0
    failing_doctor = base / "failing-doctor.sh"
    failing_doctor.write_text(
        "#!/usr/bin/env bash\n"
        "if [[ ${1-} == --preflight ]]; then exit 0; fi\n"
        "echo 'FAIL  simulated post-doctor failure'\n"
        "exit 1\n",
        encoding="utf-8",
    )
    failing_doctor.chmod(0o755)
    env_proc = dict(os.environ)
    env_proc["PATH"] = f"{env_doc_cmd.host_bin}:{env_proc['PATH']}"
    res_dc = subprocess.run(
        [sys.executable, str(INSTALL_PY), "--host", "remarkable", "--transport", "ssh", "--doctor-cmd", str(failing_doctor), "--resume"],
        env=env_proc,
        capture_output=True,
        text=True,
    )
    assert res_dc.returncode != 0 and "post-install doctor check failed" in res_dc.stderr, res_dc.stderr
    print("ok    AC4: post-install explicit --doctor-cmd failure fails activation")

    passing_doctor = base / "passing-doctor.sh"
    passing_doctor.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    passing_doctor.chmod(0o755)
    env_doc_ok = FakeTabletEnv(base, "ac4-explicit-doctor-cmd-pass")
    res_doc_ok = env_doc_ok.run_install("--transport", "ssh", doctor_cmd=passing_doctor)
    assert res_doc_ok.returncode == 0 and "Doctor: bin/doctor passed" in res_doc_ok.stdout, (
        f"{res_doc_ok.stdout}\n{res_doc_ok.stderr}"
    )
    print("ok    AC4: explicit passing --doctor-cmd hook succeeds")

    fake_parent_root = base / "parent-probe" / "a" / "b"
    fake_parent_root.mkdir(parents=True)
    fake_parent_doc = base / "parent-probe" / "bin" / "doctor"
    fake_parent_doc.parent.mkdir(parents=True)
    fake_parent_doc.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    fake_local_doc = fake_parent_root / "bin" / "doctor"
    fake_local_doc.parent.mkdir(parents=True)
    fake_local_doc.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    assert tablet_mod.resolve_doctor_cmd(REPO, None) is None
    assert tablet_mod.resolve_doctor_cmd(fake_parent_root, None) is None
    assert tablet_mod.resolve_doctor_cmd(REPO, fake_parent_doc) == fake_parent_doc.resolve()
    print("ok    AC4: resolve_doctor_cmd defaults to built-in and honors explicit --doctor-cmd")

    dist_out = base / "dist-tamper"
    subprocess.run(
        [sys.executable, str(PLUGIN_DIR / "package_release.py"), "--no-archives", "--dist-dir", str(dist_out)],
        check=True,
        capture_output=True,
        text=True,
    )
    bundle_dir = next(dist_out.iterdir())
    (bundle_dir / "files/docLinks.qmd").write_text("; tampered bundle\n", encoding="utf-8")
    env_tamper = FakeTabletEnv(base, "ac1-tampered-bundle")
    tamper_env = dict(os.environ)
    tamper_env["PATH"] = f"{env_tamper.host_bin}:{tamper_env['PATH']}"
    res_tamper = subprocess.run(
        [sys.executable, str(bundle_dir / "install.py"), "--host", "remarkable", "--transport", "ssh"],
        env=tamper_env,
        capture_output=True,
        text=True,
    )
    assert res_tamper.returncode != 0 and "Local bundle checksum mismatch" in res_tamper.stderr, res_tamper.stderr
    assert env_tamper.commands() == [], "tampered local bundle must fail before touching tablet!"
    print("ok    AC1: tampered local release bundle rejected before any SSH command")

    env_unreadable = FakeTabletEnv(base, "ac4-builtin-doctor-unreadable-xovi")
    env_unreadable.state["xovi_state"] = "unreadable"
    env_unreadable._sync_proc_maps(1000, "unreadable")
    env_unreadable.save_state()
    res_unreadable = env_unreadable.run_install("--transport", "ssh")
    assert res_unreadable.returncode != 0, "unreadable XOVI state must fail pre-install built-in doctor"
    assert "built-in doctor check failed" in res_unreadable.stderr and "XOVI state unreadable" in res_unreadable.stderr, (
        res_unreadable.stderr
    )
    assert not env_unreadable.tablet_path("home/root/.local/share/remarkable-doc-links/state/writer.lock").exists()
    assert not env_unreadable.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd").exists()
    print("ok    AC4: pre-install built-in doctor blocks unreadable XOVI state before lock or writes")

    env_full = FakeTabletEnv(base, "ac4-healthy-separated")
    res_stage = env_full.run_install("--transport", "ssh", "--no-activate")
    assert res_stage.returncode == 0, res_stage.stderr
    assert env_full.start_count() == 0
    cmds_stage = [c["cmd"] for c in env_full.commands()]
    first_lock_idx = next(i for i, c in enumerate(cmds_stage) if "writer.lock" in c and "mkdir" in c)
    pre_health_calls = sum(1 for c in cmds_stage[:first_lock_idx] if "df -Pk /" in c and "FIRMWARE=" in c)
    assert pre_health_calls >= 2, f"expected pre-install built-in doctor + preflight health checks before lock, got {pre_health_calls}"
    env_full.clear_logs()
    res_fin = env_full.run_install("--transport", "ssh", "--resume")
    assert res_fin.returncode == 0, res_fin.stderr
    assert "Doctor: built-in passed" in res_fin.stdout, res_fin.stdout
    assert env_full.start_count() == 1
    assert env_full.reload_state()["xochitl_pid"] == 1100
    cmds_act = [c["cmd"] for c in env_full.commands()]
    start_idx = next(i for i, c in enumerate(cmds_act) if "/home/root/xovi/start" in c and "__DOCLINKS_OK__" in c)
    assert any("openDocumentListener.qmd" in c for c in cmds_act[:start_idx]), "landmine check did not run right before xovi/start!"
    post_health_calls = sum(1 for c in cmds_act[start_idx + 1:] if "df -Pk /" in c and "FIRMWARE=" in c)
    assert post_health_calls >= 2, f"expected post-activation verification + post-install built-in doctor after xovi/start, got {post_health_calls}"
    print("ok    AC4: healthy --no-activate + --resume enforces pre-doctor, pre-start landmine, new PID, and post-doctor")

    env_ver = FakeTabletEnv(base, "ac2-verified-refuses-rollback")
    assert env_ver.run_install("--transport", "ssh", "--no-activate").returncode == 0
    tx_path = env_ver.tablet_path("home/root/.local/share/remarkable-doc-links/state/transaction.json")
    tx_data = json.loads(tx_path.read_text(encoding="utf-8"))
    tx_data["stage"] = "VERIFIED"
    tx_path.write_text(json.dumps(tx_data, indent=2) + "\n", encoding="utf-8")
    res_ver_rb = env_ver.run_install("--transport", "ssh", "--rollback")
    assert res_ver_rb.returncode != 0 and "already VERIFIED" in res_ver_rb.stderr, res_ver_rb.stderr
    res_ver_res = env_ver.run_install("--transport", "ssh", "--resume")
    assert res_ver_res.returncode == 0, res_ver_res.stderr
    assert not env_ver.tablet_path("home/root/.local/share/remarkable-doc-links/state/writer.lock").exists()
    print("ok    AC2: VERIFIED transaction refuses --rollback and cleans up on --resume")


def test_interrogate_regressions(base: Path) -> None:
    env_sete = FakeTabletEnv(base, "reg-run-mutating-sete")
    old_path = os.environ["PATH"]
    try:
        os.environ["PATH"] = f"{env_sete.host_bin}:{old_path}"
        sess = tablet_mod.RemoteSession(host="remarkable", user="root", transport="ssh")
        try:
            sess.run_mutating("false\necho RAN_AFTER_FALSE")
        except tablet_mod.TabletError:
            pass
        else:
            raise AssertionError("run_mutating must abort immediately when an earlier command fails under set -e")
    finally:
        os.environ["PATH"] = old_path
    print("ok    regression: run_mutating enforces set -e across multi-line commands")

    env_conc = FakeTabletEnv(base, "reg-two-writers")
    assert env_conc.run_install("--transport", "ssh", "--no-activate").returncode == 0
    env_conc.state["faults"] = [{
        "match_all": ["/home/root/xovi/start", "__DOCLINKS_OK__"],
        "action": "sleep_before",
        "seconds": 1.2,
        "once": True,
    }]
    env_conc.save_state()
    proc_env = dict(os.environ)
    proc_env["PATH"] = f"{env_conc.host_bin}:{proc_env['PATH']}"
    cmd_resume = [sys.executable, str(INSTALL_PY), "--host", "remarkable", "--transport", "ssh", "--resume"]
    p1 = subprocess.Popen(cmd_resume, env=proc_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    lock_owner = env_conc.tablet_path("home/root/.local/share/remarkable-doc-links/state/writer.lock/owner.json")
    deadline = 50
    while deadline > 0 and not lock_owner.is_file():
        subprocess.run(["sleep", "0.05"], check=True)
        deadline -= 1
    assert lock_owner.is_file(), "first --resume did not acquire writer.lock in time"
    p2 = subprocess.run(cmd_resume, env=proc_env, capture_output=True, text=True)
    out1, err1 = p1.communicate(timeout=30)
    assert p1.returncode == 0, f"first --resume failed:\n{out1}\n{err1}"
    assert p2.returncode != 0 and "writer lock" in p2.stderr.lower(), f"second --resume should be blocked:\n{p2.stdout}\n{p2.stderr}"
    assert env_conc.start_count() == 1, f"expected single xovi/start, got {env_conc.start_count()}"
    print("ok    regression: concurrent --resume writers cannot overlap or double-restart")

    env_ota = FakeTabletEnv(base, "reg-resume-ota-fw")
    assert env_ota.run_install("--transport", "ssh", "--no-activate").returncode == 0
    env_ota.state["firmware"] = "3.27.0.1"
    env_ota.save_state()
    r_ota = env_ota.run_install("--transport", "ssh", "--resume")
    assert r_ota.returncode != 0 and "firmware" in r_ota.stderr.lower(), r_ota.stderr
    assert env_ota.start_count() == 0
    print("ok    regression: --resume refuses activation after OTA to unsupported firmware")

    env_bt = FakeTabletEnv(base, "reg-resume-bt-tamper")
    assert env_bt.run_install("--transport", "ssh", "--no-activate").returncode == 0
    env_bt.write_tablet_file("home/root/xovi/exthome/qt-resource-rebuilder/betterToc.qmd", b"; tampered\n")
    r_bt = env_bt.run_install("--transport", "ssh", "--resume")
    assert r_bt.returncode != 0 and "betterToc.qmd" in r_bt.stderr, r_bt.stderr
    assert env_bt.start_count() == 0
    print("ok    regression: --resume refuses changed betterToc.qmd before starting XOVI")

    env_rbs = FakeTabletEnv(base, "reg-rollback-restart-dedup")
    assert env_rbs.run_install("--transport", "ssh", "--no-activate").returncode == 0
    env_rbs.state["start_behavior"] = "start_stock"
    env_rbs.save_state()
    assert env_rbs.run_install("--transport", "ssh", "--resume").returncode != 0
    assert env_rbs.start_count() == 1
    env_rbs.reload_state()
    env_rbs.state["start_behavior"] = "ok"
    env_rbs.state["start_in_flight"] = True
    env_rbs.save_state()
    r_inf = env_rbs.run_install("--transport", "ssh", "--rollback")
    assert r_inf.returncode != 0 and "still be running" in r_inf.stderr, r_inf.stderr
    assert env_rbs.start_count() == 1
    env_rbs.state["start_in_flight"] = False
    env_rbs.state["faults"] = [{
        "match_all": ["/home/root/xovi/start", "__DOCLINKS_OK__"],
        "action": "exit_after",
        "code": 255,
        "once": True,
    }]
    env_rbs.save_state()
    r_rb1 = env_rbs.run_install("--transport", "ssh", "--rollback")
    assert r_rb1.returncode != 0 and "ambiguous" in r_rb1.stderr.lower(), r_rb1.stderr
    assert env_rbs.start_count() == 2
    r_rb2 = env_rbs.run_install("--transport", "ssh", "--rollback")
    assert r_rb2.returncode == 0, r_rb2.stderr
    assert env_rbs.start_count() == 2, f"second rollback replayed start: count={env_rbs.start_count()}"
    print("ok    regression: --rollback blocks in-flight start and deduplicates successful rollback restart after ambiguous reply")

    for fault_cfg, label in (
        ({"match_all": ["mkdir", "writer.lock"], "action": "exit_after", "code": 255, "once": True}, "lock-mkdir"),
        ({"match": "transaction.json.tmp.", "action": "exit_before", "code": 255, "once": True}, "initial-tx"),
    ):
        env_lk = FakeTabletEnv(base, f"reg-orphan-{label}")
        env_lk.state["faults"] = [fault_cfg]
        env_lk.save_state()
        assert env_lk.run_install("--transport", "ssh").returncode != 0
        assert env_lk.tablet_path("home/root/.local/share/remarkable-doc-links/state/writer.lock").is_dir()
        assert not env_lk.tablet_path("home/root/.local/share/remarkable-doc-links/state/transaction.json").exists()
        assert env_lk.run_install("--transport", "ssh").returncode != 0
        r_clear = env_lk.run_install("--transport", "ssh", "--rollback")
        assert r_clear.returncode == 0, f"orphaned lock rollback failed ({label}): {r_clear.stderr}"
        assert not env_lk.tablet_path("home/root/.local/share/remarkable-doc-links/state/writer.lock").exists()
        r_fresh = env_lk.run_install("--transport", "ssh")
        assert r_fresh.returncode == 0, f"fresh install after orphaned lock cleanup failed ({label}): {r_fresh.stderr}"
    print("ok    regression: orphaned pre-transaction writer.lock recovers cleanly via --rollback")

    env_eb = FakeTabletEnv(base, "reg-empty-baseline")
    env_eb.write_tablet_file(
        "home/root/.local/share/remarkable-doc-links/state/baseline/manifest.json",
        json.dumps({"schema_version": 1, "files": []}),
    )
    r_eb = env_eb.run_install("--transport", "ssh")
    assert r_eb.returncode != 0 and "non-empty files list" in r_eb.stderr, r_eb.stderr
    assert not env_eb.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd").exists()

    env_ep = FakeTabletEnv(base, "reg-empty-perrun-backup")
    env_ep.write_tablet_file("home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd", b"; prior v1\n")
    env_ep.state["faults"] = [{"match": "docLinks.qmd.doclinks-new.", "action": "exit_before", "code": 1, "once": True}]
    env_ep.save_state()
    assert env_ep.run_install("--transport", "ssh").returncode != 0
    tx_ep = json.loads(env_ep.tablet_path("home/root/.local/share/remarkable-doc-links/state/transaction.json").read_text())
    bdir_ep = env_ep.tablet_path(tx_ep["backup_dir"].lstrip("/"))
    (bdir_ep / "files/docLinks.qmd").unlink()
    m_ep = json.loads((bdir_ep / "manifest.json").read_text())
    m_ep["files"] = []
    (bdir_ep / "manifest.json").write_text(json.dumps(m_ep))
    r_ep = env_ep.run_install("--transport", "ssh", "--resume", "--no-activate")
    assert r_ep.returncode != 0, "empty per-run backup manifest must fail"
    assert env_ep.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd").read_bytes() == b"; prior v1\n"
    print("ok    regression: empty baseline and empty per-run backup manifests are rejected before live writes")

    env_ed = FakeTabletEnv(base, "reg-rollback-external-edit")
    assert env_ed.run_install("--transport", "ssh", "--no-activate").returncode == 0
    env_ed.write_tablet_file("home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd", b"; manual post-install edit\n")
    r_ed = env_ed.run_install("--transport", "ssh", "--rollback")
    assert r_ed.returncode != 0 and "modified externally" in r_ed.stderr, r_ed.stderr
    assert env_ed.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd").read_bytes() == b"; manual post-install edit\n"
    print("ok    regression: --rollback preserves externally edited live files instead of deleting them")

    env_bs = FakeTabletEnv(base, "reg-broken-baseline-symlink")
    env_bs.tablet_path("home/root/.local/share/remarkable-doc-links/state").mkdir(parents=True, exist_ok=True)
    os.symlink("/nonexistent/baseline", env_bs.tablet_path("home/root/.local/share/remarkable-doc-links/state/baseline"))
    r_bs = env_bs.run_install("--transport", "ssh")
    assert r_bs.returncode != 0
    assert not env_bs.tablet_path("home/root/.local/share/remarkable-doc-links/state/writer.lock").exists()
    assert not env_bs.tablet_path("home/root/.local/share/remarkable-doc-links/state/staging").exists()
    print("ok    regression: broken state/baseline symlink fails in preflight before lock or staging")

    dist_bundle = base / "dist-standalone"
    subprocess.run(
        [sys.executable, str(PLUGIN_DIR / "package_release.py"), "--no-archives", "--dist-dir", str(dist_bundle)],
        check=True,
        capture_output=True,
        text=True,
    )
    standalone_dir = next(dist_bundle.iterdir())
    env_sb = FakeTabletEnv(base, "reg-standalone-doctor")
    sb_env = dict(os.environ)
    sb_env["PATH"] = f"{env_sb.host_bin}:{sb_env['PATH']}"
    r_sb_ok = subprocess.run(
        [sys.executable, str(standalone_dir / "install.py"), "--host", "remarkable", "--transport", "ssh"],
        env=sb_env,
        capture_output=True,
        text=True,
    )
    assert r_sb_ok.returncode == 0 and "Doctor: built-in passed" in r_sb_ok.stdout, f"{r_sb_ok.stdout}\n{r_sb_ok.stderr}"
    env_sb_bad = FakeTabletEnv(base, "reg-standalone-doctor-fail")
    env_sb_bad.state["start_behavior"] = "post_doctor_fail"
    env_sb_bad.save_state()
    sb_bad_env = dict(os.environ)
    sb_bad_env["PATH"] = f"{env_sb_bad.host_bin}:{sb_bad_env['PATH']}"
    r_sb_bad = subprocess.run(
        [sys.executable, str(standalone_dir / "install.py"), "--host", "remarkable", "--transport", "ssh"],
        env=sb_bad_env,
        capture_output=True,
        text=True,
    )
    assert r_sb_bad.returncode != 0 and "/run/xovi-mb" in r_sb_bad.stderr, r_sb_bad.stderr
    print("ok    regression: standalone release bundle runs and enforces built-in pre/post doctor")


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="doc-links-install-test-") as td:
        base = Path(td)
        test_preflight_denials(base)
        test_interruptions_and_baseline(base)
        test_migration_and_preservation(base)
        test_activation_and_doctor(base)
        test_interrogate_regressions(base)
        print("ok    all doc-links safe installer offline tests passed")


if __name__ == "__main__":
    main()
PY
