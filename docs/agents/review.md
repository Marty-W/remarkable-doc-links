# Review

Reviewers and agents read this file for how changes in `remarkable-doc-links` are checked and verified. Keep every check name and command exact so playbooks and review panels can run them without guessing.

## Checks

Run this combined command before review starts. Every check runs offline against local fixtures and a fake SSH harness, with zero tablet access:

```bash
mise exec shellcheck@0.11.0 -- shellcheck tests/*.sh && tests/doc-links-test.sh && tests/doc-links-install-test.sh && tests/doc-links-uninstall-test.sh
```

A playbook or reviewer can ask for one of these checks by name:

| Check | How to run it | What it catches |
| --- | --- | --- |
| `no-comments` | run the `no-comments` skill on the diff | comments that narrate the change or restate the code |
| `shellcheck` | `mise exec shellcheck@0.11.0 -- shellcheck tests/*.sh` | shell bugs in the test runner scripts |
| `verify-patches` | `python3 verify_patches.py` | broken, missing, or ambiguous QMD patch operations against pinned stock 3.26.0.68 QML and untouched upstream `betterToc.qmd` |
| `doc-links-test` | `tests/doc-links-test.sh` | QMD patch/checksum regressions, Qt 6 storage/marker/librarian harness failures, Node navigation regressions, invalid `inputs.json` paths, or forbidden release bundle contents (also runs the install and uninstall suites) |
| `doc-links-navigation` | `node --test tests/doc-links-navigation.test.mjs` | cross-document navigation, back stack, Better ToC sidebar, and pending link-selection regressions |
| `doc-links-install-test` | `tests/doc-links-install-test.sh` | preflight bypasses, transport switching, lock races, crash-resume/rollback bugs, legacy migration errors, or broken built-in and `--doctor-cmd` health checks |
| `doc-links-uninstall-test` | `tests/doc-links-uninstall-test.sh` | baseline restore drift, live-edit clobbering, recovery failures, standalone bundle uninstall bugs, or broken post-uninstall health checks |
| `package-release` | `python3 package_release.py --no-archives --dist-dir "$(mktemp -d)"` (or `python3 package_release.py`) | missing release inputs, license checksum mismatch, unpinned upstream citations, or forbidden bundle entries |

## Verify skill

This repo's verify skill lives at `.agents/skills/verify-doc-links/`. A failing verify skill blocks landing. A change to a feature the verify skill maps updates that feature's file in the same change; the reviewer flags a missing update.

UI behavior on the tablet still needs Martin's hands (`docs/doc-links-qa.md`).

## Principles

The reviewer checks these principles, plus any principle the author's playbook named in the run:

- `principle-laziness-protocol`: keep diffs minimal and avoid unnecessary wrappers or abstractions; prefer upstream extensions (`betterToc.qmd`, `rm-librarian`, `xovi-message-broker`) over duplicating them here.
- `principle-encode-lessons-in-structure`: tablet safety lessons (landmine guards, untouched upstream `betterToc.qmd`, single-writer locking, in-repo fixture pins) belong in verifier checks, installer guards, and tests rather than memory.
- `principle-prove-it-works`: verify every change against real patched QML, compiled Qt 6 execution, fake-SSH transactions, and built release bundles; SSH exit codes alone prove install, not tablet UI features.
- `principle-ground-the-baseline`: keep `inputs.json`, `stock-qml-checksums.json`, and the stock 3.26.0.68 QML fixtures as one authoritative offline baseline and fail closed on any checksum or structural drift.

## Risky paths

Changes that touch these paths require extra care and a `blast-radius` check:

- `files/*.qmd`: a broken or ambiguous QMD patch crashes `xochitl` under XOVI and can reboot the tablet (ME-891).
- `install.py`: owns staged payload application, baseline capture, legacy cleanup, and `/home/root/xovi/start` activation; a bug can corrupt live QMD state or trigger an unsafe restart.
- `uninstall.py`: restores `state/baseline/` onto the live tablet; a bug can clobber manual edits, drop user data, or leave `xochitl` unverified.
- `doc_links_tablet.py`: shared transport, locking, transaction state, and built-in doctor primitives trusted by both `install.py` and `uninstall.py`; a check that fails open lets unsafe state reach activation.

## Test conventions

- **Offline Qt 6 harness** (`tests/doc-links-harness.cpp`, invoked by `tests/doc-links-test.sh`): compiles with `g++ -std=c++17 -Wall -Wextra -Werror` against Qt 6 (`Qt6Core`, `Qt6Gui`, `Qt6Network`, `Qt6Qml`, `Qt6Quick`, and Qt GUI private headers), loads the emitted patched QML tree from `verify_patches.py`, and exercises `links.rm` storage, journaling, recovery, marker repositioning, and `rm-librarian` message-broker flows.
- **Node navigation test** (`tests/doc-links-navigation.test.mjs`): runs under `node --test` against the emitted patched QML tree to verify back-stack behavior, null-document transitions, Better ToC sidebar actions, and removal of dead sidebar symbols.
- **Fake-SSH installer and uninstaller suites** (`tests/doc-links-install-test.sh` and `tests/doc-links-uninstall-test.sh`): prepend fake `ssh` and `tailscale` shims onto `PATH` against an isolated fake tablet filesystem, covering preflight denials, crash/resume/rollback boundaries, single-writer locks, legacy migration, standalone release bundles, built-in doctor checks, and explicit `--doctor-cmd` hooks. Every failure path needs a negative case that fails closed.
