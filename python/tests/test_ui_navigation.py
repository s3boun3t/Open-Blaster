# SPDX-License-Identifier: GPL-2.0-only
"""The navigation composite and its stable identity neighbour."""
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import audio
import i18n
from overview import Gdk, Gio, Gtk, Overview, NAV_PAGES, Layout, sidebar, display_text
from ui.components.navigation import ObNavigation, PATH
from ui.resources import verify_lookup
from test_widget_lifetime import settle


@unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
class NavigationTest(unittest.TestCase):
    def test_resource_and_order_labels_and_callbacks(self):
        resource = verify_lookup(PATH)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "navigation.ui"
            path.write_bytes(resource.lookup_data(PATH, Gio.ResourceLookupFlags.NONE).get_data())
            result = subprocess.run(["gtk4-builder-tool", "validate", path], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn("Could not initialize", result.stderr)
        self.addCleanup(i18n.configure)
        for lang in ("fr", "en"):
            i18n.configure(lang)
            buttons, captions, events = {}, [], []
            nav = sidebar(events.append, buttons, captions)
            self.assertIsInstance(nav, ObNavigation)
            self.assertEqual(nav.get_spacing(), 5)
            self.assertIs(nav.get_first_child(), nav.brand)
            self.assertEqual(nav.brand.get_spacing(), 9)
            self.assertIs(nav.brand.get_last_child(), nav.brand_name)
            self.assertEqual(nav.brand_name.get_label(), "OPEN BLASTER")
            order = ("overview", "playback", "recording", "mixer", "equalizer", "sbx",
                     "scout", "encoder", "diagnostic", "settings", "help")
            self.assertEqual(tuple(buttons), order)
            self.assertEqual(len(captions), 15)
            for name, page in NAV_PAGES.items():
                button = buttons[page]
                self.assertIs(button.get_parent(), nav)
                self.assertEqual(button.get_tooltip_text(), display_text(name))
                self.assertEqual(button.get_child().get_last_child().get_label(), display_text(name))
                button.emit("clicked")
            self.assertEqual(events, list(NAV_PAGES.values()))

    def test_standalone_navigation_released(self):
        def construct():
            nav = sidebar(lambda _page: None, {}, [])
            window = Gtk.Window(child=nav)
            refs = [nav.weak_ref(), nav.brand.weak_ref(), nav.brand_name.weak_ref()]
            window.destroy()
            return refs
        refs = construct()
        settle()
        self.assertTrue(all(ref() is None for ref in refs))

    def test_navigation_and_identity_through_model_page_and_theme_changes(self):
        app = Gtk.Application(application_id="org.openblaster.TestNavigation",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1460, 900))
        self.addCleanup(settle)
        self.addCleanup(window.close)
        window.present()
        nav = window.navigation.get_child().get_child()
        self.assertIsInstance(nav, ObNavigation)
        buttons = dict(window.nav_buttons)
        captions = tuple(window.nav_captions)
        root = window.identity
        self.assertIs(root.get_parent(), window.identity_column)
        for model in ("ae7", "ae9", "zxr"):
            window.show_page("settings")
            window.select_demo_card(model)
            art = window.card_art
            for page in ("overview", "playback", "recording", "mixer", "encoder"):
                window.show_page(page)
                self.assertIs(window.card_art, art)
                self.assertIs(window.identity, root)
                self.assertEqual(window.nav_buttons, buttons)
                self.assertEqual(tuple(window.nav_captions), captions)
                self.assertTrue(buttons[page].grab_focus())
                for width in (999, 1000, 1920):
                    window.apply_layout(Layout.for_window(width))
                    self.assertIs(window.get_focus(), buttons[page])
                    self.assertEqual([key for key, button in buttons.items()
                                      if button.has_css_class("selected")], [page])
                window.appearance.apply(window, "light")
                window.appearance.apply(window, "dark")
            self.assertIs(window.navigation.get_child().get_child(), nav)
        for status in ("", "Identité de la carte Creative non confirmée."):
            window.render(audio.Snapshot(None, status), force=True)
            self.assertIsNone(window.card_art)
            self.assertIs(window.identity, root)
            self.assertEqual(window.identity_status.get_label(), display_text(status))
            self.assertEqual(window.identity_default.get_label(), "")
            self.assertEqual(window.nav_buttons, buttons)
        with patch.object(window, "render", wraps=window.render) as render:
            buttons["help"].emit("clicked")
            render.assert_called_once()
        self.assertIsNone(window.worker)
