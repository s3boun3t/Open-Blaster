# SPDX-License-Identifier: GPL-2.0-only
"""SBX/Scout card transitions and local shortcuts, with no hardware access."""
from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock, patch

import audio
from overview import Gdk, Gio, Gtk, Overview, tr
from test_ae9_dsp import sample
from test_widget_lifetime import descendants, settle


class EffectsPageTest(TestCase):
    def window(self, name):
        app = Gtk.Application(application_id=f"org.openblaster.TestEffects.{name}", flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1920, 1080))
        self.addCleanup(settle)
        self.addCleanup(window.close)
        for meter in (window.meter, window.playback_meter, window.optical_meter):
            self.enterContext(patch.object(meter, "start"))
        window.queue_request = Mock()
        return window

    def test_sbx_master_uses_the_same_approval_on_ae7_and_zxr(self):
        from test_rate_preferences import ae7, zxr
        window = self.window("Modes")
        first = replace(ae7(mode="DSP"), clock_observation=(4, audio.rates.RatePlan(0, 0)))
        second = replace(zxr(), core_generation=3)
        with patch.object(Gtk, "AlertDialog") as dialog:
            for snap in (first, second):
                with self.subTest(card=snap.card.key):
                    window.render(snap)
                    window.render(replace(snap))
                    window.show_page("sbx")
                    toggle = next(w for w, key in window.setting_widgets if key == "sbx_master")
                    self.assertTrue(toggle.is_sensitive())
                    toggle.emit("clicked")
                    window.queue_request.assert_not_called()
                    self.assertIn("96000", dialog.call_args.kwargs["detail"])
                    response = dialog.return_value
                    response.choose_finish.return_value = 1
                    response.choose.call_args.args[2](response, None)
                    self.assertEqual(window.queue_request.call_args.kwargs["processing"], "SBX")
                    self.assertEqual(window.queue_request.call_args.kwargs["approved_mode"],
                                     audio.clock_consent(snap, mode="SBX"))
                    window.queue_request.reset_mock()

    def test_loss_and_reappearance_of_each_card_on_both_pages(self):
        window = self.window("Loss")
        absent = audio.Snapshot(None, "Identité de la carte Creative non confirmée.")
        for page in ("sbx", "scout"):
            for name in ("ae7", "ae9", "zxr"):
                with self.subTest(page=page, model=name):
                    window.show_page("settings")
                    observed = sample(True, True) if name == "ae9" else audio.demo(name)
                    window.render(observed)
                    window.render(replace(observed))
                    window.show_page(page)
                    panels = window.panels
                    window.render(replace(observed))
                    self.assertIs(window.panels, panels)
                    refs = [panel.weak_ref() for panel in panels]
                    del panels
                    window.render(absent)
                    self.assertIsNone(window.ready_target)
                    self.assertTrue(all(not w.is_sensitive() for w, _ in window.setting_widgets))
                    if page == "sbx":
                        self.assertEqual(len([w for w in descendants(window.grid)
                                               if w.has_css_class("sbx-effect")]), 5)
                        self.assertFalse(any(w.has_css_class("selected") for w in descendants(window.grid)
                                             if w.has_css_class("sbx-effect")))
                    else:
                        radar = window.radar() if window.radar else None
                        if radar is not None:
                            self.assertFalse(radar.get_visible())
                        self.assertIn(tr("Scout Mode unavailable"),
                                      [w.get_label() for w in descendants(window.grid) if isinstance(w, Gtk.Label)])
                    settle()
                    self.assertTrue(all(ref() is None for ref in refs))
                    window.render(observed)
                    window.render(replace(observed))
                    self.assertEqual(window.snapshot.card.key, name)
                    window.queue_request.assert_not_called()

    def test_scout_shortcut_ignores_editable_focus_and_repeats(self):
        window = self.window("Shortcut")
        snap = sample(True, False)
        window.render(snap)
        window.render(replace(snap))
        window.preferences.update(scout_shortcut=True, scout_key="S", scout_modifiers="Ctrl + Alt")
        window.show_page("scout")
        modifiers = Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK
        with patch.object(window, "get_focus", return_value=Gtk.Entry()):
            self.assertFalse(window.scout_key_pressed(None, Gdk.KEY_s, 39, modifiers))
        with patch.object(window, "get_focus", return_value=None):
            self.assertFalse(window.scout_key_pressed(None, Gdk.KEY_s, 39, Gdk.ModifierType.CONTROL_MASK))
            self.assertTrue(window.scout_key_pressed(None, Gdk.KEY_s, 39, modifiers))
            self.assertTrue(window.scout_key_pressed(None, Gdk.KEY_s, 39, modifiers))
            window.queue_request.assert_called_once()
            window.scout_key_released(None, Gdk.KEY_s, 39, modifiers)
            window.render(audio.Snapshot(None, ""))
            self.assertFalse(window.scout_key_pressed(None, Gdk.KEY_s, 39, modifiers))
            window.queue_request.assert_called_once()

    def test_scout_cairo_background_follows_size_and_theme(self):
        from gi.repository import Gsk
        from test_gtk_resize import pump_until

        window = self.window("RadarFace")
        window.render(sample(True, True))
        window.show_page("scout")
        window.present()
        radar = window.radar()
        pump_until(lambda: radar.get_width() > 0)
        if not isinstance(window.get_renderer(), Gsk.CairoRenderer) or window.get_surface().get_scale() != 1:
            self.skipTest("Cairo at native scale required")
        picture = radar.get_prev_sibling()
        window.appearance.apply(window, "light")
        face = picture.get_paintable()

        def render(size):
            snapshot = Gtk.Snapshot()
            face.snapshot(snapshot, size, size)
            return snapshot.to_node().get_texture()

        first = render(184)
        self.assertEqual(render(184), first)
        self.assertEqual(render(200).get_width(), 200)
        self.assertEqual(first.get_width(), 184)
        window.appearance.apply(window, "dark")
        face = picture.get_paintable()
        self.assertNotEqual(render(184), first)

    def test_scout_radar_has_one_timer_and_releases_it_on_navigation(self):
        from overview import GLib
        from test_gtk_resize import pump_until

        window = self.window("Radar")
        window.render(sample(True, True))
        window.show_page("scout")
        settings = Gtk.Settings.get_default()
        prior = settings.get_property("gtk-enable-animations")
        self.addCleanup(settings.set_property, "gtk-enable-animations", prior)
        settings.set_property("gtk-enable-animations", True)
        radar = window.radar()
        ref = radar.weak_ref()
        starts, stops = [], []
        timeout_add, source_remove = GLib.timeout_add, GLib.source_remove

        def start(interval, callback, *args):
            source = timeout_add(interval, callback, *args)
            if interval == 33 and args and args[0] is ref():
                starts.append(source)
            return source

        def stop(source):
            if source in starts:
                stops.append(source)
            return source_remove(source)

        with patch.object(GLib, "timeout_add", side_effect=start) as timer, patch.object(GLib, "source_remove", side_effect=stop):
            window.present()
            pump_until(lambda: ref() is not None and ref().get_mapped() and bool(starts))
            window.sync_path_visibility()
            self.assertEqual(len(starts), 1)
            settings.set_property("gtk-enable-animations", False)
            self.assertEqual(stops, starts)
            settings.set_property("gtk-enable-animations", True)
            pump_until(lambda: len(starts) == 2)
            window.show_page("sbx")
            settle()
            self.assertEqual(starts, stops)
            timer.reset_mock()
        del radar
        settle()
        self.assertIsNone(ref())
