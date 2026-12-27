# SPDX-License-Identifier: GPL-2.0-only
"""Exercise the compiled Gtk.Template and its former factory in GTK4."""
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import audio
from overview import Gdk, Gio, Gtk, Overview, box, label, panel, display_text, V
import i18n
from ui.components.panel import ObPanel, PATH
from ui import resources
from test_widget_lifetime import settle


@unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
class UiPanelTest(unittest.TestCase):
    def test_registered_bundle_and_builder_validation(self):
        resource = resources.register()
        self.assertIs(resource, resources.register())
        flags = Gio.ResourceLookupFlags.NONE
        xml = resource.lookup_data(PATH, flags).get_data()
        self.assertEqual(Gio.resources_lookup_data(PATH, flags).get_data(), xml)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "panel.ui"
            path.write_bytes(xml)
            result = subprocess.run(["gtk4-builder-tool", "validate", path], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn("Could not initialize", result.stderr)
            path.write_bytes(xml.replace(b'class="GtkLabel"', b'class="GtkNoSuchWidget"'))
            result = subprocess.run(["gtk4-builder-tool", "validate", path], capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0, result.stderr)

    def test_panel_matches_factory(self):
        for title in ("", "Encodage temps réel", "A very long heading in the encoder panel"):
            with self.subTest(title=title):
                original = panel(title)
                composite = ObPanel(display_text(title))
                self.assertIs(composite.get_first_child(), composite.heading)
                self.assertEqual(self.tree(composite), self.tree(original))
                self.assertEqual(self.measures(composite), self.measures(original))
                extra = Gtk.Label(label="Extra")
                composite.append(extra)
                self.assertIs(composite.get_last_child(), extra)
                composite.set_title("Another title")
                self.assertEqual(composite.heading.get_label(), "Another title")

    @classmethod
    def tree(cls, widget):
        properties = (Gtk.Box if isinstance(widget, ObPanel) else type(widget),
                      sorted(widget.get_css_classes()), widget.get_accessible_role(),
                      widget.get_halign(), widget.get_valign(), widget.get_hexpand(), widget.get_vexpand(),
                      widget.get_sensitive(), widget.get_visible(), widget.get_focusable(),
                      widget.get_margin_start(), widget.get_margin_end(),
                      widget.get_margin_top(), widget.get_margin_bottom(), widget.get_size_request())
        if isinstance(widget, Gtk.Box):
            properties += (widget.get_orientation(), widget.get_spacing(), widget.get_homogeneous())
        if isinstance(widget, Gtk.Label):
            properties += (widget.get_label(), widget.get_xalign(), widget.get_yalign(), widget.get_wrap(),
                           widget.get_wrap_mode(), widget.get_ellipsize(), widget.get_selectable())
        children = []
        child = widget.get_first_child()
        while child is not None:
            children.append(cls.tree(child))
            child = child.get_next_sibling()
        return properties, children

    @staticmethod
    def measures(widget):
        return [widget.measure(orientation, size) for orientation in (Gtk.Orientation.HORIZONTAL,
                    Gtk.Orientation.VERTICAL) for size in (-1, 200, 320, 640)]

    @classmethod
    def allocations(cls, widget):
        rect = widget.get_allocation()
        children = []
        child = widget.get_first_child()
        while child is not None:
            children.append(cls.allocations(child))
            child = child.get_next_sibling()
        return (rect.x, rect.y, rect.width, rect.height), children

    def window(self, name):
        app = Gtk.Application(application_id=f"org.openblaster.TestUiPanel.{name}",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1360, 930))
        self.addCleanup(settle)
        self.addCleanup(window.close)
        return window

    def test_encoder_matches_old_structure_for_all_cards_and_languages(self):
        window = self.window("Models")
        language = window.preferences.get("language", "system")
        self.addCleanup(i18n.configure, language)
        for lang in ("fr", "en"):
            i18n.configure(lang)
            for snapshot in (audio.demo("ae7"), audio.demo("ae9"), audio.demo("zxr"), audio.Snapshot(None, "")):
                with self.subTest(language=lang, card=snapshot.card and snapshot.card.key):
                    composite = window.render_encoder(snapshot)
                    self.assertEqual(len(composite), 4)
                    self.assertTrue(all(isinstance(widget, ObPanel) for widget in composite))
                    # Reuse the pre-pilot factory body with already translated text.
                    def legacy(title):
                        widget = box(V, 10, "ob-card", "overview-panel")
                        widget.append(label(title, "ob-heading"))
                        return widget
                    with patch("ui.components.panel.ObPanel", side_effect=legacy):
                        original = window.render_encoder(snapshot)
                    self.assertEqual([self.tree(w) for w in composite], [self.tree(w) for w in original])
                    self.assertEqual([self.measures(w) for w in composite], [self.measures(w) for w in original])
                    for new, old in zip(composite, original, strict=True):
                        for width in (200, 320, 640):
                            height = old.measure(Gtk.Orientation.VERTICAL, width).natural
                            for widget in (new, old):
                                widget.allocate(width, height, -1, None)
                            self.assertEqual(self.allocations(new), self.allocations(old))

    def test_encoder_widgets_are_released_when_page_changes(self):
        window = self.window("Lifetime")
        window.present()
        for _ in range(3):
            window.show_page("encoder")
            settle()
            panels = [child for child in window.panels if isinstance(child, ObPanel)]
            self.assertEqual(len(panels), 4)
            refs = [(widget.weak_ref(), widget.heading.weak_ref()) for widget in panels]
            del panels
            window.show_page("overview")
            settle()
            self.assertTrue(all(ref() is None for pair in refs for ref in pair))

    def test_loader_refuses_missing_and_corrupt_bundle(self):
        # A fresh process prevents an already registered resource masking a failure.
        script = """
from pathlib import Path
from ui import resources
from tempfile import TemporaryDirectory
with TemporaryDirectory() as directory:
    resources.BUNDLE = Path(directory) / 'bundle.gresource'
    for content in (None, b'corrupt'):
        if content is not None:
            resources.BUNDLE.write_bytes(content)
        try:
            resources.register()
        except RuntimeError as error:
            assert 'Invalid Open Blaster UI resource' in str(error)
            assert resources._resource is None
        else:
            raise AssertionError('missing or altered bundle loaded')
"""
        result = subprocess.run([sys.executable, "-B", "-c", script], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_json_does_not_import_template(self):
        script = """
import runpy, sys
from pathlib import Path
import overview
sys.argv = ['overview', '--demo', '--releve']
try:
    runpy.run_path(overview.__file__, run_name='__main__')
except SystemExit as error:
    assert error.code == 0
assert 'ui.components.panel' not in sys.modules
assert 'ui.resources' not in sys.modules
"""
        result = subprocess.run([sys.executable, "-B", "-c", script], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('"simulated": true', result.stdout)
