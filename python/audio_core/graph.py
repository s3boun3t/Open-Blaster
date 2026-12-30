# SPDX-License-Identifier: GPL-2.0-only
"""Decode the PipeWire inventory into the existing Session and route facts.

Inventory ownership and process lifetime stay with the observer and facade.
PCM facts remain live reads; wpctl fallback and the listen token are supplied
by the facade so that read contexts and existing test substitutions are kept.
"""
from collections import Counter
from dataclasses import dataclass, replace
import re
import shutil

import kit_boards as boards
from sbae9kit import ae9
from cards import ae7, ae9 as ae9_card, zxr as zxr_card
from cards.ae7 import AE7_OUTPUTS, CAPTURE_PCMS
from cards.zxr import DIRECT_PORTS, ZXR_CAPTURE_PCMS, ZXR_OUTPUTS
import rate_preferences as rates
from audio_types import (CaptureBinding, CaptureSource, CaptureTarget, Node, OpticalPath,
                         OutputRoute, PlaybackApplication, PlaybackMonitor, PlaybackRoute,
                         Session, StreamTarget, route_identity, volume_percent)
from .card_readback import pcm_directory, pcm_status_at
from . import zxr_routing


@dataclass(frozen=True)
class StreamRoute:
    serial: int | None
    title: str
    nodes: tuple[int, ...]
    destination: str
    pcm: str | None
    confirmed: bool


@dataclass(frozen=True)
class RouteReading:
    identity: tuple
    default: str | None
    default_kind: str | None
    analog: tuple | None
    optical: int | None
    streams: tuple[StreamRoute, ...]
    inventory: frozenset[int] | None

    @property
    def output(self):
        return self.default, self.default_kind, self.analog, self.optical


def route_reading(snapshot):
    """Keep only passive facts. A PipeWire node ID can be reused after a profile change."""
    card, session = snapshot.card, snapshot.session
    if not card or not session:
        return None
    identity = (card.key, card.alsa, card.pci, card.driver, snapshot.generation,
                snapshot.core_generation, snapshot.simulated)
    route = session.ae9_analog_route or session.playback_route
    if not route and session.optical_path and session.optical_path.native_model:
        route = session.optical_path.analog_route
    analog = (route.serial, route.profile, route.output) if route and route.profile_confirmed else None
    streams = []
    for app in session.applications:
        if app.system_sound:
            continue
        name, pcm = app.destination, None
        confirmed = len(app.sink_nodes) == 1
        if app.sink_nodes and app.sink_nodes == (session.analog_node,):
            confirmed = bool(analog and route.node_id == session.analog_node)
            if confirmed:
                name = route.output
            pcm = session.analog_pcm
            if card.key == "zxr" and app.serial is not None and app.running:
                confirmed = confirmed and app.serial in session.zxr_linked_streams
        elif app.sink_nodes and app.sink_nodes == (session.optical_node,):
            name = "S/PDIF"
        streams.append(StreamRoute(app.serial, app.title, app.sink_nodes, name, pcm, confirmed))
    return RouteReading(identity, session.default_sink, session.default_output, analog, session.optical_node,
                        tuple(streams), session.zxr_playback_nodes)


class RouteHistory:
    """One completed comparison per window. Intermediate reads are never baselines."""

    def __init__(self):
        self.current = self.last = self.reference = self.baseline = None

    def observe(self, snapshot):
        reading = route_reading(snapshot)
        previous = self.current
        self.current = reading
        if not reading or not previous or reading.identity != previous.identity:
            self.last = self.reference = None
            self.baseline = None
        if not reading or not reading.analog:
            # During an external profile change the sink may temporarily disappear.
            # Keep the live reading visible but never replace a confirmed departure.
            return
        if self.reference is None and self.baseline and reading.output != self.baseline.output:
            self.last = self.baseline, reading
        self.baseline = reading

    def mark(self):
        self.reference = self.current

    def compare(self):
        if self.reference and self.current:
            self.last = self.reference, self.current
        self.reference = None


def compare_routes(before, after):
    """Pair only unique serials on the same connection. Never match by title."""
    if before.identity != after.identity:
        return ()
    old = Counter(stream.serial for stream in before.streams)
    new = Counter(stream.serial for stream in after.streams)
    by_serial = {stream.serial: stream for stream in after.streams}
    rows = []
    for stream in before.streams:
        serial = stream.serial
        if serial is None or old[serial] != 1 or new[serial] > 1:
            rows.append((stream, None, "unknown"))
            continue
        current = by_serial.get(serial)
        if current is None:
            state = ("gone" if after.inventory is not None and serial not in after.inventory
                     else "missing" if after.inventory is not None else "unknown")
        elif not current.nodes:
            state = "unlinked"
        elif not stream.confirmed or not current.confirmed:
            state = "unknown"
        elif (current.nodes, current.destination, current.pcm) == (stream.nodes, stream.destination, stream.pcm):
            state = "same"
        else:
            state = "changed"
        rows.append((stream, current, state))
    for stream in after.streams:
        if stream.serial is None or old[stream.serial] != 1 or new[stream.serial] != 1:
            rows.append((None, stream, "new" if stream.serial is not None and not old[stream.serial]
                         and new[stream.serial] == 1 else "unknown"))
    return tuple(rows)


def device_params(info, *keys):
    params = info.get("params") or {}
    rows = tuple(params.get(key, []) for key in keys)
    if not all(isinstance(group, list) and all(isinstance(row, dict) for row in group) for group in rows):
        return None
    return rows


def playback_route(sink, device_info, model):
    if model == "zxr":
        outputs = ZXR_OUTPUTS
    elif model == "ae7":
        outputs = AE7_OUTPUTS
    else:
        return None
    profile_device = sink.props.get("card.profile.device")
    params = device_params(device_info, "Route", "EnumRoute", "EnumProfile", "Profile")
    if profile_device is None or params is None:
        return None
    current_routes, candidates, profiles, active_profiles = params
    if any(not isinstance(row.get(key, []), list) for row in candidates for key in ("profiles", "devices")):
        return None
    routes = [
        route for route in current_routes
        if route.get("direction") == "Output"
        and str(route.get("device")) == str(profile_device)
        and route.get("available") != "no"
    ]
    if len(routes) != 1:
        return None
    route = routes[0]
    name = route.get("name")
    profile = route.get("profile")
    if model == "zxr" and profile is None and len(active_profiles) == 1:
        # ACP's live Route can omit profile on this profile set.
        profile = active_profiles[0].get("index")
    serial = sink.props.get("object.serial")
    if not isinstance(name, str) or name not in outputs or type(profile) is not int or type(serial) is not int:
        return None
    info = route.get("info") or []
    props = route.get("props") or {}
    if (not isinstance(info, list) or not all(isinstance(value, str) for value in info[1::2])
            or not isinstance(props, dict)):
        return None
    flags = dict(zip(info[1::2], info[2::2]))
    device_id = sink.props.get("device.id")
    device_serial = (device_info.get("props") or {}).get("object.serial")
    choices = tuple(
        OutputRoute(entry["index"], entry["name"], outputs[entry["name"]])
        for entry in candidates
        if entry.get("direction") == "Output" and entry.get("available") != "no"
        and isinstance(entry.get("name"), str) and entry["name"] in outputs
        and type(entry.get("index")) is int
        and profile in (entry.get("profiles") or [])
        and profile_device in (entry.get("devices") or [])
    )
    alternate = None
    alternate_outputs = ()
    alternate_profile_name = None
    profile_name = next((p.get("name") or "" for p in profiles if p.get("index") == profile), "")
    if not isinstance(profile_name, str):
        return None
    profile_confirmed = len(active_profiles) == 1 and active_profiles[0].get("index") == profile
    if (model == "ae7" and profile_confirmed and active_profiles[0].get("name", profile_name) == profile_name
            and sum(p.get("index") == profile for p in profiles) == 1
            and sum(p.get("name") == profile_name for p in profiles) == 1):
        alternate, alternate_profile_name = ae7.alternate_profile(profile_name, profiles, candidates)
    if model == "zxr":
        direct = outputs[name] in DIRECT_PORTS
        if direct != (alsa_pcm_number(sink) == "1"):
            return None
        if profiles or direct:
            if (not profile_confirmed or not graph_index(profile) or not graph_index(profile_device)
                    or not graph_index(route.get("index"))
                    or any(not graph_index(r.index) for r in choices)
                    or sum(p.get("index") == profile for p in profiles) != 1
                    or active_profiles[0].get("name", profile_name) != profile_name
                    or len([r for r in choices if r.name == name and r.index == route.get("index")]) != 1
                    or len({r.index for r in choices}) != len(choices)
                    or len({r.output for r in choices}) != len(choices)):
                return None
            pairs = zxr_card.paired_profiles(profile_name, sink.props, direct)
            if pairs is None:
                return None
            for paired in pairs:
                peers = [p for p in profiles if p.get("name") == paired]
                if not peers or (len(peers) == 1 and peers[0].get("available") == "no"):
                    continue
                if len(peers) == 1:
                    candidate = peers[0].get("index")
                    if (graph_index(candidate) and candidate != profile
                            and sum(p.get("index") == candidate for p in profiles) == 1):
                        alternate, alternate_profile_name = candidate, paired
                break
            if alternate is not None:
                ports = [r for r in candidates if r.get("direction") == "Output"
                         and alternate in r.get("profiles", []) and r.get("available") != "no"
                         and graph_index(r.get("index")) and isinstance(r.get("name"), str)
                         and r["name"] in outputs and (outputs[r["name"]] in DIRECT_PORTS) != direct]
                alternate_outputs = tuple(outputs[r["name"]] for r in ports)
                if (len(set(alternate_outputs)) != len(ports)
                        or len({r["index"] for r in ports}) != len(ports)):
                    alternate_outputs = ()
            formats = device_params(sink.info, "Format")
            if direct and not zxr_card.direct_format(sink.props, flags, formats):
                return None
    values = props.get("channelVolumes")
    gains = None
    if (props.get("channelMap") == ["FL", "FR"] and isinstance(values, list) and len(values) == 2
            and all(type(value) in (float, int) and 0 <= value <= 10 for value in values)):
        gains = tuple(values)
    ae7_channels = ()
    if model == "ae7" and name == ae7.SPEAKERS_51:
        values, _, positions = mixer_levels(props)
        if len(positions) == 6 and set(positions) == set(ae9_card.SURROUND_CHANNELS):
            gains = values
            ae7_channels = positions
    return PlaybackRoute(
        sink.id, serial, name, profile, outputs[name],
        flags.get("route.hw-volume") == "true", flags.get("route.hw-mute") == "true",
        device_id, device_serial, profile_device, choices, alternate, route.get("index"), profile_confirmed,
        profile_name, alternate_outputs, alternate_profile_name,
        ae7_channels=ae7_channels,
    ), gains, props.get("mute")


