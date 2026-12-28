# SPDX-License-Identifier: GPL-2.0-only
"""Capture widget factories and readbacks shared by the existing pages.

The window owns the current observation, bindings, commands and reader lifetime.
"""
import gi
gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

import audio
import help_text
from cards import ae9 as ae9_card
from i18n import gettext_text as tr, pgettext_text as _p
from ui.widgets import box, label

H = Gtk.Orientation.HORIZONTAL
V = Gtk.Orientation.VERTICAL



def capture_source_note(self, snapshot, *, display_text, capture_labels):
    default = snapshot.session.default_capture if snapshot.session else None
    if default == self.capture_key:
        return tr("Cinnamon default input")
    if default:
        return tr("Cinnamon default input · {source}").format(source=display_text(capture_labels[default]))
    return tr("Cinnamon input differs or is unconfirmed")


def capture_display(self, snapshot, key=None):
    key = key or self.capture_key
    source = snapshot.capture_source(key)
    pcm, fmt = snapshot.card.capture_formats.get(key, (None, None)) if snapshot.card else (None, None)
    level = audio.capture_level(snapshot, key)
    exposed = snapshot.card and key in snapshot.card.capture_formats
    line_mute = snapshot.card.capture_settings.get("line_mute") if snapshot.card and key == "line" else None
    state = ((tr("PCM exposed · PipeWire source unconfirmed") if exposed else tr("Input unavailable"))
             if not source else tr("Error reported by PipeWire") if source.state == "error"
             else tr("Muted") if (level and level[1]) or (line_mute and line_mute.value is True)
             else tr("Session muted") if source.muted else
             tr("Capturing") if pcm and source.state == "running" else
             tr("Idle") if source.state in ("idle", "suspended") else tr("Signal unconfirmed"))
    return source, pcm, fmt, level, state


def capture_control(self, parent, snapshot, key, title, labels=None, hint=None):
    setting = snapshot.card.capture_settings.get(key) if snapshot.card else None
    parent.append(label(title, "ob-value"))
    zxr_preset = bool(snapshot.card and snapshot.card.key == "zxr" and key == "morph")
    if zxr_preset and (not setting or not setting.choices):
        parent.append(label(tr("No presets provided by the driver"), "ob-subtle"))
        return
    if setting is None:
        parent.append(label(tr("Unavailable on this card"), "ob-subtle"))
        return
    names = labels or {}
    def read(snap):
        settings = snap.card.capture_settings
        voice = settings.get("voice")
        paused = key in ("mic_eq", "morph") and voice is not None and voice.value is False
        return settings[key].value, audio.capture_choices(snap, key), paused

    button = self.audio_select(title, setting.value, setting.choices, audio.capture_choices(snapshot, key),
                               lambda value: ((tr("Preset not observed") if zxr_preset else tr("Value unavailable"))
                                              if value is None else names.get(value, tr(str(value)))),
                               lambda value: self.capture_request(key, value), read)
    help_text.attach_help(button, "crystalvoice" if hint else "mic" if key == "mic_gain" else "capture", hint)
    if hint:
        help_text.attach_help(parent, "crystalvoice", hint)
    button.set_name(f"audio-control-capture-{key}")
    parent.append(button)
    self.capture_widgets.append((button, lambda snap: audio.capture_choices(snap, key)))


