#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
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
    INSTALL_LOCK_OPERATIONS,
    INSTALLED_STATE_PATH,
    LOCK_DIR,
    REMOTE_BETTERTOC,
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
    acquire_lock,
    acquire_lock_for_recovery,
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
    sha256_local_file,
    validate_health_for_preflight,
    verify_backup_dir,
    wait_for_broker_pipe_ready,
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


def _release_lock_and_cleanup(session: RemoteSession, tx: dict[str, Any], writer_id: str) -> None:
    staging_dir = str(tx["staging_dir"])
    owner_path = f"{LOCK_DIR}/owner.json"
    session.run_mutating(
        f"rm -rf {shlex.quote(staging_dir)}\n"
        f"rm -f {shlex.quote(TRANSACTION_PATH)}\n"
        f"if [ -f {shlex.quote(owner_path)} ] && grep -q {shlex.quote(writer_id)} {shlex.quote(owner_path)} 2>/dev/null; then\n"
        f"  rm -rf {shlex.quote(LOCK_DIR)}\n"
        "fi"
    )


def _expected_backup_entries(tx: dict[str, Any]) -> dict[str, tuple[bool, str | None]]:
    expected: dict[str, tuple[bool, str | None]] = {}
    for item in list(tx["writes"]) + list(tx["removals"]):
        expected[str(item["remote_path"])] = (bool(item["pre_existed"]), item["pre_sha256"])
    return expected


def _read_baseline_metadata(session: RemoteSession) -> tuple[str | None, str | None, dict[str, Any] | None]:
    manifest_path = f"{BASELINE_DIR}/manifest.json"
    if not session.exists(manifest_path):
        return None, None, None
    manifest_sha = session.sha256_file(manifest_path)
    try:
        parsed = json.loads(session.read_text(manifest_path))
    except (TabletError, json.JSONDecodeError):
        return None, manifest_sha, None
    if not isinstance(parsed, dict):
        return None, manifest_sha, None
    run_id = parsed.get("run_id")
    baseline_run_id = run_id if isinstance(run_id, str) and run_id else None
    return baseline_run_id, manifest_sha, parsed


def _record_tx_installed_state(
    session: RemoteSession,
    inventory: ReleaseInventory,
    tx: dict[str, Any],
) -> None:
    baseline_run_id, baseline_manifest_sha, baseline_manifest = _read_baseline_metadata(session)
    reset = bool(tx.get("baseline_created"))
    updates: dict[str, str | None] = {}
    if (reset or not session.exists(INSTALLED_STATE_PATH)) and baseline_manifest is not None:
        legacy_paths = set(inventory.legacy_files.values())
        files = baseline_manifest.get("files")
        if isinstance(files, list):
            for entry in files:
                if not isinstance(entry, dict):
                    continue
                rpath = entry.get("remote_path")
                if not isinstance(rpath, str):
                    continue
                if rpath == REMOTE_BETTERTOC:
                    updates[rpath] = inventory.pinned_bettertoc["sha256"]
                elif rpath in legacy_paths:
                    updates[rpath] = None
    for item in tx["writes"]:
        updates[str(item["remote_path"])] = str(item["expected_sha256"])
    for item in tx["removals"]:
        updates[str(item["remote_path"])] = None
    record_installed_state(
        session,
        package=inventory.package,
        version=str(tx["package_version"]),
        run_id=str(tx["run_id"]),
        baseline_run_id=baseline_run_id,
        baseline_manifest_sha256=baseline_manifest_sha,
        updates=updates,
        reset=reset,
    )


def _run_staging(
    session: RemoteSession,
    tx: dict[str, Any],
    local_bytes_map: dict[str, bytes],
) -> None:
    tx["stage"] = InstallStage.STAGING.value
    save_transaction(session, tx)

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
    save_transaction(session, tx)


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


