# SPDX-License-Identifier: GPL-2.0-only
"""Capture view selection, panel composition and preserved readback bindings."""
from dataclasses import replace
from threading import Event
import unittest
from unittest.mock import patch

import audio
from overview import Gdk, Gio, Gtk, Overview
from test_ae9_capture import sample
from test_widget_lifetime import descendants, settle
from ui.components.panel import ObPanel


@unittest.skipUnless(Gdk.Display.get_default(), "GTK display required")
class RecordingPageTest(unittest.TestCase):
    def setUp(self):
        app = Gtk.Application(application_id="org.openblaster.TestRecordingPage",
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        self.window = Overview(app, True, (1460, 900))
        self.addCleanup(settle)
        self.addCleanup(self.window.close)
        for meter in (self.window.meter, self.window.playback_meter, self.window.optical_meter):
            self.enterContext(patch.object(meter, "start"))

    def test_rapid_selection_keeps_default_and_rejects_stale_control(self):
        w = self.window
        snap = sample()
        w.render(snap)
        w.render(replace(snap))
        w.show_page("recording")
        w.select_capture(None, "mic")
        changed = snap.session.default_capture
        mute = next(node for node in descendants(w.grid)
                    if node.get_name() == "audio-control-capture-mic-mute")
        cancel = w.listen_cancel = Event()
        with patch.object(w, "queue_request") as queue:
            for key in ("line", "optical", "what_u_hear", "mic", "optical"):
                w.capture_source_buttons[key].emit("clicked")
                self.assertEqual(w.capture_key, key)
                self.assertEqual(w.snapshot.session.default_capture, changed)
                self.assertEqual(len(w.panels), 4)
                self.assertTrue(w.capture_source_buttons[key].has_css_class("capture-selected"))
            self.assertTrue(cancel.is_set())
            mute.emit("clicked")
            queue.assert_not_called()
            w.show_page("mixer")
            w.show_page("recording")
            self.assertEqual(w.capture_key, "optical")
            queue.assert_not_called()

    def test_panel_composition_and_identical_observation(self):
        w = self.window
        with patch.object(w, "queue_request") as queue:
            for model in ("ae7", "ae9", "zxr"):
                w.show_page("settings")
                w.select_demo_card(model)
                w.show_page("recording")
                panels = w.panels
                self.assertEqual(len(panels), 4)
                for index in (0, 1, 3):
                    self.assertIsInstance(panels[index], ObPanel)
                    self.assertIs(panels[index].get_first_child(), panels[index].heading)
                self.assertNotIsInstance(panels[2], ObPanel)
                buttons = dict(w.capture_source_buttons)
                meter = w.meter_widgets[4]
                w.render(replace(w.snapshot))
                self.assertIs(w.panels, panels)
                self.assertEqual(w.capture_source_buttons, buttons)
                self.assertIs(w.meter_widgets[4], meter)
                for key, button in buttons.items():
                    self.assertEqual(button.get_sensitive(), w.capture_available(w.snapshot, key))
            queue.assert_not_called()
