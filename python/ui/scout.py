# SPDX-License-Identifier: GPL-2.0-only
"""Scout presentation, radar lifecycle and local shortcuts.

The window owns the current observation, focus, command admission and visibility.
"""
import math

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, GLib, Gtk

import audio
import help_text
from i18n import gettext_text as tr, pgettext_text as _p
from ui.widgets import box, label

H = Gtk.Orientation.HORIZONTAL
V = Gtk.Orientation.VERTICAL


def scout_dial(active, *, drawing_available, set_svg):
    dial = Gtk.Overlay()
    frame = Gtk.Box()
    frame.set_size_request(144, 205)
    dial.set_child(frame)
    picture = Gtk.Picture(content_fit=Gtk.ContentFit.SCALE_DOWN)
    set_svg(picture, "scout-v19.5", active)
    dial.add_overlay(picture)
    if drawing_available:
        ripple = Gtk.DrawingArea(can_target=False, visible=active)
        last_frame = elapsed = 0

        def tick(widget):
            nonlocal last_frame, elapsed
            now = GLib.get_monotonic_time()
            if (not getattr(widget.get_root(), "presentation_suspended", False)
                    and not getattr(widget.get_root(), "resize_animations_paused", False)
                    and widget.get_settings().get_property("gtk-enable-animations")):
                if last_frame:
                    elapsed += (now - last_frame) / 1_000_000
                widget.queue_draw()
            last_frame = now
            return GLib.SOURCE_CONTINUE

        def draw(widget, cr, width, height):
            if not widget.get_settings().get_property("gtk-enable-animations"):
                return
            size = min(width, height, 200)
            cr.set_line_width(size * 2.6 / 200)
            for delay in (0, 1.25):
                if elapsed < delay:
                    continue
                phase = (elapsed - delay) % 2.5 / 2.5
                progress = min(1, phase / .75)
                ease = 1 - (1 - progress) ** 2
                cr.set_source_rgba(*widget.get_root().colors["red"], .86 * (1 - ease))
                cr.arc(width / 2, height / 2, size * .3 * (.48 + .88 * ease), 0, math.tau)
                cr.stroke()

        ripple.set_draw_func(draw)
        tick_id = 0

        def sync(widget, visible):
            nonlocal tick_id, last_frame
            visible = visible and widget.get_visible() and widget.get_settings().get_property("gtk-enable-animations")
            if visible and not tick_id:
                tick_id = GLib.timeout_add(33, tick, widget)
            elif not visible and tick_id:
                GLib.source_remove(tick_id)
                tick_id = last_frame = 0

        def mapped(widget):
            window = widget.get_root()
            widget.motion_handler = widget.get_settings().connect(
                "notify::gtk-enable-animations", window.sync_path_visibility)
            window.sync_path_visibility()

        def unmapped(widget):
            widget.get_settings().disconnect(widget.motion_handler)
            sync(widget, False)

        ripple.sync_radar = sync
        ripple.connect("unmap", unmapped)
        ripple.connect("map", mapped)
        dial.add_overlay(ripple)

    def update(active):
        set_svg(picture, "scout-v19.5", active)
        if drawing_available:
            ripple.set_visible(active)

    dial.set_active = update
    return dial


def scout_shortcut_value(self, key, values):
    value = self.preferences.get(key)
    return value if isinstance(value, str) and value in values else next(iter(values))


def scout_focus_changed(self, *_):
    if not self.is_active():
        self.scout_keycode = None


def scout_key_released(self, _controller, _keyval, keycode, _state):
    if self.scout_keycode == keycode:
        self.scout_keycode = None


def toggle_scout(self, *_):
    card = self.snapshot.card if self.snapshot else None
    reading = card.settings.get("sbx_scout") if card else None
    if reading is not None and reading.value is not None:
        self.request_setting("sbx_scout", not reading.value)


