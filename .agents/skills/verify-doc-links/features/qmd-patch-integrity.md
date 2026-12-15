# QMD patch integrity and release packaging

QMD patch verification proves that `docLinks.qmd` and `linkToDocumentFromSelection.qmd` apply cleanly on top of untouched pinned upstream `betterToc.qmd` and stock `3.26.0.68` QML with zero ambiguous matches, and release packaging proves the distributable bundle ships only owned files with verified checksums and licenses.

## Sub-features

- `patch-apply` applies `betterToc.qmd`, `docLinks.qmd`, and `linkToDocumentFromSelection.qmd` in alphabetical load order against pinned stock `3.26.0.68` QML and emits valid parsed QML.
- `patch-pin-strict` rejects tampered upstream `betterToc.qmd`, drifted stock QML checksums, ambiguous `LOCATE`/`TRAVERSE` targets, and `REPLACE` inside `REBUILD` in owned QMDs.
- `release-bundle` assembles a release directory from `inputs.json` containing only owned QMDs, scripts, licenses, `release-manifest.json`, and `SHA256SUMS`, rejecting forbidden files or tampered checksums.

## How to get to it (user POV)

- Run `python3 verify_patches.py` from the repository root to verify patches against the pinned fixtures.
- Run `python3 package_release.py` (or `--no-archives`) from the repository root to build and verify a release bundle.
- Run `tests/doc-links-test.sh` to execute positive and negative patch and packaging checks together.

## Driving it with verify-doc-links

Preconditions:

- Current working directory is the `remarkable-doc-links` repository root.
- `EVIDENCE_DIR` and `SCRATCH_DIR` exist outside the repo.
- `python3` is installed and `tests/fixtures/doc-links/` is present.

- **Apply patches and emit QML.** Verify the full alphabetical load stack without modifying upstream `betterToc.qmd`. Run `python3 verify_patches.py --emit-dir "${SCRATCH_DIR}/patched-qml" | tee "${EVIDENCE_DIR}/verify-patches.log"`. Exit code is `0` and stdout prints `Verified 3 QMD patch(es) across ... QML file(s).` with emitted `.qml` files under `${SCRATCH_DIR}/patched-qml`.
- **Confirm upstream immutability.** Check that the upstream fixture hash matches `inputs.json`. Run `sha256sum tests/fixtures/doc-links/upstream/betterToc.qmd` and compare against `pinned_upstream["betterToc.qmd"].sha256` in `inputs.json` (`8e7470f00843bf0795155c443c9ebf65caf15b371047c1ee963df3e2d20acb29`). Both hashes match identically.
- **Build and verify owned-only bundle.** Assemble the release tree into scratch space. Run `python3 package_release.py --no-archives --dist-dir "${SCRATCH_DIR}/dist" | tee "${EVIDENCE_DIR}/package-release.log"`. Exit code is `0`, stdout prints `Built release tree: ...`, `files/` contains only `docLinks.qmd` and `linkToDocumentFromSelection.qmd`, and `SHA256SUMS` plus `release-manifest.json` exist inside the bundle.
- **Run negative patch and packaging guards.** Confirm tampered inputs fail closed. Run `tests/doc-links-test.sh | tee "${EVIDENCE_DIR}/offline-suite.log"`. Output includes `ok    negative patch check:` lines (upstream checksum mismatch, missing manifest, broken `ASSERT`, stock checksum drift, strict ambiguity, forbidden `REPLACE` inside `REBUILD`) and `ok    negative packaging check:` lines (license mismatch, missing license, forbidden files, tampered bundle checksum).
- **Proof.** Save `${EVIDENCE_DIR}/verify-patches.log`, `${EVIDENCE_DIR}/package-release.log`, and the `ok` summary lines from `${EVIDENCE_DIR}/offline-suite.log`, then inspect `ls "${SCRATCH_DIR}/dist"/remarkable-doc-links-*/files` before removing `${SCRATCH_DIR}`.

## Gotchas

- `verify_patches.py` enforces strict ambiguity checking and pinned stock QML checksums by default. Never pass `--no-strict` or `--allow-unpinned-stock` to make a real verification run pass.
- Running `package_release.py` without `--dist-dir` writes into `dist/` inside the repo; always pass `--dist-dir "${SCRATCH_DIR}/dist"` during verification so the working tree stays clean.
- Upstream `betterToc.qmd`, `linkBackGesture.qmd`, and any `*.so` binaries are forbidden in the bundle; if any appear under `files/`, packaging fails closed with `RELEASE ERROR:`.
