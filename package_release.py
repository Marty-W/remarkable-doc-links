#!/usr/bin/env python3
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import shutil
import tarfile
from pathlib import Path
from typing import Iterable

ROOT = Path(__file__).resolve().parent
DIST_DIR = ROOT / "dist"
DEFAULT_INPUTS = ROOT / "inputs.json"


class ReleaseError(RuntimeError):
    pass


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_inputs(inputs_path: Path) -> dict[str, object]:
    if not inputs_path.is_file():
        raise ReleaseError(f"Declared inputs manifest missing: {inputs_path}")
    try:
        data = json.loads(inputs_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ReleaseError(f"Invalid JSON in {inputs_path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ReleaseError(f"Declared inputs manifest must be an object: {inputs_path}")
    for key in ("package", "firmware", "license", "owned_qmds", "release_files", "licenses", "pinned_upstream", "forbidden_bundle_entries"):
        if key not in data:
            raise ReleaseError(f"Declared inputs manifest missing required key: {key}")
    return data


def version(root: Path = ROOT) -> str:
    return (root / "VERSION").read_text(encoding="utf-8").strip()


def matches_forbidden(rel_path: str, patterns: list[str]) -> str | None:
    name = Path(rel_path).name
    for pat in patterns:
        if fnmatch.fnmatch(name, pat) or fnmatch.fnmatch(rel_path, pat):
            return pat
    return None


def verify_inputs(
    manifest: dict[str, object],
    *,
    root: Path = ROOT,
    inputs_path: Path = DEFAULT_INPUTS,
    upstream_bettertoc: Path | None = None,
) -> dict[str, str]:
    owned_qmds = manifest["owned_qmds"]
    release_files = manifest["release_files"]
    licenses = manifest["licenses"]
    pinned_upstream = manifest["pinned_upstream"]
    forbidden = list(manifest["forbidden_bundle_entries"])

    if not isinstance(owned_qmds, dict) or not owned_qmds:
        raise ReleaseError("owned_qmds must be a non-empty object")
    if not isinstance(release_files, list) or not release_files:
        raise ReleaseError("release_files must be a non-empty list")
    if not isinstance(licenses, dict) or not licenses:
        raise ReleaseError("licenses must be a non-empty object")
    if not isinstance(pinned_upstream, dict):
        raise ReleaseError("pinned_upstream must be an object")

    # Verify pinned upstream entries are never declared bundled
    for dep_name, dep_info in pinned_upstream.items():
        if not isinstance(dep_info, dict):
            raise ReleaseError(f"Invalid pinned_upstream entry: {dep_name}")
        if dep_info.get("bundled") is not False:
            raise ReleaseError(f"Pinned upstream dependency {dep_name} must declare bundled=false")

    # Verify files/ directory contains strictly the declared owned QMDs and zero forbidden files
    files_dir = root / "files"
    if not files_dir.is_dir():
        raise ReleaseError(f"Missing QMD directory: {files_dir}")
    actual_qmds = sorted(p.name for p in files_dir.iterdir() if p.is_file())
    declared_qmds = sorted(owned_qmds.keys())
    for name in actual_qmds:
        hit = matches_forbidden(f"files/{name}", forbidden)
        if hit:
            raise ReleaseError(f"Forbidden file present in files/: {name} (matched {hit})")
    if actual_qmds != declared_qmds:
        raise ReleaseError(f"files/ inventory mismatch: actual={actual_qmds}, declared={declared_qmds}")

    checksums: dict[str, str] = {}

    # Check owned QMDs
    for qmd_name, meta in owned_qmds.items():
        if not isinstance(meta, dict) or "path" not in meta:
            raise ReleaseError(f"Invalid owned_qmds entry: {qmd_name}")
        rel = str(meta["path"])
        hit = matches_forbidden(rel, forbidden)
        if hit:
            raise ReleaseError(f"Declared owned QMD is forbidden: {rel} (matched {hit})")
        src = root / rel
        if not src.is_file():
            raise ReleaseError(f"Missing owned QMD: {src}")
        checksums[rel] = sha256_file(src)

    # Check release files
    for rel in release_files:
        src = inputs_path if rel == "inputs.json" else root / str(rel)
        if not src.is_file():
            raise ReleaseError(f"Missing required release file: {src}")
        checksums[str(rel)] = sha256_file(src)

    # Check license files against pinned sha256s
    for lic_key, lic_meta in licenses.items():
        if not isinstance(lic_meta, dict) or "path" not in lic_meta or "sha256" not in lic_meta:
            raise ReleaseError(f"Invalid license entry: {lic_key}")
        rel = str(lic_meta["path"])
        src = root / rel
        if not src.is_file():
            raise ReleaseError(f"Missing declared license file: {src}")
        actual = sha256_file(src)
        expected = str(lic_meta["sha256"])
        if actual != expected:
            raise ReleaseError(f"License checksum mismatch for {rel}: got {actual}, expected {expected}")
        checksums[rel] = actual

    # Verify THIRD_PARTY.md cites pinned upstream Better ToC commit and rm-librarian version
    third_party_path = root / "THIRD_PARTY.md"
    third_party_text = third_party_path.read_text(encoding="utf-8")
    bt_info = pinned_upstream.get("betterToc.qmd", {})
    lib_info = pinned_upstream.get("rm-librarian", {})
    bt_commit = str(bt_info.get("commit", ""))
    bt_sha = str(bt_info.get("sha256", ""))
    lib_ver = str(lib_info.get("version", ""))
    if not bt_commit or bt_commit not in third_party_text:
        raise ReleaseError(f"THIRD_PARTY.md must cite pinned upstream betterToc commit {bt_commit}")
    if not lib_ver or lib_ver not in third_party_text:
        raise ReleaseError(f"THIRD_PARTY.md must cite pinned rm-librarian version {lib_ver}")

    # Verify pinned upstream betterToc.qmd fixture sha256 when provided or present
    fixture_candidate: Path | None = None
    explicit_upstream = upstream_bettertoc is not None
    if upstream_bettertoc is not None:
        fixture_candidate = upstream_bettertoc
    elif bt_info.get("fixture_path"):
        candidate = (inputs_path.parent / str(bt_info["fixture_path"])).resolve()
        if candidate.exists():
            fixture_candidate = candidate

    if fixture_candidate is not None:
        if not fixture_candidate.is_file():
            raise ReleaseError(f"Upstream betterToc.qmd not found: {fixture_candidate}")
        actual_bt = sha256_file(fixture_candidate)
        if actual_bt != bt_sha:
            raise ReleaseError(
                f"Pinned upstream betterToc.qmd sha256 mismatch: got {actual_bt}, expected {bt_sha}"
            )
    elif explicit_upstream:
        raise ReleaseError("Upstream betterToc.qmd path was not provided")

    return checksums


def build_release(
    version_string: str,
    manifest: dict[str, object],
    *,
    root: Path = ROOT,
    inputs_path: Path = DEFAULT_INPUTS,
    dist_dir: Path = DIST_DIR,
    upstream_bettertoc: Path | None = None,
) -> Path:
    source_checksums = verify_inputs(
        manifest,
        root=root,
        inputs_path=inputs_path,
        upstream_bettertoc=upstream_bettertoc,
    )

    package_name = str(manifest["package"])
    release_name = f"{package_name}-{version_string}"
    release_root = dist_dir / release_name
    if release_root.exists():
        shutil.rmtree(release_root)

    (release_root / "files").mkdir(parents=True)
    (release_root / "licenses").mkdir(parents=True)

    copied_paths: set[str] = set()

    for rel in manifest["release_files"]:
        rel_str = str(rel)
        src = inputs_path if rel_str == "inputs.json" else root / rel_str
        dst = release_root / rel_str
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        copied_paths.add(rel_str)

    for lic_meta in manifest["licenses"].values():
        rel_str = str(lic_meta["path"])
        dst = release_root / rel_str
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / rel_str, dst)
        copied_paths.add(rel_str)

    for qmd_meta in manifest["owned_qmds"].values():
        rel_str = str(qmd_meta["path"])
        dst = release_root / rel_str
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / rel_str, dst)
        copied_paths.add(rel_str)

    # Verify built tree contents and generate SHA256SUMS + release-manifest.json
    forbidden = list(manifest["forbidden_bundle_entries"])
    actual_rel_files = sorted(
        p.relative_to(release_root).as_posix()
        for p in release_root.rglob("*")
        if p.is_file()
    )
    if actual_rel_files != sorted(copied_paths):
        raise ReleaseError(
            f"Built release tree mismatch: actual={actual_rel_files}, expected={sorted(copied_paths)}"
        )

    bundle_checksums: dict[str, str] = {}
    for rel_str in actual_rel_files:
        hit = matches_forbidden(rel_str, forbidden)
        if hit:
            raise ReleaseError(f"Forbidden file entered release tree: {rel_str} (matched {hit})")
        digest = sha256_file(release_root / rel_str)
        if digest != source_checksums[rel_str]:
            raise ReleaseError(f"Copied file checksum mismatch for {rel_str}")
        bundle_checksums[rel_str] = digest

    release_manifest = {
        "package": package_name,
        "version": version_string,
        "firmware": manifest["firmware"],
        "license": manifest["license"],
        "files": bundle_checksums,
        "pinned_upstream": manifest["pinned_upstream"],
    }
    manifest_text = json.dumps(release_manifest, indent=2, sort_keys=True) + "\n"
    (release_root / "release-manifest.json").write_text(manifest_text, encoding="utf-8")

    sha_lines = [f"{bundle_checksums[rel]}  {rel}" for rel in sorted(bundle_checksums)]
    sha_lines.append(f"{sha256_file(release_root / 'release-manifest.json')}  release-manifest.json")
    (release_root / "SHA256SUMS").write_text("\n".join(sha_lines) + "\n", encoding="utf-8")

    verify_built_bundle(release_root, forbidden=forbidden)
    return release_root


