# SPDX-License-Identifier: GPL-2.0-only
"""Regression for M4-R1. Run only on a disposable, writable source extraction."""
from hashlib import sha256
import os
import json
from pathlib import Path
from unittest.mock import patch
import subprocess
import sys


def main(root, build):
    if (root / ".git").exists() or not (root / "SHA256SUMS").is_file():
        raise ValueError("A disposable source archive extraction is required")
    subprocess.run(["sha256sum", "--quiet", "-c", "SHA256SUMS"], cwd=root, check=True)
    sys.path.insert(0, str(root / "packaging"))
    from meson_stage import distribution_files
    import ui_build

    def compile_stage(*, succeeds=True):
        result = subprocess.run(["meson", "compile", "-C", str(build), "-v", "stage"])
        if (result.returncode == 0) != succeeds:
            raise RuntimeError(f"Unexpected compilation result: {result.returncode}")

    def refused():
        try:
            distribution_files(build)
        except ValueError as error:
            print("Refused:", error, flush=True)
        else:
            raise AssertionError("Stale stage accepted")

    def digest(path):
        return sha256(path.read_bytes()).hexdigest()

    baseline = distribution_files(build)
    for source, output, invalid, valid in (
        ("python/pipewire_writer.c", "python/pipewire_writer.so",
         lambda data: b"#error STALE_SOURCE\n" + data,
         lambda data: data + b"\nint ob_m5_test_symbol(void) { return 45; }\n"),
        ("python/meter_peaks.c", "python/pipewire_writer.so",
         lambda data: b"#error STALE_SOURCE\n" + data,
         lambda data: data + b"\nint ob_m5_test_peaks(void) { return 46; }\n"),
        ("python/peq.c", "python/pipewire_writer.so",
         lambda data: b"#error STALE_SOURCE\n" + data,
         lambda data: data + b"\nint ob_test_peq(void) { return 47; }\n"),
        ("python/tone.c", "python/pipewire_writer.so",
         lambda data: b"#error STALE_SOURCE\n" + data,
         lambda data: data + b"\nint ob_test_tone(void) { return 48; }\n"),
        ("python/tone.h", "python/pipewire_writer.so",
         lambda data: b"#error STALE_SOURCE\n" + data,
         lambda data: data + b"\nint ob_test_header(void) { return 49; }\n"),
        ("python/pipewire_graph.c", "python/pipewire_writer.so",
         lambda data: b"#error STALE_SOURCE\n" + data,
         lambda data: data + b"\nint ob_test_graph(void) { return 50; }\n"),
        ("python/pipewire_graph.h", "python/pipewire_writer.so",
         lambda data: b"#error STALE_SOURCE\n" + data,
         lambda data: data + b"\n__attribute__((weak)) int ob_test_graph_header(void) { return 51; }\n"),
        ("python/event_journal.c", "python/pipewire_writer.so",
         lambda data: b"#error STALE_SOURCE\n" + data,
         lambda data: data + b"\nint ob_test_journal(void) { return 52; }\n"),
        ("python/event_journal.h", "python/pipewire_writer.so",
         lambda data: b"#error STALE_SOURCE\n" + data,
         lambda data: data + b"\n__attribute__((weak)) int ob_test_journal_header(void) { return 53; }\n"),
        ("po/openblaster-python-fr.po", "po/openblaster.mo",
         lambda data: b"bad PO input\n" + data,
         lambda data: data + b'\nmsgid "M5 proof test"\nmsgstr "Preuve M5"\n'),
    ):
        path = root / source
        product = build / output
        original = path.read_bytes()
        stamp = path.stat()
        original_sha = digest(product)

        def change(data):
            path.write_bytes(data)
            os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            assert path.stat().st_mtime_ns == stamp.st_mtime_ns

        try:
            change(invalid(original))
            refused()
            compile_stage(succeeds=False)
            refused()
            assert digest(product) == original_sha
            change(valid(original))
            refused()
            compile_stage()
            distribution_files(build)
            assert digest(product) != original_sha
        finally:
            change(original)
        refused()
        compile_stage()
        assert distribution_files(build) == baseline
        assert digest(product) == original_sha
        print("PASS preserved mtime:", source, flush=True)

    for name in ("python/native-proof.json", "po/catalog-proof.json"):
        proof = build / name
        proof.unlink()
        refused()
        compile_stage()
        assert distribution_files(build) == baseline
        print("PASS missing proof:", name, flush=True)

    for name in ("python/pipewire_writer.so", "po/openblaster.mo"):
        path = build / name
        original_sha = digest(path)
        stamp = path.stat()
        path.write_bytes(path.read_bytes() + b"alteration")
        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        refused()
        compile_stage()
        assert distribution_files(build) == baseline
        assert digest(path) == original_sha
        print("PASS altered product:", name, flush=True)

    recipe = root / "python/meson.build"
    original = recipe.read_bytes()
    stamp = recipe.stat()
    try:
        recipe.write_bytes(original + b"\n# Changed recipe with preserved date\n")
        os.utime(recipe, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        refused()
        compile_stage(succeeds=False)
        refused()
    finally:
        recipe.write_bytes(original)
        os.utime(recipe, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    compile_stage()
    assert distribution_files(build) == baseline
    print("PASS stale configured recipe refused", flush=True)

    # The UI bundle embeds exact XML bytes, including comments. Test the
    # producer separately from the native and catalogue snapshot format.
    source = root / "data/ui/components/panel.ui"
    product = build / ui_build.PRODUCT
    proof = build / ui_build.PROOF
    original = source.read_bytes()
    stamp = source.stat()
    original_product = product.read_bytes()

    def change_ui(data):
        source.write_bytes(data)
        os.utime(source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        assert source.stat().st_mtime_ns == stamp.st_mtime_ns

    try:
        for invalid in (b"<invalid", original.replace(b'class="GtkLabel"', b'class="GtkUnknown"'),
                        original.replace(b'id="heading"', b'id="unknown"')):
            change_ui(invalid)
            refused()
            compile_stage(succeeds=False)
            refused()
            assert product.read_bytes() == original_product
        change_ui(original + b"\n<!-- UI proof regression -->\n")
        refused()
        # Forgery with consistent hashes but stale embedded XML must fail.
        data, fingerprints = ui_build.inputs(build)
        proof.write_text(json.dumps(ui_build.record(original_product, data, fingerprints)))
        refused()
        compile_stage()
        distribution_files(build)
        assert product.read_bytes() != original_product
        print("PASS XML with preserved mtime and forged proof", flush=True)
        prior_bundle, prior_proof = product.read_bytes(), proof.read_bytes()
        change_ui(original)
        compiler = json.loads((build / ui_build.CONFIG).read_bytes())["compiler"]
        real_run = subprocess.run

        def mutate_after_compiler(*args, **kwargs):
            result = real_run(*args, **kwargs)
            change_ui(original + b"\n<!-- concurrent edit -->\n")
            return result

        with patch.object(ui_build.subprocess, "run", side_effect=mutate_after_compiler):
            try:
                ui_build.build_resources(build, compiler)
            except ValueError as error:
                assert "changed during compilation" in str(error), error
            else:
                raise AssertionError("Concurrent edit was sealed")
        assert (product.read_bytes(), proof.read_bytes()) == (prior_bundle, prior_proof)
        refused()
        print("PASS concurrent XML edit rejected before publication", flush=True)
    finally:
        change_ui(original)
    compile_stage()
    assert distribution_files(build) == baseline and product.read_bytes() == original_product

    # An absent source and every invalid product/receipt require refusal and
    # a real compile, even when the regenerated bundle has identical bytes.
    source.unlink()
    try:
        refused()
        compile_stage(succeeds=False)
    finally:
        change_ui(original)
    for damaged in (None, b"invalid JSON", b"{}"):
        if damaged is None:
            proof.unlink()
        else:
            proof.write_bytes(damaged)
        refused()
        old_mtime = product.stat().st_mtime_ns
        compile_stage()
        assert product.stat().st_mtime_ns != old_mtime
        assert distribution_files(build) == baseline
    for damaged in (None, original_product + b"corrupt"):
        if damaged is None:
            product.unlink()
        else:
            product.write_bytes(damaged)
        refused()
        compile_stage()
        assert distribution_files(build) == baseline and product.read_bytes() == original_product
    print("PASS missing XML, absent/corrupt UI receipts and bundles", flush=True)

    for recipe, replacement in (
        (root / "data/ui/meson.build", lambda data: data + b"\n# UI recipe changed\n"),
        (root / "data/ui/resources.xml", lambda data: data.replace(b"components/panel.ui", b"missing.ui")),
    ):
        content, stamp = recipe.read_bytes(), recipe.stat()
        try:
            recipe.write_bytes(replacement(content))
            os.utime(recipe, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            refused()
            compile_stage(succeeds=False)
            refused()
        finally:
            recipe.write_bytes(content)
            os.utime(recipe, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        compile_stage()
        assert distribution_files(build) == baseline
    print("PASS stale UI recipe and manifest referencing missing resource", flush=True)

    frame = root / "data/ui/shell/frame.ui"
    content, stamp = frame.read_bytes(), frame.stat()

    def change_frame(data):
        frame.write_bytes(data)
        os.utime(frame, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        assert frame.stat().st_mtime_ns == stamp.st_mtime_ns

    try:
        for invalid in (b"<invalid", content.replace(b'id="footer"', b'id="missing"'),
                        content.replace(b'class="GtkGrid" id="footer"', b'class="GtkBox" id="footer"'),
                        content.replace(b'<object class="GtkGrid" id="footer">',
                                        b'<object class="GtkGrid" id="footer"><signal name="map" handler="unexpected"/>')):
            change_frame(invalid)
            refused()
            compile_stage(succeeds=False)
            refused()
            assert product.read_bytes() == original_product
        change_frame(content + b"\n<!-- frame proof regression -->\n")
        refused()
        data, fingerprints = ui_build.inputs(build)
        proof.write_text(json.dumps(ui_build.record(original_product, data, fingerprints)))
        refused()
        compile_stage()
        distribution_files(build)
        assert product.read_bytes() != original_product
    finally:
        change_frame(content)
    compile_stage()
    assert distribution_files(build) == baseline and product.read_bytes() == original_product
    print("PASS frame XML, type/ID/signal bindings, preserved mtime and forged proof", flush=True)

    navigation = root / "data/ui/shell/navigation.ui"
    content, stamp = navigation.read_bytes(), navigation.stat()

    def change_navigation(data):
        navigation.write_bytes(data)
        os.utime(navigation, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))

    try:
        for invalid in (b"<invalid", content.replace(b'id="brand_name"', b'id="missing"'),
                        content.replace(b'class="GtkLabel"', b'class="GtkBox"'),
                        content.replace(b'<template class="ObNavigation" parent="GtkBox">',
                                        b'<template class="ObNavigation" parent="GtkBox"><signal name="map" handler="unexpected"/>')):
            change_navigation(invalid)
            refused()
            compile_stage(succeeds=False)
            refused()
            assert product.read_bytes() == original_product
        change_navigation(content + b"\n<!-- navigation proof regression -->\n")
        refused()
        data, fingerprints = ui_build.inputs(build)
        proof.write_text(json.dumps(ui_build.record(original_product, data, fingerprints)))
        refused()
        compile_stage()
        assert product.read_bytes() != original_product
        distribution_files(build)
    finally:
        change_navigation(content)
    compile_stage()
    assert distribution_files(build) == baseline and product.read_bytes() == original_product
    print("PASS navigation XML, binding, preserved mtime and forged proof", flush=True)

    footer = root / "data/ui/shell/footer.ui"
    content, stamp = footer.read_bytes(), footer.stat()

    def change_footer(data):
        footer.write_bytes(data)
        os.utime(footer, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))

    try:
        for invalid in (b"<invalid", content.replace(b'id="scale"', b'id="missing"'),
                        content.replace(b'class="GtkScale"', b'class="GtkBox"'),
                        content.replace(b'<object class="GtkBox" id="output">',
                                        b'<object class="GtkBox" id="output"><signal name="map" handler="unexpected"/>')):
            change_footer(invalid)
            refused()
            compile_stage(succeeds=False)
            refused()
            assert product.read_bytes() == original_product
        change_footer(content + b"\n<!-- footer proof regression -->\n")
        refused()
        data, fingerprints = ui_build.inputs(build)
        proof.write_text(json.dumps(ui_build.record(original_product, data, fingerprints)))
        refused()
        compile_stage()
        assert product.read_bytes() != original_product
        distribution_files(build)
    finally:
        change_footer(content)
    compile_stage()
    assert distribution_files(build) == baseline and product.read_bytes() == original_product
    print("PASS footer XML, binding, preserved mtime and forged proof", flush=True)

    proofs = [build / name for name in ("python/native-proof.json", "po/catalog-proof.json", str(ui_build.PROOF))]
    before = [p.read_bytes() for p in proofs]
    compile_stage()
    assert [p.read_bytes() for p in proofs] == before
    print("PASS unchanged inputs kept the same producer receipts", flush=True)


if __name__ == "__main__":
    main(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))
