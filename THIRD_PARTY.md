# Third-party notices

## Upstream betterToc dependency

`files/docLinks.qmd` is a patch overlay targeting untouched upstream **betterToc** by Mitchell Scott. Upstream `betterToc.qmd` is **not** bundled in this package and is installed separately on the tablet.

- Upstream project: <https://github.com/rmitchellscott/xovi-qmd-extensions>
- Upstream file basis: `3.26/betterToc.qmd`
- Pinned upstream commit: `2de6891b9456b6b673428adf677073096f341404`
- Pinned upstream sha256: `8e7470f00843bf0795155c443c9ebf65caf15b371047c1ee963df3e2d20acb29`
- Upstream license: `GPL-3.0-only`
- Included license text: [`licenses/bettertoc-LICENSE`](./licenses/bettertoc-LICENSE)

`files/docLinks.qmd` remains GPL-3.0-only to stay compatible with upstream betterToc.

## Selection-flow basis

`files/linkToDocumentFromSelection.qmd` started from the general shape of `tocFromSelection.qmd` and related selection-menu patches used in the XOVI ecosystem.

Main references used during development:

- `tocFromSelection.qmd`
- `addTrashcanToSelection.qmd`
- `addTagsToContextMenu.qmd`

## XOVI message broker dependency

**Create linked note** uses `xovi-message-broker` at runtime.

- Upstream project: <https://github.com/asivery/rm-xovi-extensions>

`xovi-message-broker.so` is not stored in this source tree and is not downloaded by `install.py`; install it separately on the tablet.

## Linked-note creation dependency

**Create linked note** talks to `rm-librarian` over `xovi-message-broker`.

- Upstream project: <https://github.com/rmitchellscott/rm-librarian>
- Verified Paper Pro `3.26.0.68` target: `v0.3.1` (`v0.4.1` is incompatible with `3.26`)

`rm-librarian` is not bundled in this repository and is installed separately on the tablet.
