#!/usr/bin/env bash
set -euo pipefail

repo=$(cd "$(dirname "$0")/.." && pwd)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

for retired in \
  "$repo/remarkable-xovi-native" \
  "$repo/files/betterToc.qmd" \
  "$repo/files/linkBackGesture.qmd"; do
  if [[ -e $retired ]]; then
    echo "FAIL  retired path still exists: $retired" >&2
    exit 1
  fi
done
echo "ok    retired native directory, forked betterToc.qmd, and linkBackGesture.qmd are absent"

upstream_bt="$repo/tests/fixtures/doc-links/upstream/betterToc.qmd"
bt_sha_before=$(sha256sum "$upstream_bt" | cut -d' ' -f1)
python3 "$repo/verify_patches.py" --emit-dir "$tmp/patched-qml"
bt_sha_after=$(sha256sum "$upstream_bt" | cut -d' ' -f1)
if [[ $bt_sha_before != "$bt_sha_after" ]]; then
  echo "FAIL  upstream betterToc.qmd bytes changed during patch verification" >&2
  exit 1
fi
echo "ok    verify_patches.py applied upstream betterToc.qmd + docLinks.qmd + linkToDocumentFromSelection.qmd cleanly (upstream bytes unchanged)"

python3 - "$repo" "$tmp" <<'PY'
import json
import shutil
import subprocess
import sys
from pathlib import Path

repo = Path(sys.argv[1])
tmp = Path(sys.argv[2])
verify_py = repo / "verify_patches.py"
fixtures = repo / "tests/fixtures/doc-links"
stock = fixtures / "stock-qml"
hashtab = fixtures / "hashtab.json"
upstream_bt = fixtures / "upstream/betterToc.qmd"
doc_links = repo / "files/docLinks.qmd"
selection = repo / "files/linkToDocumentFromSelection.qmd"


def expect_fail(name: str, args: list[str], want_substr: str) -> None:
    res = subprocess.run([sys.executable, str(verify_py), *args], capture_output=True, text=True)
    assert res.returncode != 0, f"{name}: expected non-zero exit, got 0\nstdout={res.stdout}\nstderr={res.stderr}"
    combined = res.stdout + "\n" + res.stderr
    assert want_substr in combined, f"{name}: expected {want_substr!r} in output, got:\n{combined}"
    print(f"ok    negative patch check: {name}")


changed_bt = tmp / "changed-betterToc.qmd"
changed_bt.write_text(upstream_bt.read_text(encoding="utf-8") + "\n; tampered\n", encoding="utf-8")
expect_fail(
    "changed upstream betterToc.qmd rejected by checksum",
    ["--upstream-bettertoc", str(changed_bt), "--qmd", str(changed_bt), "--qmd", str(doc_links), "--qmd", str(selection)],
    "sha256 mismatch",
)

renamed_bt_dir = tmp / "tampered-bt-dir"
renamed_bt_dir.mkdir()
tampered_bt_same_name = renamed_bt_dir / "betterToc.qmd"
tampered_bt_same_name.write_text(
    upstream_bt.read_text(encoding="utf-8").replace("Add ToC entry at page %1", "DIFFERENT ACTION at page %1"),
    encoding="utf-8",
)
expect_fail(
    "changed betterToc.qmd passed via --qmd rejected even with default --upstream-bettertoc",
    ["--qmd", str(tampered_bt_same_name), "--qmd", str(doc_links), "--qmd", str(selection)],
    "sha256 mismatch",
)

expect_fail(
    "missing --inputs manifest fails closed instead of dropping sha256 pin",
    ["--inputs", str(tmp / "missing-inputs.json"), "--upstream-bettertoc", str(tampered_bt_same_name)],
    "Declared inputs manifest not found",
)

base_inputs = json.loads((repo / "inputs.json").read_text(encoding="utf-8"))
bt_sha_pinned = base_inputs["pinned_upstream"]["betterToc.qmd"]["sha256"]

bad_fix_inputs = json.loads(json.dumps(base_inputs))
bad_fix_inputs["pinned_upstream"]["betterToc.qmd"]["fixture_path"] = "does-not-exist/betterToc.qmd"
bad_fix_path = tmp / "inputs-bad-fixture.json"
bad_fix_path.write_text(json.dumps(bad_fix_inputs), encoding="utf-8")
expect_fail(
    "explicit --expected-upstream-sha256 still honors --inputs fixture_path",
    ["--inputs", str(bad_fix_path), "--expected-upstream-sha256", bt_sha_pinned],
    "not found",
)