def verify_built_bundle(release_root: Path, *, forbidden: list[str]) -> None:
    sums_path = release_root / "SHA256SUMS"
    if not sums_path.is_file():
        raise ReleaseError(f"Missing SHA256SUMS in {release_root}")
    recorded: dict[str, str] = {}
    for line in sums_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        parts = line.split("  ", 1)
        if len(parts) != 2:
            raise ReleaseError(f"Malformed SHA256SUMS line: {line!r}")
        digest, rel = parts
        target = release_root / rel
        if not target.is_file():
            raise ReleaseError(f"SHA256SUMS references missing file: {rel}")
        actual = sha256_file(target)
        if actual != digest:
            raise ReleaseError(f"Bundle checksum mismatch for {rel}: got {actual}, expected {digest}")
        recorded[rel] = digest

    actual_files = sorted(
        p.relative_to(release_root).as_posix()
        for p in release_root.rglob("*")
        if p.is_file() and p.name != "SHA256SUMS"
    )
    if actual_files != sorted(recorded.keys()):
        raise ReleaseError(f"SHA256SUMS coverage mismatch: actual={actual_files}, recorded={sorted(recorded)}")
    for rel in actual_files:
        hit = matches_forbidden(rel, forbidden)
        if hit:
            raise ReleaseError(f"Forbidden bundle file detected during verification: {rel} (matched {hit})")