def render_zxr_mic_equalizer(self, snapshot):
    panel = box(V, 8, "capture-choice")
    panel.set_name("recording-zxr-mic-equalizer")
    panel.append(self.capture_effect_switch(snapshot, "mic_eq_switch", tr("Microphone equalization"),
                                            tr("Enables the microphone equalizer.")))
    chart = Gtk.Grid(column_spacing=4, row_spacing=4)
    chart.attach(Gtk.Label(label="dB", xalign=0, css_classes=["ob-subtle"]), 0, 0, 1, 1)
    chart.attach(Gtk.Label(label="0 dB", xalign=0, css_classes=["ob-subtle"]), 0, 1, 1, 1)
    values, faders, captions = (Gtk.Box(orientation=H, spacing=2, homogeneous=True, hexpand=True)
                                for _ in range(3))
    faders.add_css_class("mic-eq-zero-line")
    for row, widgets in enumerate((values, faders, captions)):
        chart.attach(widgets, 1, row, 1, 1)

    target = snapshot.capture_target("mic")
    for index, key in enumerate(audio.ZXR_MIC_BANDS, 1):
        title = tr("Band {band}").format(band=index)
        minimum, maximum = audio.ZXR_INTEGER_RANGES[key]
        scale = Gtk.Scale.new_with_range(V, minimum, maximum, 1)
        scale.set_name(f"audio-control-capture-{key}")
        scale.set_draw_value(False)
        scale.set_inverted(True)
        scale.set_halign(Gtk.Align.CENTER)
        scale.set_size_request(26, 95)
        scale.add_css_class("ob-volume-fader")
        scale.add_css_class("eq-band-fader")
        scale.add_css_class("mic-eq-fader")
        scale.update_property([Gtk.AccessibleProperty.LABEL], [tr("{band} · gain in dB").format(band=title)])
        value = Gtk.Label(css_classes=["eq-band-value", "mic-eq-value"])
        caption = label(title, "eq-band-label")
        caption.set_xalign(.5)
        caption.set_justify(Gtk.Justification.CENTER)
        values.append(value)
        faders.append(scale)
        captions.append(caption)

        def read(snap, band=key):
            reading = snap.card.capture_settings.get(band)
            return reading.value if reading else None

        def show(gain, field=value, slider_ref=scale.weak_ref()):
            text = "—" if gain is None else f"{gain / 10:g}".replace(".", ",").replace("-", "−")
            field.set_label(text)
            if (slider := slider_ref()) is not None:
                slider.update_property([Gtk.AccessibleProperty.VALUE_TEXT],
                                       [tr("Gain not observed") if gain is None else f"{text} dB"])

        def submit(gain, band=key):
            if target and gain in audio.capture_choices(self.snapshot, band):
                self.capture_request(band, gain, target)

        gain = read(snapshot)
        scale.set_value(gain if gain is not None else 0)
        show(gain)
        self.capture_widgets.append((scale, lambda snap, band=key: audio.capture_choices(snap, band)))
        self.bind_level_slider(scale, submit, show, read=read)

        def update(snap, slider=scale, read_band=read, display=show):
            gain = read_band(snap)
            unknown = gain is None
            if unknown != slider.has_css_class("mic-eq-unread"):
                display(gain)
                (slider.add_css_class if unknown else slider.remove_css_class)("mic-eq-unread")

        self.live_updates.append(update)

    scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
                                 vscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True)
    scroller.set_child(chart)
    panel.append(scroller)
    return panel


def capture_slider(self, parent, title, key, minimum, value, source=None, vertical=False, *, mute_context=None):
    capture_key = source or self.capture_key
    snapshot = self.snapshot
    # Keep the strip bound to this node while its external client comes and goes.
    # Sensitivity and every submission still require a fresh writable target.
    if vertical and capture_key == "optical" and snapshot and snapshot.card and snapshot.card.key == "zxr":
        target = snapshot.identified_capture(capture_key)
    else:
        target = snapshot.capture_target(capture_key) if snapshot else None

    def submit(current):
        latest = self.snapshot
        if target and latest and latest.capture_target(capture_key) == target:
            self.capture_request(key, current, target)

    def read(snapshot):
        if key == "balance":
            return audio.capture_balance(snapshot, capture_key)
        level = audio.capture_level(snapshot, capture_key)
        return level[0] if level else None

    def available(snap):
        return (target is not None and snap.capture_target(capture_key) == target
                and audio.capture_session_controls(snap, capture_key, key)
                and (key != "balance" or audio.capture_balance(snap, capture_key) is not None))

    mute = None
    if key == "volume":
        mute = self.mute_button(lambda _button: self.capture_mute(target), "entrée", context=mute_context)
        mute.set_name(f"audio-control-capture-{capture_key}-mute")
        self.capture_widgets.append((mute, lambda snap: bool(
            target and snap.capture_target(capture_key) == target
            and audio.capture_session_controls(snap, capture_key, "mute"))))

        def update(snapshot):
            level = audio.capture_level(snapshot, capture_key)
            muted = level[1] if level else None
            self.set_mute_icon(mute, muted, "entrée")

        self.live_updates.append(update)
    scale = self.level_slider(parent, title, minimum, value, available, submit, vertical=vertical,
                              focus_id=f"capture-{capture_key}-{key}", read=read,
                              mute=mute, read_disabled=True)
    return scale


def capture_read_only(value):
    field = label(value, "capture-read-only")
    field.set_tooltip_text(tr("Observed value"))
    return field