def creative_audio_node(props):
    # The unmodified Kit has no Creative ZxR in its name fallback.
    if props.get("alsa.driver_name") or ae9.is_app_node(props) or ae9._true(props.get("node.virtual")):
        return ae9.is_our_card(props)
    return boards.model_for_props(props) is not None


def creative_node_props(node, card):
    props = node.props
    driver = str(props.get("alsa.driver_name", "")).replace("-", "_").casefold()
    if card.key == "zxr" and driver == zxr_card.DRIVER_ALIAS:
        # Accept the ZxR's ALSA driver name while retaining the kit's virtual
        # node exclusions and the actual PCI/ALSA association below.
        props = {**props, "alsa.driver_name": ae9.DRIVER}
    return props


def alsa_hardware_path(props):
    """Extract explicit card and PCM from a hardware path or known ALSA alias."""
    path = str(props.get("api.alsa.path", ""))
    return re.fullmatch(r"(?:plug)?hw:(?:CARD=)?([^,]+)(?:,(?:DEV=)?([0-9]+))?"
                        r"(?:,(?:SUBDEV=)?[0-9]+)?", path, re.I) or re.fullmatch(
                            r"front:(?:CARD=)?([^,]+)(?:,(?:DEV=)?([0-9]+))?", path, re.I)


def zxr_optical_alias(props):
    # Unlike hw:, the alias names the card but does not bind a fixed PCM.
    return props.get("api.alsa.path") == "iec958_zxr:ZxR"


def alsa_identity_matches(node, device, card, pci):
    props = node.props
    card_id = card.id.casefold()
    if any(source.get(key) not in (None, "") and str(source[key]).casefold() != card_id
           for source, key in ((props, "api.alsa.card.id"), (device, "api.alsa.card.id"),
                               (device, "alsa.id"))):
        return False
    alias = zxr_optical_alias(props)
    if alias and (card.key != "zxr" or card.id != "ZxR"
                  or props.get("media.class") != "Audio/Sink"
                  or props.get("api.alsa.pcm.stream") != "playback"
                  or props.get("device.profile.name", "optical_out") != "optical_out"
                  or node.name != f"alsa_output.pci-{pci.replace(':', '_')}.optical_out"):
        return False
    for source in (props, device):
        driver = str(source.get("alsa.driver_name", "")).replace("-", "_").casefold()
        if (source.get("device.api") not in (None, "", "alsa")
                or ae9._true(source.get("node.virtual")) or ae9._true(source.get("device.virtual"))
                or driver and driver != ae9.DRIVER and not (card.key == "zxr" and driver == zxr_card.DRIVER_ALIAS)):
            return False
        if source.get("device.bus-path") not in (None, "", f"pci-{pci}"):
            return False
        if any(source.get(key) not in (None, "") and str(source[key]) != str(card.index)
               for key in ("api.alsa.card", "alsa.card", "api.alsa.pcm.card")):
            return False
        path = alsa_hardware_path(source)
        if path and path[1].casefold() not in (card_id, str(card.index)):
            return False
        if not path and source.get("api.alsa.path") not in (None, "") and not (source is props and alias):
            return False

    number = alsa_pcm_number(node)
    if number is None or (alias and number not in ("", "4", "5")):
        return False
    parent_number = alsa_pcm_from_props(device)
    if parent_number is None or (parent_number and (number or alias) and number != parent_number):
        return False
    direction = {"Audio/Sink": "p", "Audio/Source": "c"}.get(props.get("media.class"))
    stream = {"p": "playback", "c": "capture"}.get(direction)
    if stream and ((not number and not alias) or any(
            source.get("api.alsa.pcm.stream") not in (None, "", stream) for source in (props, device))):
        return False
    if props.get("alsa.id") not in (None, "") and str(props["alsa.id"]).casefold() != card_id:
        # Some nodes publish a PCM id, distinct from the card id.
        if not number or not direction:
            return False
        info = boards._read(pcm_directory(card, f"pcm{number}{direction}") / "info")
        for field, expected in (("card", str(card.index)), ("device", number), ("id", props["alsa.id"]),
                                ("stream", stream.upper())):
            values = re.findall(rf"^{field}:(.*)$", info or "", re.M)
            if field == "stream" and not values:
                continue
            if len(values) != 1 or values[0].strip() != expected:
                return False
    return True


def hardware_audio_node(node):
    props = node.props
    return (props.get("media.class") in ("Audio/Sink", "Audio/Source")
            and not ae9.is_app_node(props) and not ae9._true(props.get("node.virtual"))
            and (props.get("device.api") == "alsa" or props.get("api.alsa.path")
                 or props.get("alsa.driver_name") or creative_audio_node(props)
                 or any(key in props for key in ("alsa.card", "api.alsa.card", "api.alsa.pcm.card"))))


def matches_card(node, devices, card, pci):
    if (not boards.confirmed(card) or not pci or not hardware_audio_node(node)
            or not creative_audio_node(creative_node_props(node, card))):
        return False
    device = devices.get(str(node.props.get("device.id")), {}).get("props") or {}
    # Require the ALSA index and the PCI address to come from the same
    # device in the graph. The name alone can be shared by unrelated nodes.
    return (str(device.get("api.alsa.card")) == str(card.index)
            and device.get("device.bus-path") == f"pci-{pci}"
            and alsa_identity_matches(node, device, card, pci))


def destination_ids(start, links, sinks):
    visited = {start}
    pending = [start]
    found = set()
    while pending:
        for target in links.get(pending.pop(), ()):
            if target in sinks:
                found.add(target)
            elif target not in visited:
                pending.append(target)
                visited.add(target)
    return tuple(sorted(found))


def object_serial(value):
    return type(value) is int and 0 < value < 2**64


def graph_index(value):
    return type(value) is int and 0 <= value < 2**31


def mixer_levels(props):
    gains = props.get("channelVolumes")
    channels = props.get("channelMap")
    valid = (isinstance(gains, list) and isinstance(channels, list)
             and 0 < len(gains) == len(channels) <= 64
             and all(type(value) in (float, int) and 0 <= value <= 10 for value in gains)
             and all(isinstance(channel, str) for channel in channels))
    mute = props.get("mute")
    return (tuple(gains) if valid else (), mute if type(mute) is bool else None,
            tuple(channels) if valid else ())


def node_mixer_props(node):
    props = (node.info.get("params") or {}).get("Props")
    if not isinstance(props, list):
        return {}
    entries = [entry for entry in props if isinstance(entry, dict)
               and ("mute" in entry or "channelVolumes" in entry)]
    return entries[0] if len(entries) == 1 else {}


def sink_volume(sink, route_gains, route_mute, *, command):
    """Skip wpctl only when Node and active ACP Route give the same stereo reading."""
    gains, muted, channels = mixer_levels(node_mixer_props(sink))
    if (channels == ("FL", "FR") and muted is not None and gains[0] == gains[1]
            and gains == route_gains and muted is route_mute):
        return volume_percent(gains), muted
    # Preserve WirePlumber's scalar semantics for asymmetric/other layouts.
    value = command("wpctl", "get-volume", str(sink.id)) or ""
    match = re.fullmatch(r"Volume:\s*([0-9]+(?:\.[0-9]+)?)(\s+\[MUTED\])?\s*", value)
    if match:
        return round(float(match[1]) * 100), bool(match[2])
    return None


