# SPDX-License-Identifier: GPL-2.0-only
"""Shared translated display of technical states."""
from dataclasses import dataclass
from functools import lru_cache

import audio
from i18n import current_catalog, gettext_text as tr

RATE_SAVE_ERROR = "Enregistrement de la préférence de fréquence impossible."


@lru_cache(maxsize=1)
def _display_translations(catalog):
    # Cache only the fixed vocabulary, never text supplied by a stream.
    tr = catalog.gettext
    return {
        "Casque": tr("Headphones"), "Enceintes": tr("Speakers"),
        audio.zxr_card.ACM_DIRECT: tr("ACM Direct headphones"),
        "Carte · arrière": tr("Card · rear"),
        "ACM · avant et arrière": tr("ACM · front and rear"),
        "Liaison ACM": tr("ACM link"),
        "Micro 3,5 mm": tr("3.5 mm microphone"),
        "Casque 3,5 mm": tr("3.5 mm headphones"),
        "Casque 6,35 mm": tr("6.35 mm headphones"),
        "analogique": tr("analog"), "optique": tr("optical"),
        "Le pilote est en cours de rechargement.": tr("The driver is reloading."),
        "Plusieurs cartes Creative compatibles détectées.": tr("Multiple compatible Creative cards detected."),
        "Aucune AE-7, AE-9 ou ZxR active avec le pilote Creative.": tr(
            "No active AE-7, AE-9 or ZxR with the Creative driver."),
        "Identité de la carte Creative non confirmée.": tr("Creative card identity unconfirmed."),
        "La carte audio a changé. Nouvelle détection au prochain relevé.": tr(
            "The sound card changed. Detection will run again on the next observation."),
        "Carte détectée": tr("Card detected"),
        audio.CARD_LOST: tr("Sound card lost. A new observation is required."),
        audio.RATE_PREVIEW_CHANGED: tr("The suggestion changed. Review the new preview before authorizing it."),
        audio.RATE_AWAITING_PCM: tr("Clock set · hardware rate to be confirmed on the next playback."),
        RATE_SAVE_ERROR: tr("Could not save the sample rate preference."),
        "Carte · arrière": tr("Card · rear"),
        "Carte principale": tr("Main card"),
        "Micro / ligne": tr("Mic / line"),
        "Micro": tr("Mic"),
        "Avant G/D": tr("Front L/R"),
        "Arrière G/D": tr("Rear L/R"),
        "Centre / caisson": tr("Center / subwoofer"),
        "Centre / sub": tr("Center / sub"),
        "Arrière": tr("Rear"),
        "RCA G": tr("RCA L"),
        "RCA D": tr("RCA R"),
        "Entrée G": tr("Input L"),
        "Entrée D": tr("Input R"),
        "TOSLINK sortie": tr("TOSLINK out"),
        "TOSLINK entrée": tr("TOSLINK in"),
        "Opt. sortie": tr("Opt. out"),
        "Opt. entrée": tr("Opt. in"),
        "Avant gauche": tr("Front left"),
        "Avant droite": tr("Front right"),
        "Arrière gauche": tr("Rear left"),
        "Arrière droite": tr("Rear right"),
        "Centre": tr("Center speaker"),
        "Caisson": tr("Subwoofer"),
        "Entrée ligne RCA": tr("RCA line input"),
        "Entrée optique": tr("Optical input"),
        "Fiche détectée": tr("Plug detected"),
        "Fiche absente": tr("No plug detected"),
        "Branchement inconnu": tr("Connection unknown"),
        "Alt + Maj": tr("Alt + Shift"),
        "Ctrl + Maj": tr("Ctrl + Shift"),
        "Non remonté": tr("Not reported"),
        "Vue d’ensemble": tr("Overview"), "Lecture": tr("Playback"),
        "Enregistrement": tr("Recording"), "Mélangeur": tr("Mixer"),
        "Égaliseur": tr("Equalizer"), "Effets SBX": tr("SBX effects"),
        "Encodeur": tr("Encoder"), "Diagnostic": tr("Diagnostics"),
        "Paramètres": tr("Settings"), "Aide": tr("Help"),
        "TRAITEMENT": tr("PROCESSING"), "SYSTÈME": tr("SYSTEM"),
        "Lecture analogique": tr("Analog playback"), "Connectique": tr("Connections"),
        "Applications en lecture": tr("Playing applications"),
        "Sortie analogique": tr("Analog output"), "Chemin du signal": tr("Signal path"),
        "Format audio": tr("Audio format"), "Format de capture": tr("Capture format"),
        "Source d’enregistrement": tr("Recording source"),
        "Apparence et accessibilité": tr("Appearance and accessibility"),
        "Ouverture de session": tr("Startup"), "Carte et routage": tr("Card and routing"),
        "Sauvegarde et entretien": tr("Storage and maintenance"),
        "Apparence": tr("Appearance"), "Police de l’interface": tr("Interface font"),
        "Police du système": tr("System font"), "Animations": tr("Animations"),
        "Suivre le système": tr("Follow system"), "Réduire les animations": tr("Reduce animations"),
        "Actualisation des vumètres": tr("Meter refresh rate"),
        "Page à l’ouverture": tr("Startup page"), "Dernier onglet audio": tr("Last audio page"),
        "Clair": tr("Light"), "Sombre": tr("Dark"),
        "Configuration": tr("Configuration"), "Traitement": tr("Processing"),
        "Format et fréquence": tr("Format and rate"), "Réglages de lecture": tr("Playback settings"),
        "Réglages d’enregistrement": tr("Recording settings"),
        "Démarrage automatique indisponible.": tr("Automatic startup unavailable."),
        "Encodage temps réel": tr("Real-time encoding"),
        "Conditions de sortie": tr("Output conditions"),
        "Chemin du signal envisagé": tr("Intended signal path"),
        "Prise en charge": tr("Support"),
        "Profils d’écoute par modèle": tr("Listening profiles by model"),
        "Préréglages et sortie": tr("Presets and output"),
        "Réglages SBX": tr("SBX settings"),
        "Profils de jeux": tr("Game profiles"),
        "Raccourci clavier": tr("Keyboard shortcut"),
        "Traitements de lecture": tr("Playback processing"),
        "Disponibilité": tr("Availability"),
        "Guide d’Open Blaster": tr("Open Blaster guide"),
        "Canaux analogiques": tr("Analog channels"),
        "Retour d’écoute": tr("Monitoring"),
        "Sortie numérique S/PDIF": tr("Digital S/PDIF output"),
        "Fichier local": tr("Local file"),
        "Sortie système par défaut": tr("Default system output"),
        "Fréquence de référence PipeWire": tr("PipeWire reference rate"),
        "Non identifiée": tr("Not identified"),
        "Non confirmée": tr("Not confirmed"),
        "Non relevé": tr("Not observed"),
        "Indisponible": tr("Unavailable"),
        "Source": tr("Source"),
        "Format": tr("Format"),
        "Destination": tr("Destination"),
        "Carte": tr("Card"),
        "Port demandé": tr("Requested port"),
        "Système": tr("System"),
        "Stéréo": tr("Stereo"),
        "Son coupé": tr("Muted"),
        "Bascule en cours": tr("Switch in progress"),
        "PCM 1 · sortie non confirmée": tr("PCM 1 · output unconfirmed"),
        "Fluide · 8/s": tr("Smooth · 8/s"),
        "Standard · 4/s": tr("Standard · 4/s"),
        "Économie · 2/s": tr("Economy · 2/s"),
    }


