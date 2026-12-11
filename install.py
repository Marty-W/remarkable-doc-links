#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import secrets
import shlex
import sys
import time
from pathlib import Path
from typing import Any, Iterable

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from doc_links_tablet import (  # noqa: E402
    BACKUP_ROOT,
    BASELINE_DIR,
    DEFAULT_HOST,
    DEFAULT_TIMEOUT,
    DEFAULT_USER,
    LOCK_DIR,
    MIN_HOME_AVAIL_KB,
    REMOTE_BETTERTOC,
    REMOTE_EXT_DIR,
    REMOTE_QMD_DIR,
    REMOTE_START_CMD,
    SHA256_RE,
    STAGING_ROOT,
    STATE_DIR,
    TRANSACTION_PATH,
    ActivationError,
    AmbiguousRemoteError,
    InstallStage,
    LocalPayload,
    LockError,
    PreflightError,
    ReleaseInventory,
    RemoteSession,
    TabletError,
    TabletHealth,
    check_unsafe_qmds_absent,
    inspect_tablet_health,
    run_doctor,
    select_transport,
    sha256_local_file,
    verify_backup_dir,
)

InstallError = TabletError

LIVE_MUTATION_STAGES = frozenset(
    {
        InstallStage.APPLYING.value,
        InstallStage.APPLIED.value,
        InstallStage.ACTIVATING.value,
    }
)


def script_dir() -> Path:
    return Path(__file__).resolve().parent


def _load_inventory_exports() -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    inv = ReleaseInventory.load(script_dir())
    files = {name: meta["remote_path"] for name, meta in inv.owned_qmds.items()}
    return files, dict(inv.legacy_files), dict(inv.pinned_bettertoc)


FILES, LEGACY_FILES, PINNED_BETTERTOC = _load_inventory_exports()


def version() -> str:
    version_path = script_dir() / "VERSION"
    return version_path.read_text(encoding="utf-8").strip() if version_path.exists() else "0.0.0"


def release_payload_path(name: str) -> Path:
    return script_dir() / "files" / name


def source_payload_path(name: str) -> Path:
    root = script_dir()
    if name in FILES:
        return root / "files" / name
    raise InstallError(f"Unknown payload: {name}")


def resolve_payload_path(name: str) -> Path:
    for candidate in (release_payload_path(name), source_payload_path(name)):
        if candidate.exists():
            return candidate
    raise InstallError(f"Missing payload file: {name}")


def _resolve_doctor_cmd(explicit: Path | None) -> Path | None:
    if explicit is not None:
        return explicit.resolve()
    candidate = script_dir().parent.parent / "bin" / "doctor"
    return candidate if candidate.is_file() else None


def _parse_recognized_legacy_overrides(
    raw_items: list[str],
    inventory: ReleaseInventory,
) -> dict[str, set[str]]:
    merged: dict[str, set[str]] = {
        name: set(hashes) for name, hashes in inventory.recognized_legacy_sha256.items()
    }
    for item in raw_items:
        if "=" not in item:
            raise PreflightError(
                f"Invalid --recognize-legacy-sha256 value {item!r}: expected NAME=SHA256"
            )
        name, digest = item.split("=", 1)
        name = name.strip()
        digest = digest.strip().lower()
        if name not in inventory.legacy_files:
            raise PreflightError(
                f"--recognize-legacy-sha256 target {name!r} is not a declared legacy file"
            )
        if not SHA256_RE.match(digest):
            raise PreflightError(f"Invalid sha256 in --recognize-legacy-sha256 for {name}: {digest!r}")
        merged.setdefault(name, set()).add(digest)
    return merged


def _verify_local_upstream_bettertoc(path: Path, inventory: ReleaseInventory) -> LocalPayload:
    resolved = path.resolve()
    if not resolved.is_file():
        raise PreflightError(f"--upstream-bettertoc file not found: {resolved}")
    raw = resolved.read_bytes()
    actual_sha = sha256_local_file(resolved)
    expected_sha = inventory.pinned_bettertoc["sha256"]
    if actual_sha != expected_sha:
        raise PreflightError(
            f"--upstream-bettertoc {resolved} sha256 mismatch: got {actual_sha}, expected pinned upstream {expected_sha}"
        )
    return LocalPayload(
        name="betterToc.qmd",
        local_path=resolved,
        remote_path=REMOTE_BETTERTOC,
        sha256=actual_sha,
        size_bytes=len(raw),
    )


def _save_transaction(session: RemoteSession, tx: dict[str, Any]) -> None:
    session.write_text(TRANSACTION_PATH, json.dumps(tx, indent=2, sort_keys=True) + "\n")


def _load_transaction(session: RemoteSession) -> dict[str, Any]:
    if not session.exists(TRANSACTION_PATH):
        raise PreflightError(f"No active transaction found at {TRANSACTION_PATH}")
    try:
        raw = session.read_text(TRANSACTION_PATH)
        tx = json.loads(raw)
    except (TabletError, json.JSONDecodeError) as exc:
        raise PreflightError(f"Could not read transaction state at {TRANSACTION_PATH}: {exc}") from exc
    if not isinstance(tx, dict) or tx.get("schema_version") != 1:
        raise PreflightError(f"Unsupported or invalid transaction state at {TRANSACTION_PATH}")
    stage = tx.get("stage")
    if stage not in {s.value for s in InstallStage}:
        raise PreflightError(f"Unknown transaction stage: {stage!r}")
    for key in ("run_id", "staging_dir", "backup_dir", "baseline_dir", "writes", "removals"):
        if key not in tx:
            raise PreflightError(f"Transaction missing required field: {key}")
    if not isinstance(tx["writes"], list) or not isinstance(tx["removals"], list):
        raise PreflightError("Transaction writes/removals must be lists")
    return tx