def _run_backup(session: RemoteSession, inventory: ReleaseInventory, tx: dict[str, Any]) -> None:
    tx["stage"] = InstallStage.BACKING_UP.value
    save_transaction(session, tx)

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
    expected_entries = _expected_backup_entries(tx)
    required_baseline = required_baseline_paths(inventory)
    verify_backup_dir(session, backup_dir, expected_entries=expected_entries)

    baseline_dir = str(tx["baseline_dir"])
    if session.is_dir(baseline_dir):
        existing_baseline = verify_backup_dir(session, baseline_dir, required_paths=required_baseline)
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
        verify_backup_dir(session, baseline_tmp, expected_entries=expected_entries)
        session.run_mutating(
            f"if [ -e {shlex.quote(baseline_dir)} ] || [ -L {shlex.quote(baseline_dir)} ]; then\n"
            "  echo 'baseline appeared concurrently' >&2\n"
            "  exit 17\n"
            "fi\n"
            f"mv {shlex.quote(baseline_tmp)} {shlex.quote(baseline_dir)}"
        )
        verify_backup_dir(session, baseline_dir, required_paths=required_baseline)
        tx["baseline_created"] = True
        save_transaction(session, tx)

    tx["stage"] = InstallStage.BACKED_UP.value
    save_transaction(session, tx)


def _cleanup_apply_temps(session: RemoteSession, tx: dict[str, Any]) -> None:
    run_id = str(tx["run_id"])
    temps = [f"{item['remote_path']}.doclinks-new.{run_id}" for item in tx["writes"]]
    temps.extend(f"{item['remote_path']}.doclinks-restore.{run_id}" for item in tx["writes"])
    temps.extend(f"{item['remote_path']}.doclinks-restore.{run_id}" for item in tx["removals"])
    cmds = [f"rm -f {shlex.quote(t)}" for t in temps]
    cmds.append(f"rm -rf {shlex.quote(STATE_DIR + '/baseline.tmp.' + run_id)}")
    if cmds:
        session.run_mutating("\n".join(cmds))


def _run_apply(session: RemoteSession, inventory: ReleaseInventory, tx: dict[str, Any]) -> None:
    backup_dir = str(tx["backup_dir"])
    baseline_dir = str(tx["baseline_dir"])
    verify_backup_dir(session, backup_dir, expected_entries=_expected_backup_entries(tx))
    verify_backup_dir(session, baseline_dir, required_paths=required_baseline_paths(inventory))

    if tx["stage"] != InstallStage.APPLYING.value:
        tx["stage"] = InstallStage.APPLYING.value
        save_transaction(session, tx)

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
        remove_file_verified(session, remote_path)

    _verify_live_applied_state(session, tx)
    tx["stage"] = InstallStage.APPLIED.value
    save_transaction(session, tx)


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


def _verify_bettertoc_for_tx(
    session: RemoteSession,
    inventory: ReleaseInventory,
    tx: dict[str, Any],
    *,
    require_pinned: bool,
    error_cls: type[TabletError] = PreflightError,
) -> None:
    pinned_sha = inventory.pinned_bettertoc["sha256"]
    bt_sha = session.sha256_file(REMOTE_BETTERTOC)
    if require_pinned:
        if bt_sha != pinned_sha:
            raise error_cls(
                f"betterToc.qmd sha256 mismatch before activation: got {bt_sha}, expected {pinned_sha}"
            )
        return
    if tx.get("bettertoc_action") == "migrate_to_upstream":
        allowed = {pinned_sha}
        for item in tx["writes"]:
            if item.get("remote_path") == REMOTE_BETTERTOC and item.get("pre_sha256"):
                allowed.add(str(item["pre_sha256"]))
        if bt_sha not in allowed:
            raise error_cls(
                f"betterToc.qmd changed unexpectedly before apply: got {bt_sha}, expected one of {sorted(allowed)}"
            )
        return
    if bt_sha != pinned_sha:
        raise error_cls(
            f"betterToc.qmd sha256 mismatch before apply: got {bt_sha}, expected {pinned_sha}"
        )


