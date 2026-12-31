# SPDX-License-Identifier: GPL-2.0-only
"""Compose the four recording panels and their signal path from a snapshot."""
import gi
gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

import audio
import help_text
from cards import ae9 as ae9_card
from i18n import gettext_text as tr, pgettext_text as _p, ngettext_text as _n
from recording_meter import dbfs
from ui.widgets import box, label

H = Gtk.Orientation.HORIZONTAL
V = Gtk.Orientation.VERTICAL


def ae7_input_mode(card):
    setting = card.capture_settings.get("input_mode")
    if setting and setting.value == "Line-In":
        return tr("Line input")
    if setting and setting.value == "Microphone":
        return "Microphone"
    return tr("Mode unconfirmed")


def build_capture_signal_path(self, *, display_text, capture_labels, rate_text, pcm_text):
    path = box(V, 8, "identity-signal-path")
    path.set_vexpand(True)
    diagram = self.add_signal_diagram(path, (
        (tr("Input"), "audio-input-microphone-symbolic"),
        ("ALSA", "alsa-symbolic"),
        ("PipeWire", "pipewire-symbolic"),
        ("Destination", "audio-x-generic-symbolic"),
    ))
    path.append(self.path_status)
    icons = {"mic": "audio-input-microphone-symbolic", "line": "audio-card-symbolic",
             "optical": "media-optical-symbolic", "what_u_hear": "audio-x-generic-symbolic"}
    origin_icon = diagram.stages[0].icon

    def update(snap):
        key = self.capture_key
        card = snap.card
        source, pcm, encoding, *_ = self.capture_display(snap, key)
        zxr = card and card.key == "zxr"
        title = display_text(capture_labels[key])
        origin = {"mic": tr("Microphone input"), "line": tr("Analog input"),
                  "optical": tr("Digital input"), "what_u_hear": tr("Internal mix")}[key]
        if zxr:
            origin = {"mic": tr("ACM microphone"), "line": "DBpro · RCA", "optical": "DBpro · TOSLINK"}.get(key, origin)
        elif card and card.key == "ae7" and key == "mic":
            title = tr("Mic / line")
            origin = ae7_input_mode(card)
        diagram.set_stage_title(0, title)
        if origin_icon.get_icon_name() != icons[key]:
            origin_icon.set_from_icon_name(icons[key])
        diagram.set_stage_reading(0, origin)
        pcm_text_value = tr("PCM unconfirmed")
        if card and key in card.capture_formats:
            channel = (audio.ZXR_CAPTURE_PCMS if zxr else ae9_card.CAPTURE_PCMS
                       if card.key == "ae9" else audio.CAPTURE_PCMS).get(key)
            name = f"PCM {channel}" if channel is not None else "PCM"
            if pcm:
                rate, channels = pcm
                layout = tr("Stereo") if channels == 2 else "Mono" if channels == 1 else _n("{count} channel", "{count} channels", channels).format(count=channels)
                pcm_text_value = f"{name} · {rate_text(rate)}\n{layout} · {encoding or tr("Unknown format")}"
            else:
                pcm_text_value = tr("{name}\nFormat not negotiated").format(name=name)
        diagram.stages[1].format_values(pcm[0] if pcm else None, rate_text, encoding if pcm else None)
        diagram.set_stage_reading(1, pcm_text_value)
        if source:
            rate, channels, encoding = source.node_format
            diagram.stages[2].format_values(rate, rate_text, encoding)
            fmt = pcm_text((rate, channels)) if rate and channels else tr("Format not negotiated")
            if encoding:
                fmt += f" · {encoding}"
            diagram.set_stage_reading(2, f"{source.title}\n{fmt}")
        else:
            diagram.stages[2].format_values(None, rate_text)
            diagram.set_stage_reading(2, tr("Source unconfirmed"))
        self.update_capture_signal_activity(snap)

    self.path_update = update
    return path


