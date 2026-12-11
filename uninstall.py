#!/usr/bin/env python3
from __future__ import annotations

import argparse
import posixpath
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
    BASELINE_DIR,
    DEFAULT_HOST,
    DEFAULT_TIMEOUT,
    DEFAULT_USER,
    INSTALLED_STATE_PATH,
    LOCK_DIR,
    NON_NEG_INT_RE,
    REMOTE_BETTERTOC,
    REMOTE_START_CMD,
    TRANSACTION_PATH,
    UNINSTALL_LOCK_OPERATIONS,
    ActivationError,
    AmbiguousRemoteError,
    LockError,
    PreflightError,
    ReleaseInventory,
    RemoteSession,
    TabletError,
    TabletHealth,
    UninstallStage,
    acquire_lock,
    acquire_lock_for_recovery,
    allowed_managed_paths,
    backup_entry_path,
    check_no_start_in_flight,
    check_unsafe_qmds_absent,
    inspect_tablet_health,
    load_installed_state,
    load_transaction,
    peek_active_operation,
    record_installed_state,
    release_writer_lock,
    remove_file_verified,
    required_baseline_paths,
    resolve_doctor_cmd,
    restore_file_atomically,
    run_doctor,
    save_transaction,
    select_transport,
    validate_health_for_preflight,
    verify_backup_dir,
    wait_for_broker_pipe_ready,
)

UninstallError = TabletError


def script_dir() -> Path:
    return Path(__file__).resolve().parent


def _normalize_manifest_dir(backup_dir: str | None) -> tuple[str, bool]:
    if backup_dir is None:
        return BASELINE_DIR, True
    cleaned = backup_dir.strip()
    if not cleaned or not cleaned.startswith("/"):
        raise PreflightError(f"--backup-dir must be an absolute remote path: {backup_dir!r}")
    normalized = posixpath.normpath(cleaned)
    return normalized, normalized == BASELINE_DIR


def _expected_manifest_entries(tx: dict[str, Any]) -> dict[str, tuple[bool, str | None]]:
    expected: dict[str, tuple[bool, str | None]] = {}
    for target in tx["targets"]:
        expected[str(target["remote_path"])] = (bool(target["baseline_existed"]), target["baseline_sha256"])
    return expected


def _load_expected_installed_map(
    session: RemoteSession,
    inventory: ReleaseInventory,
    manifest: dict[str, Any],
    *,
    is_baseline: bool,
) -> dict[str, str | None]:
    installed_state = load_installed_state(session)
    if installed_state is not None:
        if is_baseline:
            inst_base_id = installed_state.get("baseline_run_id")
            man_run_id = manifest.get("run_id")
            if inst_base_id and man_run_id and inst_base_id != man_run_id:
                raise PreflightError(
                    f"Installed state baseline_run_id ({inst_base_id}) does not match "
                    f"baseline manifest run_id ({man_run_id}); refusing to restore. No live files were changed."
                )
            inst_base_sha = installed_state.get("baseline_manifest_sha256")
            if inst_base_sha is not None:
                actual_base_sha = session.sha256_file(f"{BASELINE_DIR}/manifest.json")
                if actual_base_sha != inst_base_sha:
                    raise PreflightError(
                        f"Baseline manifest checksum mismatch (got {actual_base_sha}, expected {inst_base_sha}); "
                        "refusing to restore modified or incomplete baseline manifest. No live files were changed."
                    )
        return dict(installed_state["files"])

    local_payloads = inventory.verify_local_bundle()
    expected: dict[str, str | None] = {p.remote_path: p.sha256 for p in local_payloads.values()}
    expected[REMOTE_BETTERTOC] = inventory.pinned_bettertoc["sha256"]
    for legacy_path in inventory.legacy_files.values():
        expected[legacy_path] = None
    return expected


