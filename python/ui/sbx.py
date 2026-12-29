# SPDX-License-Identifier: GPL-2.0-only
"""SBX effect presentation and profile interactions.

The window owns widget bindings, observations, profile selection and commands.
"""
import gi
gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

import audio
import help_text
from i18n import gettext_text as tr, pgettext_text as _p
from ui.widgets import box, label

H = Gtk.Orientation.HORIZONTAL
V = Gtk.Orientation.VERTICAL


def sbx_state(self, snapshot, *, processing_view):
    card = snapshot.card
    settings = card.settings if card else {}
    master = settings.get("sbx_master")
    scout = settings.get("sbx_scout")
    view = processing_view.from_card(card)
    path, zxr = view.reported, view.zxr
    direct = view.shows_effect_mode("Direct")
    enabled = (bool(master and master.value and not master.inactive and not direct)
               if view.ae9 else view.shows_effect_mode("SBX"))
    scouting = bool(scout and scout.value and enabled)
    master_state = self.dsp_unavailable(master) or ("Direct" if direct else tr("Controlled by Scout Mode") if scouting else
                    _p("singular state", "Enabled in ALSA") if zxr and enabled else _p("singular state", "Active") if enabled else
                    _p("effect state", "Off") if path == "DSP" or zxr and master else
                    tr("Processing unconfirmed") if master else tr("State not observed"))
    if view.ae9 and master and master.value is not None and not master.inactive:
        master_state = tr("Enabled in ALSA") if master.value else tr("Disabled in ALSA")

    return master, scout, view, direct, enabled, scouting, master_state


