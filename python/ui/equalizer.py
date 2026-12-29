# SPDX-License-Identifier: GPL-2.0-only
"""Hardware equalizer presentation, gains, status and curve rendering.
The window owns observations, admission, live bindings and the graph widgets.
"""
import math

import gi
gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

import audio
import help_text
from i18n import gettext_text as tr, pgettext_text as _p
from ui.widgets import box, label
from ui.text import display_text

H = Gtk.Orientation.HORIZONTAL
V = Gtk.Orientation.VERTICAL


def equalizer_status(cls, card, *, processing_view):
    controls = card.settings if card else {}
    switch, scout = controls.get("eq_switch"), controls.get("sbx_scout")
    if not switch:
        return tr("Unavailable"), False, False
    if unavailable := cls.dsp_unavailable(switch):
        return unavailable, False, False
    view = processing_view.from_card(card)
    zxr = view.zxr
    if view.shows_effect_mode("Direct"):
        return tr("Suspended in Direct"), False, False
    path = (audio.requested_processing(card) == "DSP" if view.ae9 else
            audio.zxr_processed_output(card) if zxr else audio.equalizer_path(card))
    if scout and scout.value is True and not scout.inactive and path:
        return tr("Controlled by Scout Mode"), False, True
    if scout and scout.value is None and path:
        return tr("Processing unconfirmed"), False, False
    if switch.inactive:
        return tr("Inactive"), False, False
    if not path:
        return tr("Processing unconfirmed"), False, False
    if zxr or view.ae9:
        return (tr("Enabled in ALSA") if switch.value else tr("Disabled in ALSA")), bool(switch.value), False
    return (tr("Active") if switch.value else tr("Disabled")), bool(switch.value), False


def equalizer_band_label(band):
    return band.replace("kHz", " k").removesuffix("Hz")


def equalizer_gain(self, key, title, snapshot, vertical=False):
    reading = snapshot.card.settings.get(key) if snapshot.card else None
    value = reading.value if reading else None
    group = box(V, 4)
    divisor = 10 if snapshot.card and snapshot.card.key == "zxr" else 1
    scale = Gtk.Scale.new_with_range(V if vertical else H, -12 * divisor, 12 * divisor, 1)
    gain_text = lambda gain: f"{gain / divisor:g}"
    scale.set_value(value if value is not None else 0)
    scale.set_draw_value(False)
    scale.set_opacity(1 if value is not None else 0)
    scale.set_name("audio-control-" + key)
    scale.add_css_class("ob-volume-fader")
    scale.update_property([Gtk.AccessibleProperty.LABEL], [title])
    scale_ref = scale.weak_ref()

    def announce(gain):
        if (slider := scale_ref()) is not None:
            description = ((self.dsp_unavailable(reading) or tr("Gain not observed")) if gain is None
                           else f"{gain_text(gain).replace('.', ',')} dB")
            slider.update_property([Gtk.AccessibleProperty.VALUE_TEXT], [description])

    announce(value)
    self.setting_widgets.append((scale, key))
    if vertical:
        group.add_css_class("eq-band")
        scale.add_css_class("eq-band-fader")
        scale.set_size_request(30, 95)
        scale.set_halign(Gtk.Align.CENTER)
        scale.set_inverted(True)
        self.eq_scales.append(scale)
        digits = 5 if divisor == 10 else 3
        entry = Gtk.Entry(halign=Gtk.Align.CENTER, width_chars=digits,
                          max_width_chars=digits, xalign=.5, input_purpose=Gtk.InputPurpose.NUMBER)
        entry.set_placeholder_text("—")
        entry.add_css_class("eq-band-value")
        entry.set_name("audio-control-entry-" + key)
        entry.update_property([Gtk.AccessibleProperty.LABEL], [tr("{band} · gain in dB").format(band=title)])
        if value is not None:
            entry.set_text(gain_text(value))
        self.setting_widgets.append((entry, key))

        def edited(field):
            slider = scale_ref()
            if slider is None:
                return
            try:
                candidate = (round(float(field.get_text().replace(",", ".")) * divisor)
                             if divisor == 10 else int(field.get_text()))
            except (ValueError, OverflowError):
                candidate = None
            if field.is_sensitive() and candidate is not None and -12 * divisor <= candidate <= 12 * divisor:
                slider.set_value(candidate)
            field.set_text(gain_text(round(slider.get_value())))

        self.ui_callbacks.connect(entry, "activate", edited)
        focus = Gtk.EventControllerFocus()
        self.ui_callbacks.connect(focus, "leave", lambda controller: edited(controller.get_widget()))
        entry.add_controller(focus)
        group.append(entry)
        group.append(scale)
        caption = Gtk.Label(label=title)
        caption.add_css_class("eq-band-label")
        group.append(caption)
        show_value = lambda gain: entry.set_text(gain_text(gain))
    else:
        title_row = box(H, 4)
        caption = label(title, "ob-value")
        caption.set_hexpand(True)
        output = label("—" if value is None else f"{value / divisor:+g} dB", "ob-subtle")
        title_row.append(caption)
        title_row.append(output)
        group.append(title_row)
        group.append(scale)
        group.append(label(tr("Positive gain reduces headroom."), "ob-subtle"))
        show_value = lambda gain: output.set_label(f"{gain / divisor:+g} dB")
    if reading is not None:
        def show(gain):
            show_value(gain)
            announce(gain)

        self.bind_level_slider(scale, lambda gain: self.request_setting(key, gain), show,
                               read=lambda snap:
                               setting.value if snap.card and (setting := snap.card.settings.get(key)) else None)
    return group


