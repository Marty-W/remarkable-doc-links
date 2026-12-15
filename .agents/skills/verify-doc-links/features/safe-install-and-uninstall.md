# Safe install and uninstall

Safe install and uninstall deploy `remarkable-doc-links` onto the Paper Pro through a single-writer staged transaction with verified backups, pre/post health checks, crash recovery (`--resume`, `--rollback`, `--no-activate`, `--retry-activate`), and fail-closed baseline restoration via `uninstall.py`.

## Sub-features

- `install-preflight-and-lock` locks one transport (`ssh` or `tailscale-ssh`) before mutation, checks firmware `3.26.0.68`, `aarch64`, disk space, active `xochitl`, absence of `openDocumentListener.qmd` and `floating.qmd`, pinned `betterToc.qmd`, and acquires `/home/root/.local/share/remarkable-doc-links/state/writer.lock`.
- `install-stage-backup-apply` verifies staged payload hashes, saves verified per-run backups and immutable first-install `state/baseline/`, atomically swaps live QMDs, migrates only recognized legacy files, and supports `--no-activate` before `/home/root/xovi/start`.
- `install-crash-recovery` halts cleanly on interrupted or ambiguous remote replies and converges via `--resume`, `--rollback`, `--retry-activate` (when `xochitl` kept its pre-start PID), or `--break-stale-lock` without replaying completed writes or double-restarting `xochitl`.
- `uninstall-baseline-restore` restores strictly from verified `state/baseline/manifest.json` (or an explicit `--backup-dir`), aborts with zero live changes if any backup or post-install live file is tampered, preserves notebooks, `links.rm`, `links-journal.conf`, and `backups/`, and verifies post-activation health before clearing state.

## How to get to it (user POV)

- Offline: run `tests/doc-links-install-test.sh` and `tests/doc-links-uninstall-test.sh` (or the full `tests/doc-links-test.sh`) from the repository root.
- Live install: run `~/coding/remarkable/bin/doctor`, then `python3 install.py` (with optional `--host`, `--transport`, `--no-activate`, `--resume`, `--rollback`, `--retry-activate`).
- Live restore: run `python3 uninstall.py` (with optional `--host`, `--transport`, `--no-activate`, `--resume`, `--retry-activate`, `--backup-dir`).

## Driving it with verify-doc-links

Preconditions:

- Offline: `python3` and `bash` are installed; no live tablet access is required.
- Live: offline suites passed, `~/coding/remarkable/bin/doctor` exits `0` (or fails only on stale monorepo QMD hashes while all core safety invariants pass) and `floating.qmd` is confirmed `absent`, and no other tablet writer is running.

- **Run fake-SSH installer test suite offline.** Run `tests/doc-links-install-test.sh | tee "${EVIDENCE_DIR}/install-offline.log"`. Exit code is `0` and stdout ends with `ok    all doc-links safe installer offline tests passed` after covering preflight denials, lock contention, interrupt/ambiguous recovery, transport pinning, legacy migration, `--no-activate`, and standalone built-in doctor checks.
- **Run fake-SSH uninstaller test suite offline.** Run `tests/doc-links-uninstall-test.sh | tee "${EVIDENCE_DIR}/uninstall-offline.log"`. Exit code is `0` and stdout ends with `ok    all doc-links safe uninstaller offline tests passed` after covering baseline restoration, tamper rejection, live-edit protection, `--backup-dir`, cross-operation guards, and recovery.
- **Run live pre-change doctor check.** Run `doctor_rc=0; ~/coding/remarkable/bin/doctor >"${EVIDENCE_DIR}/doctor-pre.log" 2>&1 || doctor_rc=$?; cat "${EVIDENCE_DIR}/doctor-pre.log"; echo "doctor_rc=${doctor_rc}"`. **Check `doctor_rc` first:** if `doctor_rc` is `75`, stop immediately with zero further SSH calls, skip stream cleanup, and record live install as skipped/unverified. Only when `doctor_rc -ne 75`, extract `TABLET_HOST` and check `floating.qmd` (`TABLET_HOST=$(sed -n 's/^tablet via //p' "${EVIDENCE_DIR}/doctor-pre.log" | head -n 1); test -n "${TABLET_HOST}"; ssh -o BatchMode=yes "${TABLET_HOST}" 'if test -e /home/root/xovi/exthome/qt-resource-rebuilder/floating.qmd || test -L /home/root/xovi/exthome/qt-resource-rebuilder/floating.qmd; then echo present; else echo absent; fi' | tee "${EVIDENCE_DIR}/floating-pre.log"`). Confirm `firmware 3.26.0.68`, `rootfs < 95%`, `xochitl active`, `openDocumentListener.qmd absent`, and `floating.qmd` `absent`.
- **Deploy via staged installer.** Omit `--doctor-cmd` so `install.py` runs its built-in doctor against this repo's `inputs.json` and `files/*.qmd`. Run `python3 install.py --host "${TABLET_HOST}" 2>&1 | tee "${EVIDENCE_DIR}/install-live.log"`. Exit code is `0`, stdout prints `Installed remarkable-doc-links ...`, `Doctor: built-in passed`, and `xochitl active (pid ...), XOVI injected`.
- **Verify deployed hashes and post-change health.** Run `sha256sum files/docLinks.qmd files/linkToDocumentFromSelection.qmd >"${EVIDENCE_DIR}/local-sha256.log"` and `ssh -o BatchMode=yes "${TABLET_HOST}" 'sha256sum /home/root/xovi/exthome/qt-resource-rebuilder/betterToc.qmd /home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd /home/root/xovi/exthome/qt-resource-rebuilder/linkToDocumentFromSelection.qmd' >"${EVIDENCE_DIR}/tablet-sha256.log"`, then run `doctor_rc=0; ~/coding/remarkable/bin/doctor >"${EVIDENCE_DIR}/doctor-post.log" 2>&1 || doctor_rc=$?; cat "${EVIDENCE_DIR}/doctor-post.log"; echo "doctor_rc=${doctor_rc}"`. Tablet hashes match local `files/*.qmd` and `inputs.json`'s pinned `betterToc.qmd`, `doctor-pre.log` remains intact alongside `doctor-post.log`, and all core doctor invariants pass.
- **Restore baseline when testing uninstall.** Run `python3 uninstall.py --host "${TABLET_HOST}" 2>&1 | tee "${EVIDENCE_DIR}/uninstall-live.log"`. Exit code is `0`, stdout prints `Restored remarkable-doc-links from /home/root/.local/share/remarkable-doc-links/state/baseline`, `Doctor: built-in passed`, and `xochitl active (pid ...), XOVI injected`.

## Gotchas

- Never pass `~/coding/remarkable/bin/doctor` via `--doctor-cmd` when running standalone `remarkable-doc-links` unless that script accepts `--preflight --transport` and compares against this repo's `files/`; otherwise `install.py` and `uninstall.py` fail on CLI flags or stale monorepo hashes.
- Do not combine `--no-activate` with `--retry-activate`; both scripts reject that combination.
- On an `AmbiguousRemoteError` during `ACTIVATING`, `xochitl` may already have restarted or stayed on its pre-start PID. Run `--resume` first; it refuses a blind restart if the PID is unchanged and tells you when `--retry-activate` (or `--rollback` for install) is required.
- Never manually `rm` live QMDs in `/home/root/xovi/exthome/qt-resource-rebuilder/` to undo an install; manual edits cause `uninstall.py` to detect post-install live tampering and abort fail-closed.
- `uninstall.py` has no `--rollback` flag; interrupted uninstalls recover with `python3 uninstall.py --host "${TABLET_HOST}" --resume`.