def _acquire_lock(session: RemoteSession, run_id: str, created_at: str) -> None:
    cmd = (
        f"mkdir -p {shlex.quote(STATE_DIR)}\n"
        f"if ! mkdir {shlex.quote(LOCK_DIR)} 2>/dev/null; then\n"
        "  echo 'writer lock already held' >&2\n"
        "  exit 17\n"
        "fi"
    )
    try:
        session.run_mutating(cmd)
    except AmbiguousRemoteError:
        raise
    except TabletError as exc:
        raise LockError(f"Could not acquire single-writer lock {LOCK_DIR}: {exc}") from exc

    owner = {
        "schema_version": 1,
        "run_id": run_id,
        "created_at": created_at,
        "host": session.host,
        "user": session.user,
        "transport": session.transport,
        "pid": os.getpid(),
    }
    session.write_text(f"{LOCK_DIR}/owner.json", json.dumps(owner, indent=2, sort_keys=True) + "\n")


def _ensure_lock_for_recovery(session: RemoteSession, run_id: str, created_at: str) -> None:
    if session.is_dir(LOCK_DIR):
        owner_path = f"{LOCK_DIR}/owner.json"
        if session.exists(owner_path):
            try:
                owner = json.loads(session.read_text(owner_path))
            except (TabletError, json.JSONDecodeError) as exc:
                raise LockError(f"Unreadable writer lock owner at {owner_path}: {exc}") from exc
            owner_run = owner.get("run_id") if isinstance(owner, dict) else None
            if owner_run and owner_run != run_id:
                raise LockError(
                    f"Writer lock {LOCK_DIR} is held by a different run ({owner_run}), expected {run_id}"
                )
        return
    _acquire_lock(session, run_id, created_at)


def _release_lock_and_cleanup(session: RemoteSession, tx: dict[str, Any]) -> None:
    staging_dir = str(tx["staging_dir"])
    session.run_mutating(
        f"rm -rf {shlex.quote(staging_dir)} && "
        f"rm -f {shlex.quote(TRANSACTION_PATH)} && "
        f"rm -rf {shlex.quote(LOCK_DIR)}"
    )


