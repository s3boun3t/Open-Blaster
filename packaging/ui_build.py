# SPDX-License-Identifier: GPL-2.0-only
"""Compile UI resource snapshots and attest the actual bundle bytes."""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET

from gi.repository import Gio, GLib

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_proof import ROOT, digest, read, write

UI_DIR = Path("data/ui")
PRODUCT = UI_DIR / "openblaster-ui.gresource"
PROOF = UI_DIR / "ui-proof.json"
CONFIG = UI_DIR / "ui-config.json"
PREFIX = "/org/openblaster/OpenBlaster/ui"
FILES = ("components/panel.ui", "shell/frame.ui", "shell/navigation.ui", "shell/footer.ui")
RECIPES = ("meson.build", "data/ui/meson.build", "packaging/ui_build.py", "packaging/build_proof.py")


def configuration(compiler):
    tool = Path(compiler).resolve(strict=True)
    return {"compiler": str(tool), "compiler_sha256": digest(read(tool)),
            "recipes": {name: digest(read(ROOT / name)) for name in RECIPES},
            "options": ["--sourcedir", "--target"]}


def sources():
    data = {name: read(ROOT / UI_DIR / name) for name in ("resources.xml", *FILES)}
    try:
        manifest = ET.fromstring(data["resources.xml"])
        group, = manifest
        if (manifest.tag != "gresources" or manifest.attrib or group.tag != "gresource"
                or group.attrib != {"prefix": PREFIX}
                or tuple(node.text for node in group) != FILES
                or any(node.tag != "file" or node.attrib or len(node) for node in group)):
            raise ValueError("UI resource manifest differs from the declared inputs")
        for name in FILES:
            document = ET.fromstring(data[name])
            if document.tag != "interface":
                raise ValueError(f"Invalid UI document: {name}")
        # The pilot has one composite and one bound child. Fail before staging
        # if the declared template or its Python binding is missing/renamed.
        panel = ET.fromstring(data["components/panel.ui"])
        template = panel.find("template")
        heading = panel.find("template/child/object")
        if (template is None or template.attrib != {"class": "ObPanel", "parent": "GtkBox"}
                or heading is None or heading.attrib != {"class": "GtkLabel", "id": "heading"}
                or panel.findall(".//object") != [heading]):
            raise ValueError("Invalid ObPanel template or heading binding")
        # The static frame has exactly the named native widgets consumed by
        # the Python adapter, with no custom classes or undeclared objects.
        frame = ET.fromstring(data["shell/frame.ui"])
        expected = {
            "frame": "GtkScrolledWindow", "shell": "GtkBox", "body": "GtkGrid",
            "navigation": "GtkScrolledWindow", "main_area": "GtkBox", "scroll": "GtkScrolledWindow",
            "workspace": "GtkGrid", "identity_column": "GtkBox", "identity": "GtkBox",
            "grid": "GtkGrid", "session_status": "GtkLabel", "footer": "GtkGrid",
        }
        objects = frame.findall(".//object")
        bindings = {node.get("id"): node.get("class") for node in objects}
        if (len(objects) != len(expected) or bindings != expected or len(frame) != 1
                or frame[0].tag != "object" or frame[0].get("id") != "frame" or frame.findall(".//signal")):
            raise ValueError("Invalid frame template or widget binding")
        navigation = ET.fromstring(data["shell/navigation.ui"])
        template = navigation.find("template")
        expected = {"brand": "GtkBox", "brand_name": "GtkLabel"}
        objects = navigation.findall(".//object")
        bindings = {node.get("id"): node.get("class") for node in objects}
        if (len(navigation) != 1 or template is None
                or template.attrib != {"class": "ObNavigation", "parent": "GtkBox"}
                or len(objects) != len(expected) or bindings != expected
                or navigation.findall(".//signal")):
            raise ValueError("Invalid ObNavigation template or widget binding")
        footer = ET.fromstring(data["shell/footer.ui"])
        expected = {
            "volume_adjustment": "GtkAdjustment",
            "output": "GtkBox",
            "headphones": "GtkButton",
            "headphones_face": "GtkBox",
            "headphones_icon": "GtkImage",
            "headphones_title": "GtkLabel",
            "speakers": "GtkButton",
            "speakers_face": "GtkBox",
            "speakers_icon": "GtkImage",
            "speakers_title": "GtkLabel",
            "level": "GtkBox",
            "mute": "GtkButton",
            "mute_icon": "GtkImage",
            "scale": "GtkScale",
            "percent": "GtkLabel",
            "signal_slot": "GtkBox",
            "signal": "GtkBox",
            "process": "GtkBox",
            "mode_spacer": "GtkLabel",
            "modes": "GtkBox",
            "mode_dsp": "GtkButton",
            "mode_sbx": "GtkButton",
            "mode_direct": "GtkButton",
            "requested": "GtkLabel",
            "optical": "GtkBox",
            "optical_dot": "GtkBox",
            "optical_title": "GtkLabel",
        }
        objects = footer.findall(".//object")
        bindings = {node.get("id"): node.get("class") for node in objects}
        if (len(objects) != len(expected) or bindings != expected
                or tuple(node.get("id") for node in footer) != ("volume_adjustment", "output", "level", "signal_slot")
                or any(node.tag != "object" for node in footer) or footer.findall(".//signal")):
            raise ValueError("Invalid footer UI widget binding")
    except ET.ParseError as error:
        raise ValueError(f"Invalid resource XML: {error}") from error
    return data