def render_sbx(self, snapshot, *, panel, stat, selected_output, display_text, profiles_module):
    card = snapshot.card
    settings = card.settings if card else {}
    master, _scout, view, direct, enabled, scouting, master_state = self.sbx_state(snapshot)
    zxr = view.zxr

    controls = panel("Réglages SBX", template=True)
    badge = self.treatment_status(master_state, enabled)
    controls.append(badge)
    toolbar = box(H, 8)
    text = label(tr("SBX effects"))
    checked = (master.value if card and card.key == "ae9" else enabled) if master and master.value is not None else None
    track = self.treatment_switch(checked, enabled)
    toolbar.append(track)
    toolbar.append(text)
    toggle = Gtk.Button(child=toolbar, halign=Gtk.Align.START, valign=Gtk.Align.END)
    toggle.add_css_class("playback-button")
    toggle.add_css_class("sbx-master")
    if enabled:
        toggle.add_css_class("selected")
    toggle.update_property([Gtk.AccessibleProperty.LABEL], [tr("SBX effects")])
    if master and master.value is not None:
        toggle.update_state([Gtk.AccessibleState.PRESSED], [
            int(Gtk.AccessibleTristate.TRUE if enabled else Gtk.AccessibleTristate.FALSE),
        ])
    help_text.attach_help(toggle, "sbx")
    self.ui_callbacks.connect(toggle, "clicked", lambda *_: self.request_setting("sbx_master", not self.sbx_state(self.snapshot)[4]))
    self.setting_widgets.append((toggle, "sbx_master"))
    fields = box(V, 4)
    fields.append(label(tr("Processing profile"), "ob-value"))
    users = self.preferences.get("sbx_profiles", {})
    users = users if isinstance(users, dict) else {}
    builtins = {profile["name"]: profile for profile in profiles_module.BUILTIN}
    personal_names = users.keys() - builtins.keys() - {"custom"}
    profiles = builtins | {name: profile for name, profile in users.items() if name in personal_names}
    names = {"Default": tr("Default"), "Gaming": tr("Gaming"), "Movie": tr("Movie"),
             "Music": tr("Music"), "Night": _p("preset", "Night"), "custom": tr("Manual settings")}

    previous_snap, variants = None, {}

    def profile_selection(snap):
        nonlocal previous_snap, variants
        settings = snap.card.settings if snap.card else {}
        if snap is not previous_snap:
            variants = {name: audio.profile_changes(snap, profile) for name, profile in profiles.items()}
            previous_snap = snap
        allowed = tuple(name for name, changes in variants.items() if changes)
        matches = tuple(name for name in allowed if all(
            settings[key].value == value for key, value in variants[name].items()))
        if self.sbx_profile_choice:
            target, name = self.sbx_profile_choice
            if target != snap.playback_target() or (name not in matches and not self.command_busy()):
                self.sbx_profile_choice = None
            elif name in matches:
                return name, allowed
        return next(iter(matches), "custom"), allowed

    selected, allowed = profile_selection(snapshot)
    profile = self.audio_select(tr("Processing profile"), selected, tuple(profiles), allowed,
                                lambda key: names.get(key, key),
                                lambda key: self.request_profile(key, profiles[key]), profile_selection)
    profile.set_name("audio-control-sbx-profile")
    self.capture_widgets.append((profile, lambda snap: bool(profile_selection(snap)[1])))
    fields.append(profile)
    reset = Gtk.Button(label=tr("Reset"), valign=Gtk.Align.END)
    reset.add_css_class("playback-button")
    self.ui_callbacks.connect(reset, "clicked", lambda *_: self.request_profile("Default", profiles["Default"]))
    self.capture_widgets.append((reset, lambda snap: "Default" in profile_selection(snap)[1]))
    # The translated reset button must not set the minimum width of all
    # four columns, including both columns occupied by the profile.
    toolbar = self.detail_grid((toggle, fields, reset), ((530, 3), (300, 2)), (1, 2, 1))
    toolbar.set_column_homogeneous(False)
    controls.append(toolbar)
    def control_note(snap):
        _, scout, view, direct, _, scouting, _ = self.sbx_state(snap)
        if direct:
            return tr("Direct bypasses DSP. Switch back to DSP in Playback to adjust SBX.")
        if scouting:
            return (tr("Scout temporarily controls the equalizer and Smart Volume.") if view.ae9
                    else tr("Scout Mode controls processing. SBX settings are locked."))
        return self.dsp_unavailable(scout) or ""
    note = self.live_label(control_note, "ob-subtle")
    self.live_updates.append(lambda snap: note.set_visible(bool(control_note(snap))))
    controls.append(note)
    controls.append(label(tr("Values are preserved when SBX is disabled. SBC presets include their EQ curve."),
                          "ob-subtle"))

    engine = box(V, 8, "ob-card", "overview-panel")
    heading = box(H, 6)
    name = label("Acoustic Engine", "ob-heading")
    name.set_hexpand(True)
    heading.append(name)
    count = label("", "ob-subtle")
    heading.append(count)
    engine.append(heading)
    def engine_note(snap):
        _, _, view, _, enabled, _, _ = self.sbx_state(snap)
        return "" if enabled else tr("Processing unconfirmed.") if view.reported is None else tr("Effects suspended.")
    engine_status = self.live_label(engine_note, "ob-subtle")
    self.live_updates.append(lambda snap: engine_status.set_visible(bool(engine_note(snap))))
    engine.append(engine_status)
    effects = (
        ("surround", tr("Surround"), tr("Widens the soundstage and adds virtualization."), "audio-speakers-symbolic"),
        ("crystalizer", "Crystalizer", tr("Enhances detail, transients and contrast."), "starred-symbolic"),
        ("bass", tr("Bass"), tr("Boosts low frequencies according to the output."), "audio-volume-high-symbolic"),
        ("smart", tr("Smart Volume"), tr("Manages dynamics and listening mode."), "audio-x-generic-symbolic"),
        ("dialog", "Dialog+", tr("Enhances dialogue and voices."), "audio-input-microphone-symbolic"),
    )
    cards, active_effects, effect_widgets = [], [], {}
    for effect, title, description, icon in effects:
        toggle_key, level_key = f"sbx_{effect}_switch", f"sbx_{effect}_level"
        state = settings.get(toggle_key)
        level = settings.get(level_key)
        supported = bool(state) and (zxr or effect != "bass" or audio.bass_supported(snapshot))
        active = supported and enabled and state.value is True and not state.inactive
        if active:
            active_effects.append(title)
        tile = box(V, 8, "capture-console", "sbx-effect")
        if active:
            tile.add_css_class("selected")
        head = box(H, 8)
        image = Gtk.Image.new_from_icon_name(icon)
        image.set_pixel_size(22)
        image.add_css_class("sbx-icon")
        head.append(image)
        caption = box(V, 2)
        caption.append(label(title, "ob-value"))
        caption.append(self.treatment_status(
            self.dsp_unavailable(state) or (tr("Unavailable") if not supported else "Direct" if direct else
            tr("Controlled by Scout") if scouting and effect == "smart" else
            tr("Inactive") if state.inactive else
            _p("singular state", "Enabled in ALSA") if active and (zxr or view.ae9) else _p("singular state", "Active") if active else
            tr("Ready") if state.value else _p("effect state", "Off")), active,
        ))
        head.append(caption)
        tile.append(head)
        body = label(description, "ob-subtle")
        body.set_vexpand(True)
        body.set_valign(Gtk.Align.START)
        tile.append(body)
        slider = self.level_slider(tile, tr("Intensity ") + title, 0, level.value if level else None,
                          lambda snap, key=level_key: audio.choices_for(snap, key),
                          lambda value, key=level_key: self.request_setting(key, value),
                          focus_id=level_key, centered_readout=True,
                          read=lambda snap, key=level_key:
                          reading.value if snap.card and (reading := snap.card.settings.get(key)) else None)
        if unavailable := self.dsp_unavailable(level):
            slider.set_opacity(0)
            tile.append(label(unavailable, "ob-subtle"))
        ticks = box(H, 4)
        minimum = label("0", "meter-tick")
        minimum.set_hexpand(True)
        ticks.append(minimum)
        ticks.append(label("100", "meter-tick"))
        tile.append(ticks)
        action = Gtk.Button(label=tr("Unavailable") if not state or state.value is None else
                            tr("Disable") if state.value else tr("Enable"))
        action.add_css_class("playback-button")
        action.update_property([Gtk.AccessibleProperty.LABEL], [tr("Toggle {effect}").format(effect=title)])
        self.ui_callbacks.connect(action, "clicked", lambda _, key=toggle_key:
                       self.request_setting(key, not self.snapshot.card.settings[key].value))
        effect_widgets[toggle_key] = (title, tile, caption.get_last_child(), action)
        self.setting_widgets.append((action, toggle_key))
        tile.append(action)
        if effect == "smart":
            self.setting_control(tile, snapshot, "sbx_smart_mode", tr("Smart Volume mode"),
                                 {"Normal": tr("Normal"), "Loud": tr("Loud"), "Night": _p("Smart Volume", "Night")}, analog=True)
        if zxr and effect == "bass":
            self.detail_control(tile, snapshot, "sbx_bass_crossover", tr("X-Bass cutoff (Hz)"))
        cards.append(tile)
    count.set_label(f"{len(active_effects)} / 5 {tr("requested") if zxr or view.ae9 else tr("active")}")
    effects_grid = self.detail_grid(cards, ((970, 5), (640, 2)))
    effects_grid.add_css_class("sbx-effects")
    engine.append(effects_grid)
    if not zxr and not view.ae9:
        engine.append(label(tr("Bass is available with headphones or stereo (2.0) speakers."), "ob-subtle"))

    details = Gtk.Expander(label=tr("Processing chain and personal profiles"))
    path = box(V, 8, "capture-console")
    path.append(label(tr("Processing chain"), "ob-heading"))
    stages = [stat(tr("Input"), tr("Playback stream")),
              stat(tr("Effects"), " · ".join(active_effects) or (
                  tr("No effects selected") if enabled else tr("SBX bypassed") if master else tr("State not observed")
              )),
              self.live_stat(tr("Analog destination"), lambda snap: display_text(selected_output(snap)))]
    previous = None

    def update_effects(snap):
        nonlocal previous
        master, scout, view, direct, enabled, scouting, text = self.sbx_state(snap)
        readings = snap.card.settings if snap.card else {}
        state = (master, scout, view, tuple(readings.get(k) for k in effect_widgets),
                 audio.bass_supported(snap))
        if previous == state:
            return
        previous = state
        self.sync_treatment_status(badge, text, enabled)
        checked = (master.value if view.ae9 else enabled) if master and master.value is not None else None
        self.sync_treatment_switch(track, checked, enabled)
        (toggle.add_css_class if enabled else toggle.remove_css_class)("selected")
        toggle.update_state([Gtk.AccessibleState.PRESSED], [
            int(Gtk.AccessibleTristate.TRUE if enabled else Gtk.AccessibleTristate.FALSE)])
        active_titles = []
        for key, (title, tile, status, action) in effect_widgets.items():
            setting = readings.get(key)
            supported = bool(setting) and (view.zxr or key != "sbx_bass_switch" or audio.bass_supported(snap))
            active = supported and enabled and setting.value is True and not setting.inactive
            if active:
                active_titles.append(title)
            (tile.add_css_class if active else tile.remove_css_class)("selected")
            text = self.dsp_unavailable(setting) or (
                tr("Unavailable") if not supported else "Direct" if direct else
                tr("Controlled by Scout") if scouting and key == "sbx_smart_switch" else
                tr("Inactive") if setting.inactive else
                _p("singular state", "Enabled in ALSA") if active and (view.zxr or view.ae9) else
                _p("singular state", "Active") if active else
                tr("Ready") if setting.value else _p("effect state", "Off"))
            self.sync_treatment_status(status, text, active)
            action.set_label(tr("Unavailable") if not setting or setting.value is None else
                             tr("Disable") if setting.value else tr("Enable"))
        count.set_label(f"{len(active_titles)} / 5 {tr('requested') if view.zxr or view.ae9 else tr('active')}")
        stages[1].get_last_child().set_label(" · ".join(active_titles) or (
            tr("No effects selected") if enabled else tr("SBX bypassed") if master else tr("State not observed")))

    self.live_updates.append(update_effects)
    path.append(self.detail_grid(stages, ((620, 3),)))
    personal = box(V, 5)
    personal.append(label(tr("Current settings"), "ob-heading"))
    personal.append(self.live_stat(tr("Profile"), lambda snap: names.get(
        key, key) if (key := profile_selection(snap)[0]) else tr("Manual settings")))
    name_entry = Gtk.Entry(placeholder_text=tr("Profile name"), max_length=64)
    personal.append(name_entry)
    feedback = label("", "ob-subtle")
    save = Gtk.Button(label=tr("Save SBX profile"))
    save.add_css_class("playback-button")
    self.ui_callbacks.connect(save, "clicked", lambda *_: self.save_profile(name_entry.get_text(), feedback))
    self.capture_widgets.append((save, lambda snap: self.preferences_writable and bool(profile_selection(snap)[1])))
    personal.append(save)
    remove = Gtk.Button(label=tr("Remove personal profile"), halign=Gtk.Align.START)
    remove.add_css_class("playback-button")

    def remove_profile(_):
        selected, _ = profile_selection(self.snapshot)
        if selected not in personal_names or self.command_busy():
            return
        remaining = {name: profile for name, profile in users.items() if name != selected}
        if self.save_preference("sbx_profiles", remaining):
            self.sbx_profile_choice = None
            self.render(self.snapshot, force=True)
        else:
            feedback.set_label(tr("Could not remove the profile."))

    self.ui_callbacks.connect(remove, "clicked", remove_profile)

    def update_remove(snap):
        selected, _ = profile_selection(snap)
        remove.set_sensitive(self.preferences_writable and selected in personal_names and not self.command_busy())

    self.live_updates.append(update_remove)
    personal.append(remove)
    personal.append(feedback)
    path.append(personal)
    details.set_child(path)
    controls.append(details)
    games = panel("Profils de jeux", template=True)
    games.append(label(tr("Not yet available"), "ob-subtle"))
    return controls, engine, games