def _measure_restore_bytes(
    session: RemoteSession,
    manifest_dir: str,
    targets: list[dict[str, Any]],
) -> int:
    backup_paths = [
        backup_entry_path(manifest_dir, str(target["backup_name"]))
        for target in targets
        if target["baseline_existed"]
    ]
    if not backup_paths:
        return 0
    lines = ["total=0"]
    for path in backup_paths:
        lines.append(f"sz=$(wc -c < {shlex.quote(path)} | tr -d '[:space:]')")
        lines.append('total=$((total + sz))')
    lines.append("printf '__TOTAL_BYTES__=%s\\n' \"$total\"")
    res = session.run("\n".join(lines))
    for line in res.stdout.splitlines():
        if line.startswith("__TOTAL_BYTES__="):
            raw = line.split("=", 1)[1].strip()
            if NON_NEG_INT_RE.match(raw):
                return int(raw)
    raise PreflightError(f"Could not measure backup restore size under {manifest_dir}")


def _validate_live_targets_for_restore(session: RemoteSession, tx: dict[str, Any]) -> None:
    for target in tx["targets"]:
        remote_path = str(target["remote_path"])
        baseline_sha = target["baseline_sha256"]
        installed_known = bool(target["installed_known"])
        installed_sha = target["installed_sha256"]

        live_sha = session.sha256_file(remote_path)
        allowed = {baseline_sha}
        if installed_known:
            allowed.add(installed_sha)
        if live_sha not in allowed:
            expected_inst = installed_sha if installed_known else "<unknown>"
            raise PreflightError(
                f"Live file {remote_path} was modified after install "
                f"(got {live_sha}, expected installed {expected_inst} or baseline {baseline_sha}); "
                "refusing to overwrite or delete. No live files were changed."
            )


def _verify_live_restored_state(
    session: RemoteSession,
    tx: dict[str, Any],
    *,
    error_cls: type[TabletError] = ActivationError,
) -> None:
    for target in tx["targets"]:
        remote_path = str(target["remote_path"])
        live_sha = session.sha256_file(remote_path)
        if target["baseline_existed"]:
            expected_sha = str(target["baseline_sha256"])
            if live_sha != expected_sha:
                raise error_cls(
                    f"Restored live file mismatch for {remote_path}: got {live_sha}, expected {expected_sha}"
                )
        else:
            if live_sha is not None:
                raise error_cls(
                    f"Formerly absent file still present on tablet: {remote_path} (sha256 {live_sha})"
                )


def _verify_tx_manifest(
    session: RemoteSession,
    inventory: ReleaseInventory,
    tx: dict[str, Any],
) -> dict[str, Any]:
    manifest_dir = str(tx["manifest_dir"])
    is_baseline = bool(tx["is_baseline"])
    if not session.is_dir(manifest_dir):
        raise PreflightError(f"Backup directory missing or not a directory: {manifest_dir}")
    manifest = verify_backup_dir(
        session,
        manifest_dir,
        required_paths=required_baseline_paths(inventory),
        expected_entries=_expected_manifest_entries(tx),
        expected_package=inventory.package,
        require_baseline=is_baseline,
        allowed_remote_paths=allowed_managed_paths(inventory),
        unsafe_qmds=inventory.unsafe_qmds,
    )
    if is_baseline:
        installed_state = load_installed_state(session)
        if installed_state is not None:
            inst_base_sha = installed_state.get("baseline_manifest_sha256")
            if inst_base_sha is not None:
                actual_base_sha = session.sha256_file(f"{BASELINE_DIR}/manifest.json")
                if actual_base_sha != inst_base_sha:
                    raise PreflightError(
                        f"Baseline manifest checksum mismatch (got {actual_base_sha}, expected {inst_base_sha}); "
                        "refusing to restore modified or incomplete baseline manifest."
                    )
    return manifest