def capture_effect_switch(self, snapshot, key, title, hint):
    face = box(H, 8)
    text = label(title)
    text.set_hexpand(True)
    face.append(text)
    button = Gtk.Button(child=face)
    button.add_css_class("capture-effect")
    if key == "voice":
        button.add_css_class("capture-master")
    help_text.attach_help(button, "crystalvoice", hint)
    button.set_name(f"audio-control-capture-{key}")
    button.update_property([Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.DESCRIPTION], [title, hint])
    if snapshot.card and key in snapshot.card.capture_settings:
        master_name = tr("voice processing") if snapshot.card.key == "zxr" else "Voice Clarity"
        mark = box(H, 0, "capture-switch")
        mark.set_valign(Gtk.Align.CENTER)
        mark.set_hexpand(False)
        thumb = box(H, 0, "capture-switch-thumb")
        thumb.set_valign(Gtk.Align.CENTER)
        thumb.set_hexpand(True)
        mark.append(thumb)
        face.append(mark)

        def update(snap):
            controls = snap.card.capture_settings
            stored = bool(controls[key].value)
            master = controls.get("voice")
            engaged = stored and (key in ("voice", "monitor") or bool(master and master.value))
            if mark.has_css_class("on") != engaged:
                (mark.add_css_class if engaged else mark.remove_css_class)("on")
            thumb.set_halign(Gtk.Align.END if engaged else Gtk.Align.START)
            button.set_tooltip_text(tr("Setting saved. Enable {processing} to apply it.").format(processing=master_name)
                                    if stored and not engaged else hint)
            button.update_state([Gtk.AccessibleState.PRESSED], [
                int(Gtk.AccessibleTristate.TRUE if engaged else Gtk.AccessibleTristate.FALSE),
            ])

        def toggle(_button):
            setting = self.snapshot.card.capture_settings.get(key) if self.snapshot.card else None
            if setting is not None:
                self.capture_request(key, not bool(setting.value),
                                     self.snapshot.capture_target("mic") if key == "monitor" and self.snapshot.card.key == "ae9" else None)

        self.live_updates.append(update)
        self.ui_callbacks.connect(button, "clicked", toggle)
    else:
        face.append(label(tr("Unavailable"), "ob-subtle"))
    self.capture_widgets.append((button, lambda snap: audio.capture_choices(snap, key)))
    return button


def render_zxr_microphone(self, details, snapshot, *, capped_width):
    settings = snapshot.card.capture_settings
    port = box(V, 6, "recording-mic-field")
    port.append(label(tr("Jack"), "ob-value"))
    port.append(self.capture_read_only(tr("ACM microphone")))
    gain = box(V, 6, "recording-mic-field")
    self.capture_control(gain, snapshot, "mic_gain", tr("Microphone gain"), {
        0: "0 dB", 1: "+10 dB", 2: "+20 dB", 3: "+30 dB",
    })
    fields = self.detail_grid((port, gain), ((440, 2),))
    fields.add_css_class("recording-mic-options")
    details.append(capped_width(fields, 1088))  # V19.5 microphone fields, 68 rem
    has_effects = bool(settings.keys() - {"mic_gain", "line_mute"})
    if not has_effects:
        return

    expander = Gtk.Expander(label=tr("Voice processing and advanced settings"),
                            expanded=self.zxr_capture_expanded)
    expander.set_name("recording-zxr-advanced")
    self.ui_callbacks.connect(expander, "notify::expanded", lambda widget, _:
                     setattr(self, "zxr_capture_expanded", widget.get_expanded()))
    details.append(expander)
    controls = box(V, 8, "capture-console", "recording-zxr-controls")
    expander.set_child(controls)
    header = box(H, 8)
    title = label("CrystalVoice", "ob-heading")
    title.set_hexpand(True)
    header.append(title)
    header.append(self.live_label(lambda snap:
        (_p("singular state", "Enabled in ALSA") if master.value else _p("effect state", "Off"))
        if (master := snap.card.capture_settings.get("voice")) else tr("State not observed"), "ob-subtle"))
    controls.append(header)
    controls.append(Gtk.Separator())
    master = self.capture_effect_switch(snapshot, "voice", tr("Voice processing"),
                                        tr("Enables voice processing for the microphone input."))
    controls.append(master)
    if "mic_eq_switch" in settings or any(band in settings for band in audio.ZXR_MIC_BANDS):
        controls.append(self.render_zxr_mic_equalizer(snapshot))
    groups = []
    for key, title, hint, fields in (
        ("noise", tr("Noise reduction"), tr("Reduces ambient noise picked up by the microphone."),
         (("noise_level", tr("Intensity (%)")),)),
        ("echo", tr("Echo cancellation"), tr("Reduces echoes picked up by the microphone."), ()),
        ("smart", "Smart Volume", tr("Smooths out changes in microphone level."),
         (("smart_level", tr("Intensity (%)")),)),
        ("morph_enabled", tr("Voice morph"), tr("Enables voice morphing."), ()),
        ("focus", "Voice Focus", tr("Narrows the pickup area around the voice."),
         (("focus_angle", tr("Voice Focus angle (°)")),)),
        ("monitor", tr("Hardware mic monitoring"), tr("State read from ALSA. Control unverified in Open Blaster."),
         (("monitor_level", tr("Mic monitoring level (%)")),)),
    ):
        if key != "morph_enabled" and key not in settings and not any(field in settings for field, _ in fields):
            continue
        group = box(V, 8, "capture-choice")
        group.append(self.capture_effect_switch(snapshot, key, title, hint))
        if key == "morph_enabled":
            self.capture_control(group, snapshot, "morph", tr("Voice preset"), hint=
                tr("The driver supplies these choices. Enable CrystalVoice and then Voice morph to change the preset. The last observed value stays visible when disabled."))
        inputs = []
        for field, caption in fields:
            if field in settings:
                entry = box(V, 4)
                self.detail_control(entry, snapshot, field, caption, capture=True)
                inputs.append(entry)
        if inputs:
            group.append(self.detail_grid(tuple(inputs), ((530, 4), (310, 2))))
        groups.append(group)
    if groups:
        columns = tuple((width, count) for width, count in ((840, 3), (520, 2)) if len(groups) % count == 0)
        controls.append(self.detail_grid(tuple(groups), columns))


