# SPDX-License-Identifier: GPL-2.0-only
"""The attested native footer roots and their single signal bindings."""
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import audio
from overview import Gdk, Gio, Gtk, Overview, Layout, display_text
from ui import footer, resources
from test_widget_lifetime import settle
from test_write_safety import state


@unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
class FooterTest(unittest.TestCase):
    def test_resource_and_native_roots(self):
        path = f"{resources.PREFIX}/{footer.RESOURCE}"
        bundle = resources.verify_lookup(path)
        with TemporaryDirectory() as directory:
            xml = Path(directory) / "footer.ui"
            xml.write_bytes(bundle.lookup_data(path, Gio.ResourceLookupFlags.NONE).get_data())
            result = subprocess.run(["gtk4-builder-tool", "validate", xml], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn("Could not initialize", result.stderr)
        builder = footer.load_footer()
        get = builder.get_object
        for name in ("output", "level", "signal_slot"):
            self.assertIsNone(get(name).get_parent())
        self.assertEqual(get("output").get_accessible_role(), Gtk.AccessibleRole.GROUP)
        self.assertTrue(get("output").get_homogeneous())
        self.assertIs(get("output").get_first_child(), get("headphones"))
        self.assertIs(get("output").get_last_child(), get("speakers"))
        self.assertIs(get("level").get_first_child(), get("mute"))
        self.assertIs(get("mute").get_next_sibling(), get("scale"))
        self.assertIs(get("scale").get_next_sibling(), get("percent"))
        scale = get("scale")
        adjustment = scale.get_adjustment()
        self.assertIs(adjustment, get("volume_adjustment"))
        self.assertEqual((adjustment.get_lower(), adjustment.get_upper(), adjustment.get_step_increment(),
                          adjustment.get_page_increment(), adjustment.get_page_size()), (0, 100, 1, 10, 0))
        self.assertEqual((scale.get_digits(), scale.get_round_digits(), scale.get_draw_value()), (0, -1, False))
        self.assertIs(get("signal_slot").get_first_child(), get("signal"))
        self.assertIs(get("signal").get_first_child(), get("process"))
        self.assertIs(get("signal").get_last_child(), get("optical"))
        self.assertEqual(get("modes").get_spacing(), 4)
        self.assertTrue(get("modes").get_homogeneous())

    def test_builder_releases_all_objects_after_destroy(self):
        def construct():
            window = Gtk.Window()
            grid = Gtk.Grid()
            window.set_child(grid)
            builder = footer.load_footer()
            refs = [builder.get_object(name).weak_ref() for name in footer.BINDINGS]
            for row, name in enumerate(("output", "level", "signal_slot")):
                grid.attach(builder.get_object(name), 0, row, 1, 1)
            del builder
            window.destroy()
            return refs
        refs = construct()
        settle()
        self.assertTrue(all(ref() is None for ref in refs))

    def test_one_construction_one_signal_binding_and_no_admission_on_readback(self):
        app = Gtk.Application(application_id="org.openblaster.TestFooterBinding", flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        with (patch.object(footer, "load_footer", wraps=footer.load_footer) as load,
              patch.object(Overview, "request_output", autospec=True) as output,
              patch.object(Overview, "request_processing", autospec=True) as mode,
              patch.object(Overview, "toggle_mute", autospec=True) as mute,
              patch.object(Overview, "volume_changed", autospec=True, side_effect=Overview.volume_changed) as volume,
              patch.object(Overview, "queue_request", autospec=True) as queue):
            window = Overview(app, True, (1460, 900))
            self.addCleanup(settle)
            self.addCleanup(window.close)
            for meter in (window.meter, window.playback_meter, window.optical_meter):
                self.enterContext(patch.object(meter, "start"))
            roots = window.footer_zones
            controls = (window.scale, window.mute, window.percent, *window.output_buttons.values(),
                        *window.mode_buttons.values(), window.footer_requested, window.footer_optical)
            window.present()
            for model in ("ae7", "ae9", "zxr"):
                window.show_page("settings")
                window.select_demo_card(model)
                for page in ("overview", "playback", "mixer"):
                    window.show_page(page)
                    for width, columns in ((550, 1), (700, 2), (1920, 3)):
                        window.apply_layout(Layout.for_window(width))
                        self.assertEqual(window.layout.bar_columns, columns)
                        for index, root in enumerate(roots):
                            self.assertIs(root.get_parent(), window.footer)
                            cell = window.footer.get_layout_manager().get_layout_child(root)
                            self.assertEqual((cell.get_column(), cell.get_row(), cell.get_column_span()),
                                             (index % columns, index // columns, 2 if columns == 2 and index == 2 else 1))
                        self.assertEqual(window.footer_zones, roots)
                        self.assertEqual((window.scale, window.mute, window.percent, *window.output_buttons.values(),
                                          *window.mode_buttons.values(), window.footer_requested, window.footer_optical),
                                         controls)
                for port, button in window.output_buttons.items():
                    self.assertEqual(button.get_child().get_last_child().get_label(), display_text(port))
            window.render(audio.Snapshot(None, "Identité de la carte Creative non confirmée."), force=True)
            self.assertFalse(window.scale.get_sensitive())
            self.assertFalse(window.mute.get_sensitive())
            window.render(state())
            window.render(state())
            self.assertTrue(window.scale.get_sensitive())
            self.assertTrue(window.scale.grab_focus())
            focus = window.get_focus()
            for width in (550, 700, 1920):
                window.apply_layout(Layout.for_window(width))
                self.assertIs(window.get_focus(), focus)
            controls_before = list(window.scale.observe_controllers())
            capture = [c for c in controls_before if isinstance(c, Gtk.GestureDrag)
                       and c.get_propagation_phase() == Gtk.PropagationPhase.CAPTURE]
            self.assertEqual(len(capture), 1)
            load.assert_called_once_with()
            queue.assert_not_called()
            for name, button in window.output_buttons.items():
                output.reset_mock()
                button.emit("clicked")
                output.assert_called_once_with(window, button, name)
            for name, button in window.mode_buttons.items():
                mode.reset_mock()
                button.emit("clicked")
                mode.assert_called_once_with(window, name)
            window.mute.emit("clicked")
            mute.assert_called_once_with(window, window.mute)
            volume.reset_mock()
            window.syncing_volume = True
            window.scale.set_value(12)
            window.syncing_volume = False
            volume.assert_called_once_with(window, window.scale)
            queue.assert_not_called()
