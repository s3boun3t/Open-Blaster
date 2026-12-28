# SPDX-License-Identifier: GPL-2.0-only
"""Sound panel against synthetic observations only."""
from dataclasses import replace
import unittest
from unittest.mock import Mock, patch

import audio
import overview
from overview import Gdk, GLib, Gtk
from test_widget_lifetime import settle
from test_write_safety import state
import test_zxr
from ui.sound import SoundPanel, effective_output


def sample():
    snap = state(volume=65, balance=(.65, .65))
    binding = audio.CaptureBinding(22, 101, 3, 1, 2, "mic")
    mic = audio.CaptureTarget("AE7", snap.card.pci, "mic", 24, 103, 7, binding)
    source = audio.CaptureSource(mic, "Microphone", "running", (.064, .064), False, ("FL", "FR"))
    return replace(snap, session=replace(snap.session, analog_node=21, playback_active=False, default_output="analogique",
                                         inputs={"mic": source}))


def wait_for_slider():
    loop = GLib.MainLoop()
    GLib.timeout_add(100, loop.quit)
    loop.run()


@unittest.skipUnless(Gdk.Display.get_default(), "Affichage GTK requis")
class SoundTest(unittest.TestCase):
    def setUp(self):
        self.submit = Mock()
        self.open = Mock()
        self.panel = SoundPanel(self.submit, self.open, overview.artwork, overview.Overview.set_mute_icon, 60)
        self.window = Gtk.Window(child=self.panel)
        self.addCleanup(self.window.destroy)
        self.addCleanup(self.panel.close)
        self.window.present()
        self.snap = sample()

    def confirm(self, snap):
        self.panel.render(snap)
        self.panel.render(replace(snap))
        settle()

    def test_confirm_then_independent_mutes_and_levels(self):
        p = self.panel
        p.render(self.snap)
        p.render(self.snap)
        self.assertFalse(p.output.scale.is_sensitive())
        self.confirm(self.snap)
        self.assertTrue(p.output.scale.is_sensitive())
        self.assertTrue(p.microphone.scale.is_sensitive())
        self.assertEqual(p.microphone.scale.get_value(), 40)
        self.assertEqual(p.output.scale.get_value(), 65)
        wait_for_slider()
        self.submit.assert_not_called()
        for row, target in ((p.output, self.snap.playback_target()),
                            (p.microphone, self.snap.capture_target("mic"))):
            row.mute.emit("clicked")
            self.submit.assert_called_once_with(p.snapshot, target, "mute", True)
            self.submit.reset_mock()
            row.scale.set_value(30)
            row.scale.set_value(55)
            wait_for_slider()
            self.submit.assert_called_once_with(p.snapshot, target, "volume", 55)
            self.submit.reset_mock()
        p.open_button.emit("clicked")
        self.open.assert_called_once_with()
        self.assertIsNone(p.open_button.get_icon_name())

    def test_lost_target_and_close_cancel_pending_gestures(self):
        p = self.panel
        self.confirm(self.snap)
        old = p.output.scale
        old.set_value(22)
        p.render(replace(self.snap, generation=9))
        self.assertFalse(p.output.scale.is_sensitive())
        self.confirm(self.snap)
        old.set_value(20)
        p.microphone.scale.set_value(33)
        p.render(audio.Snapshot(None, "Deux cartes"))
        self.assertFalse(p.microphone.mute.is_sensitive())
        self.assertFalse(p.output.scale.is_sensitive())
        self.confirm(self.snap)
        p.output.scale.set_value(14)
        p.close()
        wait_for_slider()
        self.submit.assert_not_called()

    def test_demo_models_and_unavailable_switch(self):
        for model in ("ae9", "ae7", "zxr"):
            snap = audio.demo(model)
            self.confirm(snap)
            self.assertEqual(self.panel.name_label.get_label(), snap.card.name)
            self.assertFalse(self.panel.output.scale.is_sensitive())
            self.assertFalse(self.panel.microphone.mute.is_sensitive())
        self.confirm(replace(self.snap, card=replace(self.snap.card, switch_writable=False)))
        self.assertTrue(self.panel.output.scale.is_sensitive())
        self.assertFalse(self.panel.output.mute.is_sensitive())
        self.submit.assert_not_called()

    def test_effective_route_and_passthrough(self):
        fixture = test_zxr.ZxrObservationTest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.optical_stream()
        snap = fixture.observed()
        session = replace(snap.session, default_output="analogique")
        pinned = replace(snap, session=session)
        self.assertEqual(effective_output(session), "optique")
        self.confirm(pinned)
        self.assertTrue(self.panel.output.scale.is_sensitive())
        self.panel.output.mute.emit("clicked")
        self.submit.assert_called_once_with(pinned, audio.optical_target(pinned), "mute", True)
        path = replace(session.optical_path, passthrough="AC3", pcm=False)
        self.confirm(replace(snap, session=replace(session, optical_path=path)))
        self.assertFalse(self.panel.output.mute.is_sensitive())
        self.assertFalse(self.panel.output.scale.is_sensitive())
        other = audio.PlaybackApplication("Other", "HDMI", None, None, running=True, sink_nodes=(999,))
        self.assertIsNone(effective_output(replace(session, applications=(*session.applications, other))))
        self.assertIsNone(effective_output(replace(session, applications=(other,))))

    def test_worker_rechecks_route_basis_and_command_family(self):
        from ui.sound import apply_level
        target = self.snap.playback_target()
        with (patch.object(audio, "observe") as observe,
              patch.object(audio, "change_playback") as output,
              patch.object(audio, "change_capture") as capture):
            for session in (replace(self.snap.session, default_output=None),
                            replace(self.snap.session, stereo_gains=(.1, .1))):
                observe.return_value = replace(self.snap, session=session)
                self.assertTrue(apply_level(self.snap, target, "volume", 43)[1])
            output.assert_not_called()
            observe.return_value = replace(self.snap)
            apply_level(self.snap, target, "volume", 43)
            output.assert_called_once_with(target, percent=43,
                                           expected_level=audio.level_readback(self.snap, target, "volume"))
            mic = self.snap.capture_target("mic")
            apply_level(self.snap, mic, "mute", True)
            capture.assert_called_once_with(mic, key="mute", value=True,
                                            expected_level=audio.level_readback(self.snap, mic, "mute"))

    def test_ae9_mic_independent_of_default_capture(self):
        from test_ae9_capture import sample as ae9_sample
        snap = ae9_sample()
        app = replace(snap.session.applications[0], running=False)
        snap = replace(snap, session=replace(snap.session, applications=(app,)))
        self.confirm(snap)
        self.assertTrue(self.panel.output.scale.is_sensitive())
        self.assertTrue(self.panel.microphone.mute.is_sensitive())
        self.panel.microphone.mute.emit("clicked")
        self.assertEqual(self.submit.call_args.args[1], snap.capture_target("mic"))
        self.assertNotEqual(snap.session.default_capture, "mic")
        self.confirm(replace(snap, card=replace(snap.card, ae9_model_confirmed=False)))
        self.assertFalse(self.panel.output.scale.is_sensitive())
        self.assertFalse(self.panel.microphone.mute.is_sensitive())

    def test_passive_open_then_main_launcher(self):
        self.addCleanup(overview.i18n.configure)
        app = Gtk.Application(application_id="org.openblaster.TestSound",
                              flags=overview.Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        with (patch.object(audio, "refresh_ae9_output", side_effect=lambda **kw: replace(self.snap)) as observe,
              patch.object(audio, "change_playback") as change,
              patch.object(audio, "change_playback_rate") as rate,
              patch.object(overview.preferences, "load_preferences", return_value={"theme": "dark"}),
              patch.object(overview.Gio.Subprocess, "new") as launch):
            window = overview.SoundWindow(app, False)
            self.addCleanup(window.close)
            window.present()
            for _ in range(10):
                wait_for_slider()
                if window.panel.output.scale.is_sensitive():
                    break
            self.assertTrue(window.panel.output.scale.is_sensitive())
            self.assertTrue(all(call.kwargs["follow"] is False for call in observe.call_args_list))
            change.assert_not_called()
            rate.assert_not_called()
            self.assertEqual(window.appearance.choice, "dark")
            window.panel.open_button.emit("clicked")
            launch.assert_called_once_with([str(overview.ROOT / "open-blaster")], overview.Gio.SubprocessFlags.NONE)
            self.assertIsNone(window.commands.worker)

    def test_drag_uses_own_readback_and_discards_a_later_route_change(self):
        from ui import sound
        self.addCleanup(overview.i18n.configure)
        app = Gtk.Application(application_id="org.openblaster.TestSoundDrag",
                              flags=overview.Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register())
        snap = self.snap
        target = snap.playback_target()
        first = replace(snap, session=replace(snap.session, stereo_gains=(.125, .125), volume=(50, False)))
        gone = replace(first, session=replace(first.session, default_output=None))
        with (patch.object(overview.preferences, "load_preferences", return_value={}),
              patch.object(audio, "refresh_ae9_output", return_value=snap),
              patch.object(sound, "apply_level", side_effect=[(first, None), (gone, None)]) as apply):
            window = overview.SoundWindow(app, False)
            self.addCleanup(window.close)
            window.present()
            wait_for_slider()
            window.panel.render(replace(snap))
            window.submit(snap, target, "volume", 50)
            window.submit(snap, target, "volume", 51)
            window.submit(snap, target, "volume", 52)
            wait_for_slider()
            self.assertEqual(apply.call_count, 2)
            self.assertEqual(apply.call_args.args, (first, target, "volume", 52))
            self.assertFalse(window.panel.output.scale.is_sensitive())
            window.submit(first, target, "volume", 53)
            self.assertEqual(apply.call_count, 2)
