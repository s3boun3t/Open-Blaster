# SPDX-License-Identifier: GPL-2.0-only
"""Playback page assembly and placement; the window owns bindings and commands."""
import gi
gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, GLib, Gtk

import audio
import help_text
from cards import ae9 as ae9_card, common
from i18n import gettext_text as tr, pgettext_text as _p
from ui.channel_plan import SPEAKER_NAMES, SPEAKER_LAYOUTS, SpeakerRoom
from ui.text import treatment_summary
from ui.widgets import box, label

H = Gtk.Orientation.HORIZONTAL
V = Gtk.Orientation.VERTICAL


def output_profile_channels(snapshot):
    session = snapshot.session
    if not session:
        return None
    if snapshot.card.key == "ae9":
        return len(audio.ae9_channel_names(snapshot))
    route = session.playback_route
    if not route or not route.profile_confirmed:
        return None
    if snapshot.card.key == "ae7":
        return audio.ae7.speaker_channels(route) or session.channels
    if snapshot.card.key == "zxr" and route.profile_name:
        return (6 if "output:analog-surround-51" in route.profile_name else
                2 if "output:stereo-fallback" in route.profile_name else None)
    return session.channels


def playback_analog_layout(self, snapshot, normalized, *, selected_output):
    session = snapshot.session
    route = session.ae9_analog_route
    output = selected_output(snapshot)
    keys = ("headphone_profile", "speakers",
            "speaker_redirect", "speaker_crossover", "speaker_sub_boost",
            *(f"speaker_{kind}_{i}" for i in range(6) for kind in ("level", "distance")))
    return (output, bool(route), route.profile_name if route else None, output_profile_channels(snapshot),
            route.alternate_profile_name if route and route.alternate_profile is not None else None,
            bool(route and route.alternate_profile is not None),
            self.speaker_configuration(snapshot) if output == "Enceintes" else None,
            tuple((key, normalized.card.settings.get(key)) for key in keys),
            snapshot.playback_target() if output == "Enceintes" else None)


def playback_format_layout(self, snapshot, normalized):
    card, session = snapshot.card, snapshot.session
    return (audio.rate_card_key(card), audio.rate_choices(card, session.channels),
            normalized.session.graph_clock, self.rate_preference(snapshot), snapshot.rate_policy,
            session.default_output == "optique", session.optical_sink, card.optical_pcm is not None,
            tuple((key, normalized.card.settings.get(key)) for key in
                  ("playback_bits", "virtual", "filter", "optical", "mirror")))


def wide_speaker_plan(self):
    if not self.analog_parts or self.analog_parts[3].headphones:
        return False
    surface = self.get_surface()
    state = surface.get_state() if surface else Gdk.ToplevelState(0)
    return bool(state & Gdk.ToplevelState.FULLSCREEN or
                state & Gdk.ToplevelState.MAXIMIZED and self.get_width() >= 1600)


def place_analog_parts(self):
    if not self.analog_parts:
        return
    panel, grid, settings, plan, wide = self.analog_parts
    width = grid.get_width()
    if width <= 0:
        return
    stacked = settings.has_css_class("playback-calibration-columns") or wide_speaker_plan(self)
    next_wide = width >= 620 and not stacked
    if next_wide and plan.headphones:
        # The homogeneous grid gives settings just one of three columns.
        # Discount any overflow left by a previous, wider allocation.
        available = width - max(0, self.shell.get_width() - self.get_width())
        next_wide = available >= 3 * settings.measure(H, -1)[0] + 2 * grid.get_column_spacing()
    if not plan.headphones:
        plan_width = width * 2 / 3 if next_wide else width
        height = min(500 if stacked else 650, max(270, round(plan_width * (.60 if stacked else .83))))
        if plan.backdrop.get_size_request()[1] != height:
            plan.backdrop.set_size_request(-1, height)
    if wide == next_wide:
        return
    wide = next_wide
    self.analog_parts = panel, grid, settings, plan, wide
    manager = grid.get_layout_manager()
    manager.get_layout_child(settings).set_column_span(1 if wide else 3)
    plan_cell = manager.get_layout_child(plan)
    plan_cell.set_column(1 if wide else 0)
    plan_cell.set_column_span(2 if wide else 3)
    plan_cell.set_row(0 if wide else 1)