def negotiated_format(node):
    formats = (node.info.get("params") or {}).get("Format") if node else None
    if not isinstance(formats, list) or len(formats) != 1 or not isinstance(formats[0], dict):
        return None, None, None
    data = formats[0]
    rate, channels, encoding = data.get("rate"), data.get("channels"), data.get("format")
    return (rate if type(rate) is int and rate > 0 else None,
            channels if type(channels) is int and channels > 0 else None,
            encoding if isinstance(encoding, str) and encoding else None)


def playback_applications(nodes, links, sinks, analog, route, topology=None, *, model="ae7", digital=None):
    playing = [node for node in nodes
               if node.props.get("media.class") == "Stream/Output/Audio"
               and (node.info.get("state") == "running" or node.id in links)]
    topology = links if topology is None else topology
    applications = []
    for node in playing:
        ids = destination_ids(node.id, links, sinks)
        destination = " / ".join(sorted(sinks[key].title for key in ids)) or "Destination non confirmée"
        serial = node.props.get("object.serial")
        volumes, muted, channels = mixer_levels(node_mixer_props(node))
        if digital and digital.passthrough and digital.optical and digital.optical[0] in ids:
            # PipeWire can retain the previous stereo mixer properties.
            volumes, muted, channels = (), None, ()
        target = None
        if (analog and route and route.profile_confirmed and object_serial(serial)
                and graph_index(node.id) and object_serial(route.serial)
                and ids == (analog.id,) and topology.get(node.id) == {analog.id}
                and (volumes or muted is not None)):
            target = StreamTarget(node.id, serial, route.serial, model=model,
                                  ae9_route=route if model == "ae9" else None)
        if (digital and digital.pcm and ids == (digital.optical[0],) and topology.get(node.id) == set(ids)
                and object_serial(serial) and graph_index(node.id) and volumes and muted is not None
                and negotiated_format(node)[2] in ("F32LE", "F32P", "S32LE", "S16LE", "S24LE")
                and node.info["params"]["Format"][0].get("mediaSubtype", "raw") == "raw"):
            target = StreamTarget(node.id, serial, digital.optical[1], model=model)
        rate, _, _ = negotiated_format(node)
        title = node.props.get("application.name") or node.title or "Flux audio"
        icon = node.props.get("application.icon-name")
        desktop = node.props.get("application.id")
        media = node.props.get("media.name")
        role = node.props.get("media.role")
        state = node.info.get("state")
        applications.append(PlaybackApplication(
            title, destination, rate, target, volumes, muted,
            icon if isinstance(icon, str) else None,
            desktop if isinstance(desktop, str) else None, ids, channels,
            media if isinstance(media, str) else None, serial if object_serial(serial) else None,
            state == "running" if isinstance(state, str) else None,
            media_role=role if isinstance(role, str) else None,
        ))
    return tuple(applications)


def default_names(entries, key):
    values = [entry.get("value") for entry in entries if isinstance(entry, dict)
              and type(entry.get("subject")) is int and entry["subject"] == 0
              and entry.get("key") == key]
    names = (value.get("name") if isinstance(value, dict) else None for value in values)
    return tuple(name if isinstance(name, str) and name and "\x00" not in name else None for name in names)


def default_node(entries, key, nodes):
    names = default_names(entries, key)
    if len(names) != 1 or names[0] is None:
        return None
    matches = [node for node in nodes if node.name == names[0]]
    return matches[0] if len(matches) == 1 else None


def stereo_links(stream, sink, links, ports):
    pair = [(ports.get(left), ports.get(right)) for source, dest, left, right in links
            if source == stream and dest == sink and graph_index(left) and graph_index(right)]
    return len(pair) == 2 and ("FL", "FL") in pair and ("FR", "FR") in pair


def ae9_mint_analog_route(sink, parent, device_info, *, upstream_output=None):
    """Read the active ACP port of PCM 0 independently of the default sink."""
    device, profile, device_serial, profile_name, _ = parent
    serial, profile_device = sink.props.get("object.serial"), sink.props.get("card.profile.device")
    if (sink.props.get("device.id") != device or alsa_pcm_number(sink) != "0"
            or not graph_index(profile_device) or not object_serial(serial)
            or not isinstance(profile_name, str) or not profile_name):
        return None
    params = device_params(device_info, "Route", "EnumRoute", "EnumProfile")
    if params is None:
        return None
    routes, candidates, profiles = params
    active = [route for route in routes
              if route.get("direction") == "Output" and route.get("device") == profile_device]
    if len(active) != 1:
        return None
    route, = active
    index, name = route.get("index"), route.get("name")
    if (not graph_index(index) or not isinstance(name, str)
            or route.get("available") == "no" or route.get("profile", profile) != profile):
        return None
    profile_names = ae9_card.ACP_STEREO + ae9_card.ACP_SURROUND
    if name == ae9_card.UPSTREAM_OUTPUT_PORT:
        # Upstream ACP exposes a single port for both hardware outputs.
        # Only the confirmed ALSA selector says where that port is playing.
        surround = profile_name in ae9_card.ACP_SURROUND
        mapping = "analog-surround-51" if surround else "analog-stereo"
        if (upstream_output not in ae9_card.PORTS.values() or profile_name not in profile_names
                or sink.props.get("device.profile.name", mapping) != mapping
                or sink.props.get("audio.channels", 6 if surround else 2) != (6 if surround else 2)
                or not isinstance(sink.name, str) or "\x00" in sink.name
                or route.get("available") not in ("yes", "unknown")
                or (surround and upstream_output != "Enceintes")):
            return None
        current = [row for row in profiles if row.get("index") == profile or row.get("name") == profile_name]
        if (len(current) != 1 or current[0].get("index") != profile
                or current[0].get("name") != profile_name
                or current[0].get("available") not in ("yes", "unknown")):
            return None
        matching = [row for row in candidates if row.get("direction") == "Output"
                    and (row.get("name") == name or row.get("index") == index)]
        if len(matching) != 1:
            return None
        port, = matching
        membership, slots = port.get("profiles"), port.get("devices")
        if (port.get("name") != name or port.get("index") != index
                or port.get("available") not in ("yes", "unknown")
                or not isinstance(membership, list) or not all(map(graph_index, membership))
                or not isinstance(slots, list) or not all(map(graph_index, slots))
                or profile not in membership or profile_device not in slots):
            return None
        alternate, alternate_name = None, None
        if upstream_output == "Enceintes":
            paired_name = profile_names[(profile_names.index(profile_name) + len(ae9_card.ACP_STEREO)) % len(profile_names)]
            paired = [row for row in profiles if row.get("name") == paired_name]
            if len(paired) == 1:
                candidate = paired[0].get("index")
                if (graph_index(candidate) and candidate != profile and candidate in membership
                        and paired[0].get("available") in ("yes", "unknown")
                        and sum(row.get("index") == candidate for row in profiles) == 1):
                    alternate, alternate_name = candidate, paired_name
        info = route.get("info", [])
        flags = dict(zip(info[1::2], info[2::2])) if (isinstance(info, list)
                and all(isinstance(item, str) for item in info[1:]) and len(info) % 2 == 1) else {}
        return PlaybackRoute(sink.id, serial, name, profile, upstream_output,
                             flags.get("route.hw-volume") == "true", flags.get("route.hw-mute") == "true",
                             device, device_serial, profile_device, alternate_profile=alternate,
                             active_index=index, profile_confirmed=True, profile_name=profile_name,
                             alternate_profile_name=alternate_name, sink_name=sink.name)
    if name not in ae9_card.ACP_PORTS:
        return None
    choices, alternate, alternate_name = (), None, None
    if profile_name in profile_names:
        choices = ae9_acp_ports(candidates, profile, profile_name, profile_device)
        if not any((choice.index, choice.name) == (index, name) for choice in choices):
            choices = ()
        current_profiles = [row for row in profiles if row.get("index") == profile or row.get("name") == profile_name]
        if (len(current_profiles) != 1 or current_profiles[0].get("index") != profile
                or current_profiles[0].get("name") != profile_name
                or current_profiles[0].get("available") not in ("yes", "unknown")):
            choices = ()
        if choices and name == "creative-ae9-speakers":
            alternate_name = profile_names[(profile_names.index(profile_name) + len(ae9_card.ACP_STEREO)) % len(profile_names)]
            paired = [row for row in profiles if row.get("name") == alternate_name]
            if len(paired) == 1 and paired[0].get("available") in ("unknown", "yes"):
                candidate_index = paired[0].get("index")
                if (graph_index(candidate_index) and candidate_index != profile
                        and sum(row.get("index") == candidate_index for row in profiles) == 1
                        and any(choice.name == name for choice in ae9_acp_ports(
                            candidates, candidate_index, alternate_name))):
                    alternate = candidate_index
    return PlaybackRoute(sink.id, serial, name, profile, ae9_card.ACP_PORTS[name], False, False,
                         device, device_serial, profile_device, choices, alternate, active_index=index,
                         profile_confirmed=True, profile_name=profile_name,
                         alternate_profile_name=alternate_name if alternate is not None else None)