def render_sources(self, snapshot, source, zxr, ae9, *, panel, stat, display_text, capture_labels):
    sources = panel("Source d’enregistrement", template=True)
    for key, title, icon_name in (
        ("mic", "Microphone", "audio-input-microphone-symbolic"),
        ("line", tr("Line input"), "audio-card-symbolic"),
        ("optical", tr("Optical input"), "media-optical-symbolic"),
        ("what_u_hear", "What U Hear", "audio-x-generic-symbolic"),
    ):
        if not self.capture_available(snapshot, key):
            continue
        if ae9:
            note = {"mic": tr("ACM microphone · PCM 0"), "line": tr("ACM RCA input · PCM 3"),
                    "optical": tr("S/PDIF input · PCM 1"), "what_u_hear": tr("Internal mix · capture PCM 2")}[key]
        elif zxr and key in ("line", "optical"):
            note = "DBpro · RCA · PCM 6" if key == "line" else "DBpro · TOSLINK · PCM 3"
        elif key == "mic":
            if zxr:
                note = tr("ACM microphone")
            else:
                title = tr("Mic / line")
                note = "PCM 0 · " + ae7_input_mode(snapshot.card)
        else:
            note = tr("Internal card mix")
        face = box(H, 10)
        icon = Gtk.Image.new_from_icon_name(icon_name)
        icon.set_pixel_size(18)
        icon.set_valign(Gtk.Align.CENTER)
        icon.add_css_class("capture-source-icon")
        face.append(icon)
        info = box(V, 3)
        info.set_hexpand(True)
        info.append(label(title, "ob-value"))
        info.append(label(note, "ob-subtle"))
        face.append(info)
        indicator = box(H, 0, "capture-source-indicator")
        indicator.set_valign(Gtk.Align.CENTER)
        face.append(indicator)
        button = Gtk.Button(child=face)
        button.add_css_class("capture-source")
        if key == self.capture_key:
            button.add_css_class("capture-selected")
        button.update_property([Gtk.AccessibleProperty.LABEL], [title])
        button.update_state([Gtk.AccessibleState.PRESSED], [
            int(Gtk.AccessibleTristate.TRUE if key == self.capture_key else Gtk.AccessibleTristate.FALSE),
        ])
        help_text.attach_help(button, "inputs", note)
        self.ui_callbacks.connect(button, "clicked", self.select_capture, key)
        self.capture_source_buttons[key] = button
    if not self.capture_source_buttons:
        sources.append(label(tr("Input unavailable"), "ob-subtle"))
        return sources
    source_grid = self.detail_grid(tuple(self.capture_source_buttons.values()), ((600, 2),))
    source_grid.set_row_homogeneous(True)
    sources.append(source_grid)
    if source:
        reading = stat(tr("PipeWire source"), display_text(capture_labels[self.capture_key]))
        reading.set_tooltip_text(source.title)
        sources.append(reading)

    return sources


def render_format(self, snapshot, pcm, fmt, zxr, ae9, *, panel, stat, pcm_text, rate_text):
    format_panel = panel("Format de capture", template=True)
    resolution = box(V, 8, "capture-console")
    if zxr:
        resolution.append(label(tr("PCM bit depth"), "ob-value"))
        resolution.append(self.live_label(lambda snap:
            self.capture_display(snap)[2] or tr("Rate not negotiated"), "capture-read-only"))
    elif self.capture_key == "mic" and not ae9:
        self.capture_control(resolution, snapshot, "capture_bits", tr("PCM bit depth"),
                             {"24-bit": "24 bits", "32-bit": "32 bits"})
    elif ae9:
        if self.capture_key == "mic":
            self.capture_control(resolution, snapshot, "capture_bits", tr("Capture bit depth on next open"))
        resolution.append(self.live_stat(tr("PCM bit depth"), lambda snap:
            self.capture_display(snap)[2] or tr("Rate not negotiated")))
    else:
        resolution.append(stat(tr("PCM bit depth"), fmt or tr("Rate not negotiated")))
    format_panel.append(resolution)
    frequency = box(V, 8, "capture-console")
    frequency.append(label(tr("Sample rate"), "ob-value"))
    if ae9:
        reading = self.live_label(lambda snap: pcm_text(self.capture_display(snap)[1]), "capture-read-only")
        def update_rates(snap):
            available = ae9_card.capture_rates(self.capture_key, snap.card.capture_settings)
            reading.set_tooltip_text(" · ".join(rate_text(rate) for rate in available))
        self.live_updates.append(update_rates)
        update_rates(snapshot)
        frequency.append(reading)
    elif zxr:
        frequency.append(self.live_label(lambda snap: pcm_text(self.capture_display(snap)[1]), "capture-read-only"))
    else:
        frequency.append(self.capture_read_only(pcm_text(pcm)))
    format_panel.append(frequency)
    if not zxr:
        format_panel.append(self.live_label(lambda snap:
            tr("Effective format: {format}. The session negotiates the stream sample rate.").format(
                format=self.capture_display(snap)[2] or tr("not negotiated")), "ob-subtle"))
    reference = Gtk.Expander(label=tr("Creative reference"), valign=Gtk.Align.END)
    reference.set_vexpand(False)
    reference.set_child(label(
        tr("Capture capabilities depend on the source. Values shown are read from the open PCM.")
        if zxr or ae9 else tr("The selected bit depth applies the next time the PCM opens. The active stream’s sample rate and format are read separately."), "ob-subtle"))
    format_panel.append(reference)

    return format_panel


