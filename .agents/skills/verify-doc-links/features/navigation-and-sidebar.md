# Navigation and sidebar

Navigation and sidebar let a user tap an inline link marker to jump to the target document and page, return along a transient 32-entry **Back** chip stack, jump to **Last document** at the top of the Better ToC sidebar, and reorder or edit sidebar entries while keeping upstream Better ToC actions intact.

## Sub-features

- `marker-follow` opens numeric or page-ID cross-document targets when tapping an inline marker, while passive scene observers never swallow marker clicks.
- `back-chip-stack` pushes return frames onto a transient in-session stack (capped at the most recent 32 entries, cleared across `xochitl` restarts) and displays the floating **Back** chip to pop back to exact source pages.
- `last-document-shortcut` keeps **Last document** pinned at the top of the Better ToC sidebar without breaking upstream **Add ToC entry**, **Link to another document**, or **Show Table of Contents**.
- `sidebar-order-and-edit` persists sidebar row reordering (including multiple headings on one PDF page), isolates editing focus across notebook switches and reused editors, and scopes keyboard-resize scrolling to the requesting sidebar.
- `queued-action-invalidation` cancels stale queued navigation actions and late marker reads on document close, unrelated document arrival, or reopening the same document ID.

## How to get to it (user POV)

- Tap an inline link marker on a notebook page to jump to its linked document and page.
- Tap the floating **Back** chip after following a link to return to the previous source page.
- Open the Better ToC sidebar (**Show Table of Contents** / navigation sidebar) to use **Last document**, reorder entries, edit entry titles, or invoke upstream Better ToC actions.
- Offline, run `tests/doc-links-navigation.test.mjs` against freshly emitted patched QML.

## Driving it with verify-doc-links

Preconditions:

- Offline: `python3` and `node` are installed, and patched QML has been emitted to `${SCRATCH_DIR}/patched-qml`.
- Live: offline checks passed, `install.py` deployed this branch, post-change doctor and `floating.qmd` check passed, `~/coding/remarkable/bin/stream on` is active, and a notebook with at least one saved inline link marker is open.

- **Emit patched QML and run Node navigation suite.** Run `python3 verify_patches.py --emit-dir "${SCRATCH_DIR}/patched-qml"` followed by `DOC_LINKS_PATCHED_QML_DIR="${SCRATCH_DIR}/patched-qml" node --test tests/doc-links-navigation.test.mjs | tee "${EVIDENCE_DIR}/navigation.log"`. Exit code is `0` and all 11 tests pass (numeric/page-ID targets and Back, 32-entry cap and restart reset, queued-action invalidation, reorder beside Last document, focus isolation on switch/reuse, multi-heading PDF reorder, late marker read guard, keyboard-resize scroll isolation, dead sidebar branch removal, and null-document transition).
- **Confirm marker click routing in Qt 6 harness.** Run `tests/doc-links-test.sh | tee "${EVIDENCE_DIR}/offline-suite.log"`. Output includes `ok    marker click: passive scene observers do not block marker navigation`.
- **Follow a live marker and verify Back chip (hands-on with Martin).** Capture the source page with `.agents/skills/verify-doc-links/scripts/capture-screenshot.sh "${EVIDENCE_DIR}/nav-source.png"`. Ask Martin to tap an inline marker, then capture `.agents/skills/verify-doc-links/scripts/capture-screenshot.sh "${EVIDENCE_DIR}/nav-target.png"`. The target document/page opens and the floating **Back** chip is visible.
- **Return via Back chip (hands-on with Martin).** Ask Martin to tap **Back**, then capture `.agents/skills/verify-doc-links/scripts/capture-screenshot.sh "${EVIDENCE_DIR}/nav-returned.png"`. The original source page returns.
- **Verify Last document and Better ToC sidebar (hands-on with Martin).** Ask Martin to open the Better ToC sidebar and confirm **Last document** appears at the top alongside upstream **Add ToC entry** and **Link to another document**, then capture `.agents/skills/verify-doc-links/scripts/capture-screenshot.sh "${EVIDENCE_DIR}/nav-sidebar.png"`.
- **Check xochitl logs.** Run `ssh -o BatchMode=yes "${TABLET_HOST}" 'journalctl -u xochitl -n 80 --no-pager' | tee "${EVIDENCE_DIR}/nav-journal.log"` and confirm zero QML errors.

## Gotchas

- When `DOC_LINKS_PATCHED_QML_DIR` is unset, `tests/doc-links-navigation.test.mjs` automatically invokes `verify_patches.py --emit-dir` into a temp directory and cleans it up. When you pass `DOC_LINKS_PATCHED_QML_DIR`, make sure it points at freshly emitted QML from the current edit rather than a stale directory.
- The **Back** stack is transient session state. Restarting `xochitl` or running `/home/root/xovi/start` clears the stack by design.
- `docLinks.qmd` overlays untouched upstream `betterToc.qmd` in alphabetical load order (`betterToc.qmd` -> `docLinks.qmd`). If upstream `betterToc.qmd` is missing or modified on the tablet, sidebar entries and `ASSERT` anchors fail closed.