def ae9_acp_ports(candidates, profile, name, slot=None):
    ports = []
    for row in candidates:
        port, membership, devices = row.get("name"), row.get("profiles"), row.get("devices")
        if (row.get("direction") != "Output" or not isinstance(port, str) or port not in ae9_card.ACP_PORTS):
            continue
        if not (isinstance(membership, list) and all(map(graph_index, membership))
                and isinstance(devices, list) and devices and all(map(graph_index, devices))):
            return ()
        if (profile in membership and (slot is None or slot in devices)
                and row.get("available") in ("yes", "unknown")):
            if not graph_index(row.get("index")) or (name in ae9_card.ACP_SURROUND and
                                                        port != "creative-ae9-speakers"):
                return ()
            ports.append(OutputRoute(row["index"], port, ae9_card.ACP_PORTS[port]))
    if len({port.index for port in ports}) == len(ports) == len({port.name for port in ports}):
        return tuple(sorted(ports, key=lambda port: port.index))
    return ()


def ae9_mint_route_levels(route, device_info):
    rows = device_params(device_info, "Route")[0]
    contents = [row.get("props") for row in rows
                if (row.get("index"), row.get("device"), row.get("direction")) ==
                (route.active_index, route.profile_device, "Output")]
    if len(contents) != 1 or not isinstance(contents[0], dict):
        return None
    gains, muted, channels = mixer_levels(contents[0])
    layout = (ae9_card.SURROUND_CHANNELS if route.profile_name in ae9_card.ACP_SURROUND
              else ae9_card.STEREO_CHANNELS if route.profile_name in ae9_card.ACP_STEREO else ())
    if layout and channels == layout and muted is not None:
        return gains, muted, channels


def ae9_playback_layout(node):
    """Recognize the raw PCM layout; channel names identify the monitor ports."""
    rate, count, encoding = negotiated_format(node)
    if (not node or not rate or count not in (2, 6)
            or encoding not in ("S32LE", "S32_LE", "S16LE", "S16_LE")):
        return None
    fmt = node.info["params"]["Format"][0]
    if fmt.get("mediaSubtype") != "raw" or fmt.get("mediaType", "audio") != "audio":
        return None
    layout = ae9_card.STEREO_CHANNELS if count == 2 else ae9_card.SURROUND_CHANNELS
    positions = fmt.get("position")
    # Stereo can also be proved by the two matching FL/FR links. Surround
    # requires the negotiated identities, including the LFE and rear channels.
    if positions is None and count == 2:
        return layout, ()
    if (isinstance(positions, list) and len(positions) == count
            and all(channel in layout for channel in positions)
            and len(set(positions)) == count):
        return layout, tuple(positions)
    return None


def ae9_graph_channels(sink, nodes, channel_links, ports, owners):
    if not sink:
        return None
    inputs = [(source, out_port, in_port) for source, dest, out_port, in_port in channel_links if dest == sink.id]
    if not inputs and sink.info.get("state") in ("idle", "suspended"):
        return ()
    qualified = ae9_playback_layout(sink)
    if sink.info.get("state") != "running" or not qualified:
        return None
    layout, _ = qualified
    streams = {n.id for n in nodes if n.props.get("media.class") == "Stream/Output/Audio"
               and n.info.get("state") == "running"}
    if not inputs or any(source not in streams or not graph_index(out_port) or not graph_index(in_port)
                         or owners.get(out_port) != source
                         or owners.get(in_port) != sink.id or ports.get(in_port) not in layout
                         for source, out_port, in_port in inputs):
        return None
    linked = {ports[in_port] for _, _, in_port in inputs}
    return tuple(channel for channel in layout if channel in linked)


def ae9_capture_readers(sources, nodes, topology, channel_links, ports, port_nodes):
    """Match each channel of our pw-record instance to its source port."""
    readers = {}
    targets = {source.target.node_id: source.target for key, source in sources.items()
               if key in ae9_card.CAPTURE_METER_RATES}
    for node in nodes:
        token = node.props.get("openblaster.capture.token")
        if (not isinstance(token, str) or not token or not
                (ae9._true(node.props.get("openblaster.meter")) or
                 ae9._true(node.props.get("openblaster.listen")))):
            continue
        upstream = {origin for origin, destinations in topology.items() if node.id in destinations}
        target = targets.get(next(iter(upstream))) if len(upstream) == 1 else None
        if (token in readers or node.props.get("media.class") != "Stream/Input/Audio"
                or not targets or upstream and not target
                or ae9._true(node.props.get("openblaster.listen")) and not all(
                    node.props.get(key) is True for key in
                    ("node.dont-fallback", "node.dont-move", "node.dont-reconnect"))):
            readers[token] = False
        elif target and target.channels and sorted(
                (ports.get(left) or "", ports.get(right) or "")
                for origin, dest, left, right in channel_links if dest == node.id
                and port_nodes.get(left) == origin == target.node_id and port_nodes.get(right) == dest
                ) == sorted((name, name) for name in target.channels) and sum(
                    dest == node.id for _, dest, _, _ in channel_links) == len(target.channels):
            readers[token] = target.node_id, target.serial
        else:
            readers[token] = None
    return tuple(sorted(readers.items()))


def mic_feedback(inputs, nodes, topology, sinks, owned_token):
    """Reject observable direct paths and clients returning mic to an output."""
    source = inputs.get("mic")
    if not source:
        return True
    origin = source.target.node_id
    if destination_ids(origin, topology, sinks):
        return True
    peers = {node.id: node for node in nodes}
    consumers = [peers[n] for n in topology.get(origin, ()) if n in peers]
    for consumer in consumers:
        if owned_token and consumer.props.get("openblaster.capture.token") == owned_token:
            continue
        client = consumer.props.get("client.id")
        pid = consumer.props.get("application.process.id")
        for node in nodes:
            if node.props.get("media.class") != "Stream/Output/Audio":
                continue
            if ((client is not None and client == node.props.get("client.id"))
                    or (pid is not None and pid == node.props.get("application.process.id"))):
                if destination_ids(node.id, topology, sinks):
                    return True
    return False


def ae9_playback_graph_monitor(node, pci, parent, nodes, channel_links, ports, owners):
    if (not node or not parent or node.props.get("device.id") != parent[0]
            or node.props.get("api.alsa.pcm.stream") != "playback"
            or node.info.get("state") != "running"):
        return None
    qualified = ae9_playback_layout(node)
    if not qualified:
        return None
    layout, positions = qualified
    rate, count, encoding = negotiated_format(node)
    serial = node.props.get("object.serial")
    if not object_serial(serial) or sum(n.props.get("object.serial") == serial for n in nodes) != 1:
        return None
    # Qualify the actual sink, including when a stereo client feeds a 5.1 mixer.
    streams = {n.id for n in nodes if n.props.get("media.class") == "Stream/Output/Audio"
               and n.info.get("state") == "running" and not ae9._true(n.props.get("openblaster.meter"))}
    incoming = [(source, out_port, in_port) for source, dest, out_port, in_port in channel_links
                if dest == node.id and source in streams]
    if not incoming or any(not graph_index(out_port) or not graph_index(in_port)
                           or owners.get(out_port) != source or owners.get(in_port) != node.id
                           or ports.get(in_port) not in layout or not ports.get(out_port)
                           for source, out_port, in_port in incoming):
        return None
    if count == 2 and not any(stereo_links(stream, node.id, channel_links, ports) for stream in streams):
        return None
    return PlaybackMonitor(pci, serial, node.name, parent[1],
                           observation=(parent, (rate, count, encoding), node.id, positions),
                           channels=layout, rate=rate)


def native_outputs(card, pci, route, analog, optical, default, sinks):
    """Observe both mappings even with an external default. Grant no mixer rights."""
    if (not route or route.name != ae9_card.UPSTREAM_OUTPUT_PORT or not route_identity(route)
            or route.profile_name.startswith("basic:") or not optical or not default
            or alsa_pcm_number(optical) != "4" or optical.props.get("audio.channels") != 2
            or not graph_index(optical.props.get("card.profile.device"))
            or optical.props["card.profile.device"] == route.profile_device):
        return None
    mapping = "analog-surround-51" if route.profile_name in ae9_card.ACP_SURROUND else "analog-stereo"
    for node, kind in ((analog, mapping), (optical, "optical_out")):
        if (node.props.get("device.id") != route.device_id
                or node.props.get("device.profile.name") != kind
                or node.props.get("api.alsa.pcm.stream") != "playback"
                or not object_serial(node.props.get("object.serial"))
                or not isinstance(node.name, str) or not node.name or "\x00" in node.name
                or sum(other.name == node.name for other in sinks.values()) != 1):
            return None
    formats = (optical.info.get("params") or {}).get("Format")
    if formats and ae9_playback_layout(optical) != (ae9_card.STEREO_CHANNELS, ae9_card.STEREO_CHANNELS):
        return None
    if optical.info.get("state") not in ("suspended", "idle", "running"):
        return None
    return OpticalPath(pci, card.id, (route.device_id, route.device_serial), route.profile, route.profile,
                       (route.node_id, route.serial, analog.name), route,
                       (optical.id, optical.props["object.serial"], optical.name),
                       default.name, False, None, native_model=card.key)