def _verify_post_activation(
    session: RemoteSession,
    inventory: ReleaseInventory,
    tx: dict[str, Any],
    *,
    doctor_cmd: Path | None,
    local_payloads: dict[str, LocalPayload] | None = None,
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

    _verify_live_applied_state(session, tx)
    bt_sha = session.sha256_file(REMOTE_BETTERTOC)
    if bt_sha != inventory.pinned_bettertoc["sha256"]:
        raise ActivationError(
            f"betterToc.qmd sha256 mismatch after activation: got {bt_sha}, "
            f"expected {inventory.pinned_bettertoc['sha256']}"
        )

    run_doctor(
        doctor_cmd,
        session=session,
        inventory=inventory,
        preflight=False,
        local_payloads=local_payloads,
    )
    return health


def _run_activate(
    session: RemoteSession,
    inventory: ReleaseInventory,
    tx: dict[str, Any],
    *,
    writer_id: str,
    doctor_cmd: Path | None,
    local_payloads: dict[str, LocalPayload] | None = None,
) -> TabletHealth:
    _verify_live_applied_state(session, tx)
    _verify_bettertoc_for_tx(session, inventory, tx, require_pinned=True, error_cls=ActivationError)
    check_unsafe_qmds_absent(session, inventory.unsafe_qmds, error_cls=ActivationError)
    check_no_start_in_flight(session)

    try:
        run_doctor(
            doctor_cmd,
            session=session,
            inventory=inventory,
            preflight=True,
            local_payloads=local_payloads,
        )
        before_health = inspect_tablet_health(session, inventory)
        validate_health_for_preflight(before_health, inventory, 0)
    except PreflightError as exc:
        raise ActivationError(f"Pre-activation health check failed: {exc}") from exc

    tx["pre_start_pid"] = before_health.xochitl_pid
    tx["stage"] = InstallStage.ACTIVATING.value
    save_transaction(session, tx)

    try:
        session.run_mutating(REMOTE_START_CMD, timeout=90)
    except AmbiguousRemoteError:
        raise
    except TabletError as exc:
        raise ActivationError(f"{REMOTE_START_CMD} failed: {exc}") from exc

    health_after = _verify_post_activation(
        session,
        inventory,
        tx,
        doctor_cmd=doctor_cmd,
        local_payloads=local_payloads,
    )
    _record_tx_installed_state(session, inventory, tx)
    tx["stage"] = InstallStage.VERIFIED.value
    save_transaction(session, tx)
    _release_lock_and_cleanup(session, tx, writer_id)
    return health_after


def _resume_transaction(
    session: RemoteSession,
    inventory: ReleaseInventory,
    *,
    writer_id: str,
    local_payloads: dict[str, LocalPayload],
    local_bytes_map: dict[str, bytes],
    doctor_cmd: Path | None,
    no_activate: bool,
    retry_activate: bool,
    break_stale_lock: bool,
) -> tuple[dict[str, Any], TabletHealth | None]:
    acquire_lock_for_recovery(
        session,
        writer_id=writer_id,
        operation="resume",
        run_id="pending-load",
        created_at=time.strftime("%Y%m%d-%H%M%S"),
        break_stale_lock=break_stale_lock,
        allowed_stale_operations=INSTALL_LOCK_OPERATIONS,
    )
    lock_held = True
    try:
        tx = load_transaction(session, expected_operation="install")
        stage = InstallStage(tx["stage"])

        if stage == InstallStage.VERIFIED:
            _release_lock_and_cleanup(session, tx, writer_id)
            lock_held = False
            return tx, None

        if stage == InstallStage.ACTIVATING:
            if no_activate:
                raise PreflightError(
                    "Cannot use --no-activate on a transaction already in ACTIVATING; "
                    "run --resume to verify or --resume --retry-activate to retry activation."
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
                verified = _verify_post_activation(
                    session,
                    inventory,
                    tx,
                    doctor_cmd=doctor_cmd,
                    local_payloads=local_payloads,
                )
                _record_tx_installed_state(session, inventory, tx)
                tx["stage"] = InstallStage.VERIFIED.value
                save_transaction(session, tx)
                _release_lock_and_cleanup(session, tx, writer_id)
                lock_held = False
                return tx, verified

            if pre_start_pid is not None and health.xochitl_pid != pre_start_pid:
                raise ActivationError(
                    f"xochitl already moved from PID {pre_start_pid} to {health.xochitl_pid} "
                    f"(active={health.xochitl_active}, xovi_state={health.xovi_state}, fw={health.firmware}); "
                    "refusing blind restart. Inspect tablet or run --rollback."
                )

            if not retry_activate:
                raise ActivationError(
                    f"Activation was interrupted while xochitl is still on PID {pre_start_pid}; "
                    "refusing blind restart. Re-run with --resume --retry-activate to retry /home/root/xovi/start, "
                    "or run --rollback to restore pre-install files."
                )

            check_no_start_in_flight(session)
            verified = _run_activate(
                session,
                inventory,
                tx,
                writer_id=writer_id,
                doctor_cmd=doctor_cmd,
                local_payloads=local_payloads,
            )
            lock_held = False
            return tx, verified

        if stage in (
            InstallStage.LOCKED,
            InstallStage.STAGING,
            InstallStage.STAGED,
            InstallStage.BACKING_UP,
            InstallStage.BACKED_UP,
            InstallStage.APPLYING,
        ):
            run_doctor(
                doctor_cmd,
                session=session,
                inventory=inventory,
                preflight=True,
                local_payloads=local_payloads,
            )
            health = inspect_tablet_health(session, inventory)
            total_bytes = sum(int(item.get("size_bytes", 0)) for item in tx["writes"])
            validate_health_for_preflight(health, inventory, total_bytes)
            _verify_bettertoc_for_tx(session, inventory, tx, require_pinned=False, error_cls=PreflightError)

        if stage in (InstallStage.LOCKED, InstallStage.STAGING):
            _run_staging(session, tx, local_bytes_map)
            _run_backup(session, inventory, tx)
            _run_apply(session, inventory, tx)
        elif stage in (InstallStage.STAGED, InstallStage.BACKING_UP):
            for item in tx["writes"]:
                if session.sha256_file(str(item["staged_path"])) != str(item["expected_sha256"]):
                    _run_staging(session, tx, local_bytes_map)
                    break
            _run_backup(session, inventory, tx)
            _run_apply(session, inventory, tx)
        elif stage in (InstallStage.BACKED_UP, InstallStage.APPLYING):
            _run_apply(session, inventory, tx)
        elif stage == InstallStage.APPLIED:
            _verify_live_applied_state(session, tx)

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
            local_payloads=local_payloads,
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


def _validate_live_targets_for_rollback(session: RemoteSession, tx: dict[str, Any]) -> None:
    for item in tx["writes"]:
        remote_path = str(item["remote_path"])
        pre_existed = bool(item["pre_existed"])
        pre_sha = item["pre_sha256"]
        expected_sha = str(item["expected_sha256"])
        live_sha = session.sha256_file(remote_path)
        if pre_existed:
            if live_sha not in (pre_sha, expected_sha):
                raise PreflightError(
                    f"Live file {remote_path} was modified externally after install "
                    f"(got {live_sha}, expected pre-run {pre_sha} or installed {expected_sha}); "
                    "refusing to overwrite unrecognized edits during rollback"
                )
        else:
            if live_sha is not None and live_sha != expected_sha:
                raise PreflightError(
                    f"Live file {remote_path} was modified externally after install "
                    f"(got {live_sha}, expected absent or installed {expected_sha}); "
                    "refusing to delete unrecognized file during rollback"
                )

    for item in tx["removals"]:
        remote_path = str(item["remote_path"])
        pre_sha = item["pre_sha256"]
        live_sha = session.sha256_file(remote_path)
        if live_sha is not None and live_sha != pre_sha:
            raise PreflightError(
                f"Legacy path {remote_path} was modified externally after install "
                f"(got {live_sha}, expected absent or pre-run {pre_sha}); "
                "refusing to overwrite unrecognized file during rollback"
            )


def _rollback_transaction(
    session: RemoteSession,
    inventory: ReleaseInventory,
    *,
    writer_id: str,
    doctor_cmd: Path | None,
    retry_activate: bool,
    break_stale_lock: bool,
) -> dict[str, Any]:
    acquire_lock_for_recovery(
        session,
        writer_id=writer_id,
        operation="rollback",
        run_id="pending-load",
        created_at=time.strftime("%Y%m%d-%H%M%S"),
        break_stale_lock=break_stale_lock,
        allowed_stale_operations=INSTALL_LOCK_OPERATIONS,
    )
    lock_held = True
    try:
        if not session.exists(TRANSACTION_PATH):
            release_writer_lock(session, writer_id)
            lock_held = False
            return {
                "run_id": "orphaned-lock",
                "backup_dir": "(none; lock cleared before transaction start)",
            }

        tx = load_transaction(session, expected_operation="install")
        run_id = str(tx["run_id"])
        stage = str(tx["stage"])
        if stage == InstallStage.VERIFIED.value:
            raise PreflightError(
                "Transaction is already VERIFIED; run --resume to finish cleanup or uninstall.py to uninstall."
            )

        if stage == InstallStage.ACTIVATING.value or tx.get("rollback_pre_start_pid") is not None:
            check_no_start_in_flight(session)

        if stage in LIVE_MUTATION_STAGES:
            backup_dir = str(tx["backup_dir"])
            verify_backup_dir(session, backup_dir, expected_entries=_expected_backup_entries(tx))
            _validate_live_targets_for_rollback(session, tx)

        _cleanup_apply_temps(session, tx)

        if stage in LIVE_MUTATION_STAGES:
            backup_dir = str(tx["backup_dir"])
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
                    restore_file_atomically(session, backup_file, remote_path, str(pre_sha), tmp_restore)
                else:
                    if session.sha256_file(remote_path) is not None:
                        remove_file_verified(session, remote_path)

        if stage == InstallStage.ACTIVATING.value:
            health = inspect_tablet_health(session, inventory)
            pre_start_pid = tx.get("pre_start_pid")
            rb_pre_pid = tx.get("rollback_pre_start_pid")
            if rb_pre_pid is not None:
                if (
                    health.xochitl_active
                    and health.xochitl_pid > 0
                    and health.xochitl_pid != rb_pre_pid
                    and health.xovi_state == "injected"
                    and (not health.broker_present or health.xovi_mb_pipe)
                    and not health.unsafe_qmds_present
                ):
                    run_doctor(
                        doctor_cmd,
                        session=session,
                        inventory=inventory,
                        preflight=True,
                    )
                elif health.xochitl_pid == rb_pre_pid:
                    if not retry_activate:
                        raise ActivationError(
                            f"Rollback restart was interrupted while xochitl stayed on PID {rb_pre_pid}; "
                            "refusing blind restart. Inspect tablet and pass --rollback --retry-activate to retry."
                        )
                    check_no_start_in_flight(session)
                    check_unsafe_qmds_absent(session, inventory.unsafe_qmds, error_cls=ActivationError)
                    session.run_mutating(REMOTE_START_CMD, timeout=90)
                    after = wait_for_broker_pipe_ready(
                        session, inventory, inspect_tablet_health(session, inventory)
                    )
                    if (
                        not after.xochitl_active
                        or after.xochitl_pid <= 0
                        or after.xochitl_pid == rb_pre_pid
                        or after.xovi_state != "injected"
                        or (after.broker_present and not after.xovi_mb_pipe)
                    ):
                        raise ActivationError(
                            f"Rollback restart failed health check (active={after.xochitl_active}, "
                            f"pid={after.xochitl_pid}, prev_pid={rb_pre_pid}, xovi={after.xovi_state})"
                        )
                    run_doctor(
                        doctor_cmd,
                        session=session,
                        inventory=inventory,
                        preflight=True,
                    )
                else:
                    raise ActivationError(
                        f"xochitl moved from rollback pre-start PID {rb_pre_pid} to unhealthy PID {health.xochitl_pid} "
                        f"(active={health.xochitl_active}, xovi_state={health.xovi_state}); refusing blind restart."
                    )
            elif (
                not health.xochitl_active
                or (pre_start_pid is not None and health.xochitl_pid != pre_start_pid)
                or health.xovi_state != "injected"
            ):
                check_no_start_in_flight(session)
                check_unsafe_qmds_absent(session, inventory.unsafe_qmds, error_cls=ActivationError)
                prev_pid = health.xochitl_pid
                tx["rollback_pre_start_pid"] = prev_pid
                save_transaction(session, tx)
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
                    session=session,
                    inventory=inventory,
                    preflight=True,
                )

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
            session.run_mutating(
                f"rm -rf {shlex.quote(baseline_dir)}\n"
                f"rm -f {shlex.quote(INSTALLED_STATE_PATH)}"
            )

        _release_lock_and_cleanup(session, tx, writer_id)
        lock_held = False
        return tx
    except AmbiguousRemoteError:
        lock_held = False
        raise
    finally:
        if lock_held:
            try:
                release_writer_lock(session, writer_id)
            except TabletError:
                pass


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
        active_op = peek_active_operation(session)
        if active_op == "uninstall":
            raise LockError(
                f"An active writer lock or unfinished uninstall transaction already exists on the tablet "
                f"({LOCK_DIR} / {TRANSACTION_PATH}). Run uninstall.py --resume to finish recovery."
            )
        raise LockError(
            f"An active writer lock or unfinished transaction already exists on the tablet "
            f"({LOCK_DIR} / {TRANSACTION_PATH}). Run --resume to continue or --rollback to revert."
        )

    run_doctor(
        doctor_cmd,
        session=session,
        inventory=inventory,
        preflight=True,
        local_payloads=local_payloads,
    )

    health = inspect_tablet_health(session, inventory)
    total_payload_bytes = sum(p.size_bytes for p in local_payloads.values())
    if upstream_bettertoc_payload is not None:
        total_payload_bytes += upstream_bettertoc_payload.size_bytes
    warnings = validate_health_for_preflight(health, inventory, total_payload_bytes)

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
        verify_backup_dir(session, BASELINE_DIR, required_paths=required_baseline_paths(inventory))
    if session.exists(INSTALLED_STATE_PATH):
        load_installed_state(session)

    timestamp = time.strftime("%Y%m%d-%H%M%S")
    run_id = f"{timestamp}-{secrets.token_hex(4)}"
    staging_dir = f"{STAGING_ROOT}/{run_id}"
    backup_dir = f"{BACKUP_ROOT}/{run_id}"

    for item in writes_plan:
        item["staged_path"] = f"{staging_dir}/files/{item['name']}"

    tx: dict[str, Any] = {
        "schema_version": 1,
        "operation": "install",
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
        help="with --resume or --rollback at ACTIVATING, explicitly retry /home/root/xovi/start when xochitl stayed on pre-start PID",
    )
    parser.add_argument(
        "--break-stale-lock",
        action="store_true",
        help="with --resume or --rollback, override an unverified stale writer.lock after confirming no other installer runs",
    )
    return parser.parse_args(list(argv) if argv is not None else None)


def main(argv: Iterable[str] | None = None) -> int:
    args = parse_args(argv)

    if args.resume and args.rollback:
        raise PreflightError("--resume and --rollback cannot be combined")
    if args.retry_activate and not (args.resume or args.rollback):
        raise PreflightError("--retry-activate is only valid with --resume or --rollback")
    if args.break_stale_lock and not (args.resume or args.rollback):
        raise PreflightError("--break-stale-lock is only valid with --resume or --rollback")
    if args.no_activate and args.rollback:
        raise PreflightError("--no-activate and --rollback cannot be combined")
    if args.no_activate and args.retry_activate:
        raise PreflightError("--no-activate and --retry-activate cannot be combined")

    inventory = ReleaseInventory.load(script_dir())
    doctor_cmd = resolve_doctor_cmd(script_dir(), args.doctor_cmd)
    writer_id = secrets.token_hex(8)

    if args.rollback:
        session = select_transport(args.host, args.user, args.transport, timeout=DEFAULT_TIMEOUT)
        tx = _rollback_transaction(
            session,
            inventory,
            writer_id=writer_id,
            doctor_cmd=doctor_cmd,
            retry_activate=args.retry_activate,
            break_stale_lock=args.break_stale_lock,
        )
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
            writer_id=writer_id,
            local_payloads=local_payloads,
            local_bytes_map=local_bytes_map,
            doctor_cmd=doctor_cmd,
            no_activate=args.no_activate,
            retry_activate=args.retry_activate,
            break_stale_lock=args.break_stale_lock,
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
            print(f"Doctor: {'bin/doctor' if doctor_cmd is not None else 'built-in'} passed")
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

    acquire_lock(
        session,
        writer_id=writer_id,
        operation="install",
        run_id=str(tx["run_id"]),
        created_at=str(tx["created_at"]),
    )
    lock_held = True
    try:
        if session.exists(TRANSACTION_PATH):
            active_op = peek_active_operation(session)
            if active_op == "uninstall":
                raise LockError(
                    f"An unfinished uninstall transaction appeared before start ({TRANSACTION_PATH}). "
                    "Run uninstall.py --resume to finish recovery."
                )
            raise LockError(
                f"An unfinished install transaction appeared before start ({TRANSACTION_PATH}). "
                "Run --resume to continue or --rollback to revert."
            )
        save_transaction(session, tx)
        _run_staging(session, tx, plan_bytes)
        _run_backup(session, inventory, tx)
        _run_apply(session, inventory, tx)

        if args.no_activate:
            release_writer_lock(session, writer_id)
            lock_held = False
            print(
                f"Applied remarkable-doc-links {tx['package_version']} to {session.target} "
                f"via {session.transport} without activating (transaction {tx['run_id']})"
            )
            print(f"Backup saved on tablet: {tx['backup_dir']}")
            print("Run with --resume to activate or --rollback to revert.")
            return 0

        health_after = _run_activate(
            session,
            inventory,
            tx,
            writer_id=writer_id,
            doctor_cmd=doctor_cmd,
            local_payloads=local_payloads,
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

    print(f"Installed remarkable-doc-links {tx['package_version']} to {session.target}")
    print(f"Transport: {session.transport}")
    print(f"Backup saved on tablet: {tx['backup_dir']}")
    print(f"Doctor: {'bin/doctor' if doctor_cmd is not None else 'built-in'} passed")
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
