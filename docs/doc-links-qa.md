# remarkable-doc-links live QA

`remarkable-doc-links` **0.1.0-alpha3** (firmware `3.26.0.68`, pinned upstream `betterToc.qmd` `2de6891b9456b6b673428adf677073096f341404`). Built-in doctor checks in `install.py` and `uninstall.py` (or an explicit `--doctor-cmd` script) cover step 1 for the owned QMD files. Martin tests on the Paper Pro; SSH only proves install and logs.

## Order

1. Hash-match device vs repo for owned files: `files/docLinks.qmd` and `files/linkToDocumentFromSelection.qmd`. Confirm untouched upstream `betterToc.qmd` (`8e7470f00843bf0795155c443c9ebf65caf15b371047c1ee963df3e2d20acb29`) is present and retired `linkBackGesture.qmd` is absent.
2. Check maintenance invariants if asked (or if logs are screaming): landmine (`openDocumentListener.qmd`) absent, `/run/xovi-mb` is a **pipe**, `rm-librarian` is not `v0.4.1` on `3.26`, `floating.qmd` is not in the live rebuilder directory, and no retired `remarkable-xovi-native.so` remains in `extensions.d`.
3. Test one claimed feature at a time. Wait for pass, fail, or UX notes before moving to the next.

## Claimed features (hands)

1. Lasso -> **Link to document** -> pick another document and page -> verify source-page marker appears.
2. Lasso -> **Create linked note** (`rm-librarian` via `xovi-message-broker`; verify the error message when absent or incompatible, and clean creation, rename, and navigation when present).
3. Tap marker -> opens the target document and page.
4. Follow a numeric link, then a page-ID link. Start a link picker and cancel it. **Back** returns to each source page in reverse order. Only the most recent 32 returns survive; restarting `xochitl` clears them.
5. Move lassoed ink with the pen, release, then pan and pinch-zoom. The marker stays next to the moved ink, including after scrolling to a stop and reopening the notebook. Repeat with overlapping link anchors: neither marker should move. Switch pages or notebooks mid-selection and check that neither page acquired a moved marker.
6. Toolbar **Better ToC**: Add entry, Link to another document, Show ToC. Move two saved rows beside **Last document**, then close and reopen the sidebar. The saved order remains, the shortcut stays first, and it still opens the previous document.

## Known not-features

- Back navigation uses the floating **Back** chip in `files/docLinks.qmd` (the obsolete `linkBackGesture.qmd` placeholder is retired).
- Glyph and text-selection links are still phase-1 (no source markers).
- Overlapping anchors skip move-updates.
- Back stack is not persisted across `xochitl` restarts.