def observe_optical(card, pci, analog, optical, devices, default, sinks, *, pcm_format_at):
    if not pci or len(analog) != 1 or len(optical) > 1:
        return None, None
    source = analog[0]
    parent = source.props.get("device.id")
    info = devices.get(str(parent), {})
    serial = (info.get("props") or {}).get("object.serial")
    params = device_params(info, "Profile", "EnumProfile")
    if not graph_index(parent) or not object_serial(serial) or not params or len(params[0]) != 1:
        return None, None
    current, profiles = params[0][0], params[1]
    index = current.get("index")
    active = [p for p in profiles if p.get("index") == index]
    if not graph_index(index) or len(active) != 1:
        return None, None
    name = active[0].get("name")
    combined = zxr_card.optical_profile(name)
    matches = [p for p in profiles if p.get("name") == combined and p.get("available") != "no"]
    if (not combined or current.get("name", name) != name or len(matches) != 1
            or not graph_index(matches[0].get("index"))
            or sum(p.get("index") == matches[0]["index"] for p in profiles) != 1
            or alsa_pcm_number(source) != ("1" if "direct-stereo" in name else "0")
            or bool(optical) != (name == combined)):
        return None, None

    def identity(node):
        return node.id, node.props.get("object.serial"), node.name

    for node in [source, *optical]:
        if (node.props.get("device.id") != parent or not object_serial(identity(node)[1])
                or not isinstance(node.name, str) or not node.name or "\x00" in node.name
                or sum(n.name == node.name for n in sinks.values()) != 1
                or sum(n.props.get("object.serial") == identity(node)[1] for n in sinks.values()) != 1
                or node.props.get("api.alsa.pcm.stream") != "playback"):
            return None, None
    routed = playback_route(source, info, "zxr")
    route = routed[0] if routed else None
    digital = optical[0] if optical else None
    pcm = False
    pcm_format = levels = passthrough = None
    if digital:
        if digital.props.get("device.profile.name", "optical_out") != "optical_out":
            return None, None
        hardware = pcm_format_at(card, "pcm4p")
        encoded = pcm_format_at(card, "pcm5p")
        negotiated = negotiated_format(digital)
        closed = (None, None, True)
        pcm = (alsa_pcm_number(digital) != "5"
               and zxr_card.optical_pcm(digital, negotiated, hardware, encoded == closed))
        # The ACP node survives ALSA reopenings. Only the live format and
        # hardware state distinguish IEC958 playback from a stereo PCM.
        if (zxr_optical_alias(digital.props) and digital.info.get("state") == "running"
                and hardware == closed and encoded[2] and encoded[0] == (negotiated[0], 2)
                and re.search(r"^state:\s*RUNNING\s*$", pcm_status_at(card, "pcm5p"), re.M)):
            fmt = digital.info["params"]["Format"][0]
            if fmt.get("mediaSubtype") == "iec958":
                passthrough = "AC-3" if fmt.get("iec958Codec") == "AC3" else "IEC958"
        if pcm and digital.info.get("state") == "running":
            pcm = bool(re.search(r"^state:\s*RUNNING\s*$", pcm_status_at(card, "pcm4p"), re.M))
        if pcm:
            pcm_format = hardware[1]
            props = node_mixer_props(digital)
            levels = zxr_card.optical_levels(digital, props, *mixer_levels(props))
    return OpticalPath(pci, card.id, (parent, serial), index, matches[0]["index"], identity(source), route,
                       identity(digital) if digital else None, default.name if default else "", pcm, pcm_format,
                       passthrough=passthrough), levels


def zxr_test_levels(sink, device, route):
    """Keep the exact stereo gains for consent. A scalar wpctl result cannot prove either channel."""
    gains = stereo_test_gains(sink)
    if not gains:
        return ()
    routes = device_params(device, "Route")[0]
    active = [r for r in routes if r.get("direction") == "Output" and r.get("index") == route.active_index
              and r.get("name") == route.name and str(r.get("device")) == str(route.profile_device)]
    if len(active) != 1 or not isinstance(active[0].get("props"), dict):
        return ()
    port = active[0]["props"]
    if port.get("mute") is not False:
        return ()
    route_gains = ()
    if "channelVolumes" in port or "channelMap" in port:
        route_gains, _, channel_map = mixer_levels(port)
        if channel_map != ("FL", "FR") or not all(0 < v <= 1 for v in route_gains):
            return ()
    return gains + route_gains


def stereo_test_gains(node):
    return test_gains(node, ("FL", "FR"))


def test_gains(node, layout):
    props = node_mixer_props(node)
    gains, muted, order = mixer_levels(props)
    soft = props.get("softVolumes")
    if (order != layout or muted is not False or props.get("softMute") is not False
            or not isinstance(soft, list) or len(soft) != len(layout)):
        return ()
    values = gains + tuple(soft)
    if not all(type(v) in (float, int) and 0 < v <= 1 for v in values):
        return ()
    return values


def zxr_test_stream(token, nodes, channel_links, counts, sink, ports):
    """Identify both active links and reject any extra destination, including paused links."""
    sources = [n for n in nodes if n.props.get("openblaster.test.token") == token]
    if not sink or len(sources) != 1:
        return ()
    source = sources[0]
    serial = source.props.get("object.serial")
    gains = stereo_test_gains(source)
    if (not gains or negotiated_format(source) != (48000, 2, "S16LE")
            or ae9_playback_layout(source) != (("FL", "FR"), ("FL", "FR"))
            or not object_serial(serial) or sum(n.props.get("object.serial") == serial for n in nodes) != 1
            or counts.get(source.id) != 2
            or source.props.get("stream.dont-remix") is not True):
        return ()
    links = [(ports.get(out_port), out_port, in_port) for src, dst, out_port, in_port in channel_links
             if src == source.id and dst == sink.id and graph_index(out_port) and graph_index(in_port)
             and ports.get(out_port) in ("FL", "FR")]
    if len(links) != 2:
        return ()
    return source.id, serial, tuple(sorted(links)), gains


