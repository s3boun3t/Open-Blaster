# SPDX-License-Identifier: GPL-2.0-only
"""Capture view selection, panel composition and preserved readback bindings."""
from dataclasses import replace
from threading import Event
import unittest
from unittest.mock import patch

import audio
from expected_text import localized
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

    def test_only_exposed_sources_are_offered(self):
        w = self.window
        w.show_page("recording")
        for model in ("ae7", "ae9", "zxr"):
            with self.subTest(model=model):
                snap = audio.demo(model)
                w.render(snap)
                expected = ("mic", "what_u_hear") if model == "ae7" else ("mic", "line", "optical", "what_u_hear")
                self.assertEqual(tuple(w.capture_source_buttons), expected)
                self.assertTrue(all(button.get_sensitive() for button in w.capture_source_buttons.values()))
                if model != "ae7":
                    # A PCM without an active PipeWire node remains observable.
                    w.capture_source_buttons["optical"].emit("clicked")
                    self.assertEqual(w.capture_key, "optical")
                    formats = {key: value for key, value in snap.card.capture_formats.items()
                               if key not in ("line", "optical")}
                    w.render(replace(snap, card=replace(snap.card, capture_formats=formats)))
                    self.assertEqual(tuple(w.capture_source_buttons), ("mic", "what_u_hear"))
                    self.assertEqual(w.capture_key, "mic")
                    w.render(snap)
                    self.assertEqual(tuple(w.capture_source_buttons), expected)

        # A stale default must not select a hidden input when the microphone disappears.
        snap = audio.demo("ae7")
        session = replace(snap.session, inputs={})
        card = replace(snap.card, capture_formats={"what_u_hear": (None, None)})
        w.render(replace(snap, card=card, session=session))
        self.assertEqual(tuple(w.capture_source_buttons), ("what_u_hear",))
        self.assertEqual(w.capture_key, "what_u_hear")
        w.render(replace(snap, card=replace(card, capture_formats={}), session=session))
        self.assertFalse(w.capture_source_buttons)

    def test_ae7_shared_jack_shows_the_observed_mode(self):
        w = self.window
        snap = audio.demo("ae7")
        w.render(snap)
        w.show_page("recording")
        for value, label in (("Microphone", "Microphone"), ("Line-In", localized("Entrée ligne", "Line input")),
                             (None, localized("Mode non confirmé", "Mode unconfirmed"))):
            settings = dict(snap.card.capture_settings)
            if value is None:
                del settings["input_mode"]
            else:
                settings["input_mode"] = audio.Setting(value, (), False)
            w.render(replace(snap, card=replace(snap.card, capture_settings=settings)))
            self.assertEqual(tuple(w.capture_source_buttons), ("mic", "what_u_hear"))
            texts = [node.get_label() for node in descendants(w.capture_source_buttons["mic"])
                     if isinstance(node, Gtk.Label)]
            self.assertEqual(texts, [localized("Micro / ligne", "Mic / line"), "PCM 0 · " + label])
            self.assertIn(label, [node.get_label() for node in descendants(w.panels[3])
                                  if isinstance(node, Gtk.Label)])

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
