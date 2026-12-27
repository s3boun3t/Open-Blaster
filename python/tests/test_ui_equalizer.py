# SPDX-License-Identifier: GPL-2.0-only
"""Characterize the real local PEQ editor and hardware EQ faders on GTK."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import audio
from overview import Gio, GLib, Gtk, Overview, tr
from test_widget_lifetime import descendants, settle
import test_zxr


class EqualizerPageTest(TestCase):
    def window(self, name):
        app = Gtk.Application(application_id=f"org.openblaster.TestEqualizer.{name}", flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        window = Overview(app, True, (1920, 1080))
        self.addCleanup(settle)
        self.addCleanup(window.close)
        for meter in (window.meter, window.playback_meter, window.optical_meter):
            self.enterContext(patch.object(meter, "start"))
        window.queue_request = Mock()
        return window

    def test_local_peq_editor_saves_loads_and_refuses_without_audio_commands(self):
        window = self.window("PEQ")
        directory = Path(self.enterContext(TemporaryDirectory()))
        window.preferences_file = directory / "preferences.json"
        window.preferences_writable = True
        window.render(audio.demo("ae9"), force=True)
        window.show_page("playback")
        window.present()

        def editor():
            section = next(w for w in descendants(window.grid)
                           if isinstance(w, Gtk.Expander) and w.get_label() == tr("Local headphone PEQ"))
            section.set_expanded(True)
            body = tuple(descendants(section))
            name = next(w for w in body if isinstance(w, Gtk.Entry))
            buffer = next(w for w in body if isinstance(w, Gtk.TextView)).get_buffer()
            buttons = {w.get_label(): w for w in body if isinstance(w, Gtk.Button) and w.get_label()}
            return section, name, buffer, buttons

        raw = "Filter 1: ON PK Fc 1000 Hz Gain -3 dB Q 1"
        new = "Filter 1: ON PK Fc 1200 Hz Gain 2 dB Q 1"
        section, name, buffer, buttons = editor()
        name.set_text("Test")
        buffer.set_text("Not an APO filter")
        buttons[tr("Save curve")].emit("clicked")
        self.assertNotIn("ae9_peq", window.preferences)
        buffer.set_text(raw)
        self.assertTrue(any("20 Hz – 20 kHz" in w.get_label() for w in descendants(section) if isinstance(w, Gtk.Label)))
        buttons[tr("Save curve")].emit("clicked")
        self.assertEqual(json.loads(window.preferences_file.read_text())["ae9_peq"], {"Test": raw})
        window.show_page("equalizer")
        window.show_page("playback")
        section, name, buffer, buttons = editor()
        name.set_text("Test")
        buffer.set_text(new)
        buttons[tr("Save curve")].emit("clicked")
        self.assertEqual(window.preferences["ae9_peq"], {"Test": raw})
        buttons[tr("Load curve")].emit("clicked")
        self.assertEqual(buffer.get_text(*buffer.get_bounds(), False), raw)
        buffer.set_text(new)
        buttons[tr("Save curve")].emit("clicked")
        self.assertEqual(window.preferences["ae9_peq"], {"Test": new})
        buffer.set_text(raw)
        buttons[tr("Delete curve")].emit("clicked")
        self.assertEqual(window.preferences["ae9_peq"], {"Test": new})
        buttons[tr("Load curve")].emit("clicked")
        # External preference edit must invalidate the captured expected dictionary.
        window.preferences_file.write_text(json.dumps({"ae9_peq": {"External": raw}}))
        buttons[tr("Delete curve")].emit("clicked")
        self.assertEqual(json.loads(window.preferences_file.read_text())["ae9_peq"], {"External": raw})
        window.queue_request.assert_not_called()

    def test_zxr_decimal_entry_coalesces_and_does_not_send_after_navigation(self):
        fixture = test_zxr.ZxrObservationTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.configured()
        fixture.control(audio.SBX, audio.mixer.TYPE_BOOLEAN, False)
        fixture.control("Scout Mode", audio.mixer.TYPE_BOOLEAN, False, inactive=True)
        fixture.control("EQ Switch", audio.mixer.TYPE_BOOLEAN, True)
        fixture.control("EQ 31Hz Volume", audio.mixer.TYPE_INTEGER, 15, minimum=-120, maximum=120)
        fixture.control("EQ Pre-gain Volume", audio.mixer.TYPE_INTEGER, -24, minimum=-120, maximum=120)
        window = self.window("Decimal")
        window.worker = Mock()
        window.render(fixture.observed())
        window.render(fixture.observed())
        window.show_page("equalizer")
        entry = next(w for w in descendants(window.grid) if w.get_name() == "audio-control-entry-eq_31Hz")
        scale = next(w for w in descendants(window.grid) if w.get_name() == "audio-control-eq_31Hz")
        self.assertEqual(entry.get_text(), "1.5")
        self.assertTrue(scale.is_sensitive())
        with patch.object(GLib, "timeout_add", wraps=GLib.timeout_add) as timer:
            entry.set_text("-2,4")
            entry.emit("activate")
            entry.set_text("3,7")
            entry.emit("activate")
            self.assertEqual(scale.get_value(), 37)
            callback = timer.call_args.args[1]
            GLib.source_remove(window.level_timers[scale])
            callback()
        window.queue_request.assert_called_once_with(window.ready_target, setting="eq_31Hz", value=37)
        window.queue_request.reset_mock()
        fixture.values["EQ 31Hz Volume"] = -13
        window.render(fixture.observed())
        self.assertEqual(entry.get_text(), "-1.3")
        self.assertEqual(scale.get_value(), -13)
        window.queue_request.assert_not_called()
        with patch.object(GLib, "timeout_add", wraps=GLib.timeout_add) as timer:
            entry.set_text("2.8")
            entry.emit("activate")
            pending = timer.call_args.args[1]
        window.show_page("playback")
        pending()
        window.queue_request.assert_not_called()
        window.worker = None

    def test_absence_loss_reappearance(self):
        from dataclasses import replace
        from test_ae9_dsp import sample, changed

        window = self.window("Absence")
        absent = audio.Snapshot(None, "Identité de la carte Creative non confirmée.")
        window.render(absent, force=True)
        window.show_page("equalizer")
        window.present()

        def verify_absent():
            self.assertIsNone(window.ready_target)
            self.assertIn(tr("Curve unavailable"), [w.get_label() for w in descendants(window.grid) if isinstance(w,Gtk.Label)])
            for widget, key in window.setting_widgets:
                self.assertFalse(widget.is_sensitive(), key)
                if isinstance(widget,Gtk.Entry):
                    self.assertEqual(widget.get_text(),"")
                if isinstance(widget,Gtk.Scale):
                    self.assertEqual(widget.get_opacity(),0)
                if isinstance(widget,Gtk.Button):
                    widget.emit("clicked")
            window.queue_request.assert_not_called()

        snap = changed(sample(False), eq_31Hz=5, eq_pregain=-3)
        for theme in ("light","dark"):
            window.appearance.apply(window,theme)
            verify_absent()
            window.render(snap)
            window.render(replace(snap))
            self.assertIsNotNone(window.ready_target)
            old = [w for w,k in window.setting_widgets if k in ("eq_switch","eq_flat")]
            self.assertTrue(all(w.is_sensitive() for w in old))
            window.render(absent)
            verify_absent()
            window.render(snap)
            window.render(replace(snap))
            for w in old:
                w.emit("clicked")
            window.queue_request.assert_not_called()
            window.render(absent)
            window.show_page("diagnostic")
            window.show_page("equalizer")
            verify_absent()