def render_meter(self, snapshot, ae9, *, drawing_available, meter_display):
    levels = box(V, 10, "ob-card", "overview-panel")
    heading = box(H, 8)
    title = label(tr("Input level"), "ob-heading")
    title.set_hexpand(True)
    heading.append(title)
    signal_state = self.treatment_status("", False)
    signal_state.set_valign(Gtk.Align.CENTER)
    heading.append(signal_state)
    levels.append(heading)
    console = box(V, 12, "capture-console", "capture-instrument")
    console.set_vexpand(True)
    head = box(H, 8)
    instant = box(V, 2)
    instant.append(label(tr("Current level"), "ob-subtle"))
    readout = label("— dBFS", "capture-db")
    # Let GTK reserve a signed three-digit reading in the current font,
    # including when the live value is absent or rounded to a single digit.
    readings = Gtk.Stack()
    readings.add_child(readout)
    readings.add_child(label(dbfs(-100), "capture-db"))
    instant.append(readings)
    head.append(instant)
    chart = Gtk.DrawingArea(content_height=52, hexpand=True)
    history = box(V, 4)
    history.set_hexpand(True)
    if drawing_available:
        self.ui_callbacks.draw(chart, self.draw_history)
        history.append(chart)
    history.append(label(tr("History · 12 s") if drawing_available else tr("Plot unavailable"),
                         "ob-subtle"))
    head.append(history)
    console.append(head)
    names = ("M",) if self.capture_key == "mic" and not ae9 else self.capture_names(snapshot, self.capture_key)
    meter = meter_display(names, drawing_available)
    console.append(meter)
    actions = box(H, 6)
    peak = label(tr("Peak"), "ob-subtle")
    peak.set_hexpand(True)
    clear = Gtk.Button(child=label(tr("Clear peak")), sensitive=False)
    self.ui_callbacks.connect(clear, "clicked", lambda *_: self.meter.clear_peak())
    help_text.attach_help(clear, "capture", tr("Reset the measured peak level marker."))
    actions.append(peak)
    actions.append(clear)
    console.append(Gtk.Separator())
    console.append(actions)
    meter_status = label("", "ob-subtle")
    meter_status.set_vexpand(False)
    levels.append(console)
    levels.append(meter_status)
    self.meter_widgets = readout, peak, meter_status, clear, meter, chart, signal_state

    return levels


