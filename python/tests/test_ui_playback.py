# SPDX-License-Identifier: GPL-2.0-only
"""Playback controls keep their readback and command contracts."""
from dataclasses import replace
import unittest
from unittest.mock import patch

import audio
from i18n import gettext_text as tr
from overview import Gdk, Gio, Gtk, Overview
from test_ae9_setup import setup_sample
from test_ae9_dsp import changed
from test_rate_transitions import descendants
from test_widget_lifetime import settle
from ui.channel_plan import SPEAKER_LAYOUTS
from ui.playback import wide_speaker_plan


@unittest.skipUnless(Gdk.Display.get_default(), "GTK display required")
class PlaybackPageTest(unittest.TestCase):
    def setUp(self):
        app = Gtk.Application(application_id="org.openblaster.TestPlaybackPage",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        self.window = Overview(app, True, (1920, 1080))
        self.addCleanup(settle)
        self.addCleanup(self.window.close)
        for meter in (self.window.meter, self.window.playback_meter, self.window.optical_meter):
            self.enterContext(patch.object(meter, "start", side_effect=AssertionError))

    def buttons(self):
        return {w.get_name().removeprefix("audio-control-speakers-"): w
                for w in descendants(self.window.grid)
                if isinstance(w, Gtk.Button) and w.get_name().startswith("audio-control-speakers-")}

    def test_demo_readback_and_formats(self):
        w = self.window
        with patch.object(w, "queue_request") as queue:
            for model in ("ae7", "ae9", "zxr"):
                w.show_page("settings")
                w.select_demo_card(model)
                w.show_page("playback")
                setting = w.snapshot.card.settings.get("speakers")
                buttons = self.buttons()
                if setting:
                    self.assertEqual(set(buttons), (set(setting.choices) | {setting.value}) & SPEAKER_LAYOUTS.keys())
                    self.assertEqual([v for v, button in buttons.items()
                                      if button.has_css_class("capture-selected")], [setting.value])
                else:
                    self.assertFalse(buttons)
                for button in buttons.values():
                    self.assertFalse(button.is_sensitive())
                    button.emit("clicked")
                w.render(replace(w.snapshot))
                self.assertEqual(buttons, self.buttons())
                fmt = w.panels[1].get_first_child()
                labels = {widget.get_label() for widget in descendants(fmt) if isinstance(widget, Gtk.Label)}
                for field in ("PipeWire sample rate", "PipeWire format", "Graph sample rate", "Analog PCM format"):
                    self.assertNotIn(tr(field), labels)
                w.show_page("diagnostic")
                labels = {widget.get_label() for widget in descendants(w.grid) if isinstance(widget, Gtk.Label)}
                for field in ("PipeWire sample rate", "PipeWire format", "Graph sample rate", "PCM format"):
                    self.assertIn(tr(field), labels)
            queue.assert_not_called()

    def test_effective_selection_and_different_command(self):
        w = self.window
        snap = setup_sample()
        w.render(snap)
        w.render(replace(snap))
        w.show_page("playback")
        buttons = self.buttons()
        choices = audio.choices_for(w.snapshot, "speakers")
        self.assertTrue(choices)
        self.assertEqual(set(buttons), set(snap.card.settings["speakers"].choices))
        self.assertTrue(buttons["5.1"].has_css_class("capture-selected"))
        with patch.object(w, "queue_request") as queue:
            wanted = next(value for value in choices if value != "5.1")
            buttons["5.1"].emit("clicked")
            queue.assert_not_called()
            buttons[wanted].emit("clicked")
            queue.assert_called_once_with(w.ready_target, setting="speakers", value=wanted)
            self.assertTrue(buttons["5.1"].has_css_class("capture-selected"))
            self.assertFalse(buttons[wanted].has_css_class("capture-selected"))
            queue.reset_mock()
            w.render(changed(snap, speakers=wanted))
            self.assertTrue(self.buttons()[wanted].has_css_class("capture-selected"))
            queue.assert_not_called()
            self.assertEqual(w.snapshot.session.channels, snap.session.channels)
            stale = self.buttons()[wanted]
            w.show_page("diagnostic")
            stale.emit("clicked")
            queue.assert_not_called()
            w.show_page("playback")
            w.render(changed(snap, direct=True))
            self.assertTrue(all(not button.is_sensitive() for button in self.buttons().values()))
            queue.assert_not_called()

    def test_speaker_plan_policy(self):
        w = self.window
        w.show_page("settings")
        w.select_demo_card("ae7")
        w.show_page("playback")
        w.present()
        settle()
        self.assertIsNotNone(w.analog_parts)
        surface = w.get_surface()
        for state, width, expected in (
                (Gdk.ToplevelState.MAXIMIZED, 1920, True),
                (Gdk.ToplevelState.MAXIMIZED, 3440, True),
                (Gdk.ToplevelState.MAXIMIZED, 1080, False),
                (Gdk.ToplevelState.FULLSCREEN, 1080, True),
                (Gdk.ToplevelState.TILED, 1920, False),
                (Gdk.ToplevelState(0), 3440, False)):
            with self.subTest(state=state, width=width), patch.object(surface, "get_state", return_value=state), \
                    patch.object(w, "get_width", return_value=width):
                self.assertEqual(wide_speaker_plan(w), expected)
                w.place_analog_parts()
                if expected:
                    _, grid, settings, plan, _ = w.analog_parts
                    manager = grid.get_layout_manager()
                    self.assertEqual(manager.get_layout_child(settings).get_column_span(), 3)
                    self.assertEqual(manager.get_layout_child(plan).get_row(), 1)
                    self.assertEqual(manager.get_layout_child(plan).get_column_span(), 3)

    def test_calibration_reflows_without_recreating_controls(self):
        from test_gtk_resize import pump_until, x11_resizer

        w = self.window
        snap = setup_sample()
        w.render(snap)
        w.render(replace(snap))
        w.show_page("playback")
        w.present()
        pump_until(lambda: w.get_width() > 0)
        controls = dict((key, widget) for widget, key in w.setting_widgets)
        scale = controls["speaker_distance_3"]
        calibration = next(widget for widget in descendants(w.panels[0])
                           if isinstance(widget, Gtk.Expander) and widget.get_label() == tr("Speaker calibration"))
        plan = w.channel_plan
        balance = next(widget for widget in descendants(w.panels[0])
                       if widget.get_name() == "audio-control-playback-balance")

        def bounds(widget):
            ok, rect = widget.compute_bounds(w.panels[0])
            self.assertTrue(ok)
            return rect

        with patch.object(w, "queue_request") as queue, x11_resizer(w) as resize:
            for width, height, two_columns in ((3440, 1440, True), (1920, 1080, True),
                                               (1080, 780, False), (3440, 1440, True)):
                resize(width, height)
                pump_until(lambda: w.get_width() == width)
                pump_until(lambda: not w.layout_tick and not w.resize_animations_paused)
                settle()
                if calibration.get_expanded():
                    self.assertTrue(scale.has_focus())
                for expanded in (False, True):
                    calibration.set_expanded(expanded)
                    # Allow GTK to allocate after the disclosure change.
                    painted = []
                    clock = w.get_frame_clock()
                    handler = clock.connect("after-paint", lambda *_: painted.append(True))
                    w.queue_draw()
                    try:
                        pump_until(lambda: len(painted) > 0)
                    finally:
                        clock.disconnect(handler)
                    settle()
                    left, right, diagram = bounds(balance), bounds(calibration), bounds(plan)
                    if two_columns:
                        self.assertGreaterEqual(right.get_x(), left.get_x() + left.get_width())
                    else:
                        self.assertGreaterEqual(right.get_y(), left.get_y() + left.get_height())
                    self.assertGreaterEqual(diagram.get_y(), right.get_y() + right.get_height() - 1)
                    self.assertGreaterEqual(diagram.get_y(), left.get_y() + left.get_height() - 1)
                    self.assertIs(w.channel_plan, plan)
                    self.assertIs(dict((key, widget) for widget, key in w.setting_widgets)["speaker_distance_3"], scale)
                    if expanded:
                        first = controls["speaker_distance_0"]
                        second = controls["speaker_distance_1"]
                        pump_until(lambda: (abs(bounds(first).get_x() - bounds(second).get_x()) > 1)
                                   == (calibration.get_width() >= 520))
                        self.assertTrue(scale.grab_focus())
                    w.render(replace(snap))
                    self.assertIs(w.channel_plan, plan)
                    if expanded:
                        self.assertTrue(scale.has_focus())
                    queue.assert_not_called()
