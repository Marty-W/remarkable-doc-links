#!/usr/bin/env bash
set -euo pipefail

repo=$(cd "$(dirname "$0")/.." && pwd)
exec python3 - "$repo" <<'PY'
import hashlib
import json
import os
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO = Path(sys.argv[1]).resolve()
PLUGIN_DIR = REPO
INSTALL_PY = PLUGIN_DIR / "install.py"
UNINSTALL_PY = PLUGIN_DIR / "uninstall.py"
UPSTREAM_BT = REPO / "tests/fixtures/doc-links/upstream/betterToc.qmd"
DOC_LINKS_QMD = PLUGIN_DIR / "files/docLinks.qmd"
SELECTION_QMD = PLUGIN_DIR / "files/linkToDocumentFromSelection.qmd"

LEGACY_BT_PATH = REPO / "tests/fixtures/doc-links/legacy/betterToc.qmd"
LEGACY_LBG_PATH = REPO / "tests/fixtures/doc-links/legacy/linkBackGesture.qmd"
LEGACY_BT_SHA = "daad8a9008fa8c83232954ea026d8d4109f9dcd5560ed74359e8204839f6d0a6"
LEGACY_LBG_SHA = "f7d2ec8f9afacff6c6ebbceaa247dfb4735df064bcafb219337cd6300cf0a646"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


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
ORIG_DOC_LINKS_V0 = b"; pre-existing docLinks v0\n"
ORIG_NATIVE_SO = b"RECOGNIZED-LEGACY-NATIVE-SO-BYTES"
ORIG_NATIVE_SO_SHA = sha256_bytes(ORIG_NATIVE_SO)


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
            self.tablet / "home/root/.local/share/remarkable/xochitl/nb-1",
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
        self.write_tablet_file("home/root/xovi/exthome/qt-resource-rebuilder/my-custom-tweak.qmd", b"; manual user tweak\n")
        self.write_tablet_file("home/root/xovi/extensions.d/xovi-message-broker.so", b"ELF-BROKER-V1")
        self.write_tablet_file("home/root/xovi/extensions.d/librarian-aarch64.so", b"ELF-LIBRARIAN-V031")
        self.write_tablet_file("home/root/xovi/apps/koreader/koreader.sh", b"#!/bin/sh\necho koreader\n")
        self.write_tablet_file("home/root/.local/share/remarkable/xochitl/nb-1.metadata", b'{"visibleName":"Notes"}\n')
        self.write_tablet_file("home/root/.local/share/remarkable/xochitl/nb-1/links.rm", b'{"version":1,"links":[{"id":"L1"}]}\n')
        self.write_tablet_file("home/root/.local/share/remarkable-doc-links/links-journal.conf", b"journal=keep\n")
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
import json, sys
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

    def run_install(self, *args: str, script: Path | None = None, doctor_cmd: Path | None = None) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ)
        env["PATH"] = f"{self.host_bin}:{env['PATH']}"
        env.setdefault("DOC_LINKS_PIPE_WAIT_S", "0")
        cmd = [sys.executable, str(script or INSTALL_PY), "--host", "remarkable"]
        if doctor_cmd is not None:
            cmd.extend(["--doctor-cmd", str(doctor_cmd)])
        cmd.extend(args)
        return subprocess.run(cmd, env=env, capture_output=True, text=True)

    def run_uninstall(self, *args: str, script: Path | None = None, doctor_cmd: Path | None = None) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ)
        env["PATH"] = f"{self.host_bin}:{env['PATH']}"
        env.setdefault("DOC_LINKS_PIPE_WAIT_S", "0")
        cmd = [sys.executable, str(script or UNINSTALL_PY), "--host", "remarkable"]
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

    def snapshot_preserved_paths(self) -> dict[str, bytes]:
        rels = [
            "home/root/xovi/exthome/qt-resource-rebuilder/hide-dev-mode-icon.qmd",
            "home/root/xovi/exthome/qt-resource-rebuilder/my-custom-tweak.qmd",
            "home/root/xovi/extensions.d/xovi-message-broker.so",
            "home/root/xovi/extensions.d/librarian-aarch64.so",
            "home/root/xovi/apps/koreader/koreader.sh",
            "home/root/.local/share/remarkable/xochitl/nb-1.metadata",
            "home/root/.local/share/remarkable/xochitl/nb-1/links.rm",
            "home/root/.local/share/remarkable-doc-links/links-journal.conf",
            "home/root/.local/share/remarkable-doc-links/backups/defuse-20260903/openDocumentListener.qmd",
            "etc/systemd/system/xochitl.service",
        ]
        return {rel: (self.tablet / rel).read_bytes() for rel in rels if (self.tablet / rel).exists()}

    def assert_preserved(self, snap: dict[str, bytes]) -> None:
        for rel, expected in snap.items():
            p = self.tablet / rel
            assert p.is_file(), f"Preserved file disappeared: {rel}"
            assert p.read_bytes() == expected, f"Preserved file modified: {rel}"


def snapshot_live(env: FakeTabletEnv, rels: list[str]) -> dict[str, bytes | None]:
    snap: dict[str, bytes | None] = {}
    for rel in rels:
        p = env.tablet_path(rel)
        snap[rel] = p.read_bytes() if p.is_file() else None
    return snap


def assert_live_equal(env: FakeTabletEnv, expected: dict[str, bytes | None], *, expect_zero_starts: bool = True) -> None:
    for rel, content in expected.items():
        p = env.tablet_path(rel)
        if content is None:
            assert not p.exists(), f"Expected {rel} to remain absent"
        else:
            assert p.is_file() and p.read_bytes() == content, f"Expected {rel} bytes unchanged"
    if expect_zero_starts:
        assert env.start_count() == 0, f"Expected zero xovi/start calls, got {env.start_count()}"


def install_twice_clean(env: FakeTabletEnv) -> None:
    r1 = env.run_install("--transport", "ssh")
    assert r1.returncode == 0, f"install #1 failed:\n{r1.stdout}\n{r1.stderr}"
    r2 = env.run_install("--transport", "ssh")
    assert r2.returncode == 0, f"install #2 failed:\n{r2.stdout}\n{r2.stderr}"
    env.reload_state()
    env.clear_logs()


def install_twice_preexisting(env: FakeTabletEnv) -> None:
    env.write_tablet_file("home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd", ORIG_DOC_LINKS_V0)
    env.write_tablet_file("home/root/xovi/exthome/qt-resource-rebuilder/betterToc.qmd", LEGACY_BT_BYTES)
    env.write_tablet_file("home/root/xovi/exthome/qt-resource-rebuilder/linkBackGesture.qmd", LEGACY_LBG_BYTES)
    env.write_tablet_file("home/root/xovi/extensions.d/remarkable-xovi-native.so", ORIG_NATIVE_SO)

    r1 = env.run_install(
        "--transport", "ssh",
        "--upstream-bettertoc", str(UPSTREAM_BT),
        "--recognize-legacy-sha256", f"remarkable-xovi-native.so={ORIG_NATIVE_SO_SHA}",
    )
    assert r1.returncode == 0, f"migrating install #1 failed:\n{r1.stdout}\n{r1.stderr}"
    r2 = env.run_install("--transport", "ssh")
    assert r2.returncode == 0, f"re-install #2 failed:\n{r2.stdout}\n{r2.stderr}"
    env.reload_state()
    env.clear_logs()


