# SPDX-License-Identifier: GPL-2.0-only
"""Register the UI resource from this verified application tree."""
from hashlib import sha256
from pathlib import Path

from gi.repository import Gio, GLib

PREFIX = "/org/openblaster/OpenBlaster/ui"
BUNDLE = Path(__file__).resolve().parents[2] / "data/ui/openblaster-ui.gresource"
EXPECTED_SHA256 = "@UI_SHA256@"
_resource = None


def register():
    global _resource
    if _resource is None:
        try:
            if BUNDLE.is_symlink():
                raise ValueError("symlinked bundle")
            data = BUNDLE.read_bytes()
            if sha256(data).hexdigest() != EXPECTED_SHA256:
                raise ValueError("SHA-256 mismatch")
            # Register the very bytes that were checked, without a second path read.
            resource = Gio.Resource.new_from_data(GLib.Bytes.new(data))
            Gio.resources_register(resource)
            _resource = resource
        except (OSError, ValueError, GLib.Error) as error:
            raise RuntimeError(f"Invalid Open Blaster UI resource {BUNDLE}: {error}") from error
    return _resource


def verify_lookup(path):
    """Refuse a global resource lookup overridden with different UI bytes."""
    resource = register()
    flags = Gio.ResourceLookupFlags.NONE
    if Gio.resources_lookup_data(path, flags).get_data() != resource.lookup_data(path, flags).get_data():
        raise RuntimeError(f"Unexpected resource override: {path}")
    return resource
