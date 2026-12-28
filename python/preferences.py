# SPDX-License-Identifier: GPL-2.0-only
"""Read, validate and atomically persist local application preferences.

The caller owns policy and the in-memory state. No GTK or audio operations.
"""
import json
import logging
from pathlib import Path
from tempfile import NamedTemporaryFile

from i18n import gettext_text as tr
import rate_preferences as rates

LOG = logging.getLogger("open_blaster")


def read_preferences(path, *, themes, meter_rates, pages, scout_modifiers, scout_keys):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError(tr("Invalid preferences format"))
    for key, choices in (
        ("language", ("system", "fr", "en")), ("theme", themes), ("meter_rate", meter_rates), ("motion", ("system", "reduce")),
        ("startup", ("overview", "last")), ("last_page", pages),
        ("scout_modifiers", scout_modifiers), ("scout_key", scout_keys),
    ):
        value = data.get(key)
        if not isinstance(value, str) or value not in choices:
            data.pop(key, None)
    for key in ("scout_shortcut", "sound_applet_offer"):
        if type(data.get(key)) is not bool:
            data.pop(key, None)
    return data

def load_preferences(read):
    try:
        return read()
    except (OSError, ValueError):
        LOG.warning(tr("Could not read Open Blaster preferences."))
        return {}

def save_preference(path, read, key, value, *, card_key=None, expected=None):
    name = None
    try:
        current = read()
        if expected is not None and current.get(key, {}) != expected:
            return None
        if card_key and key == "capture_inputs":
            inputs = current.get(key)
            updated = {**current, key: {**(inputs if isinstance(inputs, dict) else {}), card_key: value}}
        else:
            updated = rates.update_card(current, card_key, key, value) if card_key else {**current, key: value}
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                delete=False) as file:
            name = Path(file.name)
            json.dump(updated, file, ensure_ascii=False, indent=2)
        name.replace(path)
    except (OSError, ValueError):
        if name:
            name.unlink(missing_ok=True)
        LOG.warning(tr("Could not save Open Blaster preferences."))
        return None
    return updated

