# SPDX-License-Identifier: GPL-2.0-only
"""Mixer presentation and shared stream rows. The window owns the observations,
commands, meter readers and bindings; these functions assemble their widgets.
"""
from collections import Counter
import math

import gi
gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

import audio
from cards import ae9 as ae9_card
from i18n import gettext_text as tr, pgettext_text as _p
from ui.channel_plan import SPEAKER_NAMES
from ui.widgets import box, label
from ui.text import display_text

H = Gtk.Orientation.HORIZONTAL
V = Gtk.Orientation.VERTICAL


def application_layout(self, snapshot, normalized):
    return (normalized.session.applications, snapshot.session.analog_sink,
            snapshot.session.optical_sink, normalized.session.zxr_linked_streams)


def mixer_playback_layout(self, snapshot, *, selected_output):
    return (snapshot.playback_target(), audio.optical_target(snapshot),
            selected_output(snapshot), audio.ae9_session_level(snapshot),
            snapshot.session.optical_sink, bool(audio.optical_level(snapshot)))


def mixer_capture_layout(self, snapshot, normalized, *, capture_labels):
    return (self.capture_layout(snapshot, normalized), normalized.session.capture_apps,
            tuple((key, snapshot.capture_target(key),
                   audio.capture_session_controls(snapshot, key),
                   audio.capture_session_controls(snapshot, key, "mute"))
                  for key in capture_labels))


def render_applications(self, snapshot, *, capture=False, panel, stat, application_image, displayed_playback_applications, rate_text):
    applications = panel(tr("Connected application") if capture else "Applications en lecture",
                         template=self.page == "mixer" or (self.page == "overview" and not capture))
    entries = snapshot.session.capture_apps if capture else displayed_playback_applications(snapshot.session)
    optical = (self.page == "mixer" and snapshot.card and snapshot.card.key == "zxr"
               and snapshot.capture_source("optical"))
    # On a stream change we already know the available width. Use it for
    # the first allocation instead of briefly stacking every cell vertically.
    width = 0
    # The strips are cleared before a full rebuild. Only reuse a panel
    # from the current mixer, including layouts without optical input.
    if self.page == "mixer" and self.mixer_strips:
        previous = self.mixer_clients if capture else self.panels[0]
    else:
        previous = None
    if previous is not None:
        # A burst can replace a row again before its first allocation.
        width = previous.get_width() or previous.initial_row_width
    applications.initial_row_width = width

    def client_row(info, controls):
        group = self.detail_grid((info, controls), ((390, 2),), (1, 1), initial_width=width)
        group.add_css_class("mixer-app-row")
        return group

    if not entries:
        text = tr("No external client") if capture else tr("No playback stream observed")
        if optical:
            # Use the same typography, wrapping width and padding as a client.
            # The full source name may take two lines on narrower panels.
            info = box(V, 4)
            info.append(stat(tr("State"), text))
            info.append(stat(tr("Input"), optical.title) if capture else stat("", "", translate_title=False))
            applications.append(client_row(info, box(V)))
        else:
            applications.append(label(text if snapshot.session else tr("PipeWire session unavailable"), "ob-subtle"))
        return applications
    title_counts = Counter(entry.title for entry in entries)
    stream_counts = Counter((entry.title, entry.media_name, entry.rate, entry.destination)
                            for entry in entries)
    rows = []
    for index, entry in enumerate(entries):
        identity = box(H, 8)
        identity.append(application_image(entry, 28))
        detail = (tr("Source · {rate}").format(rate=rate_text(entry.rate))
                  if entry.rate else tr("Unknown sample rate") if optical else tr("Sample rate not observed"))
        repeated = title_counts[entry.title] > 1
        if entry.media_name and entry.media_name != entry.title and repeated:
            detail = f"{entry.media_name} · {detail}"
        if stream_counts[entry.title, entry.media_name, entry.rate, entry.destination] > 1:
            detail = tr("Stream {number} · {description}").format(number=index + 1, description=detail)
        identity.append(stat(entry.title, detail, translate_title=False))
        destination = (tr("Destination unconfirmed")
                       if not entry.sink_nodes and entry.destination == "Destination non confirmée"
                       else entry.destination)
        route = stat(tr("Input") if capture else tr("Stream destination"),
                     destination if capture else self.output_reading(snapshot, destination))
        route.set_tooltip_text(destination)
        knobs = box(V, 4)
        serial = entry.serial or (entry.target.serial if entry.target else None)
        def current(snapshot, target=entry.target):
            return audio.application_stream(snapshot, target) if snapshot else None

        def observed(snapshot, serial=serial, generation=snapshot.generation):
            if serial and snapshot.session and snapshot.generation == generation:
                observed_apps = snapshot.session.capture_apps if capture else snapshot.session.applications
                return next((item for item in observed_apps
                             if item.serial == serial or (item.target and item.target.serial == serial)), None)

        def submit(value, lookup=current):
            stream = lookup(self.snapshot)
            if stream:
                self.queue_request(stream.target, application="volume", value=value)

        def toggle(_button, lookup=current):
            stream = lookup(self.snapshot)
            if stream and stream.muted is not None:
                self.queue_request(stream.target, application="mute", value=not stream.muted)

        name = (tr("Stream {number} · {description}").format(number=index + 1, description=entry.title)
                if repeated else entry.title)
        direction = tr("Recording") if capture else tr("Playback")
        context = f"{direction} · {name}"
        mute = self.mute_button(toggle, "application", context=context)
        mute.set_name(f"audio-control-flux-mute-{serial}")
        self.capture_widgets.append((mute, lambda snap, lookup=current, observed_mute=entry.muted is not None: bool(lookup(snap) and observed_mute)))
        self.live_updates.append(lambda snap, button=mute, lookup=observed: self.set_mute_icon(
            button, stream.muted if (stream := lookup(snap)) else None, "application"))
        self.level_slider(knobs, tr("Application volume"), 0, entry.percent,
                          lambda snap, lookup=current, supported=bool(entry.volumes) and (capture or entry.muted is not None):
                              bool(supported and lookup(snap)),
                          submit, focus_id=f"flux-volume-{serial}", stream_target=entry.target,
                          accessible_name=f"{tr('Application volume')} · {context}",
                          mute=mute, read_disabled=True, read=lambda snap, lookup=observed:
                          stream.percent if (stream := lookup(snap)) else None)
        info = box(V, 4)
        info.append(identity)
        info.append(route)
        rows.append(client_row(info, knobs))
    applications.append(self.detail_grid(rows, ((1450, 2),), initial_width=width))
    return applications