def request_profile(self, name, profile):
    changes = audio.profile_changes(self.snapshot, profile) if self.ready_target else None
    if not changes or self.command_busy():
        return
    self.sbx_profile_choice = self.ready_target, name
    if any(self.snapshot.card.settings[key].value != value for key, value in changes.items()):
        expected = {"mint_expected": audio.ae9_dsp_basis(self.snapshot)} if self.ready_target.model == "ae9" else {}
        self.queue_request(self.ready_target, profile=profile, **expected)
    else:
        for update in self.live_updates:
            update(self.snapshot)


def save_profile(self, name, feedback, *, profiles_module):
    name = name.strip()
    reserved = {"custom", *(item["name"] for item in profiles_module.BUILTIN)}
    users = self.preferences.get("sbx_profiles", {})
    users = users if isinstance(users, dict) else {}
    if not name or name in reserved or name in users or not name.isprintable():
        feedback.set_label(tr("Choose a unique profile name."))
        return
    if not self.ready_target or not self.snapshot.card:
        return
    settings = self.snapshot.card.settings
    try:
        profile = {"name": name, "fx": {
            title: [settings[f"sbx_{key}_switch"].value, settings[f"sbx_{key}_level"].value]
            for key, title in audio.SBX_EFFECTS.items()
        }, "sv_mode": settings["sbx_smart_mode"].value, "eq_on": settings["eq_switch"].value,
            "eq_preset": settings["eq_preset"].value,
            "eq": [settings[key].value for key in ("eq_pregain", *audio.EQ_BAND_KEYS)]}
    except KeyError:
        feedback.set_label(tr("Some profile controls could not be read."))
        return
    if (any(value is None for pair in profile["fx"].values() for value in pair)
            or any(value is None for value in profile["eq"])
            or any(profile[key] is None for key in ("sv_mode", "eq_on", "eq_preset"))):
        feedback.set_label(tr("Some profile controls could not be read."))
        return
    if self.save_preference("sbx_profiles", dict(users, **{name: profile})):
        self.render(self.snapshot, force=True)
        self.sbx_profile_choice = self.ready_target, name
        for update in self.live_updates:
            update(self.snapshot)
    else:
        feedback.set_label(tr("Could not save the profile."))