def _run_restore(
    session: RemoteSession,
    inventory: ReleaseInventory,
    tx: dict[str, Any],
    *,
    verify_manifest: bool = True,
) -> None:
    if verify_manifest:
        _verify_tx_manifest(session, inventory, tx)
    _validate_live_targets_for_restore(session, tx)

    if tx["stage"] != UninstallStage.RESTORING.value:
        tx["stage"] = UninstallStage.RESTORING.value
        save_transaction(session, tx)

    run_id = str(tx["run_id"])
    manifest_dir = str(tx["manifest_dir"])
    for target in tx["targets"]:
        remote_path = str(target["remote_path"])
        tmp_restore = f"{remote_path}.doclinks-uninstall.{run_id}"
        live_sha = session.sha256_file(remote_path)
        installed_known = bool(target["installed_known"])
        installed_sha = target["installed_sha256"]

        if target["baseline_existed"]:
            expected_sha = str(target["baseline_sha256"])
            if live_sha == expected_sha:
                if session.exists(tmp_restore):
                    session.run_mutating(f"rm -f {shlex.quote(tmp_restore)}")
                continue
            if not installed_known or live_sha != installed_sha:
                expected_inst = installed_sha if installed_known else "<unknown>"
                raise PreflightError(
                    f"Live file {remote_path} was modified after preflight "
                    f"(got {live_sha}, expected installed {expected_inst} or baseline {expected_sha}); "
                    "refusing to overwrite."
                )
            backup_file = backup_entry_path(manifest_dir, str(target["backup_name"]))
            restore_file_atomically(session, backup_file, remote_path, expected_sha, tmp_restore)
        else:
            if live_sha is None:
                if session.exists(tmp_restore):
                    session.run_mutating(f"rm -f {shlex.quote(tmp_restore)}")
                continue
            if not installed_known or live_sha != installed_sha:
                expected_inst = installed_sha if installed_known else "<unknown>"
                raise PreflightError(
                    f"Live file {remote_path} was modified after preflight "
                    f"(got {live_sha}, expected installed {expected_inst} or absent); "
                    "refusing to delete."
                )
            remove_file_verified(session, remote_path)

    _verify_live_restored_state(session, tx, error_cls=TabletError)
    tx["stage"] = UninstallStage.RESTORED.value
    save_transaction(session, tx)


def _verify_post_uninstall_activation(
    session: RemoteSession,
    inventory: ReleaseInventory,
    tx: dict[str, Any],
    *,
    doctor_cmd: Path | None,
) -> TabletHealth:
    pre_start_pid = tx.get("pre_start_pid")
    health = wait_for_broker_pipe_ready(
        session, inventory, inspect_tablet_health(session, inventory)
    )
    if health.firmware not in inventory.supported_firmwares:
        raise ActivationError(
            f"Unsupported tablet firmware {health.firmware!r} after activation "
            f"(supported: {', '.join(inventory.supported_firmwares)})"
        )
    if health.architecture not in inventory.supported_architectures:
        raise ActivationError(
            f"Unsupported tablet architecture {health.architecture!r} after activation "
            f"(supported: {', '.join(inventory.supported_architectures)})"
        )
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

    _verify_live_restored_state(session, tx, error_cls=ActivationError)

    try:
        run_doctor(
            doctor_cmd,
            session=session,
            inventory=inventory,
            preflight=True,
        )
    except PreflightError as exc:
        raise ActivationError(f"Post-uninstall doctor check failed: {exc}") from exc

    return health


def _sync_installed_state_after_partial_restore(
    session: RemoteSession,
    inventory: ReleaseInventory,
    tx: dict[str, Any],
) -> None:
    if tx.get("is_baseline"):
        return
    existing = load_installed_state(session)
    if existing is None:
        return
    updates: dict[str, str | None] = {
        str(target["remote_path"]): target["baseline_sha256"]
        for target in tx["targets"]
    }
    record_installed_state(
        session,
        package=inventory.package,
        version=str(existing.get("version", "")),
        run_id=str(tx["run_id"]),
        baseline_run_id=existing.get("baseline_run_id"),
        baseline_manifest_sha256=existing.get("baseline_manifest_sha256"),
        updates=updates,
    )