def decode_session(objects, card=None, pci=None, *, sink_volume, observe_optical, test_token, upstream_output=None):
    nodes, devices, links, topology = [], {}, {}, {}
    ports, channel_links, port_nodes = {}, [], {}
    token = test_token()
    test_counts = {}
    defaults = []
    clock = {}
    settings_objects = 0
    clock_ambiguous = False
    wireplumber_seen = False
    wireplumber_versions = set()
    ids = set()
    for obj in objects:
        if not isinstance(obj, dict) or not graph_index(obj.get("id")) or not isinstance(obj.get("type"), str):
            return None
        ident = obj["id"]
        if ident in ids:
            return None
        ids.add(ident)
        info = obj.get("info")
        if info is None:
            info = {}
        if not isinstance(info, dict):
            return None
        props, params = info.get("props"), info.get("params")
        if ((props is not None and not isinstance(props, dict))
                or (params is not None and not isinstance(params, dict))):
            return None
        props = props or {}
        kind = obj["type"].rsplit(":", 1)[-1]
        if kind == "Device":
            devices[str(obj["id"])] = info
        elif kind == "Node":
            nodes.append(Node(obj["id"], props, info))
        elif kind == "Link":
            output, input_ = info.get("output-node-id"), info.get("input-node-id")
            if not graph_index(output) or not graph_index(input_):
                return None
            topology.setdefault(output, set()).add(input_)
            if token:
                test_counts[output] = test_counts.get(output, 0) + 1
            if info.get("state") == "active":
                links.setdefault(output, set()).add(input_)
                if card:
                    channel_links.append((output, input_, info.get("output-port-id"), info.get("input-port-id")))
        elif kind == "Port" and card:
            ports[ident] = props.get("audio.channel")
            port_nodes[ident] = props.get("node.id")
        elif kind == "Client" and props.get("application.process.binary") == "wireplumber":
            wireplumber_seen = True
            version = props.get("application.version")
            wireplumber_versions.add(version if isinstance(version, str) else None)
        elif kind == "Metadata":
            metadata_props = obj.get("props")
            if metadata_props is not None and not isinstance(metadata_props, dict):
                return None
            name = (metadata_props or {}).get("metadata.name")
            entries = obj.get("metadata")
            entries = entries if isinstance(entries, list) else ()
            if name == "default":
                defaults.append(entries)
            elif name == "settings":
                settings_objects += 1
                for entry in entries:
                    if not isinstance(entry, dict) or type(entry.get("subject")) is not int or entry["subject"] != 0:
                        continue
                    key = entry.get("key")
                    if key in (
                        "clock.rate", "clock.force-rate", "clock.force-quantum", "clock.allowed-rates",
                        "clock.min-quantum", "clock.max-quantum", "clock.quantum"):
                        clock_ambiguous |= key in clock
                        clock[key] = entry.get("value")

    # Do not traverse an absent intermediate node to infer a destination.
    node_ids = {node.id for node in nodes}
    links = {source: targets & node_ids for source, targets in links.items() if source in node_ids}
    sinks = {n.id: n for n in nodes if n.props.get("media.class") == "Audio/Sink"}
    entries = defaults[0] if len(defaults) == 1 else ()
    default_sink = default_node(entries, "default.audio.sink", sinks.values())
    default_input = default_node(entries, "default.audio.source",
                                 (n for n in nodes if n.props.get("media.class") == "Audio/Source"))
    default = default_sink.title if default_sink else None
    if card is None:
        return Session(default, None, None, None, ())
    parents = [(int(ident), info) for ident, info in devices.items()
               if pci and (info.get("props") or {}).get("device.bus-path") == f"pci-{pci}"]
    if len(parents) > 1:
        return Session(default, None, None, None, ())
    serials = set()
    for node in nodes:
        serial = node.props.get("object.serial")
        if object_serial(serial):
            if serial in serials:
                return Session(default, None, None, None, ())
            serials.add(serial)
    # A sibling PCM with conflicting identity cannot leave the other
    # controls armed. Unrelated or virtual nodes do not vote on this card.
    owned = []
    for node in nodes:
        if matches_card(node, devices, card, pci):
            owned.append(node)
            continue
        parent = devices.get(str(node.props.get("device.id")), {}).get("props") or {}
        if (pci and parent.get("device.bus-path") == f"pci-{pci}"
                and hardware_audio_node(node)):
            return Session(default, None, None, None, ())
    ae7_device = zxr_device = zxr_profile_name = None
    if card.key in ("ae7", "zxr") and pci and wireplumber_seen:
        if len(parents) == 1:
            ident, info = parents[0]
            props = info.get("props") or {}
            serial = props.get("object.serial")
            if (str(props.get("api.alsa.card")) == str(card.index) and object_serial(serial)
                    and alsa_identity_matches(Node(ident, {}, {}), props, card, pci)):
                params = device_params(info, "Profile")
                profile = params[0][0].get("index") if params and len(params[0]) == 1 else None
                if card.key == "ae7":
                    ae7_device = ident, serial, profile if graph_index(profile) else None
                else:
                    zxr_device = ident, serial, profile if graph_index(profile) else None
                if card.key == "zxr" and graph_index(profile):
                    name = params[0][0].get("name")
                    if isinstance(name, str) and name:
                        zxr_profile_name = name
    analog = [n for n in owned if n.id in sinks
              and (alsa_pcm_number(n) in ("0", "1") if card.key == "zxr"
                   else alsa_pcm_number(n) == "0" and ae9.output_kind(n.props) == "main")]
    primary_input = [
        n for n in owned if n.props.get("media.class") == "Audio/Source"
        and ae9.input_kind(n.props) == "mic"
        and alsa_pcm_number(n) == "0"
    ]
    if card.key == "zxr":
        sink = zxr_card.analog_sink(analog, default_sink)
    else:
        sink = analog[0] if len(analog) == 1 else None
    route = gains = route_mute = None
    native_route = None
    if (ae7_device and sink and upstream_output and graph_index(ae7_device[2])
            and sink.props.get("api.alsa.pcm.stream") == "playback"):
        ident, serial, profile = ae7_device
        info = devices[str(ident)]
        name = info["params"]["Profile"][0].get("name")
        candidate = ae9_mint_analog_route(sink, (ident, profile, serial, name, ()), info,
                                          upstream_output=upstream_output)
        if candidate and candidate.name == ae9_card.UPSTREAM_OUTPUT_PORT:
            native_route = candidate
    rca_mute_available = False
    if (sink and sink is default_sink and (card.key == "ae7"
            or card.key == "zxr" and len(analog) == 1
            and sum(n.props.get("object.serial") == sink.props.get("object.serial") for n in nodes) == 1
            and sink.props.get("api.alsa.pcm.stream", "playback") == "playback")):
        if native_route:
            route = native_route
            levels = ae9_mint_route_levels(route, devices[str(route.device_id)])
            if levels:
                gains, route_mute, positions = levels
                if len(positions) == 6:
                    route = replace(route, ae7_channels=positions)
        else:
            routed = playback_route(sink, devices[str(sink.props["device.id"])], card.key)
            if routed:
                route, gains, route_mute = routed
    if card.key == "zxr" and sink and alsa_pcm_number(sink) == "1":
        props = node_mixer_props(sink)
        gains, mute, positions = mixer_levels(props)
        if not route or positions != ("FL", "FR") or not route_identity(route):
            route = gains = volume = None
        else:
            gains, volume, rca_mute_available = zxr_card.software_level(props, gains, mute, route_mute)
    elif card.key == "ae9":
        # A confirmed ACP route supplies the authoritative levels below.
        volume = None
    else:
        volume = sink_volume(sink, gains, route_mute) if sink else None
    node_rate, channels, node_format = negotiated_format(sink)
    ae7_surround = None
    if card.key == "ae7":
        if route and ae7.speaker_channels(route) == 6:
            if (route.ae7_channels and type(route_mute) is bool
                    and route_identity(route) and sink.props.get("audio.channels", channels) == 6
                    and channels in (None, 6)):
                ae7_surround = gains
                volume = volume_percent(gains), route_mute
            gains = None
        else:
            volume = ae7.playback_volume(volume, gains)
    optical_pcm = {"ae9": ae9_card.OPTICAL_PCM, "zxr": 4}.get(card.key)
    if optical_pcm is None:
        optical_nodes = [n for n in owned if n.id in sinks and ae9.output_kind(n.props) == "optical_out"]
    elif pcm_directory(card, f"pcm{optical_pcm}p").is_dir():
        optical_nodes = [n for n in owned if n.id in sinks and (
            alsa_pcm_number(n) == str(optical_pcm) or zxr_optical_alias(n.props))]
    else:
        optical_nodes = []
    optical = optical_nodes[0] if len(optical_nodes) == 1 else None
    path, soft = (observe_optical(card, pci, analog, optical_nodes, devices, default_sink, sinks)
                  if card.key == "zxr" else (None, None))
    if optical and zxr_optical_alias(optical.props) and not path:
        optical = None
    optical_rate, _, optical_format = negotiated_format(optical)
    if path and path.passthrough:
        optical_format = path.passthrough
    optical_silent = False
    if soft:
        optical_silent = soft.mute or soft.soft_mute or not any(soft.software + soft.advertised)
    elif optical and not (path and path.passthrough):
        optical_gains, optical_muted, _ = mixer_levels(node_mixer_props(optical))
        optical_silent = optical_muted is True or bool(optical_gains and not any(optical_gains))
    default_output = ("analogique" if sink and sink is default_sink else
                      "optique" if optical and optical is default_sink
                      else None)
    monitor = None
    ae9_optical_monitor = None
    if route and pci and shutil.which("pw-record"):
        monitor = PlaybackMonitor(pci, route.serial, route.name, route.profile)
        if card.key == "ae7" and (ae7.speaker_channels(route) == 6 or channels == 6):
            layout = ae9_playback_layout(sink)
            monitor = None
            if (ae7.speaker_channels(route) == 6 and route_identity(route) and layout and channels == 6
                    and sink.props.get("audio.channels", 6) == 6):
                monitor = PlaybackMonitor(pci, route.serial, route.name, route.profile,
                                          channels=layout[0], rate=node_rate, observation=layout[1])
    activity = bool(sink and sink.info.get("state") == "running"
                    and any(sink.id in targets for targets in links.values()))
    inputs = capture_sources(card, pci, owned, devices, nodes)
    capture_clients = {n.id for n in nodes if n.props.get("media.class") == "Stream/Input/Audio"
                       and not ae9._true(n.props.get("openblaster.meter"))
                       and (card.key != "ae9" or n.info.get("state") == "running")}
    if card.key == "ae9":
        parent = None
        if len(parents) == 1:
            ident, info = parents[0]
            params = device_params(info, "Profile")
            profile = params[0][0].get("index") if params and len(params[0]) == 1 else None
            serial = (info.get("props") or {}).get("object.serial")
            if graph_index(profile) and object_serial(serial):
                routes = device_params(info, "Route")
                if routes:
                    # Exclude mutable gains from the identity of the active routes.
                    paths = tuple((r.get("index"), r.get("device"), r.get("name"), r.get("direction"))
                                  for r in routes[0])
                    parent = ident, profile, serial, params[0][0].get("name"), paths
        for output, input_, left, right in channel_links:
            for port, owner in ((left, output), (right, input_)):
                if graph_index(port) and port_nodes.get(port) not in (None, owner):
                    ports[port] = None
        if not parent:
            capture_clients.clear()
        if parent:
            monitor = ae9_playback_graph_monitor(sink, pci, parent, nodes, channel_links, ports, port_nodes)
            ae9_optical_monitor = ae9_playback_graph_monitor(optical, pci, parent, nodes, channel_links, ports, port_nodes)
    ae9_analog_route = (ae9_mint_analog_route(sink, parent, devices[str(parent[0])],
                                            upstream_output=upstream_output)
                        if card.key == "ae9" and parent and sink else None)
    ae9_levels = None
    if ae9_analog_route:
        ae9_levels = ae9_mint_route_levels(ae9_analog_route, devices[str(parent[0])])
        if ae9_levels:
            volume = volume_percent(ae9_levels[0]), ae9_levels[1]
    if card.key == "ae9" and ae9_levels is None and sink:
        volume = sink_volume(sink, gains, route_mute)
    # A pinned analog application can remain active after the default moved.
    app_route = route or ae9_analog_route or (path.analog_route if path and path.optical else None)
    applications = playback_applications(nodes, links, sinks, sink, app_route, topology,
                                         model=card.key, digital=path)
    if card.key in ("ae7", "ae9") and wireplumber_seen:
        path = native_outputs(card, pci, native_route or ae9_analog_route, sink, optical, default_sink, sinks)
    default_capture = next((key for key, source in inputs.items()
                            if default_input and source.target.node_id == default_input.id), None)
    if card.key == "ae9":
        default_id = (default_input.id, default_input.props.get("object.serial")) if default_input else None
        for key, source in inputs.items():
            observation = parent, default_id
            inputs[key] = replace(source, target=replace(source.target, observation=observation))
    if clock_ambiguous or settings_objects != 1:
        clock.clear()
    playback_nodes = None
    if card.key == "zxr":
        serials = [node.props.get("object.serial") for node in nodes
                   if node.props.get("media.class") == "Stream/Output/Audio"]
        if all(map(object_serial, serials)) and len(set(serials)) == len(serials):
            playback_nodes = frozenset(serials)
    linked_streams = ()
    dbpro_links = ()
    test_levels = test_stream = ()
    test_format = False
    if card.key == "zxr" and sink:
        if route:
            test_levels = zxr_test_levels(sink, devices[str(route.device_id)], route)
            test_format = (sink.info.get("state") == "running"
                           and ae9_playback_layout(sink) == (("FL", "FR"), ("FL", "FR")))
            if token:
                test_stream = zxr_test_stream(token, nodes, channel_links, test_counts, sink, ports)
        linked_streams = tuple(
            app.serial for app in applications if app.serial is not None and app.sink_nodes == (sink.id,)
            and any(topology.get(node.id) == {sink.id}
                    and node.props.get("object.serial") == app.serial
                    and stereo_links(node.id, sink.id, channel_links, ports) for node in nodes)
        )
    if card.key == "zxr":
        running_clients = {n.id for n in nodes if n.id in capture_clients and n.info.get("state") == "running"}
        dbpro_links = tuple((output, input_, left, right) for output, input_, left, right in channel_links
                            if input_ in running_clients and port_nodes.get(left) == output
                            and port_nodes.get(right) == input_)
    speaker_output = speaker_stream = ()
    test_channels = test_links(token, sink, nodes, channel_links, topology, ports, port_nodes)
    if card.key in ("ae7", "ae9") and sink:
        layout = (ae9_card.SURROUND_CHANNELS if (channels or sink.props.get("audio.channels")) == 6
                  else ae9_card.STEREO_CHANNELS)
        speaker_output = test_gains(sink, layout)
        if token and test_channels == tuple(sorted(layout)):
            source = next(n for n in nodes if n.props.get("openblaster.test.token") == token)
            serial = source.props.get("object.serial")
            levels = test_gains(source, layout)
            if (levels and object_serial(serial) and test_counts.get(source.id) == len(layout)
                    and source.props.get("stream.dont-remix") is True
                    and negotiated_format(source) == (48000, len(layout), "S16LE")
                    and ae9_playback_layout(source) == (layout, layout)):
                pairs = tuple(sorted((left, right) for src, _, left, right in channel_links if src == source.id))
                speaker_stream = source.id, serial, pairs, levels
    return Session(
        default, sink.title if sink else None, volume,
        primary_input[0].title if len(primary_input) == 1 else None,
        tuple((app.title, app.destination) for app in applications), route,
        (channels or sink.props.get("audio.channels")) if sink else None,
        node_format, node_rate, optical.title if optical else None, gains,
        inputs, applications, monitor, activity, default_capture,
        next((clock[key] for key in ("clock.force-rate", "clock.rate")
              if type(clock.get(key)) is int and clock[key] > 0), None),
        default_output, wireplumber_seen, sink.id if sink else None,
        optical.id if optical else None, optical_rate, optical_format, rates.graph_clock(clock), linked_streams,
        optical_path=path, optical_levels=soft,
        wireplumber_version=next(iter(wireplumber_versions)) if len(wireplumber_versions) == 1 else None,
        zxr_routing_identity=bool(zxr_device and sink and sink.props.get("device.id") == zxr_device[0]
                                  and zxr_routing.matches_device(pci, devices[str(zxr_device[0])]["props"], sink.props)),
        ae9_capture_readers=(ae9_capture_readers(inputs, nodes, topology, channel_links, ports, port_nodes)
                             if card.key == "ae9" else ()),
        ae9_optical_monitor=ae9_optical_monitor,
        ae9_analog_route=ae9_analog_route,
        ae9_route_levels=ae9_levels,
        ae7_surround=ae7_surround,
        ae7_device=ae7_device,
        ae9_device=((parent[0], parent[2], parent[1], parent[3]) if card.key == "ae9" and parent else None),
        zxr_test_levels=test_levels, zxr_test_format=test_format, zxr_test_stream=test_stream,
        ae9_test_links=test_channels, speaker_test_output=speaker_output, speaker_test_stream=speaker_stream,
        ae9_mic_feedback=mic_feedback(inputs, nodes, topology, sinks, token) if card.key == "ae9" else False,
        ae9_analog_channels=(ae9_graph_channels(sink, nodes, channel_links, ports, port_nodes)
                             if card.key == "ae9" else None),
        ae9_defaults=(tuple(default_names(entries, key) for key in (
            "default.audio.sink", "default.audio.source", "default.configured.audio.source"))
            if card.key == "ae9" and len(defaults) == 1 else ()),
        zxr_device=zxr_device, zxr_playback_nodes=playback_nodes,
        zxr_profile_name=zxr_profile_name,
        configured_sinks=(default_names(entries, "default.configured.audio.sink") if len(defaults) <= 1 else (None,)),
        rca_mute_available=rca_mute_available,
        analog_pcm=alsa_pcm_number(sink) if sink and card.key == "zxr" else None,
        optical_running=bool(optical and optical.info.get("state") == "running"),
        optical_silent=optical_silent,
        capture_apps=(tuple(ae9_capture_apps(inputs, nodes, capture_clients, links, topology,
                                            writable=card.key == "ae9"))
                      if card.key in ("ae9", "zxr") else ()),
        capture_client_nodes=tuple(sorted(source.target.node_id for source in inputs.values()
                                          if links.get(source.target.node_id, set()) & capture_clients)),
        capture_stereo_nodes=tuple(sorted(source.target.node_id for source in inputs.values() if any(
            stereo_links(source.target.node_id, client,
                         dbpro_links if card.key == "zxr" and source.target.source in ("line", "optical")
                         else channel_links, ports)
            for client in links.get(source.target.node_id, set()) & capture_clients))),
    )