def _validate_health_for_preflight(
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
            f"xochitl must be active with a valid MainPID before install "
            f"(active={health.xochitl_active}, pid={health.xochitl_pid})"
        )
    if health.unsafe_qmds_present:
        raise PreflightError(
            f"Unsafe QMD(s) live in {REMOTE_QMD_DIR}: {', '.join(health.unsafe_qmds_present)}. "
            "Remove them before installing or restarting XOVI."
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


def _run_staging(
    session: RemoteSession,
    tx: dict[str, Any],
    local_bytes_map: dict[str, bytes],
) -> None:
    tx["stage"] = InstallStage.STAGING.value
    _save_transaction(session, tx)

    staging_dir = str(tx["staging_dir"])
    files_dir = f"{staging_dir}/files"
    session.run_mutating(f"mkdir -p {shlex.quote(files_dir)}")

    stage_entries: list[dict[str, Any]] = []
    for item in tx["writes"]:
        name = str(item["name"])
        staged_path = str(item["staged_path"])
        expected_sha = str(item["expected_sha256"])

        existing_sha = session.sha256_file(staged_path)
        if existing_sha != expected_sha:
            payload = local_bytes_map.get(name)
            if payload is None:
                if name == "betterToc.qmd":
                    raise PreflightError(
                        "Resuming staging for betterToc.qmd migration requires --upstream-bettertoc <path>"
                    )
                raise PreflightError(f"Missing local payload bytes for {name}")
            session.write_bytes(staged_path, payload, timeout=90)
            verified_sha = session.sha256_file(staged_path)
            if verified_sha != expected_sha:
                raise TabletError(
                    f"Staged file verification failed for {staged_path}: "
                    f"got {verified_sha}, expected {expected_sha}"
                )

        stage_entries.append(
            {
                "name": name,
                "remote_path": item["remote_path"],
                "staged_path": staged_path,
                "sha256": expected_sha,
                "size_bytes": item["size_bytes"],
            }
        )

    stage_manifest = {
        "schema_version": 1,
        "run_id": tx["run_id"],
        "package_version": tx["package_version"],
        "files": stage_entries,
    }
    session.write_text(
        f"{staging_dir}/stage-manifest.json",
        json.dumps(stage_manifest, indent=2, sort_keys=True) + "\n",
    )

    tx["stage"] = InstallStage.STAGED.value
    _save_transaction(session, tx)


def _build_backup_manifest_entries(tx: dict[str, Any]) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for item in tx["writes"]:
        entries.append(
            {
                "local_name": item["name"],
                "remote_path": item["remote_path"],
                "backup_name": f"files/{item['name']}",
                "existed": bool(item["pre_existed"]),
                "sha256": item["pre_sha256"],
                "kind": item["kind"],
            }
        )
    for item in tx["removals"]:
        entries.append(
            {
                "local_name": item["name"],
                "remote_path": item["remote_path"],
                "backup_name": f"files/{item['name']}",
                "existed": bool(item["pre_existed"]),
                "sha256": item["pre_sha256"],
                "kind": item["kind"],
                "legacy": True,
            }
        )
    return entries


def _run_backup(session: RemoteSession, tx: dict[str, Any]) -> None:
    tx["stage"] = InstallStage.BACKING_UP.value
    _save_transaction(session, tx)

    run_id = str(tx["run_id"])
    backup_dir = str(tx["backup_dir"])
    backup_files_dir = f"{backup_dir}/files"
    session.run_mutating(f"mkdir -p {shlex.quote(backup_files_dir)}")

    entries = _build_backup_manifest_entries(tx)
    for entry in entries:
        if not entry["existed"]:
            continue
        remote_path = str(entry["remote_path"])
        expected_sha = str(entry["sha256"])
        dst = f"{backup_dir}/{entry['backup_name']}"
        current_backup_sha = session.sha256_file(dst)
        if current_backup_sha != expected_sha:
            tmp_dst = f"{dst}.tmp.{run_id}"
            session.run_mutating(
                f"rm -f {shlex.quote(tmp_dst)}\n"
                f"cp -p {shlex.quote(remote_path)} {shlex.quote(tmp_dst)}\n"
                f"mv {shlex.quote(tmp_dst)} {shlex.quote(dst)}"
            )
            verified = session.sha256_file(dst)
            if verified != expected_sha:
                raise PreflightError(
                    f"Backup copy checksum mismatch for {dst}: got {verified}, expected {expected_sha}"
                )

    manifest = {
        "schema_version": 1,
        "package": "remarkable-doc-links",
        "version": tx["package_version"],
        "run_id": run_id,
        "created_at": tx["created_at"],
        "files": entries,
    }
    session.write_text(
        f"{backup_dir}/manifest.json",
        json.dumps(manifest, indent=2, sort_keys=True) + "\n",
    )
    verify_backup_dir(session, backup_dir)

    baseline_dir = str(tx["baseline_dir"])
    if session.is_dir(baseline_dir):
        existing_baseline = verify_backup_dir(session, baseline_dir)
        if existing_baseline.get("run_id") == run_id:
            tx["baseline_created"] = True
        else:
            tx["baseline_created"] = False
    else:
        baseline_tmp = f"{STATE_DIR}/baseline.tmp.{run_id}"
        session.run_mutating(
            f"rm -rf {shlex.quote(baseline_tmp)}\n"
            f"mkdir -p {shlex.quote(baseline_tmp + '/files')}"
        )
        for entry in entries:
            if not entry["existed"]:
                continue
            src = f"{backup_dir}/{entry['backup_name']}"
            dst = f"{baseline_tmp}/{entry['backup_name']}"
            session.run_mutating(f"cp -p {shlex.quote(src)} {shlex.quote(dst)}")
        baseline_manifest = {
            "schema_version": 1,
            "package": "remarkable-doc-links",
            "version": tx["package_version"],
            "run_id": run_id,
            "created_at": tx["created_at"],
            "baseline": True,
            "files": entries,
        }
        session.write_text(
            f"{baseline_tmp}/manifest.json",
            json.dumps(baseline_manifest, indent=2, sort_keys=True) + "\n",
        )
        verify_backup_dir(session, baseline_tmp)
        session.run_mutating(
            f"if [ -e {shlex.quote(baseline_dir)} ]; then\n"
            "  echo 'baseline appeared concurrently' >&2\n"
            "  exit 17\n"
            "fi\n"
            f"mv {shlex.quote(baseline_tmp)} {shlex.quote(baseline_dir)}"
        )
        verify_backup_dir(session, baseline_dir)
        tx["baseline_created"] = True
        _save_transaction(session, tx)

    tx["stage"] = InstallStage.BACKED_UP.value
    _save_transaction(session, tx)


def _cleanup_apply_temps(session: RemoteSession, tx: dict[str, Any]) -> None:
    run_id = str(tx["run_id"])
    temps = [f"{item['remote_path']}.doclinks-new.{run_id}" for item in tx["writes"]]
    temps.extend(f"{item['remote_path']}.doclinks-restore.{run_id}" for item in tx["writes"])
    temps.extend(f"{item['remote_path']}.doclinks-restore.{run_id}" for item in tx["removals"])
    cmds = [f"rm -f {shlex.quote(t)}" for t in temps]
    cmds.append(f"rm -rf {shlex.quote(STATE_DIR + '/baseline.tmp.' + run_id)}")
    if cmds:
        session.run_mutating("\n".join(cmds))


def _run_apply(session: RemoteSession, tx: dict[str, Any]) -> None:
    backup_dir = str(tx["backup_dir"])
    baseline_dir = str(tx["baseline_dir"])
    verify_backup_dir(session, backup_dir)
    verify_backup_dir(session, baseline_dir)

    if tx["stage"] != InstallStage.APPLYING.value:
        tx["stage"] = InstallStage.APPLYING.value
        _save_transaction(session, tx)

    run_id = str(tx["run_id"])
    for item in tx["writes"]:
        remote_path = str(item["remote_path"])
        staged_path = str(item["staged_path"])
        expected_sha = str(item["expected_sha256"])
        pre_sha = item["pre_sha256"]
        tmp_target = f"{remote_path}.doclinks-new.{run_id}"

        live_sha = session.sha256_file(remote_path)
        if live_sha == expected_sha:
            if session.exists(tmp_target):
                session.run_mutating(f"rm -f {shlex.quote(tmp_target)}")
            continue
        if live_sha != pre_sha:
            raise PreflightError(
                f"Live file {remote_path} changed unexpectedly before apply "
                f"(got {live_sha}, expected pre-run {pre_sha} or target {expected_sha}); refusing to overwrite"
            )

        staged_sha = session.sha256_file(staged_path)
        if staged_sha != expected_sha:
            raise PreflightError(
                f"Staged payload {staged_path} missing or modified before apply "
                f"(got {staged_sha}, expected {expected_sha})"
            )

        parent = str(Path(remote_path).parent)
        session.run_mutating(
            f"mkdir -p {shlex.quote(parent)}\n"
            f"rm -f {shlex.quote(tmp_target)}\n"
            f"cp -p {shlex.quote(staged_path)} {shlex.quote(tmp_target)}\n"
            f"chmod 0644 {shlex.quote(tmp_target)}"
        )
        tmp_sha = session.sha256_file(tmp_target)
        if tmp_sha != expected_sha:
            session.run_mutating(f"rm -f {shlex.quote(tmp_target)}")
            raise TabletError(
                f"Temporary target copy checksum mismatch for {tmp_target}: got {tmp_sha}, expected {expected_sha}"
            )

        session.run_mutating(f"mv {shlex.quote(tmp_target)} {shlex.quote(remote_path)}")

        verified_live = session.sha256_file(remote_path)
        if verified_live != expected_sha:
            raise TabletError(
                f"Post-rename verification failed for {remote_path}: got {verified_live}, expected {expected_sha}"
            )

    for item in tx["removals"]:
        remote_path = str(item["remote_path"])
        pre_sha = item["pre_sha256"]
        live_sha = session.sha256_file(remote_path)
        if live_sha is None:
            continue
        if live_sha != pre_sha:
            raise PreflightError(
                f"Legacy file {remote_path} changed unexpectedly before removal "
                f"(got {live_sha}, expected {pre_sha}); refusing to delete"
            )
        session.run_mutating(f"rm -f {shlex.quote(remote_path)}")
        if session.sha256_file(remote_path) is not None:
            raise TabletError(f"Failed to remove legacy file {remote_path}")

    _verify_live_applied_state(session, tx)
    tx["stage"] = InstallStage.APPLIED.value
    _save_transaction(session, tx)


def _verify_live_applied_state(session: RemoteSession, tx: dict[str, Any]) -> None:
    for item in tx["writes"]:
        remote_path = str(item["remote_path"])
        expected_sha = str(item["expected_sha256"])
        actual = session.sha256_file(remote_path)
        if actual != expected_sha:
            raise ActivationError(
                f"Applied live file mismatch for {remote_path}: got {actual}, expected {expected_sha}"
            )
    for item in tx["removals"]:
        remote_path = str(item["remote_path"])
        if session.sha256_file(remote_path) is not None:
            raise ActivationError(f"Legacy file still present on tablet: {remote_path}")


def _verify_post_activation(
    session: RemoteSession,
    inventory: ReleaseInventory,
    tx: dict[str, Any],
    *,
    doctor_cmd: Path | None,
) -> TabletHealth:
    pre_start_pid = tx.get("pre_start_pid")
    health = inspect_tablet_health(session, inventory)
    if not health.xochitl_active or health.xochitl_pid <= 0:
        raise ActivationError(
            f"xochitl is not active with a valid PID after activation "
            f"(active={health.xochitl_active}, pid={health.xochitl_pid})"
        )
    if pre_start_pid is not None and health.xochitl_pid == pre_start_pid:
        raise ActivationError(
            f"xochitl PID did not change after {REMOTE_START_CMD} (still {health.xochitl_pid})"
        )
    if health.xovi_state != "injected":
        raise ActivationError(
            f"XOVI is not injected after activation (xovi_state={health.xovi_state}, pid={health.xochitl_pid})"
        )
    if health.broker_present and not health.xovi_mb_pipe:
        raise ActivationError("/run/xovi-mb pipe is missing after activation")
    if health.unsafe_qmds_present:
        raise ActivationError(
            f"Unsafe QMD(s) detected after activation: {', '.join(health.unsafe_qmds_present)}"
        )

    _verify_live_applied_state(session, tx)
    bt_sha = session.sha256_file(REMOTE_BETTERTOC)
    if bt_sha != inventory.pinned_bettertoc["sha256"]:
        raise ActivationError(
            f"betterToc.qmd sha256 mismatch after activation: got {bt_sha}, "
            f"expected {inventory.pinned_bettertoc['sha256']}"
        )

    run_doctor(
        doctor_cmd,
        host=session.host,
        user=session.user,
        transport=session.transport,
        preflight=False,
    )
    return health


def _run_activate(
    session: RemoteSession,
    inventory: ReleaseInventory,
    tx: dict[str, Any],
    *,
    doctor_cmd: Path | None,
) -> TabletHealth:
    _verify_live_applied_state(session, tx)
    check_unsafe_qmds_absent(session, inventory.unsafe_qmds, error_cls=ActivationError)

    before_health = inspect_tablet_health(session, inventory)
    if not before_health.xochitl_active or before_health.xochitl_pid <= 0:
        raise ActivationError(
            f"xochitl must be active with a valid PID before activation "
            f"(active={before_health.xochitl_active}, pid={before_health.xochitl_pid})"
        )

    tx["pre_start_pid"] = before_health.xochitl_pid
    tx["stage"] = InstallStage.ACTIVATING.value
    _save_transaction(session, tx)

    try:
        session.run_mutating(REMOTE_START_CMD, timeout=90)
    except AmbiguousRemoteError:
        raise
    except TabletError as exc:
        raise ActivationError(f"{REMOTE_START_CMD} failed: {exc}") from exc

    health_after = _verify_post_activation(session, inventory, tx, doctor_cmd=doctor_cmd)
    tx["stage"] = InstallStage.VERIFIED.value
    _save_transaction(session, tx)
    _release_lock_and_cleanup(session, tx)
    return health_after


def _check_no_start_in_flight(session: RemoteSession) -> None:
    res = session.run("ps 2>/dev/null | grep '[x]ovi/start' || true")
    if res.stdout.strip():
        raise ActivationError(
            f"{REMOTE_START_CMD} appears to still be running on the tablet; refusing to start a second copy"
        )


def _resume_transaction(
    session: RemoteSession,
    inventory: ReleaseInventory,
    *,
    local_bytes_map: dict[str, bytes],
    doctor_cmd: Path | None,
    no_activate: bool,
    retry_activate: bool,
) -> tuple[dict[str, Any], TabletHealth | None]:
    tx = _load_transaction(session)
    _ensure_lock_for_recovery(session, str(tx["run_id"]), str(tx.get("created_at", "")))
    stage = InstallStage(tx["stage"])

    if stage == InstallStage.VERIFIED:
        _release_lock_and_cleanup(session, tx)
        return tx, None

    if stage == InstallStage.ACTIVATING:
        health = inspect_tablet_health(session, inventory)
        pre_start_pid = tx.get("pre_start_pid")
        if (
            health.xochitl_active
            and health.xochitl_pid > 0
            and pre_start_pid is not None
            and health.xochitl_pid != pre_start_pid
            and health.xovi_state == "injected"
            and (not health.broker_present or health.xovi_mb_pipe)
            and not health.unsafe_qmds_present
        ):
            verified = _verify_post_activation(session, inventory, tx, doctor_cmd=doctor_cmd)
            tx["stage"] = InstallStage.VERIFIED.value
            _save_transaction(session, tx)
            _release_lock_and_cleanup(session, tx)
            return tx, verified

        if pre_start_pid is not None and health.xochitl_pid != pre_start_pid:
            raise ActivationError(
                f"xochitl already moved from PID {pre_start_pid} to {health.xochitl_pid} "
                f"(active={health.xochitl_active}, xovi_state={health.xovi_state}); "
                "refusing blind restart. Inspect tablet or run --rollback."
            )

        if not retry_activate:
            raise ActivationError(
                f"Activation was interrupted while xochitl is still on PID {pre_start_pid}; "
                "refusing blind restart. Re-run with --resume --retry-activate to retry /home/root/xovi/start, "
                "or run --rollback to restore pre-install files."
            )

        _check_no_start_in_flight(session)
        verified = _run_activate(session, inventory, tx, doctor_cmd=doctor_cmd)
        return tx, verified

    if stage in (InstallStage.LOCKED, InstallStage.STAGING):
        _run_staging(session, tx, local_bytes_map)
        _run_backup(session, tx)
        _run_apply(session, tx)
    elif stage in (InstallStage.STAGED, InstallStage.BACKING_UP):
        for item in tx["writes"]:
            if session.sha256_file(str(item["staged_path"])) != str(item["expected_sha256"]):
                _run_staging(session, tx, local_bytes_map)
                break
        _run_backup(session, tx)
        _run_apply(session, tx)
    elif stage in (InstallStage.BACKED_UP, InstallStage.APPLYING):
        _run_apply(session, tx)
    elif stage == InstallStage.APPLIED:
        _verify_live_applied_state(session, tx)

    if no_activate:
        return tx, None

    verified = _run_activate(session, inventory, tx, doctor_cmd=doctor_cmd)
    return tx, verified


def _rollback_transaction(
    session: RemoteSession,
    inventory: ReleaseInventory,
    *,
    doctor_cmd: Path | None,
) -> dict[str, Any]:
    tx = _load_transaction(session)
    run_id = str(tx["run_id"])
    _ensure_lock_for_recovery(session, run_id, str(tx.get("created_at", "")))
    stage = str(tx["stage"])
    if stage == InstallStage.VERIFIED.value:
        raise PreflightError(
            "Transaction is already VERIFIED; run --resume to finish cleanup or uninstall.py to uninstall."
        )

    _cleanup_apply_temps(session, tx)

    if stage in LIVE_MUTATION_STAGES:
        backup_dir = str(tx["backup_dir"])
        verify_backup_dir(session, backup_dir)

        all_targets = list(tx["writes"]) + list(tx["removals"])
        for item in all_targets:
            remote_path = str(item["remote_path"])
            pre_existed = bool(item["pre_existed"])
            pre_sha = item["pre_sha256"]
            if pre_existed:
                live_sha = session.sha256_file(remote_path)
                if live_sha == pre_sha:
                    continue
                backup_file = f"{backup_dir}/files/{item['name']}"
                tmp_restore = f"{remote_path}.doclinks-restore.{run_id}"
                parent = str(Path(remote_path).parent)
                session.run_mutating(
                    f"mkdir -p {shlex.quote(parent)}\n"
                    f"rm -f {shlex.quote(tmp_restore)}\n"
                    f"cp -p {shlex.quote(backup_file)} {shlex.quote(tmp_restore)}"
                )
                tmp_sha = session.sha256_file(tmp_restore)
                if tmp_sha != pre_sha:
                    session.run_mutating(f"rm -f {shlex.quote(tmp_restore)}")
                    raise TabletError(
                        f"Restore copy verification failed for {tmp_restore}: got {tmp_sha}, expected {pre_sha}"
                    )
                session.run_mutating(f"mv {shlex.quote(tmp_restore)} {shlex.quote(remote_path)}")
                live_after = session.sha256_file(remote_path)
                if live_after != pre_sha:
                    raise TabletError(
                        f"Post-restore verification failed for {remote_path}: got {live_after}, expected {pre_sha}"
                    )
            else:
                if session.sha256_file(remote_path) is not None:
                    session.run_mutating(f"rm -f {shlex.quote(remote_path)}")
                    if session.sha256_file(remote_path) is not None:
                        raise TabletError(f"Failed to remove newly installed file during rollback: {remote_path}")

    baseline_dir = str(tx["baseline_dir"])
    baseline_created = bool(tx.get("baseline_created"))
    if not baseline_created and session.is_dir(baseline_dir):
        b_manifest_path = f"{baseline_dir}/manifest.json"
        if session.exists(b_manifest_path):
            try:
                b_manifest = json.loads(session.read_text(b_manifest_path))
                if isinstance(b_manifest, dict) and b_manifest.get("run_id") == run_id:
                    baseline_created = True
            except (TabletError, json.JSONDecodeError):
                pass
    if baseline_created:
        session.run_mutating(f"rm -rf {shlex.quote(baseline_dir)}")

    if stage == InstallStage.ACTIVATING.value:
        health = inspect_tablet_health(session, inventory)
        pre_start_pid = tx.get("pre_start_pid")
        if not health.xochitl_active or (pre_start_pid is not None and health.xochitl_pid != pre_start_pid):
            check_unsafe_qmds_absent(session, inventory.unsafe_qmds, error_cls=ActivationError)
            prev_pid = health.xochitl_pid
            session.run_mutating(REMOTE_START_CMD, timeout=90)
            after = inspect_tablet_health(session, inventory)
            if (
                not after.xochitl_active
                or after.xochitl_pid <= 0
                or after.xochitl_pid == prev_pid
                or after.xovi_state != "injected"
                or (after.broker_present and not after.xovi_mb_pipe)
            ):
                raise ActivationError(
                    f"Rollback restart failed health check (active={after.xochitl_active}, "
                    f"pid={after.xochitl_pid}, prev_pid={prev_pid}, xovi={after.xovi_state})"
                )
            run_doctor(
                doctor_cmd,
                host=session.host,
                user=session.user,
                transport=session.transport,
                preflight=True,
            )

    _release_lock_and_cleanup(session, tx)
    return tx


def _build_fresh_plan(
    session: RemoteSession,
    inventory: ReleaseInventory,
    local_payloads: dict[str, LocalPayload],
    *,
    upstream_bettertoc_payload: LocalPayload | None,
    recognized_legacy: dict[str, set[str]],
    doctor_cmd: Path | None,
) -> tuple[dict[str, Any], dict[str, bytes]]:
    if session.exists(LOCK_DIR) or session.exists(TRANSACTION_PATH):
        raise LockError(
            f"An active writer lock or unfinished transaction already exists on the tablet "
            f"({LOCK_DIR} / {TRANSACTION_PATH}). Run --resume to continue or --rollback to revert."
        )

    run_doctor(
        doctor_cmd,
        host=session.host,
        user=session.user,
        transport=session.transport,
        preflight=True,
    )

    health = inspect_tablet_health(session, inventory)
    total_payload_bytes = sum(p.size_bytes for p in local_payloads.values())
    if upstream_bettertoc_payload is not None:
        total_payload_bytes += upstream_bettertoc_payload.size_bytes
    warnings = _validate_health_for_preflight(health, inventory, total_payload_bytes)

    bt_sha = session.sha256_file(REMOTE_BETTERTOC)
    pinned_bt_sha = inventory.pinned_bettertoc["sha256"]
    bt_commit = inventory.pinned_bettertoc["commit"]
    bt_repo = inventory.pinned_bettertoc["repo"]
    bt_path = inventory.pinned_bettertoc["upstream_path"]

    if bt_sha is None:
        raise PreflightError(
            f"Upstream {REMOTE_BETTERTOC} is missing on the tablet. "
            f"Install untouched upstream {bt_path} from {bt_repo} commit {bt_commit} "
            f"(sha256 {pinned_bt_sha}) separately before installing doc-links. No files were changed."
        )

    writes_plan: list[dict[str, Any]] = []
    local_bytes_map: dict[str, bytes] = {}
    bettertoc_action = "keep_untouched"

    if bt_sha == pinned_bt_sha:
        bettertoc_action = "keep_untouched"
    elif bt_sha in inventory.recognized_legacy_bettertoc_sha256:
        if upstream_bettertoc_payload is None:
            raise PreflightError(
                f"Detected recognized legacy doc-links forked {REMOTE_BETTERTOC} (sha256 {bt_sha}). "
                f"Pass --upstream-bettertoc <path> pointing to untouched upstream {bt_path} "
                f"(sha256 {pinned_bt_sha}) to migrate safely. No files were changed."
            )
        bettertoc_action = "migrate_to_upstream"
        local_bytes_map["betterToc.qmd"] = upstream_bettertoc_payload.local_path.read_bytes()
        writes_plan.append(
            {
                "name": "betterToc.qmd",
                "kind": "bettertoc_migration",
                "remote_path": REMOTE_BETTERTOC,
                "expected_sha256": upstream_bettertoc_payload.sha256,
                "size_bytes": upstream_bettertoc_payload.size_bytes,
                "pre_existed": True,
                "pre_sha256": bt_sha,
            }
        )
    else:
        raise PreflightError(
            f"Incompatible or customized {REMOTE_BETTERTOC} on tablet (sha256 {bt_sha}, "
            f"expected pinned upstream {pinned_bt_sha}). Refusing to overwrite unrecognized betterToc.qmd. "
            "No files were changed."
        )

    for name, payload in local_payloads.items():
        pre_sha = session.sha256_file(payload.remote_path)
        local_bytes_map[name] = payload.local_path.read_bytes()
        writes_plan.append(
            {
                "name": name,
                "kind": "owned",
                "remote_path": payload.remote_path,
                "expected_sha256": payload.sha256,
                "size_bytes": payload.size_bytes,
                "pre_existed": pre_sha is not None,
                "pre_sha256": pre_sha,
            }
        )

    removals_plan: list[dict[str, Any]] = []
    for name, remote_path in inventory.legacy_files.items():
        legacy_sha = session.sha256_file(remote_path)
        if legacy_sha is None:
            continue
        allowed = recognized_legacy.get(name, set())
        if legacy_sha not in allowed:
            raise PreflightError(
                f"Unrecognized or changed legacy file on tablet: {remote_path} (sha256 {legacy_sha}). "
                f"Refusing to remove without --recognize-legacy-sha256 {name}={legacy_sha}. No files were changed."
            )
        removals_plan.append(
            {
                "name": name,
                "kind": "legacy",
                "remote_path": remote_path,
                "pre_existed": True,
                "pre_sha256": legacy_sha,
            }
        )

    if session.exists(BASELINE_DIR):
        verify_backup_dir(session, BASELINE_DIR)

    timestamp = time.strftime("%Y%m%d-%H%M%S")
    run_id = f"{timestamp}-{secrets.token_hex(4)}"
    staging_dir = f"{STAGING_ROOT}/{run_id}"
    backup_dir = f"{BACKUP_ROOT}/{run_id}"

    for item in writes_plan:
        item["staged_path"] = f"{staging_dir}/files/{item['name']}"

    tx: dict[str, Any] = {
        "schema_version": 1,
        "run_id": run_id,
        "created_at": timestamp,
        "package_version": version(),
        "host": session.host,
        "user": session.user,
        "transport": session.transport,
        "stage": InstallStage.LOCKED.value,
        "staging_dir": staging_dir,
        "backup_dir": backup_dir,
        "baseline_dir": BASELINE_DIR,
        "baseline_created": False,
        "pre_start_pid": None,
        "bettertoc_action": bettertoc_action,
        "writes": writes_plan,
        "removals": removals_plan,
        "warnings": warnings,
    }
    return tx, local_bytes_map


def parse_args(argv: Iterable[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Install remarkable-doc-links safely onto a reMarkable tablet")
    parser.add_argument("--host", default=DEFAULT_HOST, help=f"tablet host (default: {DEFAULT_HOST})")
    parser.add_argument("--user", default=DEFAULT_USER, help=f"tablet user (default: {DEFAULT_USER})")
    parser.add_argument(
        "--transport",
        choices=["auto", "ssh", "tailscale-ssh"],
        default="auto",
        help="transport preference (default: auto)",
    )
    parser.add_argument(
        "--upstream-bettertoc",
        type=Path,
        default=None,
        help="path to untouched pinned upstream betterToc.qmd for migrating a recognized legacy doc-links fork",
    )
    parser.add_argument(
        "--recognize-legacy-sha256",
        action="append",
        default=[],
        metavar="NAME=SHA256",
        help="explicitly recognize a verified legacy file sha256 for backup and removal (repeatable)",
    )
    parser.add_argument(
        "--doctor-cmd",
        type=Path,
        default=None,
        help="path to bin/doctor health check script",
    )
    parser.add_argument(
        "--no-activate",
        action="store_true",
        help="stage, back up, and apply files without running /home/root/xovi/start",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="resume an interrupted install transaction from verified tablet state",
    )
    parser.add_argument(
        "--rollback",
        action="store_true",
        help="roll back an interrupted or unactivated install transaction from its verified backup",
    )
    parser.add_argument(
        "--retry-activate",
        action="store_true",
        help="with --resume at ACTIVATING, explicitly retry /home/root/xovi/start when xochitl is still on pre_start_pid",
    )
    return parser.parse_args(list(argv) if argv is not None else None)


def main(argv: Iterable[str] | None = None) -> int:
    args = parse_args(argv)

    if args.resume and args.rollback:
        raise PreflightError("--resume and --rollback cannot be combined")
    if args.retry_activate and not args.resume:
        raise PreflightError("--retry-activate is only valid with --resume")
    if args.no_activate and args.rollback:
        raise PreflightError("--no-activate and --rollback cannot be combined")

    inventory = ReleaseInventory.load(script_dir())
    doctor_cmd = _resolve_doctor_cmd(args.doctor_cmd)

    if args.rollback:
        session = select_transport(args.host, args.user, args.transport, timeout=DEFAULT_TIMEOUT)
        tx = _rollback_transaction(session, inventory, doctor_cmd=doctor_cmd)
        print(f"Rolled back remarkable-doc-links transaction {tx['run_id']} on {session.target} via {session.transport}")
        print(f"Backup retained on tablet: {tx['backup_dir']}")
        return 0

    local_payloads = inventory.verify_local_bundle()
    local_bytes_map: dict[str, bytes] = {
        name: payload.local_path.read_bytes() for name, payload in local_payloads.items()
    }
    upstream_bt_payload: LocalPayload | None = None
    if args.upstream_bettertoc is not None:
        upstream_bt_payload = _verify_local_upstream_bettertoc(args.upstream_bettertoc, inventory)
        local_bytes_map["betterToc.qmd"] = upstream_bt_payload.local_path.read_bytes()

    if args.resume:
        session = select_transport(args.host, args.user, args.transport, timeout=DEFAULT_TIMEOUT)
        tx, health_after = _resume_transaction(
            session,
            inventory,
            local_bytes_map=local_bytes_map,
            doctor_cmd=doctor_cmd,
            no_activate=args.no_activate,
            retry_activate=args.retry_activate,
        )
        if args.no_activate:
            print(
                f"Applied remarkable-doc-links {tx['package_version']} to {session.target} "
                f"via {session.transport} without activating (transaction {tx['run_id']})"
            )
            print("Run with --resume to activate or --rollback to revert.")
            return 0
        print(f"Resumed and verified remarkable-doc-links {tx['package_version']} on {session.target} via {session.transport}")
        print(f"Backup saved on tablet: {tx['backup_dir']}")
        if health_after is not None:
            print(f"xochitl active (pid {health_after.xochitl_pid}), XOVI {health_after.xovi_state}")
        return 0

    recognized_legacy = _parse_recognized_legacy_overrides(args.recognize_legacy_sha256, inventory)
    session = select_transport(args.host, args.user, args.transport, timeout=DEFAULT_TIMEOUT)
    tx, plan_bytes = _build_fresh_plan(
        session,
        inventory,
        local_payloads,
        upstream_bettertoc_payload=upstream_bt_payload,
        recognized_legacy=recognized_legacy,
        doctor_cmd=doctor_cmd,
    )

    for warning in tx["warnings"]:
        print(f"WARNING: {warning}", file=sys.stderr)

    _acquire_lock(session, str(tx["run_id"]), str(tx["created_at"]))
    _save_transaction(session, tx)
    _run_staging(session, tx, plan_bytes)
    _run_backup(session, tx)
    _run_apply(session, tx)

    if args.no_activate:
        print(
            f"Applied remarkable-doc-links {tx['package_version']} to {session.target} "
            f"via {session.transport} without activating (transaction {tx['run_id']})"
        )
        print(f"Backup saved on tablet: {tx['backup_dir']}")
        print("Run with --resume to activate or --rollback to revert.")
        return 0

    health_after = _run_activate(session, inventory, tx, doctor_cmd=doctor_cmd)
    print(f"Installed remarkable-doc-links {tx['package_version']} to {session.target}")
    print(f"Transport: {session.transport}")
    print(f"Backup saved on tablet: {tx['backup_dir']}")
    print(f"xochitl active (pid {health_after.xochitl_pid}), XOVI {health_after.xovi_state}")
    for item in tx["writes"]:
        print(f"- {item['name']} ({item['kind']}): {item['remote_path']}")
    for item in tx["removals"]:
        print(f"- removed legacy copy: {item['remote_path']}")
    if tx["bettertoc_action"] == "keep_untouched":
        print("\nNote: upstream betterToc.qmd was left untouched.")
    else:
        print("\nNote: migrated recognized legacy betterToc.qmd to pinned untouched upstream.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except InstallError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