def test_ac1_install_twice_then_uninstall(base: Path) -> None:
    env = FakeTabletEnv(base, "ac1-clean-twice")
    snap = env.snapshot_preserved_paths()
    install_twice_clean(env)

    backups_root = env.tablet_path("home/root/.local/share/remarkable-doc-links/backups")
    run_backup_dirs = sorted(p.name for p in backups_root.iterdir() if p.is_dir() and p.name != "defuse-20260903")
    assert len(run_backup_dirs) == 2

    res = env.run_uninstall("--transport", "ssh")
    assert res.returncode == 0, f"uninstall failed:\n{res.stdout}\n{res.stderr}"
    assert env.start_count() == 1
    assert not env.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd").exists()
    assert not env.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/linkToDocumentFromSelection.qmd").exists()
    assert env.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/betterToc.qmd").read_bytes() == UPSTREAM_BT_BYTES
    env.assert_preserved(snap)
    for bname in run_backup_dirs:
        assert (backups_root / bname / "manifest.json").is_file()
    assert not env.tablet_path("home/root/.local/share/remarkable-doc-links/state/baseline").exists()
    assert not env.tablet_path("home/root/.local/share/remarkable-doc-links/state/installed.json").exists()
    assert not env.tablet_path("home/root/.local/share/remarkable-doc-links/state/transaction.json").exists()
    assert not env.tablet_path("home/root/.local/share/remarkable-doc-links/state/writer.lock").exists()

    env.clear_logs()
    res_again = env.run_uninstall("--transport", "ssh")
    assert res_again.returncode != 0 and "baseline" in res_again.stderr.lower(), res_again.stderr
    assert env.start_count() == 0
    env.assert_preserved(snap)

    r_reinstall = env.run_install("--transport", "ssh")
    assert r_reinstall.returncode == 0, r_reinstall.stderr
    assert env.tablet_path("home/root/.local/share/remarkable-doc-links/state/baseline/manifest.json").is_file()
    assert env.tablet_path("home/root/.local/share/remarkable-doc-links/state/installed.json").is_file()
    print("ok    AC1: clean tablet install twice -> uninstall removes absent files, preserves customizations/notebooks/links, blocks second uninstall, allows reinstall")

    env_pre = FakeTabletEnv(base, "ac1-preexisting-twice")
    snap_pre = env_pre.snapshot_preserved_paths()
    install_twice_preexisting(env_pre)

    res_pre = env_pre.run_uninstall("--transport", "ssh")
    assert res_pre.returncode == 0, f"pre-existing uninstall failed:\n{res_pre.stdout}\n{res_pre.stderr}"
    assert env_pre.start_count() == 1
    assert env_pre.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd").read_bytes() == ORIG_DOC_LINKS_V0
    assert env_pre.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/betterToc.qmd").read_bytes() == LEGACY_BT_BYTES
    assert env_pre.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/linkBackGesture.qmd").read_bytes() == LEGACY_LBG_BYTES
    assert env_pre.tablet_path("home/root/xovi/extensions.d/remarkable-xovi-native.so").read_bytes() == ORIG_NATIVE_SO
    assert not env_pre.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/linkToDocumentFromSelection.qmd").exists()
    env_pre.assert_preserved(snap_pre)
    print("ok    AC1: pre-existing files + legacy migration install twice -> uninstall restores exact original bytes and removes formerly absent file")


