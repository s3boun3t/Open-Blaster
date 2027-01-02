# SPDX-License-Identifier: GPL-2.0-only
"""Qualify the declared shell and the native responsive layout."""
from dataclasses import replace
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import audio
from expected_text import localized
from overview import Gdk, Gio, GLib, Gtk, Layout, Overview
from ui import frame, layout, resources
from test_widget_lifetime import settle


@unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
class UiFrameTest(unittest.TestCase):
    def test_driver_status_tracks_model_version_and_readiness(self):
        from test_rate_preferences import zxr
        from test_session_defaults import native_sample

        app = Gtk.Application(application_id="org.openblaster.TestDriverStatus",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (960, 780))
        self.addCleanup(settle)
        self.addCleanup(window.close)
        for meter in (window.meter, window.playback_meter, window.optical_meter):
            self.enterContext(patch.object(meter, "start"))
        queue = self.enterContext(patch.object(window, "queue_request"))
        window.present()
        label = window.session_status
        minimum = localized("Pilote Creative stable 0.15.2 ou ultérieur requis (série 0.x)",
                            "Stable Creative driver 0.15.2 or newer required (0.x series)")
        unknown = localized("Pilote Creative ou version non confirmés", "Creative driver or version unconfirmed")
        fork = localized(
            "Pilote ZxR 0.15.2-zxrN ou version compatible ultérieure · exception temporaire 0.15.1-zxr1",
            "ZxR driver 0.15.2-zxrN or a newer compatible version · temporary exception 0.15.1-zxr1")

        def display(sample, message):
            window.render(sample)
            window.render(replace(sample))
            self.assertIs(window.session_status, label)
            if message:
                self.assertIsNone(window.ready_target)
                self.assertFalse(window.scale.is_sensitive())
                self.assertFalse(window.mute.is_sensitive())
                self.assertEqual(label.get_opacity(), 1)
                self.assertEqual(label.get_label(), message)
            else:
                self.assertIsNotNone(window.ready_target)
                self.assertNotIn("0.15.", label.get_label())
                self.assertNotEqual(label.get_label(), unknown)

        for model in ("ae7", "ae9"):
            base = native_sample(model)
            for version in ("0.15.1", "0.15.1-zxr1", "0.15.2-rc1", "0.15.3+git", None, ""):
                with self.subTest(model=model, version=version):
                    display(replace(base, card=replace(base.card, driver=version)), minimum if version else unknown)
            with self.subTest(model=model, module="ca0132"):
                display(replace(base, card=replace(base.card, module="snd_hda_codec_ca0132")), unknown)
            with self.subTest(model=model, version=base.card.driver):
                display(base, None)

        base = zxr()
        for version in (None, "0.15.1-zxr2", "0.15.2", "0.15.2-zxr1-rc1"):
            with self.subTest(model="zxr", version=version):
                display(replace(base, card=replace(base.card, driver=version)), fork)
        for version in ("0.15.1-zxr1", "0.15.2-zxr1", "0.15.10-zxr2"):
            display(replace(base, card=replace(base.card, driver=version)), None)
        display(replace(base, card=replace(base.card, zxr_dma_state="faulted")),
                localized("Commandes ZxR indisponibles · pilote ou état DMA non confirmé",
                          "ZxR controls unavailable · driver or DMA state unconfirmed"))
        window.write_message = "Interruption"
        window.sync_controls()
        self.assertEqual(label.get_label(), "Interruption")
        window.write_message = None
        window.render(replace(base, simulated=True, card=replace(base.card, driver=None)))
        self.assertEqual(label.get_label(), "Simulation")
        queue.assert_not_called()

    def test_frame_resource_validates_with_builder_tool(self):
        bundle = resources.verify_lookup(frame.PATH)
        xml = bundle.lookup_data(frame.PATH, Gio.ResourceLookupFlags.NONE).get_data()
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'frame.ui'
            path.write_bytes(xml)
            result = subprocess.run(['gtk4-builder-tool', 'validate', path], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn('Could not initialize', result.stderr)

    def test_native_static_frame(self):
        window = Gtk.Window()
        self.addCleanup(window.destroy)
        frame.install_frame(window)
        root = window.get_child()
        self.assertIs(type(root), Gtk.ScrolledWindow)
        self.assertEqual(root.get_policy(), (Gtk.PolicyType.EXTERNAL, Gtk.PolicyType.NEVER))
        self.assertIs(type(root.get_child()), Gtk.Viewport)
        self.assertIs(root.get_child().get_child(), window.shell)
        self.assertEqual(window.shell.get_orientation(), Gtk.Orientation.VERTICAL)
        self.assertEqual(window.shell.get_spacing(), 0)
        self.assertTrue(window.shell.has_css_class('ob-shell'))
        self.assertTrue(window.shell.has_css_class('overview-shell'))
        body = window.shell.get_first_child()
        self.assertIs(type(body), Gtk.Grid)
        self.assertTrue(body.get_vexpand())
        self.assertIs(body.get_child_at(0, 0), window.navigation)
        self.assertIs(body.get_child_at(1, 0), window.main_area)
        for scroller in (window.navigation, window.scroll):
            self.assertEqual(scroller.get_policy(), (Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC))
        self.assertIs(window.main_area.get_first_child(), window.scroll)
        self.assertIs(window.scroll.get_next_sibling(), window.session_status)
        self.assertIs(window.session_status.get_next_sibling(), window.footer)
        self.assertIs(window.scroll.get_child().get_child(), window.workspace)
        self.assertIs(window.workspace.get_child_at(0, 0), window.identity_column)
        self.assertIs(window.identity_column.get_first_child(), window.identity)
        self.assertIs(window.workspace.get_child_at(1, 0), window.grid)
        self.assertTrue(window.grid.get_column_homogeneous())
        self.assertEqual((window.workspace.get_column_spacing(), window.grid.get_row_spacing()), (16, 16))
        self.assertEqual((window.footer.get_column_spacing(), window.footer.get_row_spacing()), (12, 8))
        self.assertTrue(window.footer.get_column_homogeneous())
        self.assertEqual(window.session_status.get_xalign(), 0)
        self.assertFalse(window.session_status.get_wrap())
        self.assertTrue(window.identity.get_hexpand_set())
        self.assertFalse(window.identity.get_hexpand())
        self.assertIsNone(window.navigation.get_child())
        self.assertIsNone(window.footer.get_first_child())
        self.assertIsNone(window.grid.get_first_child())
        self.assertIsNone(window.identity.get_first_child())

    def test_builder_does_not_keep_destroyed_hierarchy(self):
        def construct():
            window = Gtk.Window()
            frame.install_frame(window)
            refs = [window.weak_ref(), window.get_child().weak_ref(), window.shell.get_first_child().weak_ref()]
            refs.extend(getattr(window, name).weak_ref() for name in frame.BINDINGS if name not in ('frame', 'body'))
            window.destroy()
            return refs
        refs = construct()
        settle()
        self.assertTrue(all(ref() is None for ref in refs))

    def test_frame_stays_mounted_through_models_layouts_and_pages(self):
        app = Gtk.Application(application_id='org.openblaster.TestFrame', flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        with patch.object(frame, 'install_frame', wraps=frame.install_frame) as install:
            window = Overview(app, True, (1460, 900))
            self.addCleanup(settle)
            self.addCleanup(window.close)
            window.present()
            settle()
            names = tuple(name for name in frame.BINDINGS if name not in ('frame', 'body'))
            roots = tuple(getattr(window, name) for name in names)
            outer = window.get_child()
            for model in ('ae7', 'ae9', 'zxr'):
                window.show_page('settings')
                window.select_demo_card(model)
                for width in (999, 1000, 1600, 2560, 1080):
                    for page in ('overview', 'playback', 'recording', 'mixer', 'encoder'):
                        window.show_page(page)
                        self.assertTrue(window.nav_buttons[page].grab_focus())
                        focus = window.get_focus()
                        window.apply_layout(Layout.for_window(width))
                        self.assertIs(window.get_focus(), focus)
                        self.assertIs(window.get_child(), outer)
                        self.assertEqual(tuple(getattr(window, name) for name in names), roots)
                window.appearance.apply(window, 'light')
                window.appearance.apply(window, 'dark')
            window.render(audio.Snapshot(None, 'Identité de la carte Creative non confirmée.'), force=True)
            self.assertEqual(tuple(getattr(window, name) for name in names), roots)
            install.assert_called_once_with(window)
            self.assertIsNone(window.worker)
            self.assertFalse(window.audio_writer.closing.is_set())
            # GTK's navigation adjustment has one existing publication handler.
            settle()
            with patch.object(window.ui_callbacks, 'idle', wraps=window.ui_callbacks.idle) as idle:
                window.navigation.get_vadjustment().emit('changed')
                callbacks = [call for call in idle.call_args_list if call.args[0] == window.reveal_navigation_focus]
                self.assertEqual(len(callbacks), 1)
            window.close()
            settle()
            self.assertIsNone(window.resize_surface)
            self.assertEqual(window.configure_handler, 0)
            self.assertEqual(window.resize_layout_handler, 0)
            self.assertEqual(window.layout_tick, 0)
            self.assertFalse(window.appearance.handlers)
            self.assertTrue(window.audio_writer.closing.is_set())
            self.assertNotIn(window, app.get_windows())

    def test_layout_breakpoints_and_compatibility(self):
        self.assertIs(Layout, layout.Layout)
        self.assertEqual([Layout.for_window(w).sidebar for w in (999,1000,1599,1600,2559,2560)],
                         [64,210,210,230,230,250])
        self.assertEqual(Layout.for_window(3440).bar_height, 72)
        self.assertEqual(Layout.for_window(1080).columns, 1)
        self.assertEqual(Layout.for_window(1920).columns, 2)
