# SPDX-License-Identifier: GPL-2.0-only
"""GTK fader and readback bindings shared by mixer and other pages.
The window retains ownership of pending observations, gestures and timers.
"""
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, GLib, Gtk

import audio
from i18n import gettext_text as tr
from ui.widgets import box, label

H = Gtk.Orientation.HORIZONTAL
V = Gtk.Orientation.VERTICAL


def level_slider(self, parent, title, minimum, value, enabled, submit, vertical=False,
                 focus_id=None, centered_readout=False, read=None, mute=None, read_disabled=False, maximum=100,
                 accessible_name=None, stream_target=None, title_tooltip=None):
    suffix = " %" if maximum == 100 else f"/{maximum}"
    reading = label(tr("Unavailable") if value is None else f"{value}{suffix}", "ob-subtle")
    if value is not None or vertical:
        if value is None:
            reading.set_label("—")
            reading.set_tooltip_text(tr("Volume unavailable"))
        reading.set_wrap(False)
        reading.set_xalign(1)
        reading.set_width_chars(5 if vertical else 6)
    if centered_readout:
        reading.add_css_class("sbx-level")
        reading.set_halign(Gtk.Align.CENTER)
        reading.set_sensitive(value is not None)
        parent.append(reading)
    else:
        row = box(H, 4 if vertical else 8)
        text = label(title, "ob-subtle" if vertical else "ob-value")
        if title_tooltip:
            text.set_tooltip_text(title_tooltip)
        if vertical:
            # Long translated captions must not determine the width of
            # every mixer strip. The instrument layout aligns the rows.
            text.set_width_chars(8)
            text.set_max_width_chars(17)
        text.set_hexpand(True)
        row.append(text)
        row.append(reading)
        parent.append(row)
    scale = Gtk.Scale.new_with_range(V if vertical else H, minimum, maximum, 1)
    if title_tooltip:
        scale.set_tooltip_text(title_tooltip)
    scale.add_css_class("ob-volume-fader")
    if focus_id:
        scale.set_name("audio-control-" + focus_id)
    if vertical:
        scale.set_size_request(-1, 104)
        scale.set_inverted(True)
        scale.add_css_class("mixer-fader")
    scale.set_draw_value(False)
    scale.set_value(value if value is not None else 0)
    scale.update_property([Gtk.AccessibleProperty.LABEL], [accessible_name or title])
    if mute:
        row = box(H, 6, "volume-with-mute")
        if vertical:
            row.set_halign(Gtk.Align.CENTER)
        else:
            scale.set_hexpand(True)
        row.append(mute)
        row.append(scale)
        parent.append(row)
    else:
        parent.append(scale)
    self.capture_widgets.append((scale, enabled))
    if enabled or (read_disabled and read):
        self.bind_level_slider(scale, submit, lambda current: reading.set_label(f"{current}{suffix}"),
                               read=read, stream_target=stream_target)
    return scale