def test_ac2_fail_closed_verification(base: Path) -> None:
    live_rels = [
        "home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd",
        "home/root/xovi/exthome/qt-resource-rebuilder/linkToDocumentFromSelection.qmd",
        "home/root/xovi/exthome/qt-resource-rebuilder/betterToc.qmd",
        "home/root/xovi/exthome/qt-resource-rebuilder/linkBackGesture.qmd",
        "home/root/xovi/extensions.d/remarkable-xovi-native.so",
    ]

    env_man = FakeTabletEnv(base, "ac2-manual-backup-ignored")
    install_twice_preexisting(env_man)
    manual_dir = env_man.tablet_path("home/root/.local/share/remarkable-doc-links/backups/manual-99999999")
    env_man.write_tablet_file("home/root/.local/share/remarkable-doc-links/backups/manual-99999999/files/docLinks.qmd", b"; decoy manual backup\n")
    env_man.write_tablet_file(
        "home/root/.local/share/remarkable-doc-links/backups/manual-99999999/manifest.json",
        json.dumps({
            "schema_version": 1,
            "package": "remarkable-doc-links",
            "baseline": True,
            "files": [{
                "remote_path": "/home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd",
                "backup_name": "files/docLinks.qmd",
                "existed": True,
                "sha256": sha256_bytes(b"; decoy manual backup\n"),
            }],
        }),
    )
    os.utime(manual_dir, (4102444800, 4102444800))
    res_man = env_man.run_uninstall("--transport", "ssh")
    assert res_man.returncode == 0, res_man.stderr
    assert env_man.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd").read_bytes() == ORIG_DOC_LINKS_V0
    assert (manual_dir / "files/docLinks.qmd").read_bytes() == b"; decoy manual backup\n"
    print("ok    AC2: newer unrelated manual backup folder ignored and preserved untouched")

    env_miss = FakeTabletEnv(base, "ac2-missing-backup-file")
    install_twice_preexisting(env_miss)
    env_miss.tablet_path("home/root/.local/share/remarkable-doc-links/state/baseline/files/docLinks.qmd").unlink()
    before = snapshot_live(env_miss, live_rels)
    res_miss = env_miss.run_uninstall("--transport", "ssh")
    assert res_miss.returncode != 0 and "Backup file missing" in res_miss.stderr, res_miss.stderr
    assert_live_equal(env_miss, before)
    print("ok    AC2: missing baseline backup file fails before changing any live file")

    env_cor = FakeTabletEnv(base, "ac2-corrupt-backup-file")
    install_twice_preexisting(env_cor)
    bf = env_cor.tablet_path("home/root/.local/share/remarkable-doc-links/state/baseline/files/docLinks.qmd")
    raw = bytearray(bf.read_bytes())
    raw[0] ^= 0xFF
    bf.write_bytes(bytes(raw))
    before = snapshot_live(env_cor, live_rels)
    res_cor = env_cor.run_uninstall("--transport", "ssh")
    assert res_cor.returncode != 0 and "checksum mismatch" in res_cor.stderr, res_cor.stderr
    assert_live_equal(env_cor, before)
    print("ok    AC2: 1-byte flipped baseline backup file fails before changing any live file")

    manifest_cases = [
        ("bad_json", lambda m: "{not-json", "invalid JSON"),
        ("empty_files", lambda m: json.dumps({**m, "files": []}), "non-empty files list"),
        ("incomplete_owned", lambda m: json.dumps({**m, "files": [e for e in m["files"] if "docLinks.qmd" not in e["remote_path"]]}), "incomplete"),
        ("wrong_package", lambda m: json.dumps({**m, "package": "other-pkg"}), "unexpected package"),
        ("missing_baseline_flag", lambda m: json.dumps({k: v for k, v in m.items() if k != "baseline"}), "baseline=true"),
        ("duplicate_remote_path", lambda m: json.dumps({**m, "files": m["files"] + [m["files"][0]]}), "duplicate remote_path"),
        ("backup_name_traversal", lambda m: json.dumps({**m, "files": [{**m["files"][0], "backup_name": "../etc/passwd"}, *m["files"][1:]]}), "Invalid backup_name"),
        ("out_of_scope_path", lambda m: json.dumps({**m, "files": [*m["files"], {"remote_path": "/etc/passwd", "backup_name": "files/passwd", "existed": False, "sha256": None}]}), "out-of-scope"),
        ("unsafe_qmd_path", lambda m: json.dumps({**m, "files": [*m["files"], {"remote_path": "/home/root/xovi/exthome/qt-resource-rebuilder/openDocumentListener.qmd", "backup_name": "files/openDocumentListener.qmd", "existed": False, "sha256": None}]}), "unsafe QMD"),
        ("absent_with_sha", lambda m: json.dumps({**m, "files": [{**e, "sha256": DOC_LINKS_SHA} if not e["existed"] else e for e in m["files"]]}), "sha256=null"),
    ]
    for label, transform, want in manifest_cases:
        env_m = FakeTabletEnv(base, f"ac2-manifest-{label}")
        install_twice_preexisting(env_m)
        mpath = env_m.tablet_path("home/root/.local/share/remarkable-doc-links/state/baseline/manifest.json")
        orig_m = json.loads(mpath.read_text(encoding="utf-8"))
        mpath.write_text(transform(orig_m), encoding="utf-8")
        before = snapshot_live(env_m, live_rels)
        r = env_m.run_uninstall("--transport", "ssh")
        assert r.returncode != 0 and want in r.stderr, f"{label}: want {want!r}, got rc={r.returncode}\n{r.stderr}"
        assert_live_equal(env_m, before)
        assert not env_m.tablet_path("home/root/.local/share/remarkable-doc-links/state/writer.lock").exists()
    print("ok    AC2: all malformed/out-of-scope/traversal/unsafe baseline manifests fail before lock or live changes")

    env_sym = FakeTabletEnv(base, "ac2-broken-baseline-symlink")
    install_twice_clean(env_sym)
    bdir = env_sym.tablet_path("home/root/.local/share/remarkable-doc-links/state/baseline")
    subprocess.run(["rm", "-rf", str(bdir)], check=True)
    os.symlink("/nonexistent/baseline", bdir)
    before = snapshot_live(env_sym, live_rels[:3])
    r_sym = env_sym.run_uninstall("--transport", "ssh")
    assert r_sym.returncode != 0 and "not a directory" in r_sym.stderr, r_sym.stderr
    assert_live_equal(env_sym, before)
    print("ok    AC2: broken symlink at state/baseline fails before changing any live file")

    edit_cases = [
        ("edit_docLinks", "home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd", b"; user edited docLinks\n"),
        ("edit_migrated_betterToc", "home/root/xovi/exthome/qt-resource-rebuilder/betterToc.qmd", b"; user edited betterToc\n"),
        ("recreate_linkBackGesture", "home/root/xovi/exthome/qt-resource-rebuilder/linkBackGesture.qmd", b"; user recreated linkBackGesture\n"),
    ]
    for label, rel, edited_bytes in edit_cases:
        env_e = FakeTabletEnv(base, f"ac2-live-{label}")
        install_twice_preexisting(env_e)
        env_e.write_tablet_file(rel, edited_bytes)
        before = snapshot_live(env_e, live_rels)
        r_e = env_e.run_uninstall("--transport", "ssh")
        assert r_e.returncode != 0 and "modified after install" in r_e.stderr, f"{label}: {r_e.stderr}"
        assert_live_equal(env_e, before)
    print("ok    AC2: post-install live edits to owned, migrated, or removed legacy paths refuse before changing any live file")

    installed_cases = [
        ("bad_json", lambda p: p.write_text("{bad", encoding="utf-8"), "unreadable"),
        ("bad_schema", lambda p: p.write_text('{"schema_version":2,"files":{"/a":null}}', encoding="utf-8"), "schema_version"),
        ("bad_sha", lambda p: p.write_text('{"schema_version":1,"files":{"/a":"not-a-sha"}}', encoding="utf-8"), "invalid sha256"),
        ("baseline_mismatch", lambda p: p.write_text(json.dumps({**json.loads(p.read_text()), "baseline_run_id": "wrong-run-id"}), encoding="utf-8"), "baseline_run_id"),
        ("broken_symlink", lambda p: (p.unlink(), os.symlink("/nonexistent/installed.json", p)), "regular file"),
    ]
    for label, mutate_inst, want in installed_cases:
        env_i = FakeTabletEnv(base, f"ac2-installed-{label}")
        install_twice_clean(env_i)
        inst_path = env_i.tablet_path("home/root/.local/share/remarkable-doc-links/state/installed.json")
        mutate_inst(inst_path)
        before = snapshot_live(env_i, live_rels[:3])
        r_i = env_i.run_uninstall("--transport", "ssh")
        assert r_i.returncode != 0 and want in r_i.stderr, f"{label}: want {want!r}, got:\n{r_i.stderr}"
        assert_live_equal(env_i, before)
    print("ok    AC2: corrupt or mismatched state/installed.json fails closed before changing any live file")

    env_bd = FakeTabletEnv(base, "ac2-explicit-backup-dir")
    install_twice_preexisting(env_bd)
    env_bd.write_tablet_file("home/root/.local/share/remarkable-doc-links/backups/bad-manual/manifest.json", "{corrupt")
    before = snapshot_live(env_bd, live_rels)
    r_bad = env_bd.run_uninstall("--transport", "ssh", "--backup-dir", "/home/root/.local/share/remarkable-doc-links/backups/bad-manual")
    assert r_bad.returncode != 0 and "invalid JSON" in r_bad.stderr, r_bad.stderr
    assert_live_equal(env_bd, before)

    backups_root = env_bd.tablet_path("home/root/.local/share/remarkable-doc-links/backups")
    first_run = sorted(
        p.name for p in backups_root.iterdir()
        if p.is_dir() and p.name not in ("defuse-20260903", "bad-manual")
    )[0]
    r_good = env_bd.run_uninstall("--transport", "ssh", "--backup-dir", f"/home/root/.local/share/remarkable-doc-links/backups/{first_run}")
    assert r_good.returncode == 0, r_good.stderr
    assert env_bd.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd").read_bytes() == ORIG_DOC_LINKS_V0
    assert env_bd.tablet_path("home/root/.local/share/remarkable-doc-links/state/baseline/manifest.json").is_file()
    print("ok    AC2: --backup-dir rejects corrupt folder and restores valid folder without deleting state/baseline")