def size_mixer_instruments(self):
    if not self.mixer_instruments:
        return
    height = self.get_height()
    width = min(panel.get_width() for panel, _, _, _ in self.mixer_instruments)
    if self.layout.mixer_wide:
        # During a snap the old strip columns can temporarily stretch both
        # panels. The narrower panel cannot keep more than half the row.
        available = self.layout.panel_width(self.get_width()) - self.layout.gap
        width = min(width, available // 2)
    compact = width <= 450 or height <= 850
    length = (max(130, min(180, round(height * (.18 if height <= 850 else .16))))
              if compact else max(180, min(240, round(height * .14))))
    rail_width = 16 if compact else 22 if width >= 800 else 18
    headers = [instrument.get_first_child().get_first_child()
               for _, instrument, _, _ in self.mixer_instruments]
    # Measure the actual caption/readout at their allocated widths,
    # independently from the previous row's height request.
    header_height = 0
    for header in headers:
        child = header.get_first_child()
        while child is not None:
            if child.get_width() > 0:
                header_height = max(header_height, child.measure(V, child.get_width())[1])
            child = child.get_next_sibling()
    for header in headers:
        if header_height and header.get_size_request()[1] != header_height:
            header.set_size_request(-1, header_height)
    for _, instrument, scale, meter in self.mixer_instruments:
        spacing = 6 if compact else 12 if width >= 800 else 8
        if instrument.get_spacing() != spacing:
            instrument.set_spacing(spacing)
        if scale.get_size_request()[1] != length:
            scale.set_size_request(-1, length)
        slider = instrument.get_first_child()
        header = slider.get_first_child()
        if header.get_width() > 0:
            offset = header.measure(V, header.get_width())[1] + slider.get_spacing()
            if meter.get_margin_top() != offset:
                meter.set_margin_top(offset)
        if meter.get_valign() != Gtk.Align.START:
            meter.set_valign(Gtk.Align.START)
        meter.size_vertical(length, rail_width)


def mixer_instrument():
    instrument = box(H, 12, "mixer-instrument")
    instrument.set_halign(Gtk.Align.CENTER)
    instrument.set_valign(Gtk.Align.START)
    return instrument


def align_mixer_strips(strips):
    strips = [strip for strip in strips if not strip.has_css_class("mixer-unavailable")]
    headings = [strip.get_first_child() for strip in strips]
    if not all(heading.get_width() > 0 for heading in headings):
        return
    # Measure each label at the width where GTK actually wraps it.
    height = max(sum(child.measure(V, heading.get_width())[1]
                     for child in (heading.get_first_child(), heading.get_last_child()))
                 + heading.get_spacing() for heading in headings)
    for heading in headings:
        if heading.get_size_request()[1] != height:
            heading.set_size_request(-1, height)
    # Measure the contents so that the requested height can also shrink
    # when descriptions wrap on fewer lines after a resize.
    height = 0
    for strip in strips:
        allocated, bounds = strip.compute_bounds(strip.get_parent())
        if not allocated:
            return
        content = round(bounds.get_height()) - strip.get_height()
        child = strip.get_first_child()
        while child is not None:
            # Instrument requests may already reflect the new window size
            # while the strip still has its previous, narrower allocation.
            width = max(strip.get_width(), child.measure(H, -1)[0])
            content += child.measure(V, width)[1]
            child = child.get_next_sibling()
            if child is not None:
                content += strip.get_spacing()
        height = max(height, content)
    for strip in strips:
        if strip.get_size_request()[1] != height:
            strip.set_size_request(-1, height)


def mixer_capture_strip(self, snapshot, key, title, panel, *, stat, meter_display, drawing_available):
    strip = box(V, 7, "mixer-strip")
    zxr = snapshot.card and snapshot.card.key == "zxr"
    if key == "line" and not (zxr or snapshot.card and snapshot.card.key == "ae9"):
        strip.append(stat(title, tr("Line input selection is not integrated")))
        strip.add_css_class("mixer-unavailable")
        return strip
    name, _, fmt, level, _ = self.capture_display(snapshot, key)
    heading = self.live_stat(title, lambda snap: self.capture_display(snap, key)[4])
    strip.append(heading)
    instrument = self.mixer_instrument()
    slider = box(V, 4)
    scale = self.capture_slider(slider, "Volume", "volume", 0, level[0] if level else None,
                               source=key, vertical=True, mute_context=title)
    scale.update_property([Gtk.AccessibleProperty.LABEL], [f"Volume · {title}"])
    if zxr and key in ("what_u_hear", "optical"):
        def update_access(snap):
            tooltip = None if snap.capture_target(key) else tr("Read-only session volume")
            if slider.get_tooltip_text() != tooltip:
                slider.set_tooltip_text(tooltip)
        self.live_updates.append(update_access)
    instrument.append(slider)
    meter = meter_display(self.capture_names(snapshot, key, vertical=True), drawing_available, vertical=True)
    instrument.append(meter)
    strip.append(instrument)
    self.mixer_instruments.append((panel, instrument, scale, meter))
    measure_state = label("", "ob-subtle")
    self.capture_summaries.append((key, meter, measure_state))
    strip.append(measure_state)

    caption = label("")
    caption.set_xalign(.5)
    select = Gtk.Button(child=caption, valign=Gtk.Align.END, vexpand=True)
    select.add_css_class("playback-button")
    select.add_css_class("capture-choice")
    select.set_sensitive(bool(name or zxr and key in snapshot.card.capture_formats))

    def update_selection(snap):
        selected = self.mixer_selected(key)
        if zxr and key != "line":
            text = tr("Deselect") if selected else _p("select a source", "Select")
        else:
            text = tr("Selected") if selected else _p("select a source", "Select") if zxr else tr("Select input")
        if caption.get_label() == text:
            return
        caption.set_label(text)
        select.update_property([Gtk.AccessibleProperty.LABEL], [f"{title} · {text}"])
        select.update_state([Gtk.AccessibleState.PRESSED], [
            int(Gtk.AccessibleTristate.TRUE if selected else Gtk.AccessibleTristate.FALSE),
        ])
        if selected:
            select.add_css_class("capture-selected")
        else:
            select.remove_css_class("capture-selected")

    self.live_updates.append(update_selection)
    if zxr or snapshot.card and snapshot.card.key == "ae9":
        def update_format(snap):
            _, _, encoding, _, _ = self.capture_display(snap, key)
            tooltip = tr("PCM format: {format}").format(format=encoding) if encoding else None
            if strip.get_tooltip_text() != tooltip:
                strip.set_tooltip_text(tooltip)
        self.live_updates.append(update_format)
    elif fmt:
        strip.set_tooltip_text(tr("PCM format: {format}").format(format=fmt))
    self.ui_callbacks.connect(select, "clicked", self.select_capture, key)
    self.capture_source_buttons[key] = select
    strip.append(select)
    return strip


def render_mixer(self, snapshot):
    applications = self.bound_panel(self.render_applications, snapshot)
    playback = self.bound_panel(self.render_mixer_playback, snapshot)
    rec = self.bound_panel(self.render_mixer_capture, snapshot)
    if snapshot.card and snapshot.card.key == "zxr" and snapshot.capture_source("optical"):
        self.mixer_clients = self.bound_panel(self.render_capture_clients, snapshot)
        rec.append(self.mixer_clients)
    channels = self.bound_panel(self.render_mixer_channels, snapshot)
    if snapshot.card and snapshot.card.key == "zxr" and "monitor" in snapshot.card.capture_settings:
        return applications, playback, rec, channels, self.render_mixer_listen(snapshot)
    return applications, playback, rec, channels


def render_mixer_playback(self, snapshot, *, panel, stat, selected_output, meter_display, drawing_available):
    card, session = snapshot.card, snapshot.session
    target = snapshot.playback_target()
    playback = panel("Lecture", template=True)
    analog = box(V, 7, "mixer-strip")
    analog_heading = stat(tr("Analog"), display_text(selected_output(snapshot)))
    analog.append(analog_heading)
    instrument = self.mixer_instrument()
    slider = box(V, 4)
    volume = audio.playback_level(snapshot)

    def master(value):
        if target and target == self.ready_target:
            self.queue_request(target, percent=value)

    def mute_master(_button):
        if target and target == self.ready_target:
            self.toggle_analog_mute()

    mute = self.mute_button(mute_master, "sortie", context=tr("Analog"))
    mute.set_name("audio-control-sortie-mute")
    self.capture_widgets.append((mute, lambda snap: bool(
        target and target == self.ready_target and target.mute and audio.route_binding(target))))
    self.live_updates.append(lambda snap: self.set_mute_icon(
        mute, level[1] if (level := audio.playback_level(snap)) else None, "sortie"))
    title_tooltip = None
    if audio.uses_pcm1(snapshot):
        title = tr("Software volume")
    elif card and card.key == "ae9" and not audio.ae9_session_level(snapshot):
        title = tr("ALSA output volume")
        title_tooltip = tr("ALSA volume for the requested output")
    else:
        title = tr("ALSA master") if card and card.key == "zxr" else "Volume"
    scale = self.level_slider(slider, title,
                      0, volume[0] if volume else None,
                      lambda snap: bool(target and target.volume and audio.route_binding(target)
                                        and (target.model != "zxr" or target == self.ready_target)),
                      master, vertical=True, focus_id="sortie-volume", mute=mute, read_disabled=True,
                      title_tooltip=title_tooltip, accessible_name=f"{tr('Analog')} · {title_tooltip or title}",
                      read=lambda snap: level[0] if (level := audio.playback_level(snap)) else None)
    self.master_mixer_scale = scale
    instrument.append(slider)
    meter = meter_display(self.playback_channel_names(snapshot, vertical=True), drawing_available, vertical=True)
    instrument.append(meter)
    self.live_updates.append(lambda snap:
        self.update_meter_channels(meter, self.playback_channel_names(snap, vertical=True)))
    analog.append(instrument)
    if card and card.key == "ae9":
        def hardware_master(snap):
            values = []
            if not snap.card:
                return tr("Control not observed")
            raw = ae9_card.active_value(snap.card.settings, "master_volume")
            if raw is not None:
                values.append(tr("Raw level {value}").format(value=raw))
            enabled = ae9_card.active_value(snap.card.settings, "master_switch")
            if enabled is not None:
                values.append(tr("Switch on") if enabled else tr("Switch off"))
            return " · ".join(values) or tr("Control not observed")

        analog.append(self.live_stat(tr("ALSA hardware master"), hardware_master))
    self.mixer_instruments.append((playback, instrument, scale, meter))
    status = self.playback_measure_status()
    analog.append(status)
    self.playback_widgets.append((meter, status))
    optical = box(V, 7, "mixer-strip")
    optical_heading = stat("S/PDIF", session.optical_sink if session and session.optical_sink
                           else tr("Output unconfirmed"))
    optical.append(optical_heading)
    optical_instrument = self.mixer_instrument()
    optical_slider = box(V, 4)
    optical_mute = self.mute_button(self.toggle_optical_mute, "sortie", context="S/PDIF")
    optical_mute.set_name("audio-control-spdif-mute")
    self.capture_widgets.append((optical_mute, self.optical_mute_available))
    self.live_updates.append(lambda snap: self.set_mute_icon(
        optical_mute, level[1] if (level := audio.optical_level(snap)) else None, "sortie"))
    digital = audio.optical_target(snapshot)
    value = audio.optical_level(snapshot)

    def adjust_optical(level):
        if digital and digital == self.ready_optical:
            self.queue_request(digital, percent=level)

    optical_scale = self.level_slider(
        optical_slider, "Volume", 0, value[0] if value else None,
        lambda snap: bool(digital and digital == self.ready_optical and audio.optical_level(snap)), adjust_optical,
        vertical=True, mute=optical_mute, focus_id="spdif-volume",
        accessible_name=tr("S/PDIF software volume"),
        read=lambda snap: (audio.optical_level(snap) or (None,))[0])
    if value:
        optical_scale.set_tooltip_text(self.optical_gain_hint(snapshot))
        self.live_updates.append(lambda snap: optical_scale.set_tooltip_text(self.optical_gain_hint(snap)))
    optical_meter = meter_display((_p("left channel", "L"), _p("right channel", "R")), drawing_available, vertical=True)
    optical_instrument.append(optical_slider)
    optical_instrument.append(optical_meter)
    self.mixer_instruments.append((playback, optical_instrument, optical_scale, optical_meter))
    self.optical_display = optical_meter
    self.optical_meter_changed(initial=True)
    optical.append(optical_instrument)
    note = (tr("Software gain · balance preserved") if value else
            tr("Stereo PCM or software gain unconfirmed") if card and card.key == "zxr" else
            tr("Volume and balance are unavailable for this output"))
    optical.append(label(note, "ob-subtle"))
    outputs = self.detail_grid((analog, optical), ())
    outputs.set_valign(Gtk.Align.START)
    playback.append(outputs)

    self.mixer_strips = (analog, optical)
    return playback


def render_mixer_capture(self, snapshot, *, panel):
    card, session = snapshot.card, snapshot.session
    rec = panel("Enregistrement", template=True)
    zxr = card and card.key == "zxr"
    inputs_spec = (("mic", "Microphone"), ("line", tr("Line input")), ("what_u_hear", "What U Hear"))
    if card and card.key == "ae9":
        inputs_spec = (*inputs_spec[:2], ("optical", tr("Optical input")), inputs_spec[2])
    if zxr:
        inputs_spec = (inputs_spec[0], ("line", tr("DBpro RCA")), ("optical", tr("DBpro TOSLINK")), inputs_spec[2])
    strips = tuple(self.mixer_capture_strip(snapshot, key, title, rec) for key, title in inputs_spec)
    inputs = self.detail_grid(strips, ())
    inputs.add_css_class("mixer-capture-inputs")
    inputs.set_vexpand(False)
    rec.append(inputs)
    if session and session.capture_apps and not (zxr and snapshot.capture_source("optical")):
        rec.append(self.render_applications(snapshot, capture=True))
    rec.append(self.live_label(self.capture_source_note, "ob-subtle"))
    self.mixer_strips = (*self.mixer_strips[:2], *strips)
    return rec


def render_mixer_channels(self, snapshot, *, panel, selected_output):
    card = snapshot.card
    target = snapshot.playback_target()
    channels = panel("Canaux analogiques", template=True)
    if card:
        self.render_balance(channels, snapshot, selected_output(snapshot), compact=True)
    if card and card.key == "zxr":
        # Both relative trims describe the same stereo balance, at fixed master peak.
        return channels
    if card and card.key == "ae9":
        names = audio.ae9_channel_names(snapshot)
        if names:
            def available(snap):
                return audio.can_ae9_channels(snap, self.ready_target)

            for index, code in enumerate(names):
                self.level_slider(channels, display_text(SPEAKER_NAMES[code]), 0, self.mixer_channel_level(snapshot, index),
                                  available, lambda value, code=code: self.queue_request(
                                      self.ready_target, channel_volume=(code, value)),
                                  focus_id=f"sortie-canal-{index}", read_disabled=True,
                                  read=lambda snap, i=index: self.mixer_channel_level(snap, i))
            reset = Gtk.Button(child=label(tr("Reset channels")), halign=Gtk.Align.START)
            reset.add_css_class("playback-button")
            self.ui_callbacks.connect(reset, "clicked", lambda *_: self.queue_request(self.ready_target, trims=(100,) * len(names)))
            self.capture_widgets.append((reset, available))
            channels.append(reset)
        return channels
    gains = audio.playback_gains(snapshot)
    if target and target.volume and audio.route_binding(target) and gains is not None:
        channels.append(label(tr("Attenuation relative to the main volume"), "ob-subtle"))
        def balance_available(snap):
            return self.ready_target == target and audio.can_balance(snap, target)

        for index, title in enumerate((tr("Front left"), tr("Front right"))):
            self.level_slider(channels, title, 0, self.mixer_channel_level(snapshot, index), balance_available,
                              lambda value, index=index: self.mixer_trim(target, index, value),
                              focus_id=f"sortie-canal-{index}", read_disabled=True,
                              read=lambda snap, i=index: self.mixer_channel_level(snap, i))
        reset = Gtk.Button(child=label(tr("Reset channels")), halign=Gtk.Align.START)
        reset.add_css_class("playback-button")
        self.ui_callbacks.connect(reset, "clicked", lambda *_: self.queue_request(target, trims=(100, 100)))
        self.capture_widgets.append((reset, True))
        channels.append(reset)
    return channels


def render_mixer_listen(self, snapshot, *, panel, stat, selected_output):
    listen = panel("Retour d’écoute", template=True)
    listen.append(stat("Destination", display_text(selected_output(snapshot))))
    listen.append(self.live_stat(tr("Mic monitoring setting"), lambda snap:
        (tr("On") if setting.value else _p("feminine state", "Off"))
        if (setting := snap.card.capture_settings.get("monitor")) and type(setting.value) is bool
        else tr("Control not observed")))
    return listen


def mixer_channel_level(snapshot, index):
    if snapshot.card and snapshot.card.key == "ae9":
        gains = audio.playback_gains(snapshot)
        return round(100 * math.cbrt(gains[index])) if gains and index < len(gains) else None
    balance = audio.playback_balance(snapshot)
    if balance is not None:
        return (100 - max(0, balance), 100 + min(0, balance))[index]
