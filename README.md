# remarkable-doc-links

Experimental internal links for reMarkable notebooks via XOVI/QMD.

## What it does

- add **Link to document** to the notebook selection / lasso popout
- add **Create linked note** to the same selection flow
- persist source-page link markers in a dedicated `links.rm` sidecar
- keep source-page link markers aligned when their selected handwritten/lasso content is moved
- tap a marker to open the linked document/page
- keep a transient **back stack** with a floating **Back** chip for linked-document navigation
- keep **Last document** at the top of the Better ToC sidebar while leaving upstream **Better ToC** untouched

## Saved links and recovery

Each source notebook keeps its markers in its own `links.rm`. Before replacing that file,
doc-links saves its last verified contents in
`/home/root/.local/share/remarkable-doc-links/links-journal.conf`. Keep that journal
with notebook backups: after an interrupted write it may hold the only good copy.
Reopen the notebook to retry recovery. If doc-links cannot read the saved links
or restore the file, it shows an error rather than saving over it.

Run `tests/doc-links-test.sh` from the repository root for offline patch verification, storage, marker, navigation, and packaging checks.
It needs Python 3, Node.js, a C++ compiler, Qt 6 development tools (including the Qt GUI private headers for input simulation), Qt Quick, and the FolderListModel QML module.

## Current scope

This release is aimed at the **selection-tool / handwritten lasso** flow first.

What is currently supported well:

- handwritten / lasso source links
- cross-document picking
- create linked note directly from a selection
- back navigation after following links (via the floating **Back** chip)
- marker repositioning when linked selection-tool/lasso content is moved
- **Last document** shortcut and ordinary upstream Better ToC actions:
  - **Add ToC entry**
  - **Link to another document**
  - **Show Table of Contents**

What is still limited:

- glyph/text-selection links still use the simpler phase-1 cross-document flow
- back stack is session state, not persisted across xochitl restarts
- older links created before the page-space marker fix may render slightly off
- marker repositioning is bounds-based; if multiple links have overlapping/near-identical anchors, the update is skipped rather than guessed
- **Create linked note** requires `xovi-message-broker` and a compatible [`rm-librarian`](https://github.com/rmitchellscott/rm-librarian) extension; without them, opening documents and following existing links continue to work while creating linked notes reports the missing requirement
- a separate links-browsing surface is intentionally deferred for this release until the UX is clearer

## Compatibility

Tested primarily on:

- **reMarkable Paper Pro**
- **reMarkable OS `3.26.0.68`**
- **XOVI** with `qt-resource-rebuilder`

This package ships only the QMD patches owned by doc-links (`docLinks.qmd` and `linkToDocumentFromSelection.qmd`). It does **not** ship upstream `betterToc.qmd`, `xovi-message-broker.so`, or `rm-librarian`.

**Create linked note** uses [`rm-librarian`](https://github.com/rmitchellscott/rm-librarian) (pinned `v0.3.1` on Paper Pro `3.26.0.68`; `v0.4.1` is incompatible with `3.26` and fails with `xofm.libs.library is not installed`) over `xovi-message-broker`, and fails closed with an on-screen error if either extension is absent or incompatible with the tablet firmware.

## Upstream Better ToC dependency (no conflict)

`docLinks.qmd` is a surgical overlay that loads **after** untouched upstream `betterToc.qmd` in `qt-resource-rebuilder`'s alphabetical load order (`betterToc.qmd` -> `docLinks.qmd` -> `linkToDocumentFromSelection.qmd`).

- Install upstream `betterToc.qmd` separately (pinned baseline: `rmitchellscott/xovi-qmd-extensions`, `3.26/betterToc.qmd`, commit `2de6891b9456b6b673428adf677073096f341404`, sha256 `8e7470f00843bf0795155c443c9ebf65caf15b371047c1ee963df3e2d20acb29`).
- Upstream `betterToc.qmd` bytes are left untouched on disk; doc-links never overwrites or removes it.
- If upstream `betterToc.qmd` is absent or changes incompatibly, `docLinks.qmd` fails closed on its `ASSERT` checks.

## Files installed on the tablet

The installer writes only doc-links' own files (declared in [`inputs.json`](./inputs.json)):

- `/home/root/xovi/exthome/qt-resource-rebuilder/docLinks.qmd`
- `/home/root/xovi/exthome/qt-resource-rebuilder/linkToDocumentFromSelection.qmd`

Backups are stored on the tablet under:

- `/home/root/.local/share/remarkable-doc-links/backups/<timestamp>/`

If a tablet still has retired doc-links files (`linkBackGesture.qmd`, `desktop-clipboard-native.so`, or `remarkable-xovi-native.so`), the installer backs them up and removes those legacy copies during install. Upstream `betterToc.qmd` and `xovi-message-broker.so` are never touched or removed.

## Separate extensions required for Create linked note

To use **Create linked note**:

1. Install `xovi-message-broker.so` (from [`asivery/rm-xovi-extensions`](https://github.com/asivery/rm-xovi-extensions)) into `/home/root/xovi/extensions.d/xovi-message-broker.so`
2. Download the firmware-compatible `librarian-aarch64.so` from [`rm-librarian` releases](https://github.com/rmitchellscott/rm-librarian/releases) (`v0.3.1` for Paper Pro `3.26.0.68`; avoid `v0.4.1` on `3.26`) and copy it to `/home/root/xovi/extensions.d/librarian-aarch64.so`
3. Restart XOVI / xochitl

Without `xovi-message-broker` or a compatible `rm-librarian`, DocumentView still loads and existing links still work, while **Create linked note** stops and explains what is missing.

## Install

From a release bundle or this source tree:

```bash
python3 install.py
```

Useful options:

```bash
python3 install.py --host remarkable
python3 install.py --transport ssh
```

Installer expectations:

- `python3` on your desktop/laptop
- `ssh` and/or `tailscale ssh`
- working SSH access to `root@remarkable`
- XOVI and upstream `betterToc.qmd` already installed on the tablet

The installer will:

1. verify that XOVI exists on the tablet and that `/home/root/xovi/exthome/qt-resource-rebuilder/betterToc.qmd` matches the pinned untouched upstream sha256 (refusing cleanly before any write or restart if missing or modified)
2. back up any existing owned or legacy doc-links files
3. install `docLinks.qmd` and `linkToDocumentFromSelection.qmd`
4. remove any retired doc-links files (`linkBackGesture.qmd`, `desktop-clipboard-native.so`, `remarkable-xovi-native.so`)
5. restart XOVI via `/home/root/xovi/start`

## Uninstall / restore

To restore the most recent backup:

```bash
python3 uninstall.py
```

To restore a specific backup directory:

```bash
python3 uninstall.py --backup-dir /home/root/.local/share/remarkable-doc-links/backups/<timestamp>
```

## Maintainer release assembly and offline patch verification

Verify patches offline against the pinned upstream `betterToc.qmd` and stock QML fixtures:

```bash
python3 verify_patches.py
```

Build a verified releasable bundle from [`inputs.json`](./inputs.json) under `dist/`:

```bash
python3 package_release.py
```

`package_release.py` verifies all declared inputs, license checksums, pinned upstream notices, and forbidden-entry rules, copies only owned files, writes `release-manifest.json` and `SHA256SUMS`, and verifies every checksum in the built bundle.

## Repo layout

- [`files/`](./files/) - owned QMD patches (`docLinks.qmd`, `linkToDocumentFromSelection.qmd`)
- [`inputs.json`](./inputs.json) - declared release inputs, license checksums, and pinned upstream references
- [`verify_patches.py`](./verify_patches.py) - offline QMD patch applier and strict ambiguity verifier

## Licensing

This package is distributed under **GPL-3.0-only**.

See:

- [`LICENSE`](./LICENSE)
- [`THIRD_PARTY.md`](./THIRD_PARTY.md)
- [`licenses/bettertoc-LICENSE`](./licenses/bettertoc-LICENSE)