def test_ac3_interrupt_recovery_and_guards(base: Path) -> None:
    env_mid = FakeTabletEnv(base, "ac3-restoring-between-files")
    install_twice_preexisting(env_mid)
    env_mid.state["faults"] = [{
        "match_all": ["rm -f", "linkToDocumentFromSelection.qmd"],
        "action": "exit_before",
        "code": 1,
        "once": True,
    }]
    env_mid.save_state()
    r1 = env_mid.run_uninstall("--transport", "ssh")
    assert r1.returncode != 0
    assert env_mid.start_count() == 0
    assert env_mid.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd").read_bytes() == ORIG_DOC_LINKS_V0
    assert env_mid.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/linkToDocumentFromSelection.qmd").is_file()

    r_plain = env_mid.run_uninstall("--transport", "ssh")
    assert r_plain.returncode != 0 and "uninstall.py --resume" in r_plain.stderr, r_plain.stderr

    env_mid.clear_logs()
    r_res = env_mid.run_uninstall("--transport", "ssh", "--resume")
    assert r_res.returncode == 0, r_res.stderr
    res_cmds = [c["cmd"] for c in env_mid.commands()]
    assert not any("mv " in c and "docLinks.qmd" in c for c in res_cmds), "resume replayed mv for already-restored docLinks.qmd!"
    assert not env_mid.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/linkToDocumentFromSelection.qmd").exists()
    assert env_mid.start_count() == 1
    print("ok    AC3: RESTORING interrupt between files -> plain uninstall refuses, --resume skips already-restored files")

    env_mv255 = FakeTabletEnv(base, "ac3-restoring-mv-255")
    install_twice_preexisting(env_mv255)
    env_mv255.state["faults"] = [{
        "match_all": ["mv ", "docLinks.qmd"],
        "action": "exit_after",
        "code": 255,
        "once": True,
    }]
    env_mv255.save_state()
    r_mv = env_mv255.run_uninstall("--transport", "ssh")
    assert r_mv.returncode != 0 and "ambiguous" in r_mv.stderr.lower(), r_mv.stderr
    assert env_mv255.tablet_path("home/root/.local/share/remarkable-doc-links/state/writer.lock").is_dir()
    env_mv255.clear_logs()
    r_mv_res = env_mv255.run_uninstall("--transport", "ssh", "--resume")
    assert r_mv_res.returncode == 0, r_mv_res.stderr
    res_cmds = [c["cmd"] for c in env_mv255.commands()]
    assert not any("mv " in c and "docLinks.qmd" in c for c in res_cmds)
    assert env_mv255.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd").read_bytes() == ORIG_DOC_LINKS_V0

    env_rm255 = FakeTabletEnv(base, "ac3-restoring-rm-255")
    install_twice_clean(env_rm255)
    env_rm255.state["faults"] = [{
        "match_all": ["rm -f", "docLinks.qmd"],
        "action": "exit_after",
        "code": 255,
        "once": True,
    }]
    env_rm255.save_state()
    r_rm = env_rm255.run_uninstall("--transport", "ssh")
    assert r_rm.returncode != 0 and "ambiguous" in r_rm.stderr.lower(), r_rm.stderr
    env_rm255.clear_logs()
    r_rm_res = env_rm255.run_uninstall("--transport", "ssh", "--resume")
    assert r_rm_res.returncode == 0, r_rm_res.stderr
    res_cmds = [c["cmd"] for c in env_rm255.commands()]
    assert not any("rm -f" in c and "docLinks.qmd'" in c and ".doclinks-uninstall." not in c for c in res_cmds)

    env_trunc = FakeTabletEnv(base, "ac3-restoring-truncated-sentinel")
    install_twice_clean(env_trunc)
    env_trunc.state["faults"] = [{
        "match_all": ["rm -f", "docLinks.qmd"],
        "action": "truncate_after",
        "once": True,
    }]
    env_trunc.save_state()
    r_tr = env_trunc.run_uninstall("--transport", "ssh")
    assert r_tr.returncode != 0 and "without completion sentinel" in r_tr.stderr, r_tr.stderr
    r_tr_res = env_trunc.run_uninstall("--transport", "ssh", "--resume")
    assert r_tr_res.returncode == 0, r_tr_res.stderr
    print("ok    AC3: ambiguous exit 255 after mv/rm and truncated sentinel recover cleanly on --resume without duplicate mutations")

    env_re_edit = FakeTabletEnv(base, "ac3-resume-live-edit")
    install_twice_preexisting(env_re_edit)
    env_re_edit.state["faults"] = [{
        "match_all": ["rm -f", "linkToDocumentFromSelection.qmd"],
        "action": "exit_before",
        "code": 1,
        "once": True,
    }]
    env_re_edit.save_state()
    assert env_re_edit.run_uninstall("--transport", "ssh").returncode != 0
    env_re_edit.write_tablet_file("home/root/xovi/exthome/qt-resource-rebuilder/linkToDocumentFromSelection.qmd", b"; edited mid-restore\n")
    r_ed = env_re_edit.run_uninstall("--transport", "ssh", "--resume")
    assert r_ed.returncode != 0 and "modified after install" in r_ed.stderr, r_ed.stderr
    assert env_re_edit.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/linkToDocumentFromSelection.qmd").read_bytes() == b"; edited mid-restore\n"
    assert not env_re_edit.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/linkBackGesture.qmd").exists()

    env_re_cor = FakeTabletEnv(base, "ac3-resume-corrupt-backup")
    install_twice_preexisting(env_re_cor)
    env_re_cor.state["faults"] = [{
        "match_all": ["rm -f", "linkToDocumentFromSelection.qmd"],
        "action": "exit_before",
        "code": 1,
        "once": True,
    }]
    env_re_cor.save_state()
    assert env_re_cor.run_uninstall("--transport", "ssh").returncode != 0
    env_re_cor.write_tablet_file("home/root/.local/share/remarkable-doc-links/state/baseline/files/linkBackGesture.qmd", b"; corrupted\n")
    r_rc = env_re_cor.run_uninstall("--transport", "ssh", "--resume")
    assert r_rc.returncode != 0 and "checksum mismatch" in r_rc.stderr, r_rc.stderr
    assert env_re_cor.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/linkToDocumentFromSelection.qmd").is_file()
    print("ok    AC3: RESTORING interrupt followed by live edit or backup corruption refuses before modifying remaining files")

    env_na = FakeTabletEnv(base, "ac3-no-activate-unsafe-qmd")
    install_twice_clean(env_na)
    r_na = env_na.run_uninstall("--transport", "ssh", "--no-activate")
    assert r_na.returncode == 0, r_na.stderr
    assert env_na.start_count() == 0
    for unsafe_name in ("openDocumentListener.qmd", "floating.qmd"):
        upath = env_na.write_tablet_file(f"home/root/xovi/exthome/qt-resource-rebuilder/{unsafe_name}", b"; bad\n")
        r_blk = env_na.run_uninstall("--transport", "ssh", "--resume")
        assert r_blk.returncode != 0 and unsafe_name in r_blk.stderr, r_blk.stderr
        assert env_na.start_count() == 0
        upath.unlink()
    r_fin = env_na.run_uninstall("--transport", "ssh", "--resume")
    assert r_fin.returncode == 0, r_fin.stderr
    assert env_na.start_count() == 1
    assert not env_na.tablet_path("home/root/.local/share/remarkable-doc-links/state/baseline").exists()
    print("ok    AC3: --no-activate skips start; landmine/floating block --resume until removed")

    env_act_ok = FakeTabletEnv(base, "ac3-activating-255-after-start")
    install_twice_clean(env_act_ok)
    env_act_ok.state["faults"] = [{
        "match_all": ["/home/root/xovi/start", "__DOCLINKS_OK__"],
        "action": "exit_after",
        "code": 255,
        "once": True,
    }]
    env_act_ok.save_state()
    r_a1 = env_act_ok.run_uninstall("--transport", "ssh")
    assert r_a1.returncode != 0 and "ambiguous" in r_a1.stderr.lower(), r_a1.stderr
    assert env_act_ok.start_count() == 1
    env_act_ok.clear_logs()
    r_a2 = env_act_ok.run_uninstall("--transport", "ssh", "--resume")
    assert r_a2.returncode == 0, r_a2.stderr
    assert env_act_ok.start_count() == 0, f"resume replayed xovi/start! count={env_act_ok.start_count()}"
    assert not env_act_ok.tablet_path("home/root/.local/share/remarkable-doc-links/state/baseline").exists()
    print("ok    AC3: ambiguous ACTIVATING after successful start -> --resume finishes with ZERO extra restarts")

    env_act_no = FakeTabletEnv(base, "ac3-activating-255-before-start")
    install_twice_clean(env_act_no)
    env_act_no.state["faults"] = [{
        "match_all": ["/home/root/xovi/start", "__DOCLINKS_OK__"],
        "action": "exit_before",
        "code": 255,
        "once": True,
    }]
    env_act_no.save_state()
    r_b1 = env_act_no.run_uninstall("--transport", "ssh")
    assert r_b1.returncode != 0 and "ambiguous" in r_b1.stderr.lower(), r_b1.stderr
    assert env_act_no.start_count() == 0

    r_b_no = env_act_no.run_uninstall("--transport", "ssh", "--resume")
    assert r_b_no.returncode != 0 and "--retry-activate" in r_b_no.stderr, r_b_no.stderr
    assert env_act_no.start_count() == 0

    env_act_no.reload_state()
    env_act_no.state["start_in_flight"] = True
    env_act_no.save_state()
    r_b_inf = env_act_no.run_uninstall("--transport", "ssh", "--resume", "--retry-activate")
    assert r_b_inf.returncode != 0 and "still be running" in r_b_inf.stderr, r_b_inf.stderr
    assert env_act_no.start_count() == 0

    env_act_no.reload_state()
    env_act_no.state["start_in_flight"] = False
    env_act_no.save_state()
    r_b_go = env_act_no.run_uninstall("--transport", "ssh", "--resume", "--retry-activate")
    assert r_b_go.returncode == 0, r_b_go.stderr
    assert env_act_no.start_count() == 1
    print("ok    AC3: ambiguous ACTIVATING before start refuses blind restart, blocks in-flight start, succeeds with --retry-activate")

    for behavior, want in (
        ("keep_old_pid", "PID did not change"),
        ("start_stock", "not injected"),
        ("post_doctor_fail", "/run/xovi-mb"),
    ):
        env_af = FakeTabletEnv(base, f"ac3-actfail-{behavior}")
        install_twice_clean(env_af)
        env_af.state["start_behavior"] = behavior
        env_af.save_state()
        r_af = env_af.run_uninstall("--transport", "ssh")
        assert r_af.returncode != 0 and want in r_af.stderr, f"{behavior}: want {want!r}, got:\n{r_af.stderr}"
        assert env_af.tablet_path("home/root/.local/share/remarkable-doc-links/state/baseline").is_dir()
    print("ok    AC3: unchanged PID, stock UI, and /run/xovi-mb failure fail activation cleanly and retain baseline")

    env_x1 = FakeTabletEnv(base, "ac3-cross-op-install-blocks-uninstall")
    assert env_x1.run_install("--transport", "ssh", "--no-activate").returncode == 0
    r_xu1 = env_x1.run_uninstall("--transport", "ssh")
    assert r_xu1.returncode != 0 and "install.py --resume" in r_xu1.stderr, r_xu1.stderr
    r_xu2 = env_x1.run_uninstall("--transport", "ssh", "--resume")
    assert r_xu2.returncode != 0 and "install.py --resume" in r_xu2.stderr, r_xu2.stderr

    env_x2 = FakeTabletEnv(base, "ac3-cross-op-uninstall-blocks-install")
    install_twice_clean(env_x2)
    assert env_x2.run_uninstall("--transport", "ssh", "--no-activate").returncode == 0
    for inst_args in ((), ("--resume",), ("--rollback",)):
        r_xi = env_x2.run_install("--transport", "ssh", *inst_args)
        assert r_xi.returncode != 0 and "uninstall.py --resume" in r_xi.stderr, f"install {inst_args}: {r_xi.stderr}"
    print("ok    AC3: cross-operation guards block install/uninstall interference in both directions")

    env_ol = FakeTabletEnv(base, "ac3-orphaned-uninstall-lock")
    install_twice_clean(env_ol)
    env_ol.state["faults"] = [{"match": "transaction.json.tmp.", "action": "exit_before", "code": 255, "once": True}]
    env_ol.save_state()
    assert env_ol.run_uninstall("--transport", "ssh").returncode != 0
    assert env_ol.tablet_path("home/root/.local/share/remarkable-doc-links/state/writer.lock").is_dir()
    assert not env_ol.tablet_path("home/root/.local/share/remarkable-doc-links/state/transaction.json").exists()
    r_ib = env_ol.run_install("--transport", "ssh", "--rollback")
    assert r_ib.returncode != 0 and "uninstall.py --resume" in r_ib.stderr, r_ib.stderr
    r_uc = env_ol.run_uninstall("--transport", "ssh", "--resume")
    assert r_uc.returncode == 0, r_uc.stderr
    assert not env_ol.tablet_path("home/root/.local/share/remarkable-doc-links/state/writer.lock").exists()
    r_uf = env_ol.run_uninstall("--transport", "ssh")
    assert r_uf.returncode == 0, r_uf.stderr

    env_oil = FakeTabletEnv(base, "ac3-orphaned-install-lock-refused-by-uninstall")
    env_oil.state["faults"] = [{"match": "transaction.json.tmp.", "action": "exit_before", "code": 255, "once": True}]
    env_oil.save_state()
    assert env_oil.run_install("--transport", "ssh").returncode != 0
    r_uoil = env_oil.run_uninstall("--transport", "ssh", "--resume")
    assert r_uoil.returncode != 0 and "install.py --resume" in r_uoil.stderr, r_uoil.stderr
    assert env_oil.tablet_path("home/root/.local/share/remarkable-doc-links/state/writer.lock").is_dir()
    print("ok    AC3: orphaned uninstall lock recovers via --resume and refuses cross-operation takeover")

    env_tr = FakeTabletEnv(base, "ac3-transport-auto")
    install_twice_clean(env_tr)
    env_tr.state["transports"]["tailscale-ssh"] = "down"
    env_tr.save_state()
    r_fb = env_tr.run_uninstall("--transport", "auto")
    assert r_fb.returncode == 0, r_fb.stderr
    mut_transports = {c["transport"] for c in env_tr.commands() if c["action"] == "exec"}
    assert mut_transports == {"ssh"}, f"unexpected transports: {mut_transports}"

    env_tr2 = FakeTabletEnv(base, "ac3-transport-no-midrun-switch")
    install_twice_clean(env_tr2)
    env_tr2.state["faults"] = [{
        "transport": "tailscale-ssh",
        "match_all": ["rm -f", "docLinks.qmd"],
        "action": "exit_before",
        "code": 255,
        "once": True,
    }]
    env_tr2.save_state()
    r_ns = env_tr2.run_uninstall("--transport", "auto")
    assert r_ns.returncode != 0
    used = {c["transport"] for c in env_tr2.commands()}
    assert used == {"tailscale-ssh"}, f"switched transport mid-run! used={used}"
    print("ok    AC3: --transport auto locks once before mutation and never switches mid-run")

    preflight_cases = [
        ("unsupported_firmware", lambda e: (e.state.__setitem__("firmware", "3.27.0.1"), e.save_state()), "firmware"),
        ("unsupported_arch", lambda e: (e.state.__setitem__("arch", "armv7l"), e.save_state()), "architecture"),
        ("landmine_present", lambda e: e.write_tablet_file("home/root/xovi/exthome/qt-resource-rebuilder/openDocumentListener.qmd", b"; boom\n"), "openDocumentListener.qmd"),
        ("floating_present", lambda e: e.write_tablet_file("home/root/xovi/exthome/qt-resource-rebuilder/floating.qmd", b"; bad\n"), "floating.qmd"),
        ("rootfs_full", lambda e: (e.state.__setitem__("root_df", "/dev/root 524288 500000 24288 95% /"), e.save_state()), "rootfs"),
        ("home_full_pct", lambda e: (e.state.__setitem__("home_df", "/dev/mapper/home 2097152 2000000 97152 95% /home/root"), e.save_state()), "/home/root"),
        ("home_low_kb", lambda e: (e.state.__setitem__("home_df", "/dev/mapper/home 2097152 2096000 1024 50% /home/root"), e.save_state()), "Insufficient free space"),
    ]
    for label, mutate, want in preflight_cases:
        env_p = FakeTabletEnv(base, f"ac3-preflight-{label}")
        install_twice_clean(env_p)
        mutate(env_p)
        before = snapshot_live(env_p, [
            "home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd",
            "home/root/xovi/exthome/qt-resource-rebuilder/linkToDocumentFromSelection.qmd",
        ])
        r_p = env_p.run_uninstall("--transport", "ssh")
        assert r_p.returncode != 0 and want in r_p.stderr, f"{label}: want {want!r}, got:\n{r_p.stderr}"
        assert_live_equal(env_p, before)
    print("ok    AC3: preflight denials block uninstall before lock or live changes")

    dist_bundle = base / "dist-standalone"
    subprocess.run(
        [sys.executable, str(PLUGIN_DIR / "package_release.py"), "--no-archives", "--dist-dir", str(dist_bundle)],
        check=True,
        capture_output=True,
        text=True,
    )
    standalone_dir = next(dist_bundle.iterdir())

    env_sb = FakeTabletEnv(base, "ac3-standalone-ok")
    assert env_sb.run_install("--transport", "ssh", script=standalone_dir / "install.py").returncode == 0
    assert env_sb.run_install("--transport", "ssh", script=standalone_dir / "install.py").returncode == 0
    r_su = env_sb.run_uninstall("--transport", "ssh", script=standalone_dir / "uninstall.py")
    assert r_su.returncode == 0 and "Doctor: built-in passed" in r_su.stdout, f"{r_su.stdout}\n{r_su.stderr}"
    assert not env_sb.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd").exists()
    assert not env_sb.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/linkToDocumentFromSelection.qmd").exists()

    env_sb_bad = FakeTabletEnv(base, "ac3-standalone-post-doctor-fail")
    assert env_sb_bad.run_install("--transport", "ssh", script=standalone_dir / "install.py").returncode == 0
    env_sb_bad.reload_state()
    env_sb_bad.state["start_behavior"] = "post_doctor_fail"
    env_sb_bad.save_state()
    r_su_bad = env_sb_bad.run_uninstall("--transport", "ssh", script=standalone_dir / "uninstall.py")
    assert r_su_bad.returncode != 0 and "/run/xovi-mb" in r_su_bad.stderr, r_su_bad.stderr
    assert env_sb_bad.tablet_path("home/root/.local/share/remarkable-doc-links/state/baseline").is_dir()
    print("ok    AC3: standalone release bundle runs install twice -> uninstall with built-in pre/post doctor")

    env_unreadable = FakeTabletEnv(base, "ac3-builtin-doctor-unreadable-xovi")
    assert env_unreadable.run_install("--transport", "ssh").returncode == 0
    env_unreadable.reload_state()
    env_unreadable.state["xovi_state"] = "unreadable"
    env_unreadable._sync_proc_maps(env_unreadable.state["xochitl_pid"], "unreadable")
    env_unreadable.save_state()
    r_unreadable = env_unreadable.run_uninstall("--transport", "ssh")
    assert r_unreadable.returncode != 0, "unreadable XOVI state must fail pre-uninstall built-in doctor"
    assert "built-in doctor check failed" in r_unreadable.stderr and "XOVI state unreadable" in r_unreadable.stderr, (
        r_unreadable.stderr
    )
    assert env_unreadable.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd").is_file()
    print("ok    AC3: pre-uninstall built-in doctor blocks unreadable XOVI state before live changes")

    doctor_count = base / "uninstall-doctor-count"
    failing_doctor = base / "uninstall-failing-doctor.sh"
    failing_doctor.write_text(
        "#!/usr/bin/env bash\n"
        f"count_file={str(doctor_count)!r}\n"
        "n=0\n"
        "if [[ -f \"$count_file\" ]]; then n=$(cat \"$count_file\"); fi\n"
        "n=$((n + 1))\n"
        "printf '%s' \"$n\" > \"$count_file\"\n"
        "if [[ $n -le 1 ]]; then exit 0; fi\n"
        "echo 'FAIL  simulated post-uninstall doctor failure'\n"
        "exit 1\n",
        encoding="utf-8",
    )
    failing_doctor.chmod(0o755)
    env_dc = FakeTabletEnv(base, "ac3-explicit-post-doctor-fail")
    assert env_dc.run_install("--transport", "ssh").returncode == 0
    assert env_dc.run_uninstall("--transport", "ssh", "--no-activate").returncode == 0
    env_dc.clear_logs()
    r_dc = env_dc.run_uninstall("--transport", "ssh", "--resume", doctor_cmd=failing_doctor)
    assert r_dc.returncode != 0 and "Post-uninstall doctor check failed" in r_dc.stderr, r_dc.stderr
    assert env_dc.start_count() == 1
    assert env_dc.tablet_path("home/root/.local/share/remarkable-doc-links/state/baseline").is_dir()
    print("ok    AC3: explicit failing --doctor-cmd fails post-uninstall activation and keeps baseline")