nofix_inputs = json.loads(json.dumps(base_inputs))
del nofix_inputs["pinned_upstream"]["betterToc.qmd"]["fixture_path"]
nofix_path = tmp / "inputs-no-fixture.json"
nofix_path.write_text(json.dumps(nofix_inputs), encoding="utf-8")
expect_fail(
    "missing fixture_path in --inputs fails closed",
    ["--inputs", str(nofix_path)],
    "fixture_path",
)

esc_outside = tmp / "esc-outside"
esc_outside.mkdir()
shutil.copy2(upstream_bt, esc_outside / "betterToc.qmd")
esc_sub = tmp / "esc-sub"
esc_sub.mkdir()
esc_inputs = json.loads(json.dumps(base_inputs))
esc_inputs["pinned_upstream"]["betterToc.qmd"]["fixture_path"] = "../esc-outside/betterToc.qmd"
esc_path = esc_sub / "inputs.json"
esc_path.write_text(json.dumps(esc_inputs), encoding="utf-8")
expect_fail(
    "escaping fixture_path in --inputs rejected",
    ["--inputs", str(esc_path)],
    "escapes manifest root",
)

broken_bt = tmp / "broken-betterToc.qmd"
broken_bt.write_text(
    upstream_bt.read_text(encoding="utf-8").replace("function tocNavigateToCrossDoc(", "function tocRenamedUpstream("),
    encoding="utf-8",
)
expect_fail(
    "changed upstream betterToc.qmd rejected by ASSERT",
    [
        "--upstream-bettertoc", str(broken_bt),
        "--expected-upstream-sha256", "",
        "--qmd", str(broken_bt), "--qmd", str(doc_links), "--qmd", str(selection),
    ],
    "ASSERT",
)

stock_handler_drift = tmp / "stock-handler-drift"
shutil.copytree(stock, stock_handler_drift)
dv_drift = stock_handler_drift / "qml/device/view/documentview/DocumentView.qml"
dv_drift.write_text(
    dv_drift.read_text(encoding="utf-8").replace("loadToc();", "loadToc();\n        firmwareRefresh();"),
    encoding="utf-8",
)
expect_fail(
    "changed stock QML handler rejected by pinned stock checksums",
    ["--stock-qml", str(stock_handler_drift)],
    "Stock QML checksum mismatch",
)

changed_stock = tmp / "stock-changed"
shutil.copytree(stock, changed_stock)
dv_path = changed_stock / "qml/device/view/documentview/DocumentView.qml"
dv_path.write_text(dv_path.read_text(encoding="utf-8").replace("Settings.lastOpen = document.id;", "Settings.changed = document.id;"), encoding="utf-8")
expect_fail(
    "changed stock QML rejected structurally",
    ["--stock-qml", str(changed_stock), "--allow-unpinned-stock"],
    "substream not found",
)

ambig_node_stock = tmp / "stock-ambig-node"
shutil.copytree(stock, ambig_node_stock)
nav_path = ambig_node_stock / "qml/device/view/Navigator.qml"
nav_path.write_text(
    nav_path.read_text(encoding="utf-8").replace(
        "id: documentViewLoader\n    }",
        "id: documentViewLoader\n    }\n    DocLoader {\n        id: documentViewLoader\n    }",
    ),
    encoding="utf-8",
)
expect_fail(
    "ambiguous node selector rejected",
    ["--stock-qml", str(ambig_node_stock), "--allow-unpinned-stock"],
    "ambiguous",
)

ambig_stream_stock = tmp / "stock-ambig-stream"
shutil.copytree(stock, ambig_stream_stock)
dv_ambig = ambig_stream_stock / "qml/device/view/documentview/DocumentView.qml"
dv_ambig.write_text(
    dv_ambig.read_text(encoding="utf-8").replace(
        "Settings.lastOpen = document.id;",
        "Settings.lastOpen = document.id;\n        Settings.lastOpen = document.id;",
    ),
    encoding="utf-8",
)
expect_fail(
    "ambiguous REBUILD substream rejected",
    ["--stock-qml", str(ambig_stream_stock), "--allow-unpinned-stock"],
    "ambiguous REBUILD LOCATE substream",
)