def draw_equalizer(_area, cr, width, height, bands, pregain, applied, *, band_label):
    left, right, top, bottom = 32, width - 18, 8, height - 23
    if right <= left or bottom <= top:
        return

    valid = pregain is not None and all(gain is not None for gain in bands)
    curve = []
    if valid:
        for point in range(181):
            index = min(8, point // 20)
            fraction = point / 20 - index
            smooth = fraction * fraction * (3 - 2 * fraction)
            curve.append(bands[index] + (bands[index + 1] - bands[index]) * smooth + pregain)
    limit = max(12, math.ceil(max(map(abs, curve), default=0) / 6) * 6)
    middle = (top + bottom) / 2
    cr.set_font_size(11)
    colors = _area.get_root().colors
    muted, divider, accent = colors["muted"], colors["line"], colors["accent"]
    for frac in (0, .25, .5, .75, 1):
        y = top + (bottom - top) * frac
        cr.set_source_rgb(*(muted if frac == .5 else divider))
        cr.set_line_width(1.5 if frac == .5 else 1)
        cr.move_to(left, y)
        cr.line_to(right, y)
        cr.stroke()
        cr.set_source_rgb(*muted)
        db = round(limit * (1 - 2 * frac))
        cr.move_to(1, y + 4)
        cr.show_text(f"{db:+d}" if db else "0")

    for index, frequency in enumerate(audio.EQ_BANDS):
        x = left + (right - left) * index / 9
        cr.set_source_rgb(*divider)
        cr.set_line_width(1)
        cr.move_to(x, top)
        cr.line_to(x, bottom)
        cr.stroke()
        if width >= 480 or index % 2 == 0 or index == 9:
            cr.set_source_rgb(*muted)
            cr.move_to(x - 9, bottom + 16)
            cr.show_text(band_label(frequency))

    if not curve:
        return
    coords = [(left + (right - left) * n / 180, middle - gain * (bottom - top) / (2 * limit))
              for n, gain in enumerate(curve)]
    cr.move_to(*coords[0])
    for x, y in coords[1:]:
        cr.line_to(x, y)
    outline = cr.copy_path()
    cr.line_to(right, middle)
    cr.line_to(left, middle)
    cr.close_path()
    color = accent if applied else muted
    cr.set_source_rgba(*color, .12 if applied else .08)
    cr.fill()
    cr.append_path(outline)
    cr.set_source_rgb(*color)
    cr.set_line_width(2.4)
    if not applied:
        cr.set_dash((5, 4))
    cr.stroke()
    cr.set_dash(())


def render_equalizer(self, snapshot, *, processing_view, panel, selected_output, select_face, drawing_available):
    card = snapshot.card
    settings = card.settings if card else {}
    switch = settings.get("eq_switch")
    _scout = settings.get("sbx_scout")
    view = processing_view.from_card(card)
    zxr = view.zxr
    _direct = view.shows_effect_mode("Direct")
    checked = switch.value if switch else None
    status, active, _scout_controls_eq = self.equalizer_status(card)

    main = box(V, 10, "ob-card", "overview-panel", "equalizer")
    header = box(H, 10)
    name = label(tr("Graphic equalizer"), "ob-heading")
    name.set_hexpand(True)
    header.append(name)
    badge = self.treatment_status(status, active)
    header.append(badge)
    main.append(header)

    face = box(H, 8)
    track = self.treatment_switch(checked, active)
    face.append(track)
    name = label(tr("Equalizer"))
    name.set_wrap(False)
    face.append(name)
    master = Gtk.Button(child=face, halign=Gtk.Align.START)
    master.add_css_class("playback-button")
    master.add_css_class("sbx-master")
    master.add_css_class("eq-master")
    if active:
        master.add_css_class("selected")
    master.update_property([Gtk.AccessibleProperty.LABEL], [tr("Equalizer")])
    if checked is not None:
        master.update_state([Gtk.AccessibleState.PRESSED], [
            int(Gtk.AccessibleTristate.TRUE if checked else Gtk.AccessibleTristate.FALSE),
        ])
    help_text.attach_help(master, "eq")
    def toggle_master(button):
        if not button.is_sensitive() or not button.is_ancestor(self.workspace):
            return
        current = self.snapshot.card
        switch = current.settings.get("eq_switch") if current else None
        if switch and type(switch.value) is bool:
            self.request_setting("eq_switch", not switch.value)

    self.ui_callbacks.connect(master, "clicked", toggle_master)
    self.setting_widgets.append((master, "eq_switch"))

    def update_master(snap):
        text, active, _ = self.equalizer_status(snap.card)
        switch = snap.card.settings.get("eq_switch") if snap.card else None
        checked = switch.value if switch else None
        self.sync_treatment_status(badge, text, active)
        self.sync_treatment_switch(track, checked, active)
        (master.add_css_class if active else master.remove_css_class)("selected")
        master.update_state([Gtk.AccessibleState.PRESSED], [
            int(Gtk.AccessibleTristate.TRUE if checked else Gtk.AccessibleTristate.FALSE)])
    self.live_updates.append(update_master)

    local = box(V, 4)
    local.append(label(tr("Local profile"), "ob-value"))
    profile = Gtk.MenuButton(sensitive=False, child=select_face(tr("Unavailable")))
    profile.add_css_class("playback-select")
    local.append(profile)
    preset = box(V, 4)
    self.setting_control(preset, snapshot, "eq_preset", tr("Hardware preset"), analog=True)
    pregain = self.equalizer_gain("eq_pregain", tr("Pre-gain"), snapshot)
    flat = Gtk.Button(label=tr("Flatten"), halign=Gtk.Align.START)
    flat.add_css_class("playback-button")
    help_text.attach_help(flat, "eq", tr("Reset all ten bands to 0 dB and retain pre-gain."))
    def flatten(button):
        if button.is_sensitive() and button.is_ancestor(self.workspace):
            self.request_setting("eq_flat", True)

    self.ui_callbacks.connect(flat, "clicked", flatten)
    self.setting_widgets.append((flat, "eq_flat"))
    toolbar = self.detail_grid((master, local, preset, pregain, flat), ((740, 5), (410, 2)))
    toolbar.set_column_homogeneous(False)
    for button in (master, flat):
        button.set_hexpand(False)
        button.set_valign(Gtk.Align.CENTER)
    main.append(toolbar)

    bands = tuple(settings[key].value if key in settings else None for key in audio.EQ_BAND_KEYS)
    level = settings["eq_pregain"].value if "eq_pregain" in settings else None
    if level is not None and all(gain is not None for gain in bands):
        margin = label("", "eq-margin")

        def update_margin(snap):
            eq = snap.card.settings
            boost = (max(eq[key].value for key in audio.EQ_BAND_KEYS) + eq["eq_pregain"].value) / (10 if zxr else 1)
            warning = "eq-margin-warning"
            (margin.add_css_class if boost > 0 else margin.remove_css_class)(warning)
            margin.set_label(tr("Estimated maximum gain: +{gain:g} dB. Allow the same headroom on the input signal.").format(gain=boost) if boost > 0
                             else tr("This model’s curve has no positive gain."))

        self.live_updates.append(update_margin)
        main.append(margin)
    def eq_note(snap):
        view = processing_view.from_card(snap.card)
        if view.shows_effect_mode("Direct"):
            return tr("Select DSP in Playback.")
        _, _, scout_controls = self.equalizer_status(snap.card)
        if scout_controls:
            return tr("Scout uses its own curve. Personal settings are saved.")
        scout = snap.card.settings.get("sbx_scout") if snap.card else None
        return tr("Scout Mode state unavailable. Equalizer settings are locked.") if self.dsp_unavailable(scout) else ""
    note = self.live_label(eq_note, "ob-subtle")
    if zxr:
        # Reserve the instruction line so the curve and faders stay put.
        note.set_lines(1)
    else:
        self.live_updates.append(lambda snap: note.set_visible(bool(eq_note(snap))))
    main.append(note)

    console = box(V, 8, "capture-console", "eq-console")
    def curve_note(snap):
        controls = snap.card.settings if snap.card else {}
        if any(k not in controls or controls[k].value is None for k in audio.EQ_GAINS):
            return tr("Curve unavailable")
        if self.equalizer_status(snap.card)[1]:
            return tr("Enabled in ALSA") if zxr or view.ae9 else tr("Active processing")
        return tr("Stored settings")
    console.append(self.live_stat(tr("Estimated curve"), curve_note))
    if drawing_available:
        self.eq_chart = Gtk.DrawingArea(content_height=150, hexpand=True)
        def paint(area, cr, width, height):
            settings = self.snapshot.card.settings if self.snapshot.card else {}
            values = tuple(settings[key].value if key in settings else None for key in audio.EQ_BAND_KEYS)
            pregain = settings.get("eq_pregain")
            self.draw_equalizer(area, cr, width, height,
                                tuple(value / (10 if zxr else 1) if value is not None else None for value in values),
                                pregain.value / (10 if zxr else 1)
                                if pregain and pregain.value is not None else None, self.equalizer_status(self.snapshot.card)[1])

        self.ui_callbacks.draw(self.eq_chart, paint)
        curve = (self.equalizer_status(card)[1], *(settings[k].value if k in settings else None
                                                  for k in audio.EQ_GAINS))

        def refresh_curve(snap):
            nonlocal curve
            controls = snap.card.settings if snap.card else {}
            current = (self.equalizer_status(snap.card)[1], *(controls[k].value
                       if k in controls else None for k in audio.EQ_GAINS))
            if current != curve:
                curve = current
                self.eq_chart.queue_draw()

        self.live_updates.append(refresh_curve)
        console.append(self.eq_chart)
    console.append(label(tr("Gain in dB · frequency in Hz. Interpolated across octaves."),
                         "ob-subtle"))
    main.append(console)
    faders = [self.equalizer_gain(key, self.equalizer_band_label(frequency), snapshot, vertical=True)
              for key, frequency in zip(audio.EQ_BAND_KEYS, audio.EQ_BANDS)]
    main.append(self.detail_grid(faders, ((620, 10), (275, 5), (0, 2))))
    main.append(label(tr("The sliders can be adjusted with the keyboard. “Flatten” preserves pre-gain."),
                      "ob-subtle"))

    listening = panel("Profils d’écoute par modèle", template=True)
    listening.append(label(_p("alternate wording", "Unavailable"), "ob-subtle"))
    context = panel("Préréglages et sortie", template=True)
    context.append(self.live_stat(display_text("Configuration"), lambda snap: display_text(selected_output(snap))))
    def preset_readback(snap):
        preset = snap.card.settings.get("eq_preset") if snap.card else None
        if not preset:
            return tr("Not observed")
        if zxr and preset.value == "Custom":
            return tr("Manual setting")
        return self.dsp_unavailable(preset) or preset.value

    context.append(self.live_stat(tr("Hardware setting read back") if zxr else tr("Last hardware preset"),
                                  preset_readback))
    context.append(label(tr("Manual adjustments can change the curve of the last preset."),
                         "ob-subtle"))
    return main, listening, context


def size_equalizer(self):
    if self.eq_chart:
        wide = self.grid.get_width() >= 1420
        height = self.get_height()
        graph_height = max(116, min(155 if wide else 175, round(height * (.11 if wide else .12)))) + 31
        if self.eq_chart.get_content_height() != graph_height:
            self.eq_chart.set_content_height(graph_height)
        gain_height = max(88, min(125 if wide else 120, round(height * .09)))
        for scale in self.eq_scales:
            if scale.get_size_request()[1] != gain_height:
                scale.set_size_request(30, gain_height)