def display_text(text):
    # Technical route values remain untouched until they reach a widget.
    if not isinstance(text, str):
        return text
    if text.startswith(audio.RATE_PCM_INCOMPLETE):
        return tr("Transition incomplete: clock set, ALSA PCM") + text[len(audio.RATE_PCM_INCOMPLETE):]
    route = text.removesuffix(" · consigne ALSA")
    if route != text and route in ("Casque", "Enceintes"):
        return tr("{output} · ALSA setting").format(output=display_text(route))
    return _display_translations(current_catalog()).get(text, text)


@dataclass(frozen=True)
class ZxrPcm0View:
    output: str
    pcm: str
    master: bool | None

    @property
    def sbx(self):
        if self.master is None:
            return tr("SBX state unknown")
        return tr("SBX enabled") if self.master else tr("SBX disabled")

    @property
    def compact(self):
        return f"{self.pcm} · {self.sbx}"

    @property
    def summary(self):
        port = tr("Output unconfirmed") if self.output == "Non confirmée" else display_text(self.output)
        return f"{port} · {self.compact}"


def zxr_pcm0_view(snapshot):
    """Report independent observations. Neither the route nor SBX proves DSP execution."""
    card, session = snapshot.card, snapshot.session
    if (not card or card.key != "zxr" or not audio.zxr_card.separate_pcms(card)
            or card.processing or audio.uses_pcm1(snapshot) or audio.requested_processing(card) == "Direct"):
        return None
    route = session.playback_route if session else None
    ready = audio.zxr_card.driver_ready(card)
    output = "Non confirmée"
    if (ready and route and route.profile_confirmed and route.profile_name and session.analog_pcm == "0"
            and session.analog_node == route.node_id
            and session.zxr_device == (route.device_id, route.device_serial, route.profile)
            and audio.zxr_processed_output(card) and route.output == card.requested_output):
        output = route.output
    pcm = tr("PCM 0 unconfirmed")
    if ready and card.pcm_confirmed:
        if card.pcm and card.pcm_endpoint == "pcm0p" and card.pcm_started:
            pcm = tr("PCM 0 active")
        elif not card.pcm and card.pcm_released:
            pcm = tr("PCM 0 idle")
    master = card.settings.get("sbx_master")
    value = master.value if ready and master and not master.inactive else None
    return ZxrPcm0View(output, pcm, value if isinstance(value, bool) else None)


def treatment_summary(snapshot):
    observed = zxr_pcm0_view(snapshot)
    return observed.summary if observed else audio.treatment_display(snapshot.card)