expect_fail(
    "missing upstream betterToc.qmd file rejected",
    ["--upstream-bettertoc", str(tmp / "does-not-exist.qmd")],
    "not found",
)
expect_fail(
    "docLinks.qmd without upstream betterToc.qmd fails closed",
    ["--qmd", str(doc_links), "--qmd", str(selection)],
    "ASSERT",
)

bad_rebuild_qmd = tmp / "z_badRebuild.qmd"
bad_rebuild_qmd.write_text(
    """
AFFECT [[1224665461898798997]]
    TRAVERSE [[8397993708429497603]]
        REBUILD _open_helper
            LOCATE BEFORE { Settings.lastOpen = }
            REPLACE LOCATED WITH { Settings.other = }
        END REBUILD
    END TRAVERSE
END AFFECT
""",
    encoding="utf-8",
)
expect_fail(
    "REPLACE inside REBUILD forbidden in owned QMDs",
    ["--qmd", str(upstream_bt), "--qmd", str(bad_rebuild_qmd)],
    "REPLACE inside REBUILD is forbidden",
)
PY

moc_bin=$(command -v moc || command -v /usr/lib/qt6/moc || command -v moc-qt6 || true)
if [[ -z $moc_bin ]]; then
  echo "FAIL  Qt6 moc not found" >&2
  exit 1
fi

mapfile -t qt_cflags < <(pkg-config --cflags Qt6Core Qt6Gui Qt6Network Qt6Qml Qt6Quick | tr ' ' '\n' | grep -v '^$')
mapfile -t qt_libs < <(pkg-config --libs Qt6Core Qt6Gui Qt6Network Qt6Qml Qt6Quick | tr ' ' '\n' | grep -v '^$')
qt_incdir=$(pkg-config --variable=includedir Qt6Gui)
qt_ver=$(pkg-config --modversion Qt6Gui)

"$moc_bin" "$repo/tests/doc-links-harness.cpp" -o "$tmp/doc-links-harness.moc"

g++ -std=c++17 -Wall -Wextra -Werror -fPIC \
  -I"$tmp" \
  -I"$qt_incdir/QtGui/$qt_ver" \
  -I"$qt_incdir/QtGui/$qt_ver/QtGui" \
  "${qt_cflags[@]}" \
  "$repo/tests/doc-links-harness.cpp" \
  "${qt_libs[@]}" \
  -o "$tmp/doc-links-harness"

"$tmp/doc-links-harness" \
  "$tmp/patched-qml" \
  "$repo/files/docLinks.qmd" \
  "$repo/files/linkToDocumentFromSelection.qmd"

DOC_LINKS_PATCHED_QML_DIR="$tmp/patched-qml" node --test "$repo/tests/doc-links-navigation.test.mjs"

python3 "$repo/package_release.py" --no-archives --dist-dir "$tmp/dist" >/dev/null
python3 - "$repo" "$tmp" <<'PY'
import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path

plugin_root = Path(sys.argv[1])
tmp = Path(sys.argv[2])
dist_root = tmp / "dist"
ver = (plugin_root / "VERSION").read_text(encoding="utf-8").strip()
bundle = dist_root / f"remarkable-doc-links-{ver}"
files_dir = bundle / "files"

bundled = sorted(p.name for p in files_dir.iterdir())
expected = ["docLinks.qmd", "linkToDocumentFromSelection.qmd"]
assert bundled == expected, f"unexpected bundled files: {bundled}"
for doc in ("README.md", "THIRD_PARTY.md", "doc_links_tablet.py", "install.py", "uninstall.py", "VERSION", "LICENSE", "inputs.json", "SHA256SUMS", "release-manifest.json"):
    assert (bundle / doc).is_file(), f"missing bundle file: {doc}"
assert (bundle / "licenses" / "bettertoc-LICENSE").is_file(), "missing bettertoc-LICENSE"

raw_inputs = json.loads((plugin_root / "inputs.json").read_text(encoding="utf-8"))
fixture_rel = raw_inputs["pinned_upstream"]["betterToc.qmd"]["fixture_path"]
assert isinstance(fixture_rel, str) and fixture_rel and not fixture_rel.startswith(("/", "..")), (
    f"inputs.json fixture_path must be a relative in-repo path: {fixture_rel!r}"
)
resolved_fixture = (plugin_root / fixture_rel).resolve()
assert resolved_fixture.is_relative_to(plugin_root.resolve()) and resolved_fixture.is_file(), (
    f"inputs.json fixture_path must resolve to an existing file inside repo: {resolved_fixture}"
)

