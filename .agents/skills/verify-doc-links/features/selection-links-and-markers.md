# Selection links and inline markers

Selection links let a user lasso handwritten content in a notebook, attach a link to another document or page, persist that link safely in the notebook's `links.rm` sidecar with journaled recovery, see an inline marker on the source page, and have the marker follow when the linked ink is moved.

## Sub-features

- `selection-link-create` adds **Link to document** to the selection popout and creates a normalized page-space source anchor after picking a target document/page.
- `links-storage-journal` persists markers in `<doc>/links.rm`, backs up the last verified copy in `/home/root/.local/share/remarkable-doc-links/links-journal.conf`, recovers from interrupted writes on reopen, and fails closed with a visible error chip instead of overwriting unreadable or corrupt files.
- `marker-render-viewport` renders visible inline markers on the source page, tracks pan, zoom, and kinetic motion without polling on idle frames, and clips offscreen markers.
- `marker-move-reposition` updates a marker's stored anchor when its linked lasso selection is dragged and committed, while leaving overlapping/ambiguous anchors untouched and avoiding saves during mid-drag or multi-finger lift.

## How to get to it (user POV)

- On the Paper Pro, select handwritten strokes with the lasso tool, tap **Link to document** in the selection popout, and choose a target document and page in the picker.
- Reopen the source notebook to observe the persisted inline marker on the source page.
- Select the linked strokes again with the lasso tool, drag them to a new spot on the page, and release to observe the marker reposition.
- Offline, run the Qt 6 Quick harness via `tests/doc-links-test.sh`.

## Driving it with verify-doc-links

Preconditions:

- Offline: Qt 6 development packages (including QtGui private headers and `moc`) and `FolderListModel` are installed.
- Live: offline checks passed, `install.py` deployed this branch, post-change doctor and `floating.qmd` check passed, `~/coding/remarkable/bin/stream on` is active, and a scratch notebook with handwritten strokes is open on the Paper Pro.

- **Verify storage, markers, and move tracking offline.** Compile and run the extracted production QML in the Qt 6 Quick harness. Run `tests/doc-links-test.sh | tee "${EVIDENCE_DIR}/offline-suite.log"`. Output contains `ok    compile extracted production QML`, `ok    storage:` and `ok    AC1:`/`AC2:`/`AC3:` journaled-storage checks, `ok    scene: popout link creation uses unified selection math and renders marker`, `ok    marker follows kinetic motion after touch release`, `ok    unrelated idle frames do not sample the native transform`, and `All doc-links preservation, tracking, and librarian creation checks passed.`.
- **Verify navigation handoff after null document transition offline.** Run `python3 verify_patches.py --emit-dir "${SCRATCH_DIR}/patched-qml"` and `DOC_LINKS_PATCHED_QML_DIR="${SCRATCH_DIR}/patched-qml" node --test tests/doc-links-navigation.test.mjs | tee "${EVIDENCE_DIR}/navigation.log"`. The test `Link to document survives intermediate null document transition and saves link marker` passes with exit code `0`.
- **Capture live baseline before linking.** Capture the source page before the gesture. Run `.agents/skills/verify-doc-links/scripts/capture-screenshot.sh "${EVIDENCE_DIR}/selection-before.png"`. A verified non-empty PNG is saved.
- **Create a live lasso link (hands-on with Martin).** Ask Martin to lasso strokes, tap **Link to document**, pick a target document/page, and return to the source page. Run `.agents/skills/verify-doc-links/scripts/capture-screenshot.sh "${EVIDENCE_DIR}/selection-linked.png"`. The after screenshot shows the inline link marker aligned with the linked strokes.
- **Verify live persistence and journal.** Read back the notebook's sidecar and journal presence without printing notebook contents unnecessarily. Run `ssh -o BatchMode=yes "${TABLET_HOST}" 'ls -l /home/root/.local/share/remarkable-doc-links/links-journal.conf'` and confirm `xochitl` logs show no QML errors with `ssh -o BatchMode=yes "${TABLET_HOST}" 'journalctl -u xochitl -n 80 --no-pager' | tee "${EVIDENCE_DIR}/selection-journal.log"`.
- **Verify live ink move (hands-on with Martin).** Ask Martin to lasso the linked strokes, drag them to a new area on the page, and release, then close and reopen the notebook. Run `.agents/skills/verify-doc-links/scripts/capture-screenshot.sh "${EVIDENCE_DIR}/selection-moved.png"`. The marker renders at the new stroke position after reopen.

## Gotchas

- Glyph/text-selection links still use the phase-1 cross-document flow without source-page inline markers; test inline markers and move tracking with handwritten lasso selections.
- Marker repositioning is bounds-based. If two links have overlapping or near-identical anchors, doc-links intentionally skips the move update rather than guessing.
- Never delete `/home/root/.local/share/remarkable-doc-links/links-journal.conf` during cleanup; it protects recovery after an interrupted `links.rm` write.
- Offline Qt 6 harness checks require QtGui private headers for touch/pointer input simulation; missing private headers fail compilation in `tests/doc-links-test.sh`.