def _cleanup_uninstall_verified(session: RemoteSession, tx: dict[str, Any], writer_id: str) -> None:
    run_id = str(tx["run_id"])
    owner_path = f"{LOCK_DIR}/owner.json"
    cmds = [
        f"rm -f {shlex.quote(str(target['remote_path']) + '.doclinks-uninstall.' + run_id)}"
        for target in tx["targets"]
    ]
    if tx.get("is_baseline"):
        cmds.append(f"rm -rf {shlex.quote(BASELINE_DIR)}")
        cmds.append(f"rm -f {shlex.quote(INSTALLED_STATE_PATH)}")
    cmds.append(f"rm -f {shlex.quote(TRANSACTION_PATH)}")
    cmds.append(
        f"if [ -f {shlex.quote(owner_path)} ] && grep -q {shlex.quote(writer_id)} {shlex.quote(owner_path)} 2>/dev/null; then\n"
        f"  rm -rf {shlex.quote(LOCK_DIR)}\n"
        "fi"
    )
    session.run_mutating("\n".join(cmds))


def _run_activate(
    session: RemoteSession,
    inventory: ReleaseInventory,
    tx: dict[str, Any],
    *,
    writer_id: str,
    doctor_cmd: Path | None,
) -> TabletHealth:
    _verify_live_restored_state(session, tx, error_cls=ActivationError)
    check_unsafe_qmds_absent(session, inventory.unsafe_qmds, error_cls=ActivationError)
    check_no_start_in_flight(session)

    try:
        run_doctor(
            doctor_cmd,
            session=session,
            inventory=inventory,
            preflight=True,
        )
        before_health = inspect_tablet_health(session, inventory)
        validate_health_for_preflight(before_health, inventory, 0)
    except PreflightError as exc:
        raise ActivationError(f"Pre-activation health check failed: {exc}") from exc

    tx["pre_start_pid"] = before_health.xochitl_pid
    tx["stage"] = UninstallStage.ACTIVATING.value
    save_transaction(session, tx)

    try:
        session.run_mutating(REMOTE_START_CMD, timeout=90)
    except AmbiguousRemoteError:
        raise
    except TabletError as exc:
        raise ActivationError(f"{REMOTE_START_CMD} failed: {exc}") from exc

    health_after = _verify_post_uninstall_activation(
        session,
        inventory,
        tx,
        doctor_cmd=doctor_cmd,
    )
    _sync_installed_state_after_partial_restore(session, inventory, tx)
    tx["stage"] = UninstallStage.VERIFIED.value
    save_transaction(session, tx)
    _cleanup_uninstall_verified(session, tx, writer_id)
    return health_after


def _build_fresh_plan(
    session: RemoteSession,
    inventory: ReleaseInventory,
    *,
    manifest_dir: str,
    is_baseline: bool,
    doctor_cmd: Path | None,
) -> dict[str, Any]:
    if session.exists(LOCK_DIR) or session.exists(TRANSACTION_PATH):
        active_op = peek_active_operation(session)
        if active_op == "install":
            raise LockError(
                f"An active writer lock or unfinished install transaction already exists on the tablet "
                f"({LOCK_DIR} / {TRANSACTION_PATH}). Run install.py --resume or install.py --rollback first."
            )
        raise LockError(
            f"An active writer lock or unfinished uninstall transaction already exists on the tablet "
            f"({LOCK_DIR} / {TRANSACTION_PATH}). Run uninstall.py --resume to continue recovery."
        )

    run_doctor(
        doctor_cmd,
        session=session,
        inventory=inventory,
        preflight=True,
    )
    health = inspect_tablet_health(session, inventory)
    validate_health_for_preflight(health, inventory, 0)
    check_no_start_in_flight(session)

    if not session.is_dir(manifest_dir):
        if is_baseline:
            raise PreflightError(
                f"Original baseline directory missing or not a directory: {manifest_dir}. "
                "Nothing to restore; no live files were changed."
            )
        raise PreflightError(
            f"Backup directory missing or not a directory: {manifest_dir}. No live files were changed."
        )

    manifest = verify_backup_dir(
        session,
        manifest_dir,
        required_paths=required_baseline_paths(inventory),
        expected_package=inventory.package,
        require_baseline=is_baseline,
        allowed_remote_paths=allowed_managed_paths(inventory),
        unsafe_qmds=inventory.unsafe_qmds,
    )

    expected_installed = _load_expected_installed_map(
        session,
        inventory,
        manifest,
        is_baseline=is_baseline,
    )

    targets: list[dict[str, Any]] = []
    for entry in manifest["files"]:
        remote_path = str(entry["remote_path"])
        existed = bool(entry["existed"])
        baseline_sha = str(entry["sha256"]).lower() if existed else None
        has_installed = remote_path in expected_installed
        installed_sha = expected_installed.get(remote_path)
        targets.append(
            {
                "remote_path": remote_path,
                "backup_name": str(entry["backup_name"]),
                "baseline_existed": existed,
                "baseline_sha256": baseline_sha,
                "installed_known": has_installed,
                "installed_sha256": installed_sha,
            }
        )

    timestamp = time.strftime("%Y%m%d-%H%M%S")
    run_id = f"{timestamp}-{secrets.token_hex(4)}"
    tx: dict[str, Any] = {
        "schema_version": 1,
        "operation": "uninstall",
        "run_id": run_id,
        "created_at": timestamp,
        "package": inventory.package,
        "host": session.host,
        "user": session.user,
        "transport": session.transport,
        "stage": UninstallStage.LOCKED.value,
        "manifest_dir": manifest_dir,
        "manifest_run_id": manifest.get("run_id"),
        "is_baseline": is_baseline,
        "pre_start_pid": None,
        "targets": targets,
    }

    _validate_live_targets_for_restore(session, tx)
    required_bytes = _measure_restore_bytes(session, manifest_dir, targets)
    validate_health_for_preflight(health, inventory, required_bytes)
    return tx


