# SPDX-License-Identifier: GPL-2.0-only
"""Playback controls keep their readback and command contracts."""
from dataclasses import replace
import unittest
from unittest.mock import ANY, Mock, call, patch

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

    def test_speakers_follow_confirmed_output_profile(self):
        from test_session_defaults import native_sample
        from test_rate_preferences import zxr

        def sample(model, count):
            if model == "zxr":
                snap = zxr()
                name = "stereo-fallback" if count == 2 else "analog-surround-51"
                route = replace(snap.session.playback_route, profile_name=f"output:{name}+input:stereo-fallback")
                snap = replace(snap, session=replace(snap.session, playback_route=route, channels=count))
            else:
                snap = native_sample(model, count)
            speakers = audio.Setting("2.1", tuple(SPEAKER_LAYOUTS), True)
            return replace(snap, card=replace(snap.card, settings=dict(snap.card.settings, speakers=speakers)))

        w = self.window
        for model in ("ae7", "ae9", "zxr"):
            with self.subTest(model=model), patch.object(w, "queue_request") as queue, \
                    patch.object(Gtk, "AlertDialog") as dialog:
                stereo = sample(model, 2)
                surround = sample(model, 6)
                w.render(stereo)
                w.render(replace(stereo))
                w.show_page("playback")
                names = [widget.get_name() for widget in descendants(w.grid)]
                self.assertLess(names.index("audio-control-stream-layout-6"), names.index("audio-control-speakers"))
                self.assertEqual(set(self.buttons()), {"2.0", "2.1"})
                button = next(widget for widget in descendants(w.grid)
                              if widget.get_name() == "audio-control-stream-layout-6")
                if model == "zxr":
                    self.assertFalse(button.is_sensitive())
                    queue.assert_not_called()
                else:
                    self.assertTrue(button.is_sensitive())
                    for answer in (0, 1):
                        button.emit("clicked")
                        self.assertNotIn("Mint", dialog.call_args.kwargs["message"])
                        queue.assert_not_called()
                        dialog.return_value.choose_finish.return_value = answer
                        dialog.return_value.choose.call_args.args[-1](dialog.return_value, Mock())
                        self.assertEqual(set(self.buttons()), {"2.0", "2.1"})
                    queue.assert_called_once()
                    self.assertEqual(queue.call_args.kwargs["value"], 6)
                w.render(surround)
                self.assertEqual(set(self.buttons()), {"4.0", "4.1", "5.1"})
                self.assertFalse(any(b.has_css_class("capture-selected") for b in self.buttons().values()))
                w.render(changed(surround, speakers="4.1"))
                self.assertTrue(self.buttons()["4.1"].has_css_class("capture-selected"))
                w.render(stereo)
                self.assertEqual(set(self.buttons()), {"2.0", "2.1"})

    def test_native_selectors_confirm_before_dispatch(self):
        from test_session_defaults import native_sample

        w = self.window
        for model in ("ae7", "ae9"):
            for digital in (False, True):
                with (self.subTest(model=model, optical=digital), patch.object(w, "worker", Mock()),
                      patch.object(w, "start_worker") as start, patch.object(Gtk, "AlertDialog") as dialog):
                    sample = native_sample(model, digital=digital)
                    w.render(sample)
                    w.show_page("playback")
                    key = "analog" if digital else "optical"
                    button = w.path_buttons[key]
                    self.assertFalse(button.is_sensitive())
                    w.render(replace(sample))
                    self.assertTrue(button.is_sensitive())
                    for answer in (0, 1):
                        button.emit("clicked")
                        start.assert_not_called()
                        self.assertEqual(dialog.call_args.kwargs["default_button"], 0)
                        dialog.return_value.choose_finish.return_value = answer
                        dialog.return_value.choose.call_args.args[-1](dialog.return_value, Mock())
                    start.assert_called_once_with(audio.change_default, audio.optical_target(sample),
                                                  destination="analogique" if digital else "optique",
                                                  context=audio.optical_context(sample), port=None)
                    w.writing = w.switching = False
                    w.output_pending = None
            sample = native_sample(model, basic=True, optical=False)
            w.render(sample)
            w.render(replace(sample))
            self.assertFalse(w.path_buttons["optical"].is_sensitive())
            self.assertEqual(w.path_buttons["optical"].get_tooltip_text(), tr("No confirmed optical output"))
            with patch.object(w, "queue_request") as queue, patch.object(Gtk, "AlertDialog") as dialog:
                w.output_buttons["Casque"].emit("clicked")
                dialog.return_value.choose.assert_called_once()
                queue.assert_not_called()
                dialog.return_value.choose_finish.return_value = 1
                dialog.return_value.choose.call_args.args[-1](dialog.return_value, Mock())
                queue.assert_called_once_with(sample.playback_target(), setting="output", value="Casque",
                                              mint_expected=(audio.ae9_switch_basis if model == "ae9"
                                                             else audio.mint_context)(sample))

    def test_native_pcm4_format_without_meter_and_loss_of_sync(self):
        from test_session_defaults import native_sample

        w = self.window
        for model in ("ae7", "ae9"):
            with self.subTest(model=model):
                playing = native_sample(model, digital=True, rate=48000)
                w.render(playing)
                w.show_page("overview")
                for rate in (48000, 44100, 48000):
                    w.render(replace(playing, session=replace(playing.session, optical_rate=rate)))
                    labels = {widget.get_text() for widget in descendants(w.grid) if isinstance(widget, Gtk.Label)}
                    confirmed = rate == 48000
                    self.assertEqual("PCM 4 · 48 kHz · S32_LE" in labels, confirmed)
                    self.assertEqual("S/PDIF · PCM 4" in labels, confirmed)
                    self.assertEqual(w.optical_caption.get_label(), tr("Measurement unavailable") if confirmed
                                     else tr("No confirmed optical PCM stream"))
                    self.assertIsNone(w.optical_meter.requested)
                w.show_page("playback")
                stage = w.path_diagram.stages[2]
                self.assertEqual(stage.rate.get_label(), "48 kHz")
                self.assertIn("S32_LE", stage.get_tooltip_text())
                w.render(replace(playing, card=replace(playing.card, ae9_optical_pcm_audio=False)))
                self.assertEqual(w.path_diagram.stages[2].rate.get_label(), "? kHz")

    def test_external_default_is_not_a_missing_optical_output(self):
        from test_session_defaults import native_sample

        w = self.window
        for model in ("ae7", "ae9"):
            with self.subTest(model=model), patch.object(w, "queue_request") as queue:
                snap = native_sample(model, external=True)
                w.render(snap)
                w.render(replace(snap))
                w.show_page("playback")
                self.assertEqual(snap.session.default_sink, "HDMI")
                self.assertIsNone(audio.optical_target(snap))
                button = w.path_buttons["optical"]
                self.assertFalse(button.get_sensitive())
                self.assertEqual(button.get_tooltip_text(), tr("The default output is on another device."))
                button.emit("clicked")
                queue.assert_not_called()
                w.render(native_sample(model, external=True, basic=True, optical=False))
                self.assertEqual(w.path_buttons["optical"].get_tooltip_text(), tr("No confirmed optical output"))

    def test_native_confirmation_expires_on_transient_change(self):
        from test_session_defaults import native_sample

        w = self.window
        for model in ("ae7", "ae9"):
            base = native_sample(model)
            for key, changed in (("default", native_sample(model, digital=True)),
                                 ("port", native_sample(model, phones=True))):
                with (self.subTest(model=model, command=key), patch.object(w, "queue_request") as queue,
                      patch.object(Gtk, "AlertDialog") as dialog):
                    w.render(base)
                    w.render(replace(base))
                    w.show_page("playback")
                    button = w.path_buttons["optical"] if key == "default" else w.output_buttons["Casque"]
                    button.emit("clicked")
                    dialog.return_value.choose.assert_called_once()
                    finish = dialog.return_value.choose.call_args.args[-1]
                    w.render(changed)
                    w.render(base)
                    w.render(replace(base))
                    self.assertIsNotNone(w.ready_optical)
                    self.assertIsNotNone(w.ready_target)
                    dialog.return_value.choose_finish.return_value = 1
                    finish(dialog.return_value, Mock())
                    queue.assert_not_called()

    def test_native_direct_pcm_and_dsd_optical_availability(self):
        from test_session_defaults import native_sample

        w = self.window
        base = native_sample()
        direct = replace(base, card=replace(base.card, processing="Direct", pcm=(44100, 2), pcm_format="S32_LE",
                         settings=dict(base.card.settings, direct=audio.Setting(True, (False, True), True))))
        with patch.object(w, "queue_request") as queue:
            w.render(direct)
            w.show_page("playback")
            w.render(replace(direct))
            button = w.path_buttons["optical"]
            self.assertTrue(button.is_sensitive())
            w.render(replace(direct, card=replace(direct.card, pcm=(88200, 2), pcm_format="DSD_U32_BE")))
            self.assertFalse(w.path_buttons["optical"].is_sensitive())
            digital = native_sample(digital=True)
            app = audio.PlaybackApplication("Pinned", "Analog", 48000, None, running=True, sink_nodes=(21,))
            w.render(replace(digital, session=replace(digital.session, playback_active=True, applications=(app,))))
            self.assertTrue(w.path_buttons["optical"].has_css_class("capture-selected"))
            self.assertEqual(w.path_view, "analog")
            w.render(digital)
            self.assertEqual(w.path_view, "optical")
            queue.assert_not_called()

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
        snap = setup_sample("2.1")
        w.render(snap)
        w.render(replace(snap))
        w.show_page("playback")
        buttons = self.buttons()
        choices = audio.choices_for(w.snapshot, "speakers")
        self.assertTrue(choices)
        self.assertEqual(set(buttons), {"2.0", "2.1"})
        self.assertTrue(buttons["2.1"].has_css_class("capture-selected"))
        with patch.object(w, "queue_request") as queue:
            wanted = "2.0"
            buttons["2.1"].emit("clicked")
            queue.assert_not_called()
            buttons[wanted].emit("clicked")
            queue.assert_called_once_with(w.ready_target, setting="speakers", value=wanted)
            self.assertTrue(buttons["2.1"].has_css_class("capture-selected"))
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

    def test_demo_label_button_sequence_stop_and_motion_preference(self):
        from test_gtk_resize import pump_until

        w = self.window
        w.show_page("settings")
        w.select_demo_card("ae7")
        w.show_page("playback")
        w.present()
        plan = w.channel_plan
        room = plan.room
        settings = w.get_settings()
        animations = settings.get_property("gtk-enable-animations")
        self.addCleanup(settings.set_property, "gtk-enable-animations", animations)
        settings.set_property("gtk-enable-animations", True)
        pump_until(lambda: room.get_height() > 0 and not w.resize_animations_paused)
        self.assertFalse(room.origins)
        button = plan.buttons["FR"]
        self.assertTrue(room.markers["FR"][1].is_ancestor(button))
        self.assertTrue(button.grab_focus())
        with patch.object(w, "queue_request") as queue:
            button.emit("clicked")
            pump_until(lambda: plan.stop.get_mapped() and room.timer)
            self.assertEqual(room.levels, {"FR": None})
            self.assertTrue(plan.stop.is_sensitive())
            settings.set_property("gtk-enable-animations", False)
            self.assertFalse(room.timer)
            self.assertEqual(set(room.origins), {"FR"})
            settings.set_property("gtk-enable-animations", True)
            self.assertTrue(room.timer)
            w.presentation_suspended = True
            w.sync_path_visibility()
            self.assertFalse(room.timer)
            w.presentation_suspended = False
            w.sync_path_visibility()
            self.assertTrue(room.timer)
            plan.stop.emit("clicked")
            self.assertTrue(w.test_notice_timer)
            self.assertFalse(room.origins)
            self.assertFalse(room.timer)
            self.assertFalse(plan.stop.get_visible())
            plan.start.emit("clicked")
            self.assertFalse(w.test_notice_timer)
            self.assertEqual(set(room.origins), {"FL"})
            pump_until(lambda: w.test_active == "FR")
            self.assertEqual(set(room.origins), {"FR"})
            w.show_page("settings")
            self.assertFalse(room.timer or w.test_timer)
            queue.assert_not_called()

    def bass_radii(self, room):
        cr = Mock()
        room.draw(room.canvas, cr, room.canvas.get_width(), room.canvas.get_height())
        center = room.positions["LFE"][:2]
        rings = [args[2] for args, _ in cr.arc.call_args_list if args[:2] == center]
        if rings:
            self.assertIn(call(*room.get_root().colors["red"], ANY), cr.set_source_rgba.call_args_list)
        return sorted(rings)

    def test_stereo_subwoofer_rings_follow_activity_without_a_fake_channel(self):
        from gi.repository import GLib
        from test_gtk_resize import pump_until, simulated_window, test_zxr

        fixture = test_zxr.ZxrObservationTest()
        with simulated_window(fixture=fixture) as (w, _, _):
            fixture.zxr5_identity()
            fixture.graph[1]["info"]["state"] = "running"
            snap = fixture.observed()
            monitor = replace(snap.session.monitor, generation=snap.generation)
            snap = replace(snap, session=replace(snap.session, monitor=monitor))
            w.render(snap)
            w.render(replace(snap))
            w.show_page("playback")
            plan = w.channel_plan
            self.assertEqual(plan.configuration, "2.1")
            self.assertEqual(plan.buttons["LFE"].get_tooltip_text(),
                             tr("Stereo activity only. No separate subwoofer measurement or test."))
            room = plan.room
            pump_until(lambda: "LFE" in room.positions and not w.resize_animations_paused)
            meter = w.playback_meter
            self.assertEqual(meter.requested, monitor)

            meter.levels = (-60., -7.)
            meter.sample_time = GLib.get_monotonic_time()
            w.playback_meter_changed()
            self.assertEqual(room.levels, {"FR": -7.})
            self.assertEqual(set(room.origins), {"FR"})
            now = GLib.get_monotonic_time()
            frame = now - now % 1_500_000 + 150_000
            room.advance(frame)
            initial = self.bass_radii(room)
            self.assertEqual(len(initial), 3)
            room.advance(frame + 50_000)
            for before, after in zip(initial, self.bass_radii(room)):
                self.assertGreater(after, before)
            settings = room.get_settings()
            self.addCleanup(settings.set_property, "gtk-enable-animations",
                            settings.get_property("gtk-enable-animations"))
            settings.set_property("gtk-enable-animations", False)
            self.assertEqual(len(self.bass_radii(room)), 1)
            self.assertFalse(room.timer)
            room.present_levels(meter, "FL")
            self.assertEqual(self.bass_radii(room), [])
            meter.levels = (-60., -60.)
            meter.sample_time = GLib.get_monotonic_time()
            w.playback_meter_changed()
            self.assertEqual(self.bass_radii(room), [])

    def test_ae7_surround_room_and_volume(self):
        from gi.repository import GLib
        from test_gtk_resize import pump_until
        from test_rate_preferences import ae7

        w = self.window
        sample = ae7(mode="DSP", channels=6)
        layout = audio.ae9_card.SURROUND_CHANNELS
        route = replace(sample.session.playback_route, name=audio.ae7.SPEAKERS_51, ae7_channels=layout)
        monitor = audio.PlaybackMonitor(sample.card.pci, route.serial, route.name, route.profile,
                                        sample.generation, channels=layout, rate=44100)
        stream = audio.PlaybackApplication("Plex", "Analogique", 44100, None, sink_nodes=(21,), running=True)
        session = replace(sample.session, playback_route=route, monitor=monitor, analog_node=21,
                          applications=(stream,), stereo_gains=None, ae7_surround=(1.,) * 6,
                          wireplumber_seen=True, default_output="analogique", speaker_test_output=(1.,) * 12,
                          node_rate=44100, node_format="S32LE")
        settings = dict(sample.card.settings, speakers=audio.Setting("5.1", ("5.1",), True),
                        mirror=audio.Setting(False, (False, True), True))
        card = replace(sample.card, driver="0.15.2", module=audio.ae9.DRIVER, pcm=(44100, 6),
                       pcm_endpoint="pcm0p", pcm_started="12.30", pcm_format="S32_LE",
                       master_raw=180, master_enabled=True, settings=settings)
        snap = replace(sample, card=card, session=session)
        with patch.object(w.playback_meter, "start"), patch.object(w, "queue_request") as queue:
            w.render(snap)
            w.render(replace(snap))
            w.show_page("playback")
            w.present()
            room = w.channel_plan.room
            pump_until(lambda: "LFE" in room.positions and not w.resize_animations_paused)
            meter = w.playback_meter
            self.assertEqual(meter.requested, monitor)
            meter.target = monitor
            meter.levels = (-9., -10., -11., -12., -13., -14.)
            meter.sample_time = GLib.get_monotonic_time()
            w.playback_meter_changed()
            self.assertEqual(room.levels, dict(zip(layout, meter.levels)))
            self.assertEqual(set(room.origins), set(layout))
            self.assertEqual(len(self.bass_radii(room)), 3)
            meter.levels = (-float("inf"),) * 6
            w.playback_meter_changed()
            self.assertFalse(room.origins)
            plan = w.channel_plan
            self.assertTrue(plan.start.is_sensitive())
            with patch.object(w, "choose_dialog") as dialog:
                plan.buttons["LFE"].emit("clicked")
                prompt, accept = dialog.call_args.args
                self.assertEqual(prompt.get_default_button(), 0)
                answer = Mock()
                answer.choose_finish.return_value = 1
                w.deferred_snapshot = replace(snap, card=replace(card, master_raw=179))
                accept(answer, None)
                queue.assert_not_called()
                w.deferred_snapshot = None
                plan.start.emit("clicked")
                dialog.call_args.args[1](answer, None)
                change = dict(channels=layout, mint_expected=audio.channel_test_basis(snap))
                queue.assert_called_once_with(snap.playback_target(), **change)
                self.assertFalse(w.refuse_ae9_request(snap, snap.playback_target(), change))
                w.sync_channel_plan()
                self.assertTrue(plan.stop.get_visible())
                token = w.test_cancel
                plan.stop.emit("clicked")
                self.assertTrue(token.is_set())
                w.test_cancel = None
                queue.reset_mock()
                w.sync_controls()
            self.assertTrue(w.scale.is_sensitive())
            w.scale.set_value(50)
            pump_until(lambda: queue.called)
            queue.assert_called_once_with(snap.playback_target(), percent=50)

    def test_measured_channels_and_optical_are_independent(self):
        from gi.repository import GLib
        from test_ae9_outputs import with_playback
        from test_gtk_resize import pump_until

        w = self.window
        channels = audio.ae9_card.SURROUND_CHANNELS
        snap = with_playback(setup_sample(), 6, channels)
        analog = audio.PlaybackMonitor(snap.card.pci, 120, "fixture", 1, snap.generation, channels=channels)
        digital = replace(analog, serial=122, channels=("FL", "FR"))
        snap = replace(snap, card=replace(snap.card, optical_pcm=((48000, 2), "S32_LE"),
                       ae9_optical_pcm_audio=True, ae9_running_pcms=frozenset(("pcm0p", "pcm4p"))),
                       session=replace(snap.session, monitor=analog, playback_active=True,
                       optical_node=22, optical_sink="S/PDIF", optical_rate=48000, optical_format="S32LE",
                       optical_running=True, ae9_optical_monitor=digital))
        with patch.object(w.playback_meter, "start"), patch.object(w.optical_meter, "start"):
            w.render(snap)
            w.render(replace(snap))
            w.show_page("playback")
            w.present()
            room, optical = w.channel_plan.room, w.optical_plan
            pump_until(lambda: room.get_height() > 0 and not w.resize_animations_paused)
            self.assertEqual(set(optical.markers), {"FL", "FR"})
            self.assertFalse(any(isinstance(widget, Gtk.Button) for widget in descendants(optical)))
            for meter, target, levels, notify in (
                    (w.playback_meter, analog, (-9., -float("inf"), -12., -18., -24., -30.), w.playback_meter_changed),
                    (w.optical_meter, digital, (-float("inf"), -15.), w.optical_meter_changed)):
                self.assertEqual(meter.requested, target)
                meter.target = target
                meter.levels = levels
                meter.sample_time = GLib.get_monotonic_time()
                notify()
            self.assertEqual(room.levels, {"FL": -9., "FC": -12., "LFE": -18., "RL": -24., "RR": -30.})
            self.assertEqual(len(self.bass_radii(room)), 3)
            self.assertEqual(optical.levels, {"FR": -15.})
            self.assertTrue(room.origins)
            timer, expiry = room.timer, room.expiry
            self.assertTrue(timer)
            with patch.object(room.canvas, "queue_draw") as draw:
                for i in range(10):
                    w.playback_meter.levels = (-10. - i, -30. if i % 2 else -65., -12., -18., -24., -30.)
                    w.playback_meter.sample_time = GLib.get_monotonic_time()
                    w.playback_meter_changed()
                self.assertEqual((room.timer, room.expiry), (timer, expiry))
                draw.assert_not_called()
                room.tick()
                draw.assert_called_once_with()
            pump_until(lambda: not room.origins)
            self.assertFalse(room.timer)
            meter = w.playback_meter
            meter.sample_time = GLib.get_monotonic_time()
            meter.target = replace(analog, generation=analog.generation + 1)
            w.playback_meter_changed()
            self.assertFalse(room.levels)
            meter.target = analog
            w.playback_meter_changed()
            self.assertTrue(room.origins)
            meter.levels = (-9., -7., -12., -60., -24., -30.)
            w.playback_meter_changed()
            self.assertEqual(self.bass_radii(room), [])
            meter.peaks, meter.levels = meter.levels, (-float("inf"),) * 6
            w.playback_meter_changed()
            self.assertFalse(room.origins or room.timer)
            self.assertEqual(optical.levels, {"FR": -15.})
            w.render(replace(snap, card=replace(snap.card, ae9_optical_pcm_audio=False)))
            self.assertFalse(w.optical_plan.get_visible())
            self.assertFalse(optical.origins or optical.timer)


