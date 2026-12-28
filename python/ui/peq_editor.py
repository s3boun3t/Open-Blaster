# SPDX-License-Identifier: GPL-2.0-only
"""Local headphone PEQ editor; the native numerical engine is supplied by
Overview and preference persistence remains owned by the window.
"""
import gi
gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

from i18n import gettext_text as tr
from ui.widgets import box, label

H = Gtk.Orientation.HORIZONTAL
V = Gtk.Orientation.VERTICAL


def local_peq(self, parent, *, engine, drawing_available):
    section = Gtk.Expander(label=tr("Local headphone PEQ"))
    body = box(V, 6)
    section.set_child(body)
    parent.append(section)
    name = Gtk.Entry(placeholder_text=tr("Curve name"))
    name.update_property([Gtk.AccessibleProperty.LABEL], [tr("Curve name")])
    body.append(name)
    text = Gtk.TextView(monospace=True, wrap_mode=Gtk.WrapMode.WORD_CHAR)
    text.update_property([Gtk.AccessibleProperty.LABEL], [tr("APO filters")])
    scroll = Gtk.ScrolledWindow(min_content_height=95, child=text)
    body.append(scroll)
    buffer = text.get_buffer()
    buffer.set_text(engine.to_apo([engine.Band()]))
    chart = Gtk.DrawingArea(content_height=90)
    if drawing_available:
        body.append(chart)
    result = label("", "ob-subtle")
    actions = box(H, 6)
    body.append(actions)
    body.append(result)
    saved = self.preferences.get("ae9_peq", {})
    if not isinstance(saved, dict):
        section.set_sensitive(False)
        return
    loaded = None
    names = Gtk.StringList.new(sorted(saved))
    picker = Gtk.DropDown(model=names)
    picker.set_visible(bool(saved))
    body.prepend(picker)
    points = []

    def draw(area, cr, width, height):
        cr.set_source_rgba(.45, .5, .55, .55)
        cr.move_to(0, height / 2)
        cr.line_to(width, height / 2)
        cr.stroke()
        cr.set_source_rgb(.14, .45, .92)
        cr.set_line_width(2)
        for i, gain in enumerate(points):
            cr.line_to(i * width / (len(points) - 1), height / 2 - gain * height / 48)
        cr.stroke()

    if drawing_available:
        self.ui_callbacks.draw(chart, draw)

    def preview(*_):
        raw = buffer.get_text(*buffer.get_bounds(), False)
        bands, notes = engine.parse_apo(raw) if len(raw) <= 8192 else ([], [])
        lines = [line for line in raw.splitlines() if line.strip()
                 and not line.lstrip().startswith(("#", "Preamp", "preamp"))]
        valid = bands and not notes and len(lines) == len(bands)
        points[:] = engine.curve(bands, engine.log_freqs(160, 20, 20000)) if valid else []
        chart.queue_draw()
        result.set_label(f"20 Hz – 20 kHz · {max(points):+.1f} dB" if points else tr("Check the APO filters."))
        return raw if valid else None

    def load(*_):
        nonlocal loaded
        item = picker.get_selected_item()
        if item and isinstance(saved.get(item.get_string()), str):
            loaded = item.get_string()
            name.set_text(loaded)
            buffer.set_text(saved[loaded])

    def edit(_, remove):
        nonlocal saved, loaded
        key = name.get_text().strip()
        updated = dict(saved)
        if not key or len(key) > 80 or not key.isprintable():
            result.set_label(tr("Curve name"))
            return
        if key in saved and loaded != key:
            result.set_label(tr("Load the saved curve first."))
            return
        if remove:
            if key not in saved or saved[key] != buffer.get_text(*buffer.get_bounds(), False):
                result.set_label(tr("Load the saved curve first."))
                return
            del updated[key]
        else:
            raw = preview()
            if not raw:
                return
            updated[key] = raw
        if not self.save_preference("ae9_peq", updated, expected=saved):
            result.set_label(tr("Could not save Open Blaster preferences."))
            return
        saved = updated
        loaded = None if remove else key
        names.splice(0, names.get_n_items(), sorted(saved))
        picker.set_visible(bool(saved))
        load_button.set_sensitive(bool(saved))
        if key in saved:
            picker.set_selected(sorted(saved).index(key))
        result.set_label(tr("Local curves") + f" · {len(saved)}")

    load_button = Gtk.Button(label=tr("Load curve"), sensitive=bool(saved))
    self.ui_callbacks.connect(load_button, "clicked", load)
    actions.append(load_button)
    for title, remove in ((tr("Save curve"), False), (tr("Delete curve"), True)):
        button = Gtk.Button(label=title, sensitive=self.preferences_writable)
        self.ui_callbacks.connect(button, "clicked", edit, remove)
        actions.append(button)
    self.ui_callbacks.connect(buffer, "changed", preview)
    preview()
