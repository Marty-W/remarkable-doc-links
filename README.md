# remarkable-doc-links

Experimental internal links for reMarkable notebooks via XOVI/QMD.

## What it does

- add **Link to document** to the notebook selection / lasso popout
- add **Create linked note** to the same selection flow
- persist source-page link markers in a dedicated `links.rm` sidecar
- keep source-page link markers aligned when their selected handwritten/lasso content is moved
- tap a marker to open the linked document/page
- keep a transient **back stack** for linked-document navigation
- keep **Better ToC** as the primary toolbar entry, with working actions for:
  - **Add ToC entry**
  - **Link to another document**
  - **Show Table of Contents**

## Saved links and recovery

Each source notebook keeps its markers in its own `links.rm`. Before replacing that file,
doc-links saves its last verified contents in
`/home/root/.local/share/remarkable-doc-links/links-journal.conf`. Keep that journal
with notebook backups: after an interrupted write it may hold the only good copy.
Reopen the notebook to retry recovery. If doc-links cannot read the saved links
or restore the file, it shows an error rather than saving over it.

Run `tests/doc-links-test.sh` from the repository root for offline storage and marker checks.
It needs a C++ compiler, Qt 6 development tools (including the Qt GUI private headers for input simulation), Qt Quick, and the FolderListModel QML module.

## Current scope

This release is aimed at the **selection-tool / handwritten lasso** flow first.

What is currently supported well:

- handwritten / lasso source links
- cross-document picking
- create linked note directly from a selection
- back navigation after following links
- marker repositioning when linked selection-tool/lasso content is moved
- the current Better ToC actions:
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

This package ships QMD patches only (no native helper plugin). **Create linked note** uses [`rm-librarian`](https://github.com/rmitchellscott/rm-librarian) (pinned `v0.3.1` on Paper Pro `3.26.0.68`; `v0.4.1` is incompatible with `3.26` and fails with `xofm.libs.library is not installed`) over `xovi-message-broker`, and fails closed with an on-screen error if either extension is absent or incompatible with the tablet firmware.

This repo's installer does **not** install `rm-librarian` for you; install the firmware-compatible `rm-librarian` release separately (`v0.3.1` on `3.26.0.68`) if you use **Create linked note**.

## Important dependency / conflict note

This package includes a **modified fork of `betterToc.qmd`**.

That means:

- you do **not** install upstream betterToc separately for this package
- if you already have another `betterToc.qmd`, this package **replaces it**
- the installer backs up the existing `betterToc.qmd` before replacing it
- if you installed betterToc through another package manager, uninstall or disable that package first so it does not overwrite this fork later

Your existing `toc.rm` data should remain usable; the main conflict is the patch file itself.

## Files installed on the tablet

The installer writes these files:

- `/home/root/xovi/exthome/qt-resource-rebuilder/betterToc.qmd`
- `/home/root/xovi/exthome/qt-resource-rebuilder/linkToDocumentFromSelection.qmd`
- `/home/root/xovi/exthome/qt-resource-rebuilder/linkBackGesture.qmd`
- `/home/root/xovi/extensions.d/xovi-message-broker.so`

Backups are stored on the tablet under:

- `/home/root/.local/share/remarkable-doc-links/backups/<timestamp>/`

If a tablet already has retired native helpers (`desktop-clipboard-native.so` or `remarkable-xovi-native.so`), the installer backs them up and removes those legacy copies during install.

## Required for Create linked note: rm-librarian

To use **Create linked note**:

1. Download the firmware-compatible `librarian-aarch64.so` from [`rm-librarian` releases](https://github.com/rmitchellscott/rm-librarian/releases) (`v0.3.1` for Paper Pro `3.26.0.68`; avoid `v0.4.1` on `3.26`)
2. Copy it to:
   - `/home/root/xovi/extensions.d/librarian-aarch64.so`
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
python3 install.py --skip-broker
```

Installer expectations:

- `python3` on your desktop/laptop
- `ssh` and/or `tailscale ssh`
- working SSH access to `root@remarkable`
- XOVI already installed on the tablet

The installer will:

1. verify that XOVI exists on the tablet
2. back up any existing conflicting files
3. install the bundled QMD patches
4. download/install `xovi-message-broker.so` unless `--skip-broker` is used
5. remove any retired legacy plugin copies (`desktop-clipboard-native.so`, `remarkable-xovi-native.so`)
6. restart XOVI via `/home/root/xovi/start`

## Uninstall / restore

To restore the most recent backup:

```bash
python3 uninstall.py
```

To restore a specific backup directory:

```bash
python3 uninstall.py --backup-dir /home/root/.local/share/remarkable-doc-links/backups/<timestamp>
```

## Maintainer release assembly

Build a releasable bundle under `dist/`:

```bash
python3 package_release.py
```

That script copies:

- release docs
- installer / uninstaller
- bundled QMD files

## Repo layout

- [`files/`](./files/) - bundled QMD patches

## Licensing

This package should be treated as **GPL-3.0-only** because it bundles a modified derivative of `betterToc.qmd`.

See:

- [`LICENSE`](./LICENSE)
- [`THIRD_PARTY.md`](./THIRD_PARTY.md)
- [`licenses/bettertoc-LICENSE`](./licenses/bettertoc-LICENSE)
