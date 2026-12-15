---
name: verify-doc-links
description: Verify remarkable-doc-links changes offline (QMD patch verification, Qt 6 Quick harness, Node navigation tests, release packaging, fake-SSH install/uninstall) and on the live reMarkable Paper Pro tablet (bin/doctor, install.py, bin/stream, /screenshot). Invoke after editing QMD patches, installer/uninstaller code, packaging, or before shipping any build slice.
---

# Verify remarkable-doc-links

Run offline verification first on every build slice. Proceed to live Paper Pro tablet verification only after all offline checks pass. For feature-by-feature test steps and proof criteria, read [features/README.md](features/README.md).

## Surfaces and isolation

- **Offline surface:** `verify_patches.py` (QMD patch applier), `tests/doc-links-test.sh` (compiles and runs the Qt 6 Quick harness `tests/doc-links-harness.cpp`, runs Node navigation tests `tests/doc-links-navigation.test.mjs`, checks `package_release.py --no-archives`, and invokes fake-SSH install/uninstall suites `tests/doc-links-install-test.sh` and `tests/doc-links-uninstall-test.sh`). Every offline command isolates temporary state in its own `mktemp -d` or caller-provided scratch directory, so offline runs are safe in parallel.
- **Live tablet surface:** reMarkable Paper Pro (`imx8mm-ferrari`, `aarch64`, firmware `3.26.0.68`, tethered XOVI only, never boot-time XOVI). Strictly **single-writer**. `install.py` and `uninstall.py` enforce `/home/root/.local/share/remarkable-doc-links/state/writer.lock`. Never overlap tablet writers (`install.py`, `uninstall.py`, `/home/root/xovi/start`) or double-drive `bin/stream`. Parallel read-only checks (`bin/doctor`, `sha256sum`, `journalctl`) are safe.

## Launch

### Offline prerequisites

Confirm these tools are available from the `remarkable-doc-links` repository root:

- `python3`, `node`, `g++`, `pkg-config`
- Qt 6 development packages: `Qt6Core`, `Qt6Gui` (including QtGui private headers), `Qt6Network`, `Qt6Qml`, `Qt6Quick`, `moc` (`moc`, `/usr/lib/qt6/moc`, or `moc-qt6`), and the `FolderListModel` QML module

### Offline commands (run from repo root)

Create a disposable scratch directory and a separate evidence directory outside the repo:

```bash
set -o pipefail
RUN_ID=$(date +%Y%m%d-%H%M%S)-$$
EVIDENCE_DIR="/tmp/verify-doc-links-${RUN_ID}"
SCRATCH_DIR=$(mktemp -d "/tmp/verify-doc-links-scratch-${RUN_ID}.XXXXXX")
mkdir -p "$EVIDENCE_DIR"
```

Run the full offline suite:

```bash
tests/doc-links-test.sh 2>&1 | tee "${EVIDENCE_DIR}/offline-suite.log"
```

`tests/doc-links-test.sh` is ready and passed when it exits `0` and prints `ok` summaries for retired-file checks, `verify_patches.py`, negative patch checks, the Qt 6 harness (`All doc-links preservation, tracking, and librarian creation checks passed.`), `node --test`, packaging checks, `tests/doc-links-install-test.sh`, and `tests/doc-links-uninstall-test.sh`.

Run individual offline seams when iterating on one area:

```bash
python3 verify_patches.py --emit-dir "${SCRATCH_DIR}/patched-qml"
DOC_LINKS_PATCHED_QML_DIR="${SCRATCH_DIR}/patched-qml" node --test tests/doc-links-navigation.test.mjs
tests/doc-links-install-test.sh
tests/doc-links-uninstall-test.sh
python3 package_release.py --no-archives --dist-dir "${SCRATCH_DIR}/dist"
```

### Live tablet launch (only after offline checks pass)

