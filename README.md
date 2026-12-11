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

Backups and install state are stored on the tablet under `/home/root/.local/share/remarkable-doc-links/`:

- `backups/<timestamp>-<run_id>/` — verified pre-run backup (`manifest.json` + `files/`)
- `state/baseline/` — immutable original pre-first-install baseline preserved across reinstalls
- `state/installed.json` — verified hashes of the latest installed state, used by `uninstall.py` to detect post-install live edits
- `state/staging/<run_id>/` — staged payloads verified before touching live files
- `state/writer.lock/` and `state/transaction.json` — single-writer lock and crash-recovery state

If a tablet still has retired doc-links files (`linkBackGesture.qmd`, `desktop-clipboard-native.so`, or `remarkable-xovi-native.so`), the installer only backs up and removes copies whose sha256 is recognized (in [`inputs.json`](./inputs.json) or explicitly via `--recognize-legacy-sha256 NAME=SHA256`), refusing unrecognized copies before touching live files. Upstream `betterToc.qmd` is left untouched when it matches the pinned upstream sha256; recognized historical doc-links forks of `betterToc.qmd` can be migrated explicitly with `--upstream-bettertoc <path>`. Shared extensions (`xovi-message-broker.so`, `librarian-aarch64.so`) are never downloaded, downgraded, or removed.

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
python3 install.py --no-activate
python3 install.py --resume
python3 install.py --resume --retry-activate
python3 install.py --rollback
python3 install.py --rollback --break-stale-lock
python3 install.py --upstream-bettertoc /path/to/upstream/betterToc.qmd
python3 install.py --recognize-legacy-sha256 remarkable-xovi-native.so=<sha256>
```

Installer expectations:

- `python3` on your desktop/laptop
- `ssh` and/or `tailscale ssh`
- working SSH access to `root@remarkable`
- Paper Pro (`aarch64`) on supported firmware (`3.26.0.68`) with XOVI and untouched upstream `betterToc.qmd`

The installer runs a staged, single-writer transaction:

1. **Preflight** (read-only): selects one transport (`tailscale-ssh` or `ssh`) before any mutation, runs pre-install doctor checks (`bin/doctor --preflight` in the repo, or built-in doctor checks in a standalone release bundle), verifies firmware, architecture, free space, active `xochitl` PID, absence of unsafe QMDs (`openDocumentListener.qmd`, `floating.qmd`), `betterToc.qmd`, legacy file hashes, and existing `state/baseline` integrity
2. **Stage**: transfers payloads to `state/staging/<run_id>/` and verifies every `sha256sum`
3. **Back up**: saves and verifies all touched targets into `backups/<timestamp>-<run_id>/`, creating immutable `state/baseline/` atomically on first install and preserving it across reinstalls
4. **Apply**: copies verified staged files to temp paths in each target directory, atomically renames them into place, removes recognized legacy files, and verifies live hashes (stopping here with `--no-activate`)
5. **Activate**: re-verifies preflight health, live applied files, `betterToc.qmd`, and unsafe QMDs right before `/home/root/xovi/start`, verifies a new active `xochitl` PID with XOVI injected and `/run/xovi-mb` when broker is installed, runs post-install doctor (`bin/doctor` or built-in), and releases the lock

If an install is interrupted or a remote reply is ambiguous, the installer stops without replaying writes or restarts. Run `python3 install.py --resume` to inspect verified tablet state and finish without replaying completed steps, or `python3 install.py --rollback` to restore pre-run files from the verified backup. If activation stopped while `xochitl` stayed on its pre-start PID, `--resume` refuses a blind restart until you explicitly pass `--resume --retry-activate` (or `--rollback`).

## Uninstall / restore

To restore the verified original pre-first-install baseline (`state/baseline/`):

```bash
python3 uninstall.py
```

Useful options:

```bash
python3 uninstall.py --host remarkable
python3 uninstall.py --transport ssh
python3 uninstall.py --no-activate
python3 uninstall.py --resume
python3 uninstall.py --resume --retry-activate
python3 uninstall.py --resume --break-stale-lock
python3 uninstall.py --backup-dir /home/root/.local/share/remarkable-doc-links/backups/<timestamp>-<run_id>
```

The uninstaller reuses the installer's single-transport selection, writer lock, and health checks (`bin/doctor --preflight` in the repo, or built-in doctor checks in a standalone release bundle):

- Always restores from `state/baseline/manifest.json` by default and never scans `backups/` for the newest folder (unrelated manual backup folders are ignored and preserved)
- Verifies the complete manifest, every backup file checksum, and every live target against the expected installed state before changing any live file; missing/corrupt backups or later live edits abort with zero live changes
- Restores pre-existing files atomically, removes files that were originally absent, preserves notebooks, `links.rm`, `links-journal.conf`, manual customizations, unrelated plugins, shared extensions, and `backups/`, then restarts XOVI and verifies health before clearing `state/baseline/` and `state/installed.json`
- Passing `--backup-dir` restores that verified backup directory without removing `state/baseline/`
- If interrupted or run with `--no-activate`, re-run with `python3 uninstall.py --resume` (or `--resume --retry-activate` if activation stopped while `xochitl` stayed on its pre-start PID)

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
