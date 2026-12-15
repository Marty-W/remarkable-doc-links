# remarkable-doc-links

Internal links XOVI/QMD plugin for Martin's reMarkable Paper Pro (`imx8mm-ferrari`, `aarch64`, firmware `3.26.0.68`). This repository builds, verifies, packages, and tests itself offline with no external repository paths.

| Path | What |
| --- | --- |
| `files/docLinks.qmd` | Surgical QMD overlay for links storage (`links.rm`), journaled recovery, floating **Back** chip, marker rendering and move-tracking, and **Last document** in Better ToC. |
| `files/linkToDocumentFromSelection.qmd` | Selection and lasso popout actions (**Link to document** and **Create linked note**). |
| `inputs.json` | Single manifest of owned QMDs, release files, license SHA-256 sums, pinned upstream `betterToc.qmd`, legacy file hashes, and forbidden bundle entries. |
| `verify_patches.py` | Offline QMD patch applier and strict ambiguity verifier against stock `3.26.0.68` QML and untouched upstream `betterToc.qmd`. |
| `package_release.py` | Builds and verifies a standalone release bundle under `dist/` from `inputs.json`. |
| `install.py` | Staged, single-writer installer with preflight, backup, immutable `state/baseline/`, atomic apply, activation, `--resume`, and `--rollback`. |
| `uninstall.py` | Baseline-first uninstaller that verifies backups and live hashes before restoring `state/baseline/` or `--backup-dir`. |
| `doc_links_tablet.py` | Shared SSH and Tailscale SSH transport, writer lock, transaction state, and built-in tablet doctor checks. |
| `tests/` | Offline Qt 6 harness (`doc-links-harness.cpp`), Node navigation tests (`doc-links-navigation.test.mjs`), fake-SSH install/uninstall suites, and pinned `3.26.0.68` fixtures under `tests/fixtures/doc-links/`. |
| `docs/doc-links-qa.md` | Hands-on QA order on the Paper Pro. |
| `docs/agents/` | Tracker, triage label, and review docs. |

Never print `xochitl.conf` tokens, rmapi or device tokens, or SSH private keys.

## Target device and tablet safety

- Target hardware is reMarkable Paper Pro (`aarch64`) on firmware `3.26.0.68` with XOVI and `qt-resource-rebuilder`.
- `docLinks.qmd` loads after untouched upstream `betterToc.qmd`. Never bundle, overwrite, or delete upstream `betterToc.qmd`.
- The tablet shell is BusyBox: use `head -n N` and `sed -n`, with no GNU-only flags.
- Keep one writer on the tablet at a time (`state/writer.lock/` enforces this for `install.py` and `uninstall.py`). Parallel reads are fine. Treat any child agent's claim that it changed the tablet as untrusted until you re-read the device.
- XOVI is tethered on purpose via a tmpfs drop-in (`LD_PRELOAD=/home/root/xovi/xovi.so` in `/etc/systemd/system/xochitl.service.d/00-xovi.conf`). A reboot returns the stock UI. Never make XOVI start on boot: a bad QMD crashes `xochitl` into a reboot loop on an encrypted `/home`.
- Before any `/home/root/xovi/start` or triple power-button press, verify the landmine guard passes: neither `openDocumentListener.qmd` nor `floating.qmd` may exist in `/home/root/xovi/exthome/qt-resource-rebuilder/`. A broken `openDocumentListener.qmd` crashed `Toolbar.qml` and rebooted the tablet (ME-891).
- `install.py` and `uninstall.py` run built-in pre-install and post-install doctor checks by default, or an explicit `--doctor-cmd` script when passed.

## Offline checks

Run all offline checks before review or landing:

```bash
mise exec shellcheck@0.11.0 -- shellcheck tests/*.sh && tests/doc-links-test.sh && tests/doc-links-install-test.sh && tests/doc-links-uninstall-test.sh
```

`tests/doc-links-test.sh` runs `verify_patches.py` (positive and negative checks), compiles and executes `tests/doc-links-harness.cpp` against Qt 6, runs `node --test tests/doc-links-navigation.test.mjs`, verifies `package_release.py` and `inputs.json`, and invokes both fake-SSH suites. Leave no `dist/` or temporary files in the working tree.

## Agent docs

- [Issue tracker](docs/agents/issue-tracker.md): `vib` (`~/code/core/tickets`), team `VIB`, project `remarkable`; publishing level **commit and stop**.
- [Triage labels](docs/agents/triage-labels.md): intake and issue labels.
- [Review](docs/agents/review.md): checks, verify skill (`.agents/skills/verify-doc-links/`), principles, risky paths, and test conventions.
- [Live QA](docs/doc-links-qa.md): hands-on verification steps on the Paper Pro.