def inputs(build, compiler=None):
    configured = json.loads(read(build / CONFIG))
    if compiler is None:
        compiler = configured["compiler"]
    if configured != configuration(compiler):
        raise ValueError("Stale UI recipes, run meson setup --reconfigure")
    data = sources()
    fingerprints = {str(UI_DIR / name): digest(content) for name, content in data.items()}
    for name in (str(CONFIG), "build.ninja", "meson-info/intro-buildoptions.json"):
        fingerprints[name] = digest(read(build / name))
    return data, fingerprints


def validate_bundle(bundle, data):
    """Check every resource in the unregistered bundle against the exact XML."""
    flags = Gio.ResourceLookupFlags.NONE
    try:
        resource = Gio.Resource.new_from_data(GLib.Bytes.new(bundle))

        def entries(path):
            for name in resource.enumerate_children(path, flags):
                child = path + name
                if name.endswith("/"):
                    yield from entries(child)
                else:
                    yield child

        expected = {f"{PREFIX}/{name}": data[name] for name in FILES}
        if set(entries("/")) != set(expected):
            raise ValueError("Unexpected or missing UI resource")
        for path, content in expected.items():
            if resource.lookup_data(path, flags).get_data() != content:
                raise ValueError(f"Resource does not match its XML input: {path}")
    except GLib.Error as error:
        raise ValueError(f"Invalid UI bundle: {error}") from error


def record(bundle, data, fingerprints):
    return {"inputs": fingerprints, "snapshots": {name: digest(content) for name, content in data.items()},
            "product": {str(PRODUCT): digest(bundle)}}


def verify(build):
    try:
        data, fingerprints = inputs(build)
        bundle = read(build / PRODUCT)
        if json.loads(read(build / PROOF)) != record(bundle, data, fingerprints):
            raise ValueError("UI receipt mismatch")
        # Even a receipt recomputed against an old bundle cannot attest stale XML.
        validate_bundle(bundle, data)
        if inputs(build) != (data, fingerprints):
            raise ValueError("UI inputs changed during verification")
        return bundle
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise ValueError(f"Stale or missing UI compilation proof: {error}; run meson compile") from error


def build_resources(build, compiler):
    data, fingerprints = inputs(build, compiler)
    try:
        verify(build)
        return
    except ValueError:
        pass
    # Compile a private mirror of the exact bytes, without modifying XML or
    # adding a generation token to the reproducible output.
    with TemporaryDirectory(prefix="ui-inputs-", dir=build / UI_DIR) as temporary:
        directory = Path(temporary)
        for name, content in data.items():
            path = directory / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        output = directory / PRODUCT.name
        subprocess.run([compiler, "--sourcedir", str(directory), "--target", str(output),
                        str(directory / "resources.xml")], check=True)
        bundle = read(output)
        validate_bundle(bundle, data)
        if (any(read(directory / name) != content for name, content in data.items())
                or inputs(build, compiler) != (data, fingerprints)):
            raise ValueError("UI inputs changed during compilation")
        # Each replacement is atomic. The receipt is the commit point; readers
        # reject a mismatched pair if interrupted between replacements.
        write(build / PRODUCT, bundle)
        write(build / PROOF, json.dumps(record(bundle, data, fingerprints), sort_keys=True, indent=2).encode())


if __name__ == "__main__":
    try:
        if sys.argv[1] == "configuration":
            print(json.dumps(configuration(sys.argv[2]), sort_keys=True))
        else:
            action, directory, compiler = sys.argv[1:]
            if action != "build":
                raise ValueError(f"Unknown UI producer action: {action}")
            build_resources(Path(directory).resolve(strict=True), compiler)
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error)) from None