class WaveGeometryTest(unittest.TestCase):
    def test_native_speed_spacing_and_budget(self):
        from ui.channel_plan import WaveState, WAVE_INTERVAL_MS

        self.assertEqual(WAVE_INTERVAL_MS, 50)
        for db, period in ((-59, 739220), (-30, 521739), (0, 400000), (6, 400000)):
            wave = WaveState()
            self.assertEqual(len(wave.advance(198, 0, db)), 1)
            self.assertEqual(len(wave.advance(198, period - 5, db)), 1)
            fronts = wave.advance(198, period + 5, db)
            self.assertEqual(len(fronts), 2)
            self.assertAlmostEqual(fronts[-1].radius, 68, places=2)
            self.assertLess(fronts[-1].alpha, fronts[0].alpha)
            for now in range(800000, 6100000, 50000):
                fronts = wave.advance(198, now, db)
                self.assertLessEqual(len(fronts), 4)
                self.assertTrue(all(28 <= f.radius < 188 for f in fronts))
            self.assertEqual(len(fronts), 4)

    def test_integrated_motion_and_silence(self):
        from ui.channel_plan import WaveState

        wave = WaveState()
        wave.advance(198, 0, -55)
        old = 28
        for i, db in enumerate([-55] * 4 + [0] * 9 + [-55] * 8, 1):
            now = i * 50000
            radius = wave.advance(198, now, db)[-1].radius
            self.assertTrue(2.66 < radius - old <= 5.001)
            self.assertEqual(wave.advance(198, now, -30)[-1].radius, radius)
            if i == 5:
                self.assertLess(radius - old, 3.5)
            if i == 13:
                self.assertGreater(radius - old, 4.7)
            old = radius
        for silent in (-float("inf"), float("nan"), -60):
            self.assertFalse(wave.advance(198, 1100000, silent))
            self.assertEqual(wave.advance(198, 1200000, 0)[0].radius, 28)
        self.assertEqual(len(wave.advance(198, -1, -6)), 1)
        self.assertFalse(wave.advance(38, 0, -6))
        self.assertEqual(len(wave.advance(198, 0, None)), 1)
        self.assertEqual(len(wave.advance(198, 510000, None)), 3)
