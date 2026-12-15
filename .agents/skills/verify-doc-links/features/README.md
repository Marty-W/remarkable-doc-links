# Feature map

This map documents each user-facing feature of `remarkable-doc-links` and how to verify it through the offline harnesses and the live reMarkable Paper Pro checks in [SKILL.md](../SKILL.md).

## Baseline preconditions

- Run every command from the `remarkable-doc-links` repository root.
- Offline checks require `python3`, `node`, `g++`, `pkg-config`, Qt 6 (`Qt6Core`, `Qt6Gui` with private headers, `Qt6Network`, `Qt6Qml`, `Qt6Quick`, `moc`), and the `FolderListModel` QML module.
- Live tablet checks require offline checks to pass first, `~/coding/remarkable/bin/doctor` to report core safety invariants healthy (`firmware 3.26.0.68`, `rootfs < 95%`, `xochitl active`, `openDocumentListener.qmd` absent, `XOVI injected`, `/run/xovi-mb` pipe when broker is present), and `floating.qmd` absent in `/home/root/xovi/exthome/qt-resource-rebuilder/`.
- Live screenshot capture requires `~/coding/remarkable/bin/stream on` and a readable `${STREAM_LOGIN_FILE:-$HOME/.config/remarkable/stream.env}`.
- Write proof artifacts to a caller-named directory outside the repo (`EVIDENCE_DIR="/tmp/verify-doc-links-${RUN_ID}"`) and temporary outputs to a separate `SCRATCH_DIR`.

## Driving conventions

- Run offline verification before touching the live tablet.
- Treat the Paper Pro as strictly single-writer. Never overlap `install.py`, `uninstall.py`, `/home/root/xovi/start`, or `bin/stream`.
- Treat every command as literal. Keep quoted names, paths, and flags unchanged.
- Omit `--doctor-cmd` when running `install.py` or `uninstall.py` from standalone `remarkable-doc-links` so they use their built-in doctor against local `inputs.json` and `files/*.qmd`.
- Stop cleanly with zero SSH retries if `~/coding/remarkable/bin/doctor` or `~/coding/remarkable/bin/stream` exits `75`.
- Coordinate live UI gestures one feature at a time with Martin, capturing before and after PNGs with `.agents/skills/verify-doc-links/scripts/capture-screenshot.sh`.
- Remove `SCRATCH_DIR` and stop `gomarkablestream` during cleanup, and retain every proof file in `EVIDENCE_DIR`.

## Proof and skip reporting

- Capture both the action and the resulting state, not only a final screen or bare exit code `0`.
- Offline proof includes the exact command, exit code, and `ok` summary lines for each check run.
- Live proof includes pre- and post-change doctor output (plus the `floating.qmd` check), deployed vs local `sha256sum` output, `xochitl` PID and XOVI status, before/after `/screenshot` PNG paths with byte sizes, and relevant `journalctl -u xochitl` lines.
- Record the feature file and sub-feature IDs with every artifact.
- Report an unreachable tablet (exit `75`) or unrun hands-on step explicitly as skipped/unverified with the attempted command and unmet precondition.
- Never report a skipped live path as verified through an offline test, and never print secrets from `stream.env`, bearer tokens, `xochitl.conf`, or SSH keys.

## Feature entry contract

Each feature file starts with an H1 title and one paragraph describing the user-visible behavior. It then uses exactly four H2 sections in this order:

1. `Sub-features` lists short IDs with one line for each behavior.
2. `How to get to it (user POV)` lists every user entry point.
3. `Driving it with verify-doc-links` starts with `Preconditions:` and uses labeled bullets that pair each user action with an exact command and observable result.
4. `Gotchas` lists traps that can waste or invalidate a verification run.

## Features

- [QMD patch integrity and release packaging](./qmd-patch-integrity.md) covers offline QMD patching against pinned stock `3.26.0.68` QML, strict ambiguity rejection, and owned-only release bundle assembly.
- [Selection links and inline markers](./selection-links-and-markers.md) covers lasso "Link to document", journaled `links.rm` persistence, source-page inline markers, and event-driven ink-move repositioning.
- [Create linked note](./create-linked-note.md) covers creating a new notebook from a selection via `xovi-message-broker` and pinned `rm-librarian` `v0.3.1`, fail-closed extension errors, rename, and folder inheritance.
- [Navigation and sidebar](./navigation-and-sidebar.md) covers following inline markers, the floating **Back** chip return stack, **Last document**, Better ToC sidebar ordering and editing, and queued-action invalidation.
- [Safe install and uninstall](./safe-install-and-uninstall.md) covers single-writer staged installation, doctor pre/post checks and exit-75 handling, crash recovery, and verified baseline restoration.