def _resume_uninstall(
    session: RemoteSession,
    inventory: ReleaseInventory,
    *,
    writer_id: str,
    doctor_cmd: Path | None,
    no_activate: bool,
    retry_activate: bool,
    break_stale_lock: bool,
) -> tuple[dict[str, Any], TabletHealth | None]:
    lock_existed, _ = acquire_lock_for_recovery(
        session,
        writer_id=writer_id,
        operation="uninstall-resume",
        run_id="pending-load",
        created_at=time.strftime("%Y%m%d-%H%M%S"),
        break_stale_lock=break_stale_lock,
        allowed_stale_operations=UNINSTALL_LOCK_OPERATIONS,
    )
    lock_held = True
    try:
        if not session.exists(TRANSACTION_PATH):
            if lock_existed:
                release_writer_lock(session, writer_id)
                lock_held = False
                return {
                    "run_id": "orphaned-lock",
                    "manifest_dir": "(none; lock cleared before transaction start)",
                    "is_baseline": False,
                    "targets": [],
                }, None
            raise PreflightError(f"No active uninstall transaction found at {TRANSACTION_PATH}")

        tx = load_transaction(session, expected_operation="uninstall")
        stage = UninstallStage(tx["stage"])

        if stage == UninstallStage.VERIFIED:
            _cleanup_uninstall_verified(session, tx, writer_id)
            lock_held = False
            return tx, None

        if stage == UninstallStage.ACTIVATING:
            if no_activate:
                raise PreflightError(
                    "Cannot use --no-activate on an uninstall transaction already in ACTIVATING; "
                    "run uninstall.py --resume to verify or uninstall.py --resume --retry-activate to retry activation."
                )
            health = inspect_tablet_health(session, inventory)
            pre_start_pid = tx.get("pre_start_pid")
            if (
                health.firmware in inventory.supported_firmwares
                and health.architecture in inventory.supported_architectures
                and health.xochitl_active
                and health.xochitl_pid > 0
                and pre_start_pid is not None
                and health.xochitl_pid != pre_start_pid
                and health.xovi_state == "injected"
                and (not health.broker_present or health.xovi_mb_pipe)
                and not health.unsafe_qmds_present
            ):
                verified = _verify_post_uninstall_activation(
                    session,
                    inventory,
                    tx,
                    doctor_cmd=doctor_cmd,
                )
                _sync_installed_state_after_partial_restore(session, inventory, tx)
                tx["stage"] = UninstallStage.VERIFIED.value
                save_transaction(session, tx)
                _cleanup_uninstall_verified(session, tx, writer_id)
                lock_held = False
                return tx, verified

            if pre_start_pid is not None and health.xochitl_pid != pre_start_pid:
                raise ActivationError(
                    f"xochitl already moved from PID {pre_start_pid} to {health.xochitl_pid} "
                    f"(active={health.xochitl_active}, xovi_state={health.xovi_state}, fw={health.firmware}); "
                    "refusing blind restart. Inspect tablet before retrying."
                )

            if not retry_activate:
                raise ActivationError(
                    f"Uninstall activation was interrupted while xochitl is still on PID {pre_start_pid}; "
                    "refusing blind restart. Re-run with --resume --retry-activate to retry /home/root/xovi/start."
                )

            check_no_start_in_flight(session)
            verified = _run_activate(
                session,
                inventory,
                tx,
                writer_id=writer_id,
                doctor_cmd=doctor_cmd,
            )
            lock_held = False
            return tx, verified

        if stage in (UninstallStage.LOCKED, UninstallStage.RESTORING):
            run_doctor(
                doctor_cmd,
                session=session,
                inventory=inventory,
                preflight=True,
            )
            health = inspect_tablet_health(session, inventory)
            validate_health_for_preflight(health, inventory, 0)
            check_no_start_in_flight(session)
            _verify_tx_manifest(session, inventory, tx)
            required_bytes = _measure_restore_bytes(session, str(tx["manifest_dir"]), tx["targets"])
            validate_health_for_preflight(health, inventory, required_bytes)
            _run_restore(session, inventory, tx, verify_manifest=False)
        elif stage == UninstallStage.RESTORED:
            _verify_live_restored_state(session, tx, error_cls=PreflightError)

        if no_activate:
            release_writer_lock(session, writer_id)
            lock_held = False
            return tx, None

        verified = _run_activate(
            session,
            inventory,
            tx,
            writer_id=writer_id,
            doctor_cmd=doctor_cmd,
        )
        lock_held = False
        return tx, verified
    except AmbiguousRemoteError:
        lock_held = False
        raise
    finally:
        if lock_held:
            try:
                release_writer_lock(session, writer_id)
            except TabletError:
                pass