def ae9_capture_apps(inputs, nodes, clients, links, topology, *, writable=True):
    """Client levels belong to the stream. Never retarget it on a default change."""
    for node in nodes:
        if node.id not in clients:
            continue
        origins = {src for src, destinations in topology.items() if node.id in destinations}
        sources = [s for s in inputs.values() if node.id in links.get(s.target.node_id, ())]
        if not sources:
            continue
        gains, mute, channels = mixer_levels(node_mixer_props(node))
        serial = node.props.get("object.serial")
        source = sources[0].target
        target = None
        if (writable and origins == {source.node_id} and source.binding and object_serial(serial)
                and sum(n.props.get("object.serial") == serial for n in nodes) == 1
                and graph_index(node.id) and (gains or mute is not None)):
            target = StreamTarget(node.id, serial, source.serial, model="ae9", capture=source)
        yield PlaybackApplication(node.props.get("application.name") or node.title,
                                  " / ".join(s.title for s in sources), negotiated_format(node)[0],
                                  target, gains, mute, channels=channels, serial=serial)


def capture_binding(node, devices, key, *, ae9_input=False):
    device_id = node.props.get("device.id")
    slot = node.props.get("card.profile.device")
    device = devices.get(str(device_id), {})
    serial = (device.get("props") or {}).get("object.serial")
    params = device_params(device, "Profile", "Route")
    if params is None:
        return None, {}
    profiles, input_routes = params
    profile = profiles[0].get("index") if len(profiles) == 1 else None
    if not object_serial(serial) or not all(map(graph_index, (device_id, profile, slot))):
        return None, {}
    routes = [route for route in input_routes
              if route.get("direction") == "Input" and route.get("device") == slot]
    if not routes and (key == "what_u_hear" or ae9_input and key != "mic"):
        return CaptureBinding(device_id, serial, profile, slot, None, None), node_mixer_props(node)
    if len(routes) == 1:
        route = routes[0]
        index, name = route.get("index"), route.get("name")
        props = route.get("props") or {}
        # The ACP microphone and the independent mix capture must never share a write.
        if (graph_index(index) and isinstance(name, str) and isinstance(props, dict)
                and (name == "analog-input") == (key == "mic")
                and (route.get("profile") is None or route["profile"] == profile)):
            return CaptureBinding(device_id, serial, profile, slot, index, name), props
    return None, {}