def build_archives(release_root: Path) -> tuple[Path, Path]:
    zip_path = Path(shutil.make_archive(str(release_root), "zip", root_dir=release_root.parent, base_dir=release_root.name))
    tar_path = Path(str(release_root) + ".tar.gz")
    with tarfile.open(tar_path, "w:gz") as tar:
        tar.add(release_root, arcname=release_root.name)
    return zip_path, tar_path


def parse_args(argv: Iterable[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build a remarkable-doc-links release bundle from declared pinned inputs")
    parser.add_argument("--version", help="override version string")
    parser.add_argument("--dist-dir", type=Path, default=DIST_DIR, help="output directory (default: dist/)")
    parser.add_argument("--inputs", type=Path, default=DEFAULT_INPUTS, help="declared inputs manifest (default: inputs.json)")
    parser.add_argument("--upstream-bettertoc", type=Path, default=None, help="optional upstream betterToc.qmd path to verify against pinned sha256")
    parser.add_argument("--no-archives", action="store_true", help="only build the directory tree")
    return parser.parse_args(list(argv) if argv is not None else None)


def main(argv: Iterable[str] | None = None) -> int:
    args = parse_args(argv)
    inputs_path = args.inputs.resolve()
    root = inputs_path.parent
    manifest = load_inputs(inputs_path)
    version_string = args.version or version(root)
    release_root = build_release(
        version_string,
        manifest,
        root=root,
        inputs_path=inputs_path,
        dist_dir=args.dist_dir,
        upstream_bettertoc=args.upstream_bettertoc,
    )
    print(f"Built release tree: {release_root}")

    if not args.no_archives:
        zip_path, tar_path = build_archives(release_root)
        print(f"Built zip: {zip_path}")
        print(f"Built tar.gz: {tar_path}")

    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ReleaseError as exc:
        print(f"RELEASE ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