def scout_key_pressed(self, controller, keyval, keycode, state, *, scout_modifiers, scout_keys):
    if self.scout_keycode == keycode:
        return True
    if self.preferences.get("scout_shortcut") is not True or not self.ready_target:
        return False
    focus = self.get_focus()
    if (isinstance(focus, (Gtk.Editable, Gtk.Range, Gtk.MenuButton))
            or (focus and (focus.get_ancestor(Gtk.Popover) or focus.get_ancestor(Gtk.MenuButton)))):
        return False
    modifiers = self.scout_shortcut_value("scout_modifiers", scout_modifiers)
    key = self.scout_shortcut_value("scout_key", scout_keys)
    if (state & Gtk.accelerator_get_default_mod_mask()) != scout_modifiers[modifiers]:
        return False
    if chr(Gdk.keyval_to_unicode(keyval)).upper() != key:
        event = controller.get_current_event() if controller and key.isdigit() else None
        if not isinstance(event, Gdk.KeyEvent):
            return False
        mapped, entries, keyvals = self.get_display().map_keycode(keycode)
        if not mapped or not any(entry.group == event.get_layout()
                                 and chr(Gdk.keyval_to_unicode(symbol)) == key
                                 for entry, symbol in zip(entries, keyvals)):
            return False
    choices = audio.choices_for(self.snapshot, "sbx_scout")
    if not choices or self.command_busy():
        return False
    self.scout_keycode = keycode
    self.toggle_scout()
    return True


def scout_shortcuts(self, snapshot, *, panel, display_text, scout_modifiers, scout_keys):
    section = panel("Raccourci clavier", template=True)
    check = Gtk.CheckButton(label=tr("Enable shortcut"))
    check.set_active(self.preferences.get("scout_shortcut") is True)
    check.set_sensitive(self.preferences_writable)
    section.append(check)
    check_ref = check.weak_ref()
    choices = []
    feedback = label("", "ob-subtle")

    def change(key, value):
        if self.save_preference(key, value):
            self.render(self.snapshot)
        else:
            feedback.set_label(tr("Could not save the shortcut."))
            control = check_ref()
            if key == "scout_shortcut" and control is not None:
                control.handler_block(toggled)
                control.set_active(self.preferences.get(key) is True)
                control.handler_unblock(toggled)

    toggled = self.ui_callbacks.connect(check, "toggled", lambda button: change("scout_shortcut", button.get_active()))
    for key, title, values in (("scout_modifiers", tr("Modifiers"), tuple(scout_modifiers)),
                               ("scout_key", tr("Key"), scout_keys)):
        field = box(V, 6)
        field.append(label(title, "ob-value"))

        def read(_, key=key, values=values):
            return self.scout_shortcut_value(key, values), values if check.get_active() else ()

        widget = self.audio_select(title, self.scout_shortcut_value(key, values), values, values,
                                   display_text, lambda value, key=key: change(key, value), read)
        field.append(widget)
        choices.append(field)
        self.live_updates.append(lambda _snap, widget=widget:
                                 widget.set_sensitive(self.preferences_writable and check.get_active()))
    section.append(self.detail_grid(choices, ((345, 2),)))
    readout = box(H, 8, "scout-key-readout")
    title = label(tr("Assigned shortcut"), "ob-subtle")
    title.set_hexpand(True)
    readout.append(title)
    readout.append(self.live_label(lambda _:
        f"{display_text(self.scout_shortcut_value('scout_modifiers', scout_modifiers))} + "
        f"{self.scout_shortcut_value('scout_key', scout_keys)}", "scout-chip"))
    section.append(readout)
    section.append(label(tr("The shortcut works when Open Blaster has keyboard focus and the cursor is outside a text field."), "ob-subtle"))
    section.append(feedback)
    return section


def scout_status_row(title, value):
    row = box(H, 8, "scout-status-row")
    name = label(title, "ob-subtle")
    name.set_hexpand(True)
    row.append(name)
    if isinstance(value, str):
        value = label(value, "ob-value")
        value.set_xalign(1)
    row.append(value)
    return row