def ae9_voice_status(self, snapshot):
    settings = snapshot.card.capture_settings
    if ae9_card.active_value(settings, "voice") is None:
        return tr("State not observed")
    if not ae9_card.voice_wanted(settings):
        return tr("Effects are remembered while Voice Clarity is off.") if not (
            ae9_card.active_value(settings, "voice")) else tr("Master enabled · no effects requested")
    pcm, _ = snapshot.card.capture_formats.get("mic", (None, None))
    if pcm and pcm[0] != 48000:
        return tr("Reopening at 48 kHz is required")
    return tr("48 kHz requested · DSP effect unmeasured")


def render_ae9_listen(self, parent, snapshot):
    title = tr("Microphone monitoring")
    names = {"off": tr("Disabled"), "hardware": tr("Hardware (DSP)"),
             "software": tr("Software (PipeWire)"), "unknown": tr("State unconfirmed")}

    def read(snap):
        if not snap.card or snap.card.key != "ae9":
            return "unknown", ()
        monitor = ae9_card.active_value(snap.card.capture_settings, "monitor")
        current = self.listen_mode or ("hardware" if monitor is True else "off" if monitor is False else "unknown")
        allowed = (("off",) if self.listen_cancel or
                   monitor is True and False in audio.capture_choices(snap, "monitor")
                   else audio.ae9_listen_modes(snap) if not self.command_busy() else ())
        return current, allowed

    def choose(mode):
        if mode != "off":
            self.request_listen(mode)
        elif self.listen_cancel:
            self.stop_listen()
        else:
            self.capture_request("monitor", False, self.snapshot.capture_target("mic"))

    parent.append(label(title, "ob-value"))
    current, allowed = read(snapshot)
    menu = self.audio_select(title, current, ("off", "hardware", "software"), allowed,
                             names.__getitem__, choose, read, readback_only=("unknown",), reapply=True)
    menu.set_name("audio-control-mic-monitoring")
    # A running listen command remains cancellable via the same selector.
    self.capture_widgets.append((menu, lambda snap: bool(read(snap)[1])))
    parent.append(menu)


def microphone_session_is_hardware(self, snapshot):
    if not snapshot.card:
        return False
    if snapshot.card.key in ("ae7", "zxr"):
        return True
    source = snapshot.capture_source("mic")
    binding = source.target.binding if source else None
    # The AE-9 lot 6 readbacks proved the analog-input ACP/ALSA
    # coupling on this dedicated driver. An independent input does
    # not inherit that conclusion. Writes still use the qualified
    # target checked by capture_slider and the backend.
    return bool(snapshot.card.key == "ae9" and snapshot.card.driver == "0.14.1-zxr"
                and binding and binding.name == "analog-input" and binding.route is not None)