def parse_args(argv: Iterable[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Restore remarkable-doc-links to its verified original tablet installation"
    )
    parser.add_argument("--host", default=DEFAULT_HOST, help=f"tablet host (default: {DEFAULT_HOST})")
    parser.add_argument("--user", default=DEFAULT_USER, help=f"tablet user (default: {DEFAULT_USER})")
    parser.add_argument(
        "--transport",
        choices=["auto", "ssh", "tailscale-ssh"],
        default="auto",
        help="transport preference (default: auto)",
    )
    parser.add_argument(
        "--backup-dir",
        default=None,
        help=f"explicit remote verified backup directory to restore (default: {BASELINE_DIR})",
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
        help="restore and verify files without running /home/root/xovi/start",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="resume an interrupted or unactivated uninstall transaction from verified tablet state",
    )
    parser.add_argument(
        "--retry-activate",
        action="store_true",
        help="with --resume at ACTIVATING, explicitly retry /home/root/xovi/start when xochitl stayed on pre-start PID",
    )
    parser.add_argument(
        "--break-stale-lock",
        action="store_true",
        help="with --resume, override an unverified stale writer.lock after confirming no other writer runs",
    )
    return parser.parse_args(list(argv) if argv is not None else None)


def main(argv: Iterable[str] | None = None) -> int:
    args = parse_args(argv)

    if args.retry_activate and not args.resume:
        raise PreflightError("--retry-activate is only valid with --resume")
    if args.break_stale_lock and not args.resume:
        raise PreflightError("--break-stale-lock is only valid with --resume")
    if args.backup_dir is not None and args.resume:
        raise PreflightError("--backup-dir cannot be combined with --resume")
    if args.no_activate and args.retry_activate:
        raise PreflightError("--no-activate and --retry-activate cannot be combined")

    inventory = ReleaseInventory.load(script_dir())
    doctor_cmd = resolve_doctor_cmd(script_dir(), args.doctor_cmd)
    writer_id = secrets.token_hex(8)
    uninstall_hint = "inspect and run uninstall.py --resume"

    if args.resume:
        session = select_transport(
            args.host,
            args.user,
            args.transport,
            timeout=DEFAULT_TIMEOUT,
            recovery_hint=uninstall_hint,
        )
        tx, health_after = _resume_uninstall(
            session,
            inventory,
            writer_id=writer_id,
            doctor_cmd=doctor_cmd,
            no_activate=args.no_activate,
            retry_activate=args.retry_activate,
            break_stale_lock=args.break_stale_lock,
        )
        if tx["run_id"] == "orphaned-lock":
            print(f"Cleared orphaned uninstall writer lock on {session.target} via {session.transport}")
            return 0
        if args.no_activate:
            print(
                f"Restored remarkable-doc-links files from {tx['manifest_dir']} on {session.target} "
                f"via {session.transport} without activating (transaction {tx['run_id']})"
            )
            print("Run uninstall.py --resume to activate.")
            return 0
        print(f"Resumed and verified remarkable-doc-links uninstall from {tx['manifest_dir']} on {session.target}")
        print(f"Transport: {session.transport}")
        print(f"Doctor: {'bin/doctor' if doctor_cmd is not None else 'built-in'} passed")
        if health_after is not None:
            print(f"xochitl active (pid {health_after.xochitl_pid}), XOVI {health_after.xovi_state}")
        return 0

    manifest_dir, is_baseline = _normalize_manifest_dir(args.backup_dir)
    session = select_transport(
        args.host,
        args.user,
        args.transport,
        timeout=DEFAULT_TIMEOUT,
        recovery_hint=uninstall_hint,
    )
    tx = _build_fresh_plan(
        session,
        inventory,
        manifest_dir=manifest_dir,
        is_baseline=is_baseline,
        doctor_cmd=doctor_cmd,
    )

    acquire_lock(
        session,
        writer_id=writer_id,
        operation="uninstall",
        run_id=str(tx["run_id"]),
        created_at=str(tx["created_at"]),
    )
    lock_held = True
    try:
        if session.exists(TRANSACTION_PATH):
            active_op = peek_active_operation(session)
            if active_op == "install":
                raise LockError(
                    f"An unfinished install transaction appeared before start ({TRANSACTION_PATH}). "
                    "Run install.py --resume or install.py --rollback first."
                )
            raise LockError(
                f"An unfinished uninstall transaction appeared before start ({TRANSACTION_PATH}). "
                "Run uninstall.py --resume to continue recovery."
            )
        check_no_start_in_flight(session)
        _verify_tx_manifest(session, inventory, tx)
        _validate_live_targets_for_restore(session, tx)
        save_transaction(session, tx)
        _run_restore(session, inventory, tx, verify_manifest=False)

        if args.no_activate:
            release_writer_lock(session, writer_id)
            lock_held = False
            print(
                f"Restored remarkable-doc-links files from {tx['manifest_dir']} on {session.target} "
                f"via {session.transport} without activating (transaction {tx['run_id']})"
            )
            print("Run uninstall.py --resume to activate.")
            return 0

        health_after = _run_activate(
            session,
            inventory,
            tx,
            writer_id=writer_id,
            doctor_cmd=doctor_cmd,
        )
        lock_held = False
    except AmbiguousRemoteError:
        lock_held = False
        raise
    finally:
        if lock_held:
            try:
                release_writer_lock(session, writer_id)
            except TabletError:
                pass

    print(f"Restored remarkable-doc-links from {tx['manifest_dir']} on {session.target}")
    print(f"Transport: {session.transport}")
    print(f"Doctor: {'bin/doctor' if doctor_cmd is not None else 'built-in'} passed")
    print(f"xochitl active (pid {health_after.xochitl_pid}), XOVI {health_after.xovi_state}")
    for target in tx["targets"]:
        action = "restored" if target["baseline_existed"] else "removed"
        print(f"- {action}: {target['remote_path']}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except UninstallError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