def scout_state(self, snapshot, *, processing_view):
    card = snapshot.card
    controls = card.settings if card else {}
    reading, master = (controls.get(key) for key in ("sbx_scout", "sbx_master"))
    value = bool(reading and reading.value)
    view = processing_view.from_card(card)
    zxr = view.zxr
    direct = view.shows_effect_mode("Direct")
    enabled = bool(master and master.value and (card.processing == "DSP · SBX actif"
                   or view.ae9 and not master.inactive and not direct
                   or zxr and view.requested == "SBX"))
    active = value and not reading.inactive and (not direct if zxr else enabled)
    if not reading:
        state, note = tr("Unavailable"), tr("The Scout Mode control was not observed.")
    elif reading.value is None:
        state = self.dsp_unavailable(reading)
        note = tr("The ALSA control is present. The command needs a readable value.")
    elif direct:
        state, note = tr("Unavailable (Direct)"), tr("Scout Mode is unavailable in Direct mode.")
    elif reading.inactive:
        state, note = tr("Inactive"), tr("The saved value is readable. The ALSA control is inactive.")
    elif card.key == "ae9":
        state = tr("Enabled in ALSA") if reading.value else tr("Disabled in ALSA")
        note = tr("Scout temporarily controls the equalizer and Smart Volume.")
    elif zxr and active and not enabled:
        state = _p("singular state", "Enabled in ALSA")
        note = tr("Scout is still requested. You can turn it off if the output is confirmed.")
    elif master and master.value is False:
        state, note = tr("SBX off"), tr("Enable the master switch in SBX effects to use Scout.")
    elif not enabled:
        state, note = tr("Processing unconfirmed"), tr("The output and processing mode must be confirmed.")
    else:
        state = (_p("singular state", "Enabled in ALSA") if zxr else _p("singular state", "Active")) if active else _p("masculine state", "Disabled")
        note = (tr("Scout temporarily controls the equalizer and Smart Volume.") if audio.choices_for(snapshot, "sbx_scout")
                else tr("Controls are waiting for confirmation of the output and processing mode."))

    return reading, master, view, value, direct, enabled, active, state, note