def render_analog(self, snapshot, *, panel, selected_output, stat, display_text, audio_configuration, playback_heading, Gtk, box, label):
    card, session = snapshot.card, snapshot.session
    output = selected_output(snapshot)
    analog = panel("Sortie analogique")
    header = analog.get_first_child()
    analog.remove(header)
    header.set_hexpand(True)
    heading = box(H, 8)
    heading.append(header)
    heading.append(Gtk.Image.new_from_icon_name("audio-volume-high-symbolic"))
    analog.append(heading)
    if card and card.key == "zxr":
        direct = audio.direct_pcm1(snapshot)
        processing = self.live_stat(tr("Processing"), treatment_summary)
        # Keep room for the wrapped idle reading when the PCM starts.
        value = processing.get_last_child()
        value.set_yalign(0)
        value.add_css_class("zxr-processing")
        analog.append(self.detail_grid((
            self.live_stat(tr("Output"), lambda snap: display_text(selected_output(snap))),
            processing,
        ), ((280, 2),)))
        if self.optical_default() and not audio.optical_return_ports(snapshot):
            analog.append(label(tr("Port selection unavailable · check the PCM 0 port and ALSA setting."), "ob-subtle"))
        settings = box(V, 10)
        settings.set_valign(Gtk.Align.START)
        if audio.uses_pcm1(snapshot) and not direct:
            analog.append(label(tr("PCM 1 route, profile or channels unconfirmed."), "ob-subtle"))
        elif direct or (card.requested_output == "Enceintes" and audio.requested_processing(card) == "Direct"):
            title = tr("Effective layout") if direct else tr("Requested layout")
            settings.append(stat(title, tr("Stereo 2.0 · FL / FR")))
            if direct:
                settings.append(label(tr("Software volume · DSP calibration suspended"), "ob-subtle"))
                settings.append(self.live_label(lambda snap:
                    tr("ALSA playback switch is off") if snap.card.master_enabled is False else
                    tr("ALSA playback switch unconfirmed") if snap.card.master_enabled is None else "", "ob-subtle"))
                settings.append(self.live_label(lambda snap: audio.processed_mode_block(snap) or "", "ob-subtle"))
            self.append_analog_plan(analog, settings, snapshot, audio.DIRECT_PORTS.get(output, output), "2.0",
                                    {code: SPEAKER_NAMES[code] for code in ("FL", "FR")})
        elif card.requested_output == "Enceintes":
            self.append_profile_choices(settings, snapshot)
            self.append_speaker_choices(settings, snapshot, tr("Speaker setup"))
            if session and session.channels == 6:
                settings.append(stat(tr("Negotiated channels"), audio_configuration(snapshot)))
            calibration = None
            if setting := card.settings.get("speakers"):
                self.append_speaker_layout_recovery(settings)
                if "5.1" in setting.choices and session and session.channels == 2:
                    settings.append(label(tr("5.1 requires a confirmed six-channel profile. "
                                             "The current profile is stereo."), "ob-subtle"))
                setup = Gtk.Expander(label=tr("Speaker calibration"))
                controls = box(V, 8)
                for key, title in (
                    ("speaker_redirect", tr("Bass redirection")), ("speaker_crossover", tr("Cutoff (Hz)")),
                    ("speaker_full_front", tr("Full-range fronts")), ("speaker_full_rear", tr("Full-range rears")),
                    ("speaker_eq", tr("Speaker equalization")), ("speaker_sub_boost", tr("Subwoofer gain")),
                ):
                    self.detail_control(controls, snapshot, key, title)
                channels = []
                for index in audio.zxr_speaker_indices(setting.value):
                    channel = (tr("Front left"), tr("Front right"), tr("Center speaker"), tr("Subwoofer"), tr("Rear left"), tr("Rear right"))[index]
                    field = box(V, 6, "capture-console")
                    field.append(label(channel, "ob-value"))
                    self.detail_control(field, snapshot, f"speaker_level_{index}", tr("Level (dB)"))
                    self.detail_control(field, snapshot, f"speaker_distance_{index}", tr("Distance (cm)"))
                    self.detail_control(field, snapshot, f"speaker_polarity_{index}", tr("Inverted polarity"))
                    field.set_valign(Gtk.Align.START)
                    channels.append(field)
                if channels:
                    controls.append(self.detail_grid(channels, ((520, 2),)))
                setup.set_child(controls)
                calibration = setup
            configuration = str(setting.value) if setting else "Non confirmée"
            names = {code: SPEAKER_NAMES[code] for code in SPEAKER_LAYOUTS.get(configuration, ("FL", "FR"))}
            self.append_analog_plan(analog, settings, snapshot, "Enceintes", configuration, names,
                                    calibration=calibration)
        elif card.requested_output == "Casque":
            settings.append(stat("Connectique", tr("ACM 6.35 mm jack")))
            self.append_analog_plan(analog, settings, snapshot, "Casque", "Stéréo",
                                    {"FL": tr("Left"), "FR": tr("Right")})
        return analog
    if card and card.key == "ae9":
        analog.append(self.detail_grid((
            self.live_stat(tr("Output"), lambda snap: display_text(selected_output(snap))),
            self.live_stat(tr("Processing"), treatment_summary),
        ), ((280, 2),)))
    if not card or output not in ("Casque", "Enceintes"):
        if card and card.key == "ae9" and session and session.ae9_analog_route:
            self.append_profile_choices(analog, snapshot)
        if not card or card.key != "ae9":
            analog.append(label(display_text(output), "ob-subtle"))
        return analog

    if card.key == "ae7":
        analog.append(self.detail_grid((
            self.live_stat(tr("Output"), lambda snap: display_text(selected_output(snap))),
            self.live_stat(tr("Processing"), treatment_summary),
        ), ((280, 2),)))
    headphones = output == "Casque"
    calibration = None
    settings = box(V, 10)
    settings.set_valign(Gtk.Align.START)
    settings.set_margin_top(4)
    if ((card.key == "ae9" and session and session.ae9_analog_route)
            or (card.key == "ae7" and not headphones and audio.choices_for(snapshot, "stream_layout"))):
        self.append_profile_choices(settings, snapshot)
    if headphones:
        settings.append(Gtk.Separator())
        connection = {"ae9": tr("ACM · 3.5 / 6.35 mm"), "ae7": tr("3.5 mm card jack · ACM possible"),
                      "zxr": tr("6.35 mm card jack · ACM possible")}.get(card.key, "Non confirmée")
        row = box(H, 10)
        title = label("Connectique", "ob-subtle")
        title.set_size_request(91, -1)
        row.append(title)
        connector = label(connection, "ob-value")
        connector.set_hexpand(True)
        connector.set_xalign(1)
        row.append(connector)
        settings.append(row)
        if card.key == "ae7":
            self.render_headphone_gain(settings, snapshot)
        elif card.key == "ae9":
            settings.append(playback_heading(tr("Hardware gain"), tr("Not reported"), "ob-subtle"))
            settings.append(label(tr("ACM selector positions"), "ob-value"))
            gains = Gtk.Grid(column_homogeneous=True, column_spacing=8)
            for index, (name, value) in enumerate(
                (("IEM", "16–31 Ω"), (tr("Normal"), "32–149 Ω"), (tr("High"), "150–600 Ω"))
            ):
                item = stat(name, value)
                item.add_css_class("playback-inspector")
                gains.attach(item, index, 0, 1, 1)
            settings.append(gains)
            settings.append(label(tr("Set the gain on the ACM. On the AE-9, the 3.5 mm jack takes priority."),
                                  "ob-subtle"))
        configuration = "Stéréo"
        names = {"FL": tr("Left"), "FR": tr("Right")}
        profile = card.settings.get("headphone_profile")
        if profile and (card.key == "ae9" or profile.value != "Off" or audio.choices_for(snapshot, "headphone_profile")):
            self.setting_control(settings, snapshot, "headphone_profile", tr("Headphone profile"),
                                 {"Off": _p("masculine state", "Disabled")}, analog=True)
        if card.key == "ae9":
            if profile and profile.value != "Off":
                settings.append(label(tr("FIR requested, DSP loading unconfirmed."), "ob-subtle"))
            self.local_peq(settings)
    else:
        self.append_speaker_choices(settings, snapshot, tr("Speaker setup"),
                                    tr("Configurations shown in simulation. ALSA capabilities still need verification.")
                                    if snapshot.simulated else None)
        configuration = self.speaker_configuration(snapshot)
        names = {code: SPEAKER_NAMES[code] for code in SPEAKER_LAYOUTS.get(configuration, ("FL", "FR"))}
        if card.key == "ae9":
            calibration = self.ae9_calibration(snapshot, settings, configuration)
    self.append_analog_plan(analog, settings, snapshot, output, configuration, names,
                            calibration=calibration)
    return analog