def render_details(self, snapshot, level, microphone, shared_volume, mic_volume_in_details, zxr, ae9, *, panel, stat, capture_labels, column_flow):
    card = snapshot.card
    dbpro_key = self.capture_key if zxr and self.capture_key in ("line", "optical") else None
    details = panel(capture_labels[dbpro_key or self.capture_key] if dbpro_key or ae9
                    else "Microphone" if microphone else tr("Internal mix"), template=True)
    if mic_volume_in_details:
        self.capture_slider(details, tr("Input volume"), "volume", 0, level[0] if level else None)
    if dbpro_key:
        details.append(stat(tr("Origin"), "DBpro · RCA · PCM 6" if dbpro_key == "line" else "DBpro · TOSLINK · PCM 3"))
        details.append(self.live_stat(tr("State"), lambda snap: self.capture_display(snap)[4]))
        if dbpro_key == "line":
            details.append(self.live_stat(tr("RCA hardware mute"), lambda snap:
                (tr("On") if setting.value else _p("feminine state", "Off"))
                if (setting := snap.card.capture_settings.get("line_mute")) else tr("Control not observed")))
        else:
            details.append(label(tr("S/PDIF carrier not measured."), "ob-subtle"))
    elif ae9 and not microphone:
        details.append(stat(tr("Origin"), {
            "line": tr("ACM RCA input · PCM 3"), "optical": tr("S/PDIF input · PCM 1"),
            "what_u_hear": tr("Internal mix · capture PCM 2"),
        }[self.capture_key]))
        details.append(self.live_stat(tr("State"), lambda snap: self.capture_display(snap)[4]))
    elif not microphone:
        details.append(stat(tr("Origin"), tr("Internal mix · capture PCM 2")))
        details.append(self.live_stat(tr("State"), lambda snap: self.capture_display(snap)[4]))
        details.append(label(tr("Monitoring is unavailable for this mix."), "ob-subtle"))
    elif zxr:
        self.render_zxr_microphone(details, snapshot)
    elif ae9:
        microphone_settings = box(V, 8)
        microphone_settings.append(stat(tr("Jack"), tr("ACM microphone")))
        self.capture_control(microphone_settings, snapshot, "mic_gain", tr("Microphone gain"),
                             {i: f"+{10*i} dB" for i in range(3)})
        volume = card.capture_settings.get("mic_volume")
        if volume and not shared_volume:
            def hardware_percent(snap):
                setting = snap.card.capture_settings.get("mic_volume")
                return round(setting.value * 100 / 99) if setting and setting.value is not None else None
            self.level_slider(microphone_settings, tr("Input volume") + " · ALSA", 0,
                              hardware_percent(snapshot),
                              lambda snap: bool(audio.capture_choices(snap, "mic_volume")),
                              lambda percent: self.capture_request("mic_volume", round(percent * 99 / 100)),
                              focus_id="ae9-capture-alsa", read_disabled=True, read=hardware_percent)
        self.ae9_readbacks(microphone_settings, (
            ("mic_jack", tr("ACM 3.5 mm microphone jack")),
            ("phantom", tr("48 V phantom power · ALSA readback")),
        ), capture=True)
        crystal = box(V, 8, "capture-console")
        crystal.append(label("CrystalVoice", "ob-heading"))
        crystal.append(self.live_label(self.ae9_voice_status, "ob-subtle"))
        crystal.append(self.capture_effect_switch(snapshot, "voice", "CrystalVoice",
                                                   tr("Enables hardware voice processing.")))
        crystal.append(self.detail_grid([
            self.capture_effect_switch(snapshot, key, title, title)
            for key, title in (("echo", tr("Echo cancellation")),
                               ("noise", tr("Noise reduction")), ("smart", tr("Smart Volume")))
        ], ((530, 3),)))
        for key, title in (("mic_eq", tr("Microphone equalization")), ("morph", tr("Voice morph"))):
            self.capture_control(crystal, snapshot, key, title)
        self.render_ae9_listen(microphone_settings, snapshot)
        details.append(self.detail_grid((microphone_settings, crystal), ((730, 2),)))
    else:
        settings = card.capture_settings if card else {}
        jack = settings.get("mic_jack")
        fields = column_flow(2)
        port = box(V, 6, "capture-console")
        port.append(label(tr("Jack"), "ob-value"))
        port.append(self.capture_read_only(ae7_input_mode(card) if card else tr("Mode unconfirmed")))
        port.append(label((tr("Jack plugged in") if jack.value else tr("Jack unplugged"))
                          if jack else tr("Jack connection not observed"), "ob-subtle"))
        fields.append(port)
        gain = box(V, 6, "capture-console")
        self.capture_control(gain, snapshot, "mic_gain", tr("Microphone gain"), {
            0: "0 dB", 1: "+10 dB", 2: "+20 dB", 3: "+30 dB",
        })
        fields.append(gain)
        details.append(fields)
        detail = box(V, 8, "capture-console")
        voice_header = box(H, 8)
        voice_icon = Gtk.Image.new_from_icon_name("audio-x-generic-symbolic")
        voice_icon.set_pixel_size(18)
        voice_icon.add_css_class("sbx-icon")
        voice_icon.set_valign(Gtk.Align.CENTER)
        voice_header.append(voice_icon)
        brand = box(V, 2)
        brand.set_hexpand(True)
        brand.append(label("CrystalVoice", "ob-heading"))
        voice_header.append(brand)
        detail.append(voice_header)
        def voice_status(snap):
            controls = snap.card.capture_settings if snap.card else {}
            master = controls.get("voice")
            if master is None:
                return tr("State not observed")
            if not master.value:
                return _p("masculine state", "Disabled")
            engaged = any(controls[key].value not in (False, "Off", "Neutral")
                          for key in ("echo", "noise", "smart", "mic_eq", "morph") if key in controls)
            if not engaged:
                return tr("Master enabled · no effects requested")
            _, acquired, _, _, _ = self.capture_display(snap, "mic")
            if acquired and acquired[0] != 48000:
                return tr("Reopening at 48 kHz is required")
            return tr("Setting active · 48 kHz")

        voice_header.append(self.live_label(voice_status, "ob-value", "ob-subtle"))
        detail.append(Gtk.Separator())
        effects = []
        for key, title, hint in (
            ("voice", "Voice Clarity", tr("Enables hardware voice processing.")),
            ("noise", tr("Noise reduction"), tr("Reduces ambient noise picked up by the microphone.")),
            ("echo", tr("Echo cancellation"), tr("Reduces echoes picked up by the microphone.")),
            ("smart", "Smart Volume", tr("Smooths out changes in microphone level.")),
        ):
            effects.append(self.capture_effect_switch(snapshot, key, title, hint))
        switches = self.detail_grid(effects[1:], ((530, 3),))
        detail.append(self.detail_grid((effects[0], switches), ((950, 2),), (1, 3)))
        presets = []
        for key, title, hint in (
            ("mic_eq", tr("Microphone equalization"), tr("Applies an equalizer preset to the microphone.")),
            ("morph", tr("Voice morph"), tr("Applies a voice morph preset.")),
        ):
            group = box(V, 6, "capture-choice")
            self.capture_control(group, snapshot, key, title, hint=hint)
            presets.append(group)
        detail.append(self.detail_grid(presets, ((420, 2),)))
        reminder = label(tr("Effects are remembered while Voice Clarity is off."), "ob-subtle")

        def update_reminder(snap):
            control = snap.card.capture_settings.get("voice") if snap.card else None
            reminder.set_visible(bool(control and not control.value))

        update_reminder(snapshot)
        self.live_updates.append(update_reminder)
        detail.append(reminder)
        details.append(detail)
        details.append(label(tr("Hardware mic monitoring and 48 V are unavailable on the AE-7."), "ob-subtle"))
    return details