def render_scout(self, snapshot, *, panel, selected_output, display_text, scout_dial):
    card = snapshot.card
    reading, master, view, value, direct, enabled, active, state, note = self.scout_state(snapshot)
    zxr = view.zxr
    scout = box(V, 10, "ob-card", "overview-panel", "scout-hero")
    if active:
        scout.add_css_class("active")
    header = box(H, 8)
    title = label("Scout Mode", "ob-heading")
    title.set_hexpand(True)
    header.append(title)
    badge = self.treatment_status(state, active)
    header.append(badge)
    scout.append(header)
    illustration = box(V, 8, "scout-illustration")
    dial = scout_dial(active)
    ripple = dial.get_last_child()
    self.radar = ripple.weak_ref() if hasattr(ripple, "sync_radar") else None
    illustration.append(dial)
    copy = box(V, 8, "scout-description")
    copy.set_valign(Gtk.Align.CENTER)
    toggle = Gtk.Button(child=label(tr("Scout Mode unavailable") if not reading or reading.value is None
                                   else tr("Disable Scout Mode") if value else tr("Enable Scout Mode")),
                        halign=Gtk.Align.START)
    toggle.add_css_class("playback-button")
    toggle.add_css_class("scout-toggle")
    toggle.set_name("audio-control-sbx-scout")
    if active:
        toggle.add_css_class("capture-selected")
    if reading and reading.value is not None:
        toggle.update_state([Gtk.AccessibleState.PRESSED], [
            int(Gtk.AccessibleTristate.TRUE if active else Gtk.AccessibleTristate.FALSE),
        ])
    help_text.attach_help(toggle, "scout")
    self.ui_callbacks.connect(toggle, "clicked", self.toggle_scout)
    self.setting_widgets.append((toggle, "sbx_scout"))
    copy.append(toggle)
    feature = self.detail_grid((illustration, copy), ((530, 2),), (2, 3))
    feature.set_column_spacing(0)
    feature.set_row_spacing(0)
    feature.add_css_class("scout-feature")
    scout.append(feature)
    notice = label(note, "ob-subtle")
    scout.append(notice)

    treatments = panel("Traitements de lecture", template=True)
    treatments.append(label(tr("Scout uses the SBX master switch and temporarily takes over EQ and Smart Volume."),
                            "ob-subtle"))
    eq_state, eq_active, scout_eq = self.equalizer_status(card)
    sbx_state = self.dsp_unavailable(master) or ((_p("plural state", "Enabled in ALSA") if zxr or view.ae9 else _p("plural state", "Active")) if enabled
                 else _p("alternate wording", "Unavailable") if direct or not master else _p("plural state", "Disabled"))
    badges = []
    for title, text, on in (
        ("Scout Mode", state, active),
        (tr("Equalizer"), eq_state, scout_eq or eq_active),
        (tr("SBX effects"), sbx_state, enabled),
    ):
        status = self.treatment_status(text, on)
        badges.append(status)
        treatments.append(self.scout_status_row(title, status))
    previous_state = active

    def update(snap):
        nonlocal previous_state
        reading, master, view, value, direct, enabled, active, state, note = self.scout_state(snap)
        self.sync_treatment_status(badge, state, active)
        if notice.get_label() != note:
            notice.set_label(note)
        if previous_state != active:
            previous_state = active
            dial.set_active(active)
            (scout.add_css_class if active else scout.remove_css_class)("active")
            self.sync_path_visibility()
        (toggle.add_css_class if active else toggle.remove_css_class)("capture-selected")
        text = (tr("Scout Mode unavailable") if not reading or reading.value is None
                else tr("Disable Scout Mode") if value else tr("Enable Scout Mode"))
        if toggle.get_child().get_label() != text:
            toggle.get_child().set_label(text)
        toggle.update_state([Gtk.AccessibleState.PRESSED], [
            int(Gtk.AccessibleTristate.TRUE if active else Gtk.AccessibleTristate.FALSE)])
        eq_state, eq_active, scout_eq = self.equalizer_status(snap.card)
        sbx_state = self.dsp_unavailable(master) or (
            (_p("plural state", "Enabled in ALSA") if view.zxr or view.ae9 else _p("plural state", "Active")) if enabled
            else _p("alternate wording", "Unavailable") if direct or not master else _p("plural state", "Disabled"))
        for status, text, on in zip(badges, (state, eq_state, sbx_state),
                                    (active, scout_eq or eq_active, enabled)):
            self.sync_treatment_status(status, text, on)

    self.live_updates.append(update)
    treatments.append(label(tr("When Scout is turned off, the driver restores EQ and Smart Volume."), "ob-subtle"))

    availability = panel("Disponibilité", template=True)
    output = self.live_label(lambda snap: display_text(selected_output(snap)), "ob-value")
    output.set_xalign(1)
    for title, value in (
        (tr("Selected card"), card.name.removeprefix("Sound Blaster ") if card else tr("Not identified")),
        (tr("Analog output"), output),
        (tr("Manufacturer feature"), tr("Documented")),
        (tr("Linux support"), tr("ALSA control observed") if reading else tr("Control not observed")),
    ):
        availability.append(self.scout_status_row(title, value))
    references = Gtk.Expander(label=tr("Creative references"))
    links = box(V, 3)
    if card and card.key in ("ae7", "ae9"):
        article = {"ae7": "200221", "ae9": "200213"}[card.key]
        links.append(Gtk.LinkButton(uri=f"https://support.creative.com/kb/ShowArticle.aspx?sid={article}",
                                    label=tr("Product guide"), halign=Gtk.Align.START))
    links.append(Gtk.LinkButton(
        uri="https://files.creative.com/manualdn/Manuals/TSD/14190/qfWrGlGToW/"
            "Sound%20Blaster%20Command%20Software%20Guide.pdf",
        label=tr("Sound Blaster Command guide"), halign=Gtk.Align.START))
    references.set_child(links)
    availability.append(references)
    panels = scout, self.scout_shortcuts(snapshot), treatments, availability
    for section in panels:
        section.add_css_class("scout-panel")
    return panels