1. Run the pre-change doctor check writing `DOCTOR_LOG="${EVIDENCE_DIR}/doctor-pre.log"` (see **Doctor**) and initialize `STREAM_STARTED=0`. On exit `75`, stop cleanly right here with zero further SSH calls and skip stream teardown in **Cleanup**. Otherwise capture `TABLET_HOST` from `doctor-pre.log` and confirm `floating.qmd` is absent.
2. Deploy from the repo root via `install.py` targeting `"${TABLET_HOST}"` (uses single-writer locking, staged backup, built-in pre/post doctor against this repo's `inputs.json` and `files/*.qmd`, and `/home/root/xovi/start`):

```bash
python3 install.py --host "${TABLET_HOST}" 2>&1 | tee "${EVIDENCE_DIR}/install.log"
```

Useful `install.py` flags:

- `--host <host>` (default `remarkable`), `--transport auto|ssh|tailscale-ssh`
- `--no-activate`: stage, back up, and apply live files without running `/home/root/xovi/start`
- `--resume`: finish an interrupted or `--no-activate` transaction from verified tablet state
- `--rollback`: revert an interrupted or unactivated install from its verified backup
- `--retry-activate`: pair with `--resume` or `--rollback` at `ACTIVATING` when `xochitl` stayed on its pre-start PID
- `--break-stale-lock`: pair with `--resume` or `--rollback` only after confirming no other writer runs

3. Run the post-change doctor check writing a separate `DOCTOR_LOG="${EVIDENCE_DIR}/doctor-post.log"` (so `doctor-pre.log` is preserved) and confirm deployed QMD `sha256sum` values on `"${TABLET_HOST}"` match local `files/*.qmd` and `inputs.json` (see **Doctor**).
4. Start the tailnet screen stream for visual capture and mark `STREAM_STARTED=1` on success:

```bash
~/coding/remarkable/bin/stream on "${TABLET_HOST}" 2>&1 | tee "${EVIDENCE_DIR}/stream-on.log" && STREAM_STARTED=1
```

`bin/stream on` starts `gomarkablestream` strictly bound to `127.0.0.1:2001` (reachable over Tailscale at `https://100.90.26.11:2001`), verifies loopback-only binding, and confirms `/login` succeeds. It is ready when stdout prints `streaming at https://100.90.26.11:2001 ...` and exits `0`. It exits `75` if unreachable and `1` if the bind widens past loopback or login fails.

## Doctor

Run the read-only tablet health check before (`DOCTOR_LOG="${EVIDENCE_DIR}/doctor-pre.log"`) and after (`DOCTOR_LOG="${EVIDENCE_DIR}/doctor-post.log"`) every live change:

```bash
DOCTOR_LOG="${DOCTOR_LOG:-${EVIDENCE_DIR}/doctor-pre.log}"
doctor_rc=0
~/coding/remarkable/bin/doctor >"${DOCTOR_LOG}" 2>&1 || doctor_rc=$?
cat "${DOCTOR_LOG}"
echo "doctor_rc=${doctor_rc}"
```

Exact exit codes of `~/coding/remarkable/bin/doctor` (default host order: `remarkable`, then `remarkable-usb`):

- `0`: all checks passed.
- `75`: tablet unreachable (`tablet unreachable via: remarkable remarkable-usb`). **Stop cleanly immediately. Do not run the `floating.qmd` check, `bin/stream`, or any other SSH command.** Report live checks as skipped/unverified because the tablet was unreachable.
- `1`: one or more checks failed. Inspect every `FAIL` line before deciding whether to stop.

### Required safety invariants

Every live check or XOVI activation requires all of these core invariants to pass. Never ignore a failure on any of them:

- `firmware 3.26.0.68`
- `rootfs < 95%` (and `/home/root < 95%` in built-in doctor)
- `xochitl active`
- `landmine openDocumentListener.qmd absent`
- `floating.qmd` absent in `/home/root/xovi/exthome/qt-resource-rebuilder/`
- `XOVI injected` (or `stock` before activation)
- `/run/xovi-mb is a pipe` whenever XOVI is injected (and `xovi-message-broker.so` is installed)

`~/coding/remarkable/bin/doctor` on `main` checks `openDocumentListener.qmd` but does not check `floating.qmd`. Only when `doctor_rc -ne 75`, capture `TABLET_HOST` from `tablet via <host>` and run this single read-only check confirming `absent`:

```bash
if [[ $doctor_rc -ne 75 ]]; then
  TABLET_HOST=$(sed -n 's/^tablet via //p' "${DOCTOR_LOG}" | head -n 1)
  test -n "${TABLET_HOST}"
  ssh -o BatchMode=yes "${TABLET_HOST}" 'if test -e /home/root/xovi/exthome/qt-resource-rebuilder/floating.qmd || test -L /home/root/xovi/exthome/qt-resource-rebuilder/floating.qmd; then echo present; else echo absent; fi'
fi
```

### QMD hash check nuance

`~/coding/remarkable/bin/doctor` compares tablet QMD hashes against `~/coding/remarkable/plugins/doc-links/files/`. When `~/coding/remarkable` is on `main` or differs from this standalone `remarkable-doc-links` branch, `~/coding/remarkable/bin/doctor` can exit `1` solely on its QMD hash lines while every core tablet safety invariant passed.

- In standalone `remarkable-doc-links`, omit `--doctor-cmd` when calling `install.py` and `uninstall.py` so they run their built-in doctor against this repo's `inputs.json` and `files/*.qmd`. Never pass `~/coding/remarkable/bin/doctor` via `--doctor-cmd` unless that script supports `--preflight --transport` and matches this repo's `files/`.
- For read-only verification of deployed QMD bytes, compare tablet hashes on `"${TABLET_HOST}"` directly against local `files/*.qmd` and the pinned `betterToc.qmd` sha256 in `inputs.json`:

```bash
sha256sum files/docLinks.qmd files/linkToDocumentFromSelection.qmd
ssh -o BatchMode=yes "${TABLET_HOST}" 'sha256sum /home/root/xovi/exthome/qt-resource-rebuilder/betterToc.qmd /home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd /home/root/xovi/exthome/qt-resource-rebuilder/linkToDocumentFromSelection.qmd'
```

## Drive

### Offline driving

Run `tests/doc-links-test.sh` or the seam commands under **Launch**, then follow the feature-specific entry in [features/README.md](features/README.md) for the area changed:

- Patch integrity and packaging: [features/qmd-patch-integrity.md](features/qmd-patch-integrity.md)
- Selection linking, `links.rm` journaled storage, inline markers, and move tracking: [features/selection-links-and-markers.md](features/selection-links-and-markers.md)
- Create linked note via `xovi-message-broker` + `rm-librarian`: [features/create-linked-note.md](features/create-linked-note.md)
- Marker navigation, Back chip, Last document, and sidebar editing: [features/navigation-and-sidebar.md](features/navigation-and-sidebar.md)
- Staged install, recovery, and baseline uninstall: [features/safe-install-and-uninstall.md](features/safe-install-and-uninstall.md)

### Live driving and hands-on boundary

Live tablet gestures (lasso selection, tapping inline markers, tapping the Back chip, opening the Better ToC sidebar) require Martin's hands on the Paper Pro. Coordinate one mapped feature at a time:

1. Capture a before-action screenshot with `.agents/skills/verify-doc-links/scripts/capture-screenshot.sh "${EVIDENCE_DIR}/<feature>-before.png"`.
2. Ask Martin to perform the exact user gesture listed in the feature file.
3. Capture an after-action screenshot with `.agents/skills/verify-doc-links/scripts/capture-screenshot.sh "${EVIDENCE_DIR}/<feature>-after.png"`.
4. Check `xochitl` logs on the tablet for QML or runtime errors (the tablet runs BusyBox, so use `head -n`, `sed -n`, and avoid GNU-only flags):

```bash
ssh -o BatchMode=yes "${TABLET_HOST}" 'journalctl -u xochitl -n 80 --no-pager' | tee "${EVIDENCE_DIR}/xochitl-journal.log"
```

## Evidence

Store all proof artifacts in a caller-named directory outside the repository, defaulting to `/tmp/verify-doc-links-<run_id>/`.

### Required offline proof

- Exact command run, exit code, and `ok` summary lines for `verify_patches.py`, the Qt 6 harness, `tests/doc-links-navigation.test.mjs`, `package_release.py --no-archives`, `tests/doc-links-install-test.sh`, and `tests/doc-links-uninstall-test.sh`.

### Required live proof

- Pre- and post-change `~/coding/remarkable/bin/doctor` output (plus the `floating.qmd` check), or an explicit exit-75 unreachable record.
- Local vs deployed `sha256sum` comparison for `files/docLinks.qmd`, `files/linkToDocumentFromSelection.qmd`, and pinned `betterToc.qmd` from `inputs.json`.
- Active `xochitl` PID, XOVI presence in `/proc/<pid>/maps`, and `/run/xovi-mb` pipe status.
- Before and after `/screenshot` PNG file paths and byte sizes from `capture-screenshot.sh`.
- Relevant `journalctl -u xochitl` excerpt confirming zero QML load or runtime errors.

### Proof standards

- Exercise the real patched QML and real tablet state. Never rely on exit code `0` alone without inspecting stdout summary lines, hashes, and saved PNGs.
- Never print secrets (`~/.config/remarkable/stream.env`, bearer tokens, `xochitl.conf`, or SSH private keys) into logs, terminal output, or reports.
- Never report an exit-75 unreachable tablet as passed. Record live checks explicitly as skipped/unverified.

## Cleanup

Run cleanup after every verification run, including failed runs:

1. Stop the live tablet stream ONLY if this run started it (`STREAM_STARTED=1`), and verify `gomarkablestream` is inactive (skip completely when live verification stopped on exit `75` or never ran `bin/stream on`, making zero SSH calls):

```bash
if [[ ${STREAM_STARTED:-0} -eq 1 ]]; then
  ~/coding/remarkable/bin/stream off "${TABLET_HOST}"
  ~/coding/remarkable/bin/stream status "${TABLET_HOST}" || true
fi
```

`bin/stream status` prints `gomarkablestream inactive` and exits `1` when stopped (or `75` if unreachable). Confirm the output reads `gomarkablestream inactive`. Never kill processes by name on the tablet; stop only `gomarkablestream` through `bin/stream off`.

2. Remove temporary scratch directories while keeping the evidence directory intact:

```bash
rm -rf "${SCRATCH_DIR}"
ls -la "${EVIDENCE_DIR}"
```

Confirm every recorded proof file still exists under `${EVIDENCE_DIR}` after cleanup.

3. To revert a live test install back to the pre-first-install baseline, run the verified uninstaller rather than removing QMDs by hand:

```bash
python3 uninstall.py --host "${TABLET_HOST}"
```

## Helpers

### `.agents/skills/verify-doc-links/scripts/capture-screenshot.sh`

Executable bash helper that authenticates against `goMarkableStream`, downloads `/screenshot`, verifies a complete decodable PNG via ImageMagick's PNG decoder (`magick "png:<tmp>" null:`), and atomically writes the file.

- **Invocation:** `.agents/skills/verify-doc-links/scripts/capture-screenshot.sh <output-png-path>`
- **Environment variables:**
  - `STREAM_URL` (default `https://100.90.26.11:2001`)
  - `STREAM_LOGIN_FILE` (default `$HOME/.config/remarkable/stream.env`)
- **Output:** prints `<output-png-path> (<bytes> bytes)` on success.
- **Exit codes:** `0` on verified decodable PNG capture; `1` on bad arguments (including an existing directory or trailing `/`), missing tools (`curl`, `jq`, `magick`, etc.), missing/incomplete login file, login failure (10 s timeout), HTTP error, screenshot timeout (25 s), empty body, truncated/corrupt PNG, or non-PNG payload. Leaves no partial file at `<output-png-path>` on failure.
- **Secret handling:** reads `stream.env` directly via `jq` stdin (`< "$login_file"`), pipes the login JSON via bash builtin `printf` into curl `--data-binary @-`, and passes the bearer token via curl `-K -` stdin config so credentials and tokens never appear in any child process `argv` or stdout/stderr.