def render_capture(self, snapshot, *, panel, stat, display_text, capture_labels, pcm_text, rate_text, column_flow, drawing_available, meter_display):
    card = snapshot.card
    source, pcm, fmt, level, _state = self.capture_display(snapshot)
    zxr = card and card.key == "zxr"
    ae9 = card and card.key == "ae9"
    sources = render_sources(self, snapshot, source, zxr, ae9, panel=panel, stat=stat,
                             display_text=display_text, capture_labels=capture_labels)
    format_panel = render_format(self, snapshot, pcm, fmt, zxr, ae9, panel=panel, stat=stat,
                                 pcm_text=pcm_text, rate_text=rate_text)
    levels = render_meter(self, snapshot, ae9, drawing_available=drawing_available, meter_display=meter_display)

    microphone = self.capture_key == "mic"
    session_control = audio.capture_session_controls(snapshot, self.capture_key)
    shared_volume = microphone and self.microphone_session_is_hardware(snapshot)
    raw_mic = bool(ae9 and "mic_volume" in card.capture_settings)
    mic_volume_in_details = microphone and (shared_volume or not raw_mic)
    if not mic_volume_in_details and (not microphone or source):
        self.capture_slider(levels, tr("Input volume"), "volume", 0, level[0] if level else None)
    levels.append(self.live_label(self.capture_source_note, "ob-subtle"))
    if ae9:
        selected = snapshot.capture_target(self.capture_key)
        button = Gtk.Button(label=tr("Cinnamon default input") + " → " + display_text(capture_labels[self.capture_key]))
        button.add_css_class("playback-button")
        button.set_name("audio-control-default-input")
        self.ui_callbacks.connect(button, "clicked", lambda *_: self.capture_request("default", self.snapshot.session.ae9_defaults, selected))
        self.capture_widgets.append((button, lambda snap: bool(selected and snap.session and
            audio.ae9_capture_allowed(snap, selected, "default", snap.session.ae9_defaults))))
        levels.append(button)
    if source and not session_control and not mic_volume_in_details:
        levels.append(label(tr("Read-only session volume"), "ob-subtle"))
    if not microphone and not (zxr and self.capture_key in ("what_u_hear", "optical") and session_control):
        balance = audio.capture_balance(snapshot, self.capture_key)
        self.capture_slider(levels, tr("Left / right balance"), "balance", -100, balance)

    details = render_details(self, snapshot, level, microphone, shared_volume, mic_volume_in_details,
                             zxr, ae9, panel=panel, stat=stat, capture_labels=capture_labels, column_flow=column_flow)
    if self.path_panel is None:
        self.path_panel = self.build_capture_signal_path()
        self.identity.append(self.path_panel)
    self.live_updates.append(self.path_update)
    self.meter_changed(initial=True)
    return sources, format_panel, levels, details