manifest = json.loads((bundle / "release-manifest.json").read_text(encoding="utf-8"))
assert sorted(manifest["files"].keys()) == [
    "LICENSE", "README.md", "THIRD_PARTY.md", "VERSION",
    "doc_links_tablet.py", "files/docLinks.qmd", "files/linkToDocumentFromSelection.qmd",
    "inputs.json", "install.py", "licenses/bettertoc-LICENSE", "uninstall.py",
]
assert manifest["pinned_upstream"]["betterToc.qmd"]["bundled"] is False

spec = importlib.util.spec_from_file_location("doc_links_install", plugin_root / "install.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
assert sorted(mod.FILES.keys()) == expected, f"unexpected install FILES: {mod.FILES}"
for forbidden in ("betterToc.qmd", "linkBackGesture.qmd", "xovi-message-broker.so", "remarkable-xovi-native.so"):
    assert forbidden not in mod.FILES, f"{forbidden} must not be in install FILES"
assert {"desktop-clipboard-native.so", "remarkable-xovi-native.so", "linkBackGesture.qmd"} <= set(mod.LEGACY_FILES.keys())
assert "betterToc.qmd" not in mod.LEGACY_FILES, "betterToc.qmd must never be in LEGACY_FILES"
assert "xovi-message-broker.so" not in mod.LEGACY_FILES, "xovi-message-broker.so must never be in LEGACY_FILES"
assert not hasattr(mod, "download_broker_binary"), "download_broker_binary must be removed"
assert not hasattr(mod, "BROKER_RELEASE_URL"), "BROKER_RELEASE_URL must be removed"
for qmd in expected:
    assert mod.source_payload_path(qmd).is_file(), f"install payload missing: {qmd}"
for bad in ("betterToc.qmd", "linkBackGesture.qmd", "remarkable-xovi-native.so", "xovi-message-broker.so"):
    try:
        mod.source_payload_path(bad)
    except mod.InstallError:
        pass
    else:
        raise AssertionError(f"source_payload_path must reject {bad}")

for doc in ("README.md", "THIRD_PARTY.md"):
    text = (bundle / doc).read_text(encoding="utf-8")
    assert "v0.3.1" in text, f"{doc} must name pinned rm-librarian v0.3.1"

pkg_spec = importlib.util.spec_from_file_location("doc_links_pkg", plugin_root / "package_release.py")
pkg_mod = importlib.util.module_from_spec(pkg_spec)
pkg_spec.loader.exec_module(pkg_mod)


tmp_resolved = tmp.resolve()
tmp_ancestors = {tmp_resolved, *tmp_resolved.parents}


def ignore_repo_junk(dirpath: str, names: list[str]) -> set[str]:
    base_dir = Path(dirpath)
    ignored = {n for n in names if n in {".git", "dist", "tests", "__pycache__", ".doc-links-tmp"}}
    for n in names:
        if n not in ignored and (base_dir / n).resolve() in tmp_ancestors:
            ignored.add(n)
    return ignored


def make_copy(name: str) -> Path:
    dst = tmp / f"pkg-{name}"
    shutil.copytree(plugin_root, dst, ignore=ignore_repo_junk)
    return dst


def expect_pkg_fail(name: str, pkg_dir: Path, extra_args: list[str], want: str) -> None:
    res = subprocess.run(
        [sys.executable, str(plugin_root / "package_release.py"), "--no-archives", "--inputs", str(pkg_dir / "inputs.json"), "--dist-dir", str(tmp / f"dist-{name}"), *extra_args],
        capture_output=True,
        text=True,
    )
    assert res.returncode != 0, f"pkg negative {name}: expected non-zero exit"
    out = res.stdout + "\n" + res.stderr
    assert "RELEASE ERROR:" in res.stderr, f"pkg negative {name}: expected clean RELEASE ERROR on stderr, got:\n{out}"
    assert "Traceback" not in out and "NameError" not in out, f"pkg negative {name}: unexpected traceback:\n{out}"
    assert want in out, f"pkg negative {name}: expected {want!r} in:\n{out}"
    print(f"ok    negative packaging check: {name}")


fixtures_dir = plugin_root / "tests/fixtures/doc-links"
upstream_fixture = fixtures_dir / "upstream/betterToc.qmd"

c_lic = make_copy("bad-license")
(c_lic / "LICENSE").write_text("tampered\n", encoding="utf-8")
expect_pkg_fail("mismatched license checksum", c_lic, ["--upstream-bettertoc", str(upstream_fixture)], "License checksum mismatch")

c_mlic = make_copy("missing-license")
(c_mlic / "licenses/bettertoc-LICENSE").unlink()
expect_pkg_fail("missing license file", c_mlic, ["--upstream-bettertoc", str(upstream_fixture)], "Missing declared license file")

for bad_name in ("betterToc.qmd", "linkBackGesture.qmd", "rogue.so"):
    c_forb = make_copy(f"forb-{bad_name}")
    (c_forb / "files" / bad_name).write_text("nope\n", encoding="utf-8")
    expect_pkg_fail(f"forbidden file {bad_name}", c_forb, ["--upstream-bettertoc", str(upstream_fixture)], "Forbidden file present")

c_missing_up = make_copy("missing-up")
expect_pkg_fail("missing declared upstream betterToc.qmd fixture", c_missing_up, [], "Pinned upstream betterToc.qmd not found")

c_esc_up = make_copy("escaping-up")
esc_pkg_inputs = json.loads((c_esc_up / "inputs.json").read_text(encoding="utf-8"))
esc_pkg_inputs["pinned_upstream"]["betterToc.qmd"]["fixture_path"] = "../outside/betterToc.qmd"
(c_esc_up / "inputs.json").write_text(json.dumps(esc_pkg_inputs, indent=2) + "\n", encoding="utf-8")
expect_pkg_fail("escaping fixture_path in inputs.json rejected", c_esc_up, [], "escapes manifest root")

no_sums_fixtures = tmp / "fixtures-no-sums"
shutil.copytree(fixtures_dir, no_sums_fixtures)
(no_sums_fixtures / "stock-qml-checksums.json").unlink()
c_no_sums = make_copy("missing-stock-sums")
expect_pkg_fail(
    "missing stock-qml-checksums.json rejected during packaging",
    c_no_sums,
    ["--upstream-bettertoc", str(no_sums_fixtures / "upstream/betterToc.qmd")],
    "Stock QML checksums manifest missing",
)

bad_up = tmp / "tampered-up-bt.qmd"
bad_up.write_text("; wrong\n", encoding="utf-8")
c_up = make_copy("bad-up")
expect_pkg_fail("tampered upstream betterToc.qmd", c_up, ["--upstream-bettertoc", str(bad_up)], "sha256 mismatch")

c_broken_patch = make_copy("broken-patch")
(c_broken_patch / "files/docLinks.qmd").write_text(
    (c_broken_patch / "files/docLinks.qmd").read_text(encoding="utf-8").replace(
        "LOCATE BEFORE { Settings.lastOpen = document.id; }",
        "LOCATE BEFORE { Settings.lastOpen = document.nonexistent; }",
    ),
    encoding="utf-8",
)
expect_pkg_fail(
    "broken docLinks.qmd rejected during packaging",
    c_broken_patch,
    ["--upstream-bettertoc", str(upstream_fixture)],
    "Patch verification failed",
)

tampered_bundle = tmp / "tampered-bundle"
shutil.copytree(bundle, tampered_bundle)
(tampered_bundle / "files/docLinks.qmd").write_text("; tampered\n", encoding="utf-8")
try:
    pkg_mod.verify_built_bundle(tampered_bundle, forbidden=json.loads((plugin_root / "inputs.json").read_text())["forbidden_bundle_entries"])
except pkg_mod.ReleaseError as exc:
    assert "Bundle checksum mismatch" in str(exc)
    print("ok    negative packaging check: built bundle checksum tampering rejected")
else:
    raise AssertionError("verify_built_bundle must reject tampered bundle file")

print("ok    packaging builds owned-only QMD bundle from inputs.json and installer aligns inventory")
PY

"$repo/tests/doc-links-install-test.sh"
"$repo/tests/doc-links-uninstall-test.sh"