def alsa_pcm_number(node):
    return alsa_pcm_from_props(node.props)


def alsa_pcm_from_props(props):
    """Return the PCM number, an empty string if absent, or None on conflict."""
    path = alsa_hardware_path(props)
    numbers = {str(value) for value in (props.get("api.alsa.pcm.device"),
                                       props.get("alsa.device"), path[2] if path else None)
               if value not in (None, "")}
    if not numbers:
        return ""
    if len(numbers) == 1 and (number := next(iter(numbers))).isascii() and number.isdecimal():
        return number
    return None


def zxr_stereo_mix(node, devices, all_nodes):
    props = node.props
    device = devices.get(str(props.get("device.id")), {})
    profiles = device_params(device, "Profile")
    if not profiles or len(profiles[0]) != 1:
        return False
    profile = profiles[0][0]
    if (not graph_index(profile.get("index"))
            or not zxr_card.stereo_mix_profile(profile, node)
            or sum(n.props.get("object.serial") == props["object.serial"] for n in all_nodes) != 1):
        return False
    params = device_params(node.info, "Format", "Props")
    if not params:
        return False
    formats, controls = params
    observed = negotiated_format(node) if formats else None
    return zxr_card.stereo_mix_format(props, formats, controls, observed)


def zxr_dbpro_meter_binding(node, devices, key, all_nodes):
    """Keep the optical binding across idle periods. Only raw stereo may run."""
    mapping = {"line": "rear_line_in", "optical": "optical_in"}[key]
    props = node.props
    device = devices.get(str(props.get("device.id")), {})
    profiles = device_params(device, "Profile")
    formats = device_params(node.info, "Format")
    if (not profiles or len(profiles[0]) != 1
            or profiles[0][0].get("name") not in (f"input:{mapping}", f"output:stereo-fallback+input:{mapping}")
            or props.get("device.profile.name") != mapping
            or props.get("api.alsa.pcm.stream") != "capture"
            or not formats
            or sum(n.props.get("object.serial") == props.get("object.serial") for n in all_nodes) != 1):
        return None
    # PipeWire may publish the running state before Format. Retain identity
    # only: without a negotiated format neither reader nor writer can start.
    pending = key == "optical" and not formats[0]
    if not pending and (len(formats[0]) != 1 or formats[0][0].get("mediaSubtype") != "raw"
                     or formats[0][0].get("position") != ["FL", "FR"]
                     or negotiated_format(node) != (48000, 2, "S32LE")):
        return None
    binding, _ = capture_binding(node, devices, key, ae9_input=True)
    return binding


def zxr_node_binding(node, devices, all_nodes, key):
    """Admit only an independent stereo capture node, never an ACP route."""
    mapping = {"what_u_hear": "what_u_hear", "optical": "optical_in"}[key]
    binding, props = capture_binding(node, devices, key, ae9_input=True)
    if (not binding or binding.route is not None or not isinstance(node.name, str) or not node.name.strip()
            or node.props.get("device.profile.name") != mapping
            or node.props.get("audio.channels") != 2
            or node.props.get("audio.position") not in (None, "FL,FR", "[ FL, FR ]", ["FL", "FR"])
            or sum(n.name == node.name for n in all_nodes) != 1
            or sum(str(n.props.get("device.id")) == str(binding.device_id)
                   and str(n.props.get("card.profile.device")) == str(binding.slot) for n in all_nodes) != 1):
        return None
    routes = devices[str(binding.device_id)]["params"].get("Route")
    if routes is None or any(str(route.get("device")) == str(binding.slot) for route in routes):
        return None
    gains, muted, channels = mixer_levels(props)
    # The independent software stage stays at unity when channelVolumes changes.
    soft = props.get("softVolumes")
    if (channels != ("FL", "FR") or muted is None or max(gains) > 1
            or props.get("softMute") is not False
            or not isinstance(soft, list) or not all(type(v) in (float, int) for v in soft)
            or soft != [1., 1.]):
        return None
    formats = node.info["params"].get("Format")
    if formats and (len(formats) != 1 or formats[0].get("mediaType", "audio") != "audio"
                    or formats[0].get("mediaSubtype") != "raw"
                    or formats[0].get("format") != "S32LE" or formats[0].get("position") != ["FL", "FR"]):
        return None
    return binding


def capture_sources(card, pci, nodes, devices, all_nodes):
    if card.key not in ("ae7", "zxr", "ae9") or not pci:
        return {}
    sources = {}
    pcms = {"zxr": ZXR_CAPTURE_PCMS, "ae7": CAPTURE_PCMS, "ae9": ae9_card.CAPTURE_PCMS}[card.key]
    bound_sources = {"zxr": zxr_card.BOUND_CAPTURE_SOURCES, "ae7": ae7.BOUND_CAPTURE_SOURCES}.get(card.key, ())
    for key, device in pcms.items():
        if card.key != "ae7" and not pcm_directory(card, f"pcm{device}c").is_dir():
            continue
        matches = [
            node for node in nodes if node.props.get("media.class") == "Audio/Source"
            and node.props.get("api.alsa.pcm.stream", "capture" if card.key != "ae7" else None) == "capture"
            and alsa_pcm_number(node) == str(device)
            and (card.key != "ae7" or ae9.input_kind(node.props) == key)
        ]
        if len(matches) != 1:
            continue
        node = matches[0]
        serial = node.props.get("object.serial")
        if not graph_index(node.id) or not object_serial(serial):
            continue
        if card.key in ("ae9", "zxr") and sum(other.props.get("object.serial") == serial for other in all_nodes) != 1:
            continue
        if card.key == "ae9":
            binding, props = capture_binding(node, devices, key, ae9_input=True)
        else:
            binding, props = capture_binding(node, devices, key) if key in bound_sources else (None, {})
        node_props = node_mixer_props(node)
        gains, muted, channels = mixer_levels(props if binding else node_props)
        if card.key == "zxr" and key in ("line", "optical"):
            binding = zxr_dbpro_meter_binding(node, devices, key, all_nodes)
        mix = card.key == "zxr" and key == "what_u_hear" and zxr_stereo_mix(node, devices, all_nodes)
        writable = None
        if mix or (card.key == "zxr" and key == "optical" and binding):
            writable = zxr_node_binding(node, devices, all_nodes, key)
            if mix:
                binding = writable
        target = CaptureTarget(card.id, pci, key, node.id, serial, binding=binding, model=card.key)
        if writable:
            target = replace(target, name=node.name)
        if card.key == "ae9":
            # ACP can expose a six-position map with only two gain values.
            # The PCM map and gain capabilities are independent.
            raw_map = node_props.get("channelMap")
            positions = tuple(raw_map) if isinstance(raw_map, list) else ()
            layout = ae9_playback_layout(node)
            formats = (node.info.get("params") or {}).get("Format")
            if formats:
                positions = (layout[1] or layout[0]) if layout else ()
                if (not layout and isinstance(formats, list) and len(formats) == 1
                        and isinstance(formats[0], dict) and "position" not in formats[0]
                        and formats[0].get("mediaSubtype", "raw") == "raw"
                        and negotiated_format(node)[1:] in ((2, "S32LE"), (2, "S32_LE"))):
                    positions = ae9_card.STEREO_CHANNELS
            elif not positions and node.props.get("audio.channels", 2) == 2:
                positions = ae9_card.STEREO_CHANNELS
            if positions != ae9_card.STEREO_CHANNELS and not (
                    key == "what_u_hear" and len(positions) == 6 and
                    all(isinstance(name, str) for name in positions)
                    and set(positions) == set(ae9_card.SURROUND_CHANNELS)):
                positions = ()
            unique = sum(other.name == node.name for other in all_nodes) == 1
            target = replace(target, channels=positions, name=node.name if unique else "")
        sources[key] = CaptureSource(
            target, node.title,
            node.info.get("state", ""), gains or None, muted, channels,
            negotiated_format(node) if card.key != "ae7" else (None, None, None),
            stereo_mix=mix,
        )
    return sources


def test_links(token, sink, nodes, channel_links, topology, ports, owners):
    if not token or not sink:
        return ()
    matches = [n for n in nodes if n.props.get("openblaster.test.token") == token]
    if len(matches) != 1:
        return ()
    source = matches[0]
    if (source.info.get("state") != "running" or topology.get(source.id) != {sink.id}
            or source.props.get("media.class") != "Stream/Output/Audio"
            or not all(source.props.get(key) is True for key in
                       ("node.dont-fallback", "node.dont-move", "node.dont-reconnect"))):
        return ()
    pairs = []
    for src, dst, out_port, in_port in channel_links:
        if src != source.id:
            continue
        if (dst != sink.id or owners.get(out_port) != src or owners.get(in_port) != dst
                or not ports.get(out_port) or ports[out_port] != ports.get(in_port)):
            return ()
        pairs.append(ports[out_port])
    return tuple(sorted(pairs))