def test_interrogate_regressions(base: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor

    env_me = FakeTabletEnv(base, "reg-missing-entry")
    install_twice_preexisting(env_me)
    base_manifest = env_me.tablet_path("home/root/.local/share/remarkable-doc-links/state/baseline/manifest.json")
    m_me = json.loads(base_manifest.read_text(encoding="utf-8"))
    m_me["files"] = [e for e in m_me["files"] if not e["remote_path"].endswith("linkBackGesture.qmd")]
    base_manifest.write_text(json.dumps(m_me), encoding="utf-8")
    r_me = env_me.run_uninstall("--transport", "ssh")
    assert r_me.returncode != 0, f"incomplete baseline manifest should fail:\n{r_me.stdout}\n{r_me.stderr}"
    assert env_me.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/linkToDocumentFromSelection.qmd").is_file()
    assert base_manifest.is_file() and env_me.start_count() == 0

    env_me2 = FakeTabletEnv(base, "reg-missing-entry-and-file")
    install_twice_preexisting(env_me2)
    base_manifest2 = env_me2.tablet_path("home/root/.local/share/remarkable-doc-links/state/baseline/manifest.json")
    m_me2 = json.loads(base_manifest2.read_text(encoding="utf-8"))
    m_me2["files"] = [e for e in m_me2["files"] if not e["remote_path"].endswith("linkBackGesture.qmd")]
    base_manifest2.write_text(json.dumps(m_me2), encoding="utf-8")
    env_me2.tablet_path("home/root/.local/share/remarkable-doc-links/state/baseline/files/linkBackGesture.qmd").unlink()
    r_me2 = env_me2.run_uninstall("--transport", "ssh")
    assert r_me2.returncode != 0 and "Baseline manifest checksum mismatch" in r_me2.stderr, r_me2.stderr
    assert env_me2.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/linkToDocumentFromSelection.qmd").is_file()
    assert env_me2.start_count() == 0

    env_ei = FakeTabletEnv(base, "reg-explicit-incomplete")
    install_twice_clean(env_ei)
    orig_run = json.loads(
        env_ei.tablet_path("home/root/.local/share/remarkable-doc-links/state/baseline/manifest.json").read_text(encoding="utf-8")
    )["run_id"]
    b_manifest = env_ei.tablet_path(f"home/root/.local/share/remarkable-doc-links/backups/{orig_run}/manifest.json")
    m_ei = json.loads(b_manifest.read_text(encoding="utf-8"))
    m_ei["files"] = [e for e in m_ei["files"] if not e["remote_path"].endswith("docLinks.qmd")]
    b_manifest.write_text(json.dumps(m_ei), encoding="utf-8")
    r_ei = env_ei.run_uninstall("--transport", "ssh", "--backup-dir", f"/home/root/.local/share/remarkable-doc-links/backups/{orig_run}")
    assert r_ei.returncode != 0 and "incomplete" in r_ei.stderr, r_ei.stderr
    assert env_ei.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd").is_file()
    assert env_ei.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/linkToDocumentFromSelection.qmd").is_file()
    assert env_ei.start_count() == 0
    print("ok    regression: incomplete baseline or --backup-dir manifests fail closed with zero changes")

    env_lr = FakeTabletEnv(base, "reg-lock-race-install")
    install_twice_clean(env_lr)
    disp_lr = env_lr.host_bin / "dispatch.py"
    arm_lr, paused_lr, release_lr = env_lr.root / "arm", env_lr.root / "paused", env_lr.root / "release"
    trigger_lr = (
        f"\nif 'if ! mkdir' in cmd and '/writer.lock' in cmd and Path({str(arm_lr)!r}).exists():\n"
        f"    Path({str(arm_lr)!r}).rename({str(paused_lr)!r})\n"
        f"    for _ in range(400):\n"
        f"        if Path({str(release_lr)!r}).exists(): break\n"
        f"        time.sleep(0.05)\n"
    )
    disp_lr.write_text(disp_lr.read_text(encoding="utf-8").replace("rewritten = (", trigger_lr + "\nrewritten = ("), encoding="utf-8")
    arm_lr.touch()
    with ThreadPoolExecutor() as pool:
        fut = pool.submit(env_lr.run_uninstall, "--transport", "ssh")
        for _ in range(400):
            if paused_lr.exists():
                break
            subprocess.run(["sleep", "0.05"], check=True)
        assert paused_lr.exists()
        r_inst_na = env_lr.run_install("--transport", "ssh", "--no-activate")
        assert r_inst_na.returncode == 0, r_inst_na.stderr
        release_lr.touch()
        r_uninst_lr = fut.result()
    assert (
        r_uninst_lr.returncode != 0
        and "Traceback" not in r_uninst_lr.stderr
        and "unfinished install transaction" in r_uninst_lr.stderr.lower()
    ), f"racing uninstall should refuse cleanly:\n{r_uninst_lr.stdout}\n{r_uninst_lr.stderr}"
    tx_after = json.loads(env_lr.tablet_path("home/root/.local/share/remarkable-doc-links/state/transaction.json").read_text(encoding="utf-8"))
    assert tx_after["operation"] == "install" and tx_after["stage"] == "APPLIED"
    assert env_lr.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/linkToDocumentFromSelection.qmd").is_file()

    env_lu = FakeTabletEnv(base, "reg-lock-race-uninstall")
    install_twice_clean(env_lu)
    disp_lu = env_lu.host_bin / "dispatch.py"
    arm_lu, paused_lu, release_lu = env_lu.root / "arm", env_lu.root / "paused", env_lu.root / "release"
    trigger_lu = (
        f"\nif 'if ! mkdir' in cmd and '/writer.lock' in cmd and Path({str(arm_lu)!r}).exists():\n"
        f"    Path({str(arm_lu)!r}).rename({str(paused_lu)!r})\n"
        f"    for _ in range(400):\n"
        f"        if Path({str(release_lu)!r}).exists(): break\n"
        f"        time.sleep(0.05)\n"
    )
    disp_lu.write_text(disp_lu.read_text(encoding="utf-8").replace("rewritten = (", trigger_lu + "\nrewritten = ("), encoding="utf-8")
    arm_lu.touch()
    with ThreadPoolExecutor() as pool:
        fut2 = pool.submit(env_lu.run_uninstall, "--transport", "ssh")
        for _ in range(400):
            if paused_lu.exists():
                break
            subprocess.run(["sleep", "0.05"], check=True)
        assert paused_lu.exists()
        assert env_lu.run_uninstall("--transport", "ssh").returncode == 0
        release_lu.touch()
        r_loser = fut2.result()
    assert (
        r_loser.returncode != 0
        and "Traceback" not in r_loser.stderr
        and "backup directory missing" in r_loser.stderr.lower()
    ), f"losing racing uninstall should refuse cleanly:\n{r_loser.stdout}\n{r_loser.stderr}"
    assert not env_lu.tablet_path("home/root/.local/share/remarkable-doc-links/state/transaction.json").exists()
    assert not env_lu.tablet_path("home/root/.local/share/remarkable-doc-links/state/writer.lock").exists()
    assert env_lu.run_install("--transport", "ssh").returncode == 0
    print("ok    regression: lock-race uninstall neither overwrites pending install nor wedges transaction.json")

    env_le = FakeTabletEnv(base, "reg-late-edit")
    install_twice_clean(env_le)
    disp_le = env_le.host_bin / "dispatch.py"
    trigger_le = (
        "\nif 'transaction.json.tmp.' in cmd and b'\"stage\": \"RESTORING\"' in stdin_data:\n"
        "    (tablet / 'home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd').write_bytes(b'; late manual edit\\n')\n"
    )
    disp_le.write_text(disp_le.read_text(encoding="utf-8").replace("rewritten = (", trigger_le + "\nrewritten = ("), encoding="utf-8")
    r_le = env_le.run_uninstall("--transport", "ssh")
    assert r_le.returncode != 0 and "modified after preflight" in r_le.stderr, r_le.stderr
    assert env_le.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd").read_bytes() == b"; late manual edit\n"
    assert env_le.start_count() == 0
    print("ok    regression: late live edit during RESTORING aborts before deleting or overwriting")

    env_if = FakeTabletEnv(base, "reg-inflight-before-mutate")
    install_twice_clean(env_if)
    env_if.state["start_in_flight"] = True
    env_if.save_state()
    r_if = env_if.run_uninstall("--transport", "ssh")
    assert r_if.returncode != 0 and "still be running" in r_if.stderr, r_if.stderr
    assert env_if.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd").is_file()
    assert env_if.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/linkToDocumentFromSelection.qmd").is_file()
    print("ok    regression: in-flight xovi/start blocks before modifying live QMDs")

    env_rs = FakeTabletEnv(base, "reg-rollback-clears-installed")
    env_rs.state["faults"] = [{"match": "installed.json.tmp.", "action": "exit_after", "code": 255, "once": True}]
    env_rs.save_state()
    assert env_rs.run_install("--transport", "ssh").returncode != 0
    assert env_rs.run_install("--transport", "ssh", "--rollback").returncode == 0
    assert not env_rs.tablet_path("home/root/.local/share/remarkable-doc-links/state/installed.json").exists()
    assert not env_rs.tablet_path("home/root/.local/share/remarkable-doc-links/state/baseline").exists()
    assert env_rs.run_install("--transport", "ssh").returncode == 0
    assert env_rs.run_uninstall("--transport", "ssh").returncode == 0
    print("ok    regression: first-install rollback cleans stale installed.json so next install uninstalls cleanly")

    env_ir = FakeTabletEnv(base, "reg-interrupted-recovery-lock")
    install_twice_clean(env_ir)
    env_ir.state["faults"] = [
        {"match_all": ["rm -f", "docLinks.qmd"], "action": "exit_after", "code": 255, "once": True},
        {"match_all": ["if ! mkdir", "/recovery.lock"], "action": "exit_after", "code": 255, "once": True},
    ]
    env_ir.save_state()
    assert env_ir.run_uninstall("--transport", "ssh").returncode != 0
    assert env_ir.run_uninstall("--transport", "ssh", "--resume").returncode != 0
    r_rec = env_ir.run_uninstall("--transport", "ssh", "--resume", "--break-stale-lock")
    assert r_rec.returncode == 0, f"stale recovery.lock should recover:\n{r_rec.stdout}\n{r_rec.stderr}"
    assert not env_ir.tablet_path("home/root/.local/share/remarkable-doc-links/state/recovery.lock").exists()
    print("ok    regression: interrupted recovery.lock reclaims cleanly on subsequent recovery")

    env_na = FakeTabletEnv(base, "reg-conflicting-no-activate-retry")
    install_twice_clean(env_na)
    env_na.state["faults"] = [{"match_all": ["/home/root/xovi/start", "__DOCLINKS_OK__"], "action": "exit_before", "code": 255, "once": True}]
    env_na.save_state()
    assert env_na.run_uninstall("--transport", "ssh").returncode != 0
    r_conflict = env_na.run_uninstall("--transport", "ssh", "--resume", "--retry-activate", "--no-activate")
    assert r_conflict.returncode != 0 and "--no-activate and --retry-activate cannot be combined" in r_conflict.stderr, r_conflict.stderr
    assert env_na.start_count() == 0
    r_act_na = env_na.run_uninstall("--transport", "ssh", "--resume", "--no-activate")
    assert r_act_na.returncode != 0 and "ACTIVATING" in r_act_na.stderr, r_act_na.stderr
    assert env_na.start_count() == 0
    r_inst_conflict = env_na.run_install("--transport", "ssh", "--resume", "--retry-activate", "--no-activate")
    assert r_inst_conflict.returncode != 0 and "--no-activate and --retry-activate cannot be combined" in r_inst_conflict.stderr, r_inst_conflict.stderr
    print("ok    regression: --no-activate + --retry-activate and --no-activate at ACTIVATING are rejected")

    env_leg = FakeTabletEnv(base, "reg-legacy-baseline-then-reinstall")
    orig_dl = b"; original v0 docLinks\n"
    env_leg.write_tablet_file("home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd", orig_dl)
    env_leg.write_tablet_file("home/root/xovi/exthome/qt-resource-rebuilder/betterToc.qmd", LEGACY_BT_BYTES)
    env_leg.write_tablet_file("home/root/xovi/exthome/qt-resource-rebuilder/linkBackGesture.qmd", LEGACY_LBG_BYTES)
    assert env_leg.run_install("--transport", "ssh", "--upstream-bettertoc", str(UPSTREAM_BT)).returncode == 0
    env_leg.tablet_path("home/root/.local/share/remarkable-doc-links/state/installed.json").unlink()
    assert env_leg.run_install("--transport", "ssh").returncode == 0
    r_leg_u = env_leg.run_uninstall("--transport", "ssh")
    assert r_leg_u.returncode == 0, f"uninstall after reinstall over pre-installed.json migrated baseline failed:\n{r_leg_u.stderr}"
    assert env_leg.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd").read_bytes() == orig_dl
    assert env_leg.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/betterToc.qmd").read_bytes() == LEGACY_BT_BYTES
    assert env_leg.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/linkBackGesture.qmd").read_bytes() == LEGACY_LBG_BYTES
    assert not env_leg.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/linkToDocumentFromSelection.qmd").exists()
    print("ok    regression: reinstall over migrated baseline without installed.json seeds migrated paths cleanly")

    env_bd = FakeTabletEnv(base, "reg-backup-dir-then-baseline")
    env_bd.write_tablet_file("home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd", b"; orig v0\n")
    assert env_bd.run_install("--transport", "ssh").returncode == 0
    env_bd.write_tablet_file("home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd", b"; v1 intermediate\n")
    assert env_bd.run_install("--transport", "ssh").returncode == 0
    bdirs = sorted(
        d.name for d in env_bd.tablet_path("home/root/.local/share/remarkable-doc-links/backups").iterdir()
        if d.is_dir() and d.name != "defuse-20260903"
    )
    run2 = bdirs[-1]
    r_bd1 = env_bd.run_uninstall("--transport", "ssh", "--backup-dir", f"/home/root/.local/share/remarkable-doc-links/backups/{run2}")
    assert r_bd1.returncode == 0, r_bd1.stderr
    assert env_bd.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd").read_bytes() == b"; v1 intermediate\n"
    r_bd2 = env_bd.run_uninstall("--transport", "ssh")
    assert r_bd2.returncode == 0, f"baseline uninstall after --backup-dir failed:\n{r_bd2.stderr}"
    assert env_bd.tablet_path("home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd").read_bytes() == b"; orig v0\n"
    print("ok    regression: --backup-dir restore syncs installed.json so subsequent baseline uninstall succeeds")

    env_ol = FakeTabletEnv(base, "reg-orphan-lock-rm-fail-and-hint")
    install_twice_clean(env_ol)
    env_ol.state["faults"] = [{"match": "transaction.json.tmp.", "action": "exit_before", "code": 255, "once": True}]
    env_ol.save_state()
    r_ol1 = env_ol.run_uninstall("--transport", "ssh")
    assert r_ol1.returncode != 0
    assert "uninstall.py --resume" in r_ol1.stderr and "--rollback" not in r_ol1.stderr, r_ol1.stderr
    env_ol.reload_state()
    env_ol.state["faults"] = [{"match_all": ["rm -rf", "writer.lock"], "action": "exit_before", "code": 255, "once": True}]
    env_ol.save_state()
    r_ol2 = env_ol.run_uninstall("--transport", "ssh", "--resume")
    assert r_ol2.returncode != 0, "failed lock release on orphaned-lock --resume must exit non-zero"
    assert env_ol.tablet_path("home/root/.local/share/remarkable-doc-links/state/writer.lock").is_dir()
    r_ol3 = env_ol.run_uninstall("--transport", "ssh", "--resume")
    assert r_ol3.returncode == 0, r_ol3.stderr
    assert not env_ol.tablet_path("home/root/.local/share/remarkable-doc-links/state/writer.lock").exists()
    print("ok    regression: uninstall AmbiguousRemoteError omits --rollback and orphaned-lock release failure exits non-zero")


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="doc-links-uninstall-test-") as td:
        base = Path(td)
        test_ac1_install_twice_then_uninstall(base)
        test_ac2_fail_closed_verification(base)
        test_ac3_interrupt_recovery_and_guards(base)
        test_interrogate_regressions(base)
        print("ok    all doc-links safe uninstaller offline tests passed")


if __name__ == "__main__":
    main()
PY