def bind_level_slider(self, scale, submit, show_value, *, read=None, fader_interval_ms, stream_target=None):
    page = self.page
    scale_ref = scale.weak_ref()
    previous = scale.get_value()
    sent = None
    vertical = scale.get_orientation() == V
    limits = scale.get_adjustment()
    minimum, maximum = limits.get_lower(), limits.get_upper()

    def apply():
        nonlocal sent
        scale = scale_ref()
        self.level_timers.pop(scale, None)
        observation = self.level_observations.pop(scale, None)
        if (submit and scale is not None and self.worker and self.page == page and scale.is_ancestor(self.workspace)
                and scale.is_sensitive()):
            value = round(scale.get_value())
            dragging = self.level_drag is scale
            if not dragging or sent != value:
                if dragging:
                    sent = value
                self.submit_level(submit, value, observation)
        return GLib.SOURCE_REMOVE

    def complete(commit, observation=None):
        scale = scale_ref()
        self.level_timers.pop(scale, None)
        self.level_observations.pop(scale, None)
        if scale is None:
            return GLib.SOURCE_REMOVE
        value = round(scale.get_value())
        latest, self.deferred_snapshot = self.deferred_snapshot, None
        if latest is not None and self.worker:
            self.render(latest)
        belongs = self.worker and self.page == page and scale.is_ancestor(self.workspace)
        if belongs and commit and submit and scale.is_sensitive() and value != sent:
            self.submit_level(submit, value, observation)
        elif belongs:
            if read:
                update_readback(self.snapshot)
            else:
                scale.handler_block(value_changed)
                scale.set_value(previous)
                scale.handler_unblock(value_changed)
                show_value(round(scale.get_value()))
        return GLib.SOURCE_REMOVE

    def changed(scale):
        if submit:
            self.level_observations[scale] = self.deferred_snapshot or self.snapshot
        show_value(round(scale.get_value()))
        if scale is self.master_mixer_scale:
            self.discard_volume()
        if submit and scale not in self.level_timers:
            self.level_timers[scale] = GLib.timeout_add(fader_interval_ms, apply)

    def preview(x, y):
        scale = scale_ref()
        if scale is None:
            return
        rect = scale.get_range_rect()
        length = rect.height if vertical else rect.width
        position = rect.y + rect.height - y if vertical else x - rect.x
        if self.level_drag is scale and length:
            ratio = max(0, min(1, position / length))
            scale.set_value(round(minimum + (maximum - minimum) * ratio))

    def begin(gesture, x, y):
        nonlocal sent
        scale = gesture.get_widget()
        self.cancel_level_timer(scale)
        scale.grab_focus()
        sent = None
        self.level_drag = scale
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        preview(x, y)

    def update(gesture, x, y):
        started, start_x, start_y = gesture.get_start_point()
        if started:
            preview(start_x + x, start_y + y)

    def end(gesture, *_):
        if self.level_drag is gesture.get_widget():
            # GTK may scroll the focused scale during release. Keep the last motion value.
            scale = gesture.get_widget()
            observation = self.level_observations.get(scale, self.deferred_snapshot or self.snapshot)
            self.cancel_level_timer(scale)
            self.level_drag = None
            # Submit after GTK completes the gesture.
            self.level_timers[scale] = GLib.idle_add(complete, True, observation)

    def cancel(*_):
        if self.level_drag is scale_ref():
            scale = scale_ref()
            self.cancel_level_timer(scale)
            self.level_drag = None
            self.level_timers[scale] = GLib.idle_add(complete, False)

    gesture = Gtk.GestureDrag(button=Gdk.BUTTON_PRIMARY)
    gesture.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
    self.ui_callbacks.connect(gesture, "drag-begin", begin)
    self.ui_callbacks.connect(gesture, "drag-update", update)
    self.ui_callbacks.connect(gesture, "drag-end", end)
    self.ui_callbacks.connect(gesture, "cancel", cancel)
    scale.add_controller(gesture)
    value_changed = self.ui_callbacks.connect(scale, "value-changed", changed)

    shown = previous

    def update_readback(snapshot):
        nonlocal shown
        scale = scale_ref()
        if scale is None:
            return
        if scale in self.level_timers or self.level_drag is scale:
            return
        if self.request or self.writing or self.level_intents:
            # Only independent application streams can follow a readback while
            # another stream is busy. Hardware levels may share a control.
            if stream_target is None or self.command_busy():
                return
            pending = list(self.level_intents)
            if self.request_level:
                pending.append(self.request_level[0])
            if self.active_level:
                pending.append(self.active_level)
            if any(not isinstance(target, audio.StreamTarget) or target == stream_target
                   for target, _ in pending):
                return
            if not audio.application_stream(snapshot, stream_target):
                return
        value = read(snapshot)
        if value is not None and (scale.get_value() != max(minimum, min(maximum, value)) or shown != value):
            scale.handler_block(value_changed)
            scale.set_value(value)
            scale.handler_unblock(value_changed)
            show_value(value)
            shown = value

    if read:
        self.live_updates.append(update_readback)
