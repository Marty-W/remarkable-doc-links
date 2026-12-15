# Create linked note

Create linked note lets a user lasso strokes in a notebook and immediately create a new linked notebook in the same folder via `xovi-message-broker` and pinned `rm-librarian` `v0.3.1`, or see a clear fail-closed error when either extension is absent or incompatible.

## Sub-features

- `create-note-flow` creates a new notebook in the source document's folder (root or subfolder UUID), renames it cleanly, skips deleted `cPages` entries when finding the first page, saves the source marker, and opens the new note.
- `create-note-preflight-fail-closed` stops with an on-screen error chip and writes zero links when `xovi-message-broker` is missing, `rm-librarian` is absent/uninitialized/incompatible, source storage is unreadable, source is in Trash, or parent metadata is missing.
- `create-note-ambiguity-guards` fails closed without renaming or linking on lookup timeout, ambiguous lookup, target moved to Trash while `.content` is pending, or duplicate trigger taps while creation is in flight.
- `create-note-no-broker-degradation` keeps `DocumentView` compiling and existing links working when `XoviMessageBroker` is not installed.

## How to get to it (user POV)

- On the Paper Pro, select handwritten strokes with the lasso tool and tap **Create linked note** in the selection popout.
- Offline, run the Qt 6 Quick harness inside `tests/doc-links-test.sh`, which tests both missing-broker degradation and a fake `rm-librarian` covering root, subfolder, rename, timeout, Trash, and metadata edge cases.

## Driving it with verify-doc-links

Preconditions:

- Offline: Qt 6 prerequisites installed and repo root selected.
- Live: offline checks passed, `install.py` deployed this branch, post-change doctor passed with `/run/xovi-mb is a pipe`, and both `/home/root/xovi/extensions.d/xovi-message-broker.so` and compatible `rm-librarian` `v0.3.1` (`/home/root/xovi/extensions.d/librarian-aarch64.so`) are present on the tablet (unless specifically verifying the missing-extension fail-closed error path).

- **Run offline broker and librarian matrix.** Run `tests/doc-links-test.sh | tee "${EVIDENCE_DIR}/offline-suite.log"`. Output confirms `ok    AC2: DocumentView compiles cleanly without XoviMessageBroker module`, `ok    AC2: missing broker still opens docs/links and fails create closed with visible error`, `ok    AC2: absent librarian keeps docs/links working and fails create closed with zero writes`, `ok    AC3: root-folder creation verifies temp name, renames, skips deleted cPage, persists link, navigates, stops timer`, `ok    AC3: subfolder creation uses parent UUID, legacy pages fallback, and blocks duplicate triggers`, and all lookup/Trash/metadata fail-closed `ok` lines.
- **Check live extension preconditions.** Confirm broker pipe and extension files before triggering live creation. Run `ssh -o BatchMode=yes "${TABLET_HOST}" 'ls -l /home/root/xovi/extensions.d/xovi-message-broker.so /home/root/xovi/extensions.d/librarian-aarch64.so; test -p /run/xovi-mb && echo pipe-ok || echo pipe-missing' | tee "${EVIDENCE_DIR}/create-note-ext.log"`. Both `.so` files exist and output prints `pipe-ok`.
- **Capture live before-state.** Run `.agents/skills/verify-doc-links/scripts/capture-screenshot.sh "${EVIDENCE_DIR}/create-note-before.png"`. A verified PNG shows the open source notebook.
- **Trigger Create linked note (hands-on with Martin).** Ask Martin to lasso strokes in a test notebook and tap **Create linked note**. Capture the opened new notebook with `.agents/skills/verify-doc-links/scripts/capture-screenshot.sh "${EVIDENCE_DIR}/create-note-after.png"`. The new note opens without an error chip.
- **Confirm Back return and saved source marker (hands-on with Martin).** Ask Martin to tap the floating **Back** chip to return to the source notebook and confirm the inline marker is visible, then capture `.agents/skills/verify-doc-links/scripts/capture-screenshot.sh "${EVIDENCE_DIR}/create-note-back.png"`. Check `ssh -o BatchMode=yes "${TABLET_HOST}" 'journalctl -u xochitl -n 80 --no-pager' | tee "${EVIDENCE_DIR}/create-note-journal.log"` for zero QML or broker errors.

## Gotchas

- `rm-librarian` `v0.4.1` is incompatible with firmware `3.26.0.68` and fails with `xofm.libs.library is not installed`. Only `v0.3.1` is supported on `3.26.0.68`.
- `install.py` warns if `librarian-aarch64.so` is absent but does not block install, and never downloads or removes shared extensions (`xovi-message-broker.so`, `librarian-aarch64.so`).
- Never test live **Create linked note** inside a notebook sitting in Trash; preflight intentionally blocks creation when the source `parent` is `trash` or missing.
- Clean up any test notebook created on the Paper Pro only when Martin confirms it is disposable; never delete user notebooks automatically.