def layout_icons(kinds, columns, playback_icon):
    icons = Gtk.Grid(column_homogeneous=True, column_spacing=3, row_spacing=2,
                     halign=Gtk.Align.CENTER)
    for index, kind in enumerate(kinds):
        if kind is not None:
            icons.attach(playback_icon(kind, 19), index % columns, index // columns, 1, 1)
    return icons


def append_speaker_choices(self, parent, snapshot, title, note=None, *, playback_icon):
    parent.append(label(title, "ob-value"))
    setting = snapshot.card.settings.get("speakers")
    if setting is None:
        parent.append(label(tr("Unavailable in this configuration"), "ob-subtle"))
        return

    # Keep temporary write restrictions separate from the confirmed transport.
    compatible = common.SPEAKER_CONFIGURATIONS.get(output_profile_channels(snapshot), ())
    values = tuple(value for value in dict.fromkeys((*setting.choices, setting.value))
                   if value in compatible)
    group = Gtk.FlowBox(min_children_per_line=1, max_children_per_line=max(1, len(values)),
                        homogeneous=True, column_spacing=8, row_spacing=8,
                        selection_mode=Gtk.SelectionMode.NONE, halign=Gtk.Align.START)
    group.set_name("audio-control-speakers")
    help_text.attach_help(group, "speakers")
    buttons = {}
    selected = object()

    def pick(button, value):
        if not button.is_ancestor(self.grid) or not button.is_sensitive():
            return
        current = self.snapshot.card.settings.get("speakers") if self.snapshot.card else None
        if current and value != current.value and value in audio.choices_for(self.snapshot, "speakers"):
            self.request_setting("speakers", value)

    for value in values:
        channels = SPEAKER_LAYOUTS[value]
        face = box(V, 3)
        if value in ("2.0", "4.0"):
            kinds = ("speaker",) * len(channels)
            columns = 2
        else:
            positions = ("FL", "FC", "FR", "RL", "LFE", "RR")
            kinds = tuple(("sub" if channel == "LFE" else "speaker") if channel in channels else None
                          for channel in positions)
            columns = 3
        face.append(layout_icons(kinds, columns, playback_icon))
        caption = box(H, 4)
        caption.set_halign(Gtk.Align.CENTER)
        caption.append(label(value))
        check = Gtk.Image.new_from_icon_name("object-select-symbolic")
        caption.append(check)
        face.append(caption)
        button = Gtk.Button(child=face)
        button.add_css_class("playback-button")
        button.set_size_request(88, 88)
        button.set_name(f"audio-control-speakers-{value}")
        name = f'{title} · {tr("Stereo (2.0)") if value == "2.0" else value}'
        button.update_property([Gtk.AccessibleProperty.LABEL], [name])
        button.set_tooltip_text(name)
        self.ui_callbacks.connect(button, "clicked", pick, value)
        self.setting_widgets.append((button, ("speakers", value)))
        buttons[value] = button, check
        group.append(button)

    unavailable = label("", "ob-subtle")
    def update(snap):
        nonlocal selected
        current = snap.card.settings.get("speakers") if snap.card else None
        value = current.value if current else None
        if value == selected:
            return
        selected = value
        for config, (button, check) in buttons.items():
            active = config == value
            (button.add_css_class if active else button.remove_css_class)("capture-selected")
            button.update_state([Gtk.AccessibleState.PRESSED], [
                int(Gtk.AccessibleTristate.TRUE if active else Gtk.AccessibleTristate.FALSE)])
            check.set_visible(active)
        unavailable.set_label(tr("Value unavailable") if value is None else
                              tr("Reported configuration: {layout}").format(layout=value))
        unavailable.set_visible(value not in buttons)

    update(snapshot)
    self.live_updates.append(update)
    if values:
        parent.append(group)
        self.setting_widgets.append((group, "speakers"))
    parent.append(unavailable)
    if note:
        parent.append(label(note, "ob-subtle"))


def append_profile_choices(self, parent, snapshot, *, playback_icon):
    active = output_profile_channels(snapshot)
    parent.append(label(tr("Output profile"), "ob-value"))
    row = box(H, 8)
    row.set_halign(Gtk.Align.START)
    for count, title in ((2, tr("Stereo (2.0)")), (6, "5.1")):
        selected = count == active
        face = box(V, 3)
        face.append(layout_icons(tuple("sub" if count == 6 and index == 4 else "speaker"
                                       for index in range(count)),
                                 2 if count == 2 else 3, playback_icon))
        caption = box(H, 4)
        caption.set_halign(Gtk.Align.CENTER)
        caption.append(label("2.0" if count == 2 else "5.1"))
        if selected:
            caption.append(Gtk.Image.new_from_icon_name("object-select-symbolic"))
        face.append(caption)
        button = Gtk.Button(child=face)
        button.add_css_class("playback-button")
        if selected:
            button.add_css_class("capture-selected")
        button.set_size_request(88, 88)
        button.set_name(f"audio-control-stream-layout-{count}")
        button.update_property([Gtk.AccessibleProperty.LABEL], [title])
        button.update_state([Gtk.AccessibleState.PRESSED], [int(Gtk.AccessibleTristate.TRUE if selected
                                                               else Gtk.AccessibleTristate.FALSE)])
        button.set_tooltip_text(title)
        self.ui_callbacks.connect(button, "clicked", lambda *_args, count=count: self.request_setting("stream_layout", count))
        self.setting_widgets.append((button, ("stream_layout", count)))
        row.append(button)
    parent.append(row)
    if snapshot.card.key == "zxr":
        parent.append(label(tr("Change the profile in the system sound settings."), "ob-subtle"))


def speaker_configuration(snapshot):
    card, session = snapshot.card, snapshot.session
    if card.key == "ae9" and ae9_card.active_value(card.settings, "direct") is True and session:
        return "5.1" if session.channels == 6 else "2.0"
    speakers = card.settings.get("speakers")
    return str(speakers.value) if speakers else (
        "2.0" if session and session.channels == 2 else "Non confirmée")


def append_analog_plan(self, analog, settings, snapshot, output, configuration, names, *, display_text, ChannelPlan,
                       calibration=None, drawing=True):
    columns = Gtk.Grid(column_homogeneous=True, column_spacing=12, row_spacing=12)
    self.render_balance(settings, snapshot, output, compact=True)
    if calibration is not None:
        if calibration.get_parent() == settings:
            settings.remove(calibration)
        calibration.set_valign(Gtk.Align.START)
        calibration.set_margin_top(settings.get_margin_top())
        self.ui_callbacks.connect(calibration, "notify::expanded", lambda *_: self.request_layout_frame())
        settings = self.detail_grid((settings, calibration), ((620, 2),))
        settings.add_css_class("playback-calibration-columns")
        settings.set_valign(Gtk.Align.START)
    if self.channel_selection not in names:
        self.channel_selection = "FL"
    plan = self.channel_plan
    if (plan is not None and plan.configuration == configuration and plan.headphones == (output == "Casque")
            and plan.names == {channel: display_text(name) for channel, name in names.items()}):
        plan.get_parent().remove(plan)
    else:
        plan = ChannelPlan(names, configuration, output == "Casque",
                           self.choose_channel, self.start_channel_test, self.stop_channel_test,
                           self.ui_callbacks, drawing=drawing)
    self.channel_plan = plan
    columns.set_vexpand(True)
    columns.attach(settings, 0, 0, 3, 1)
    columns.attach(plan, 0, 1, 3, 1)
    analog.append(columns)
    self.analog_parts = analog, columns, settings, plan, False


def render_playback(self, snapshot):
    analog = self.bound_panel(self.render_analog, snapshot)
    formats = self.bound_panel(self.render_playback_formats, snapshot)
    if self.path_panel is None:
        self.path_panel = self.build_signal_path()
        self.identity.append(self.path_panel)
    self.live_updates.append(self.path_update)
    return analog, formats


def default_format(snap):
    if not snap.session:
        return None, None
    if snap.session.default_output == "optique" and snap.card and snap.card.key in ("zxr", "ae9", "ae7"):
        return snap.session.optical_rate, snap.session.optical_format
    return snap.session.node_rate, snap.session.node_format


def append_zxr_routing(self, parent, snapshot):
    title = tr("Avoid switching to another output")
    check = Gtk.CheckButton()
    check.set_child(label(title))
    check.update_property([Gtk.AccessibleProperty.LABEL], [title])
    check.set_name("audio-control-zxr-routing")
    hint = label("", "ob-subtle")
    parent.append(check)
    parent.append(hint)

    def available(snap):
        policy = snap.zxr_routing
        return bool(self.worker and not snap.simulated and policy and (policy.enabled or policy.available)
                    and self.ready_target == snap.playback_target() and (policy.enabled or self.ready_target))

    def update(snap):
        policy = snap.zxr_routing
        if policy and policy.conflict:
            text = tr("Check your WirePlumber files before changing this option.")
        elif policy and policy.outdated:
            text = tr("Previous rule found. Uncheck to remove it.")
        elif policy and policy.enabled and (
                not snap.session or not audio.zxr_routing.supports_wireplumber(snap.session.wireplumber_version)):
            text = tr("Compatibility unconfirmed. Uncheck to remove the rule.")
        elif not policy or not (policy.available or policy.enabled):
            text = tr("Requires a confirmed stereo ZxR and WirePlumber 0.5 (from 0.5.13) or 0.6.")
        else:
            text = tr("Applies at the next WirePlumber start.")
        if hint.get_label() != text:
            hint.set_label(text)
            check.update_property([Gtk.AccessibleProperty.DESCRIPTION], [text])
        check.handler_block(handler)
        try:
            check.set_active(bool(policy and policy.enabled))
        finally:
            check.handler_unblock(handler)

    def toggled(button):
        enabled = button.get_active()
        snap = self.deferred_snapshot or self.snapshot
        update(snap)
        if not available(snap) or self.command_busy() or self.dialogs or enabled == snap.zxr_routing.enabled:
            return
        policy, target, revision = snap.zxr_routing, self.ready_target, self.output_revision
        if enabled:
            message = tr("Protect ZxR playback during a switch?")
            detail = tr("WirePlumber can wait up to 600 ms for the ZxR instead of using another output. "
                        "This can lengthen the interruption. A saved or explicit destination can bypass "
                        "the wait. After the timeout, another output may still be used.")
            action = tr("Enable")
        else:
            message = tr("Remove the ZxR switching protection?")
            detail = tr("Open Blaster will remove its two WirePlumber files from your user account.")
            action = tr("Disable")
        detail += "\n\n" + tr("This affects applications in your session. WirePlumber will not be restarted.")

        def closed(dialog, result):
            try:
                if dialog.choose_finish(result) != 1:
                    return
            except GLib.Error:
                return
            current = self.deferred_snapshot or self.snapshot
            if (self.command_busy() or revision != self.output_revision or target != self.ready_target
                    or not available(current) or policy != current.zxr_routing):
                self.write_message = tr("Setting canceled: the audio target changed.")
                self.sync_controls()
                return
            self.queue_request(target, routing=policy, enabled=enabled)

        self.choose_dialog(Gtk.AlertDialog(message=message, detail=detail, buttons=[tr("Cancel"), action],
                                           cancel_button=0, default_button=0), closed)

    handler = self.ui_callbacks.connect(check, "toggled", toggled)
    self.live_updates.append(update)
    self.capture_widgets.append((check, available))
    update(snapshot)


def render_playback_formats(self, snapshot, *, panel, stat, pcm_text, drawing_available):
    card, session = snapshot.card, snapshot.session
    fmt = panel("Format audio", template=True)
    requested = box(V, 8)
    zxr = bool(card and card.key == "zxr")
    if audio.rate_card_key(card):
        self.render_rate_preferences(requested, snapshot)
        if card.key == "ae7":
            requested.append(stat(tr("Analog PCM bit depth"), tr("24 valid bits as set by the driver")))
    else:
        requested.append(stat(tr("Sample rate mode"), tr("Sample rate negotiated by the session")))
        if zxr and audio.uses_pcm1(snapshot):
            self.append_rate_readback(requested)
            requested.append(self.live_label(self.rate_summary, "ob-subtle"))
        if card and card.key == "ae7":
            requested.append(stat(tr("Analog PCM bit depth"), tr("24 valid bits as set by the driver")))
    fmt.append(requested)
    if card and card.key in ("ae9", "zxr"):
        self.append_playback_meter(fmt)
    if zxr:
        append_zxr_routing(self, fmt, snapshot)
    controls = card.settings if card else {}
    if card and card.key == "ae9":
        self.setting_control(requested, snapshot, "playback_bits", tr("Playback bit depth on next open"), analog=True)
    processing = []
    if "virtual" in controls:
        virtual = box(V, 8)
        self.setting_control(virtual, snapshot, "virtual", tr("Headphone virtualization"),
                             {False: _p("feminine state", "Disabled"), True: tr("Enabled by the driver")},
                             tr("Read-only on the AE-7") if card.key == "ae7" else None, analog=True)
        processing.append(virtual)
    if "filter" in controls:
        dac = box(V, 8)
        self.setting_control(dac, snapshot, "filter", tr("DAC digital filter"),
                             note=tr("Digital-to-analog converter filter."), analog=True)
        processing.append(dac)
    if processing:
        fmt.append(Gtk.Separator())
        fmt.append(label(tr("Audio processing"), "ob-heading"))
        fmt.append(self.detail_grid(processing, ((620, 2),)) if len(processing) > 1 else processing[0])

    optical = panel("Sortie numérique S/PDIF", template=True)
    optical.set_vexpand(False)
    optical_default = self.optical_default() or bool(card and card.key in ("ae7", "ae9") and session
                                                    and session.default_output == "optique")
    optical.append(stat(tr("Independent output · default") if optical_default else tr("Independent output"),
                        self.output_reading(snapshot, session.optical_sink if session else None)
                        or tr("No confirmed optical output")))
    if session and session.optical_sink:
        optical.get_last_child().set_tooltip_text(session.optical_sink)
    if card and card.key in ("ae7", "ae9") and card.optical_pcm is not None:
        def optical_pcm(snap):
            pcm, encoding = snap.card.optical_pcm or (None, None) if snap.card else (None, None)
            if snap.card and snap.session and snap.session.optical_path and snap.session.optical_path.native_model:
                reason = audio.native_optical_blocker(snap.card, snap.session)
                if reason or not pcm:
                    return reason or tr("PCM idle")
            return f"{pcm_text(pcm)} · {encoding}" if pcm and encoding else tr("PCM format not observed")

        optical.append(self.live_stat(tr("Optical output · PCM 4"), optical_pcm))
    if card and (card.key == "ae9" or zxr and session and session.optical_sink):
        self.append_playback_meter(optical, optical=True)
        if drawing_available:
            self.optical_plan = SpeakerRoom({"FL": tr("Left"), "FR": tr("Right")})
            self.optical_plan.set_visible(False)
            optical.append(self.optical_plan)
    optical_mode = box(V, 8)
    mirror = box(V, 8)
    if card and card.key == "zxr":
        if not audio.optical_destination(snapshot):
            reason = (tr("WirePlumber not detected") if session and not session.wireplumber_seen
                      else tr("PCM 0 analog port missing or ambiguous") if self.optical_default()
                      and session.optical_path and not session.optical_path.analog_route
                      else tr("ZxR combined profile, port or default output unconfirmed"))
            optical_mode.append(label(reason, "ob-subtle"))
        if "optical" in controls:
            optical_mode.append(self.live_stat(tr("Optical output"), lambda snap:
                tr("On") if snap.card.settings["optical"].value else _p("feminine state", "Disabled")))
        if "mirror" in controls:
            mirror.append(self.live_stat(tr("Analog mirroring"), lambda snap:
                tr("On") if snap.card.settings["mirror"].value else _p("feminine state", "Disabled")))
    else:
        self.setting_control(optical_mode, snapshot, "optical", tr("Optical output"),
                             {False: _p("feminine state", "Disabled"), True: tr("On")})
        self.setting_control(mirror, snapshot, "mirror", tr("Analog mirroring"),
                             {False: _p("feminine state", "Disabled"), True: tr("On")})
    optical.append(self.detail_grid((optical_mode, mirror), ((480, 2),))
                   if mirror.get_first_child() else optical_mode)
    formats = box(V, self.layout.gap if self.layout else 16)
    formats.set_valign(Gtk.Align.FILL)
    formats.append(fmt)
    formats.append(optical)
    if zxr:
        optical.set_valign(Gtk.Align.START)
    else:
        optical.set_vexpand(True)

    return formats
