# SPDX-License-Identifier: GPL-2.0-only
"""Route, profile and default-device transactions on qualified audio targets.

The facade supplies fresh observation, admission and shared dispatch entry
points. WirePlumber owns stream routing; AudioWriter owns the native Core,
generation, emission locks and readback state.
"""
from dataclasses import replace
import logging
import math
import time

from i18n import gettext_text as tr
from sbae9kit import ae9
from audio_writer import CURRENT, Operation, WriteRefused
from audio_observer import OBSERVATION
from audio_math import scaled_gains
from audio_types import OpticalPath, route_binding, route_identity, volume_percent
from cards import ae7, ae9 as ae9_card
from cards.ae9 import ae9_master_basis
from cards.zxr import DIRECT_PORTS, RCA_DIRECT, ZXR_PORTS, zxr_processed_output
from .levels import balance_reference, level_readback
from .targets import (native_optical_blocker, optical_destination, optical_rca_target, optical_return_ports,
                      optical_target, direct_pcm1, requested_processing)

LOG = logging.getLogger("open_blaster.audio")


def change_ae9_default(before, target, expected, *, observe, ae9_capture_allowed):
    writer = CURRENT.get()
    binding = target.binding
    try:
        with writer.bound(target.generation, target.node_id, target.serial, binding.device_id,
                          binding.serial, ae9_scope="source") as connection:
            revision = writer.watch_route(connection, Operation.AE9_SOURCE)
            fresh = observe()
            if (not ae9_capture_allowed(fresh, target, "default", expected)
                    or fresh.ae9_command_blocker(before, "identity")):
                return fresh, tr("Request canceled: the input is no longer confirmed.")
            writer.enqueue(connection, revision, Operation.AE9_SOURCE, expected[1][0], target.name)
            writer.finish(connection)
            deadline = time.monotonic() + 3
            while True:
                after = observe()
                current = after.capture_target(target.source)
                if (not current or replace(current, observation=target.observation) != target
                        or after.ae9_command_blocker(before, "identity")):
                    break
                if (after.session.default_capture == target.source and
                        after.session.ae9_defaults[1:] == ((target.name,), (target.name,))):
                    return after, None
                if time.monotonic() >= deadline:
                    break
                revision = writer.wait_route_event(connection, revision)
            return after, tr("The readable value differs from the requested value.")
    except WriteRefused as error:
        return observe(), str(error)


def write_route(target, operation, index, precondition, gains=(0., 0.), *, observe):
    writer = CURRENT.get()
    optical = isinstance(target, OpticalPath)
    if optical:
        route = target.analog_route
        if (operation != Operation.PROFILE or not target.optical or not route
                or not route_identity(route) or target.default != target.optical[2]):
            return tr("Write unavailable: PipeWire connection or identity unconfirmed.")
        node = target.optical[:2]
    elif route_binding(target):
        route = target.route
        node = route.node_id, route.serial
    else:
        return tr("Write unavailable: PipeWire connection or identity unconfirmed.")
    if not writer:
        return tr("Write unavailable: PipeWire connection or identity unconfirmed.")
    try:
        with writer.bound(target.generation, *node, route.device_id, route.device_serial) as connection:
            revision = writer.watch_route(connection, operation)
            fresh = observe()
            current = optical_rca_target(fresh) if optical else fresh.playback_target()
            if current != target or not precondition(fresh):
                return tr("Request canceled: the route, profile or setting changed.")
            writer.enqueue(connection, revision, operation, index, route.profile_device, *gains)
            writer.finish(connection)
    except WriteRefused as error:
        return str(error)
    return None


def mint_context(snapshot):
    if not snapshot or not snapshot.card or not snapshot.session:
        return None
    card, session = snapshot.card, snapshot.session
    return (snapshot.playback_target(), card.requested_output, requested_processing(card),
            card.settings.get("speakers"), card.settings.get("sbx_scout"), card.settings.get("sbx_master"),
            card.pcm_endpoint, card.pcm, card.pcm_started,
            session.default_output, session.default_sink, session.zxr_device,
            card.settings.get("jack_headphones"), card.settings.get("direct_output"),
            session.graph_clock, session.graph_rate, session.node_rate,
            snapshot.clock_observation, snapshot.clock_owner, snapshot.rate_policy,
            session.capture_client_nodes,
            tuple((app.serial, app.rate, app.sink_nodes) for app in session.applications), session.configured_sinks,
            (session.volume, session.stereo_gains, card.master_enabled) if direct_pcm1(snapshot) else None)


def optical_context(snapshot):
    manager = bool(snapshot and snapshot.session and snapshot.session.wireplumber_seen)
    path = optical_target(snapshot)
    context = path, mint_context(snapshot), manager
    if path and path.native_model:
        card, session = snapshot.card, snapshot.session
        return (*context, card.driver, card.module_build_id, card.module_srcversion,
                card.settings.get("optical"), card.settings.get("mirror"), card.optical_pcm,
                card.ae9_optical_pcm_audio, session.optical_rate, session.optical_format,
                session.optical_running, optical_destination(snapshot))
    return context


def mint_default_compatible(before, after, expected=None):
    configured = after.session.configured_sinks if after.session else ()
    return (len(configured) <= 1 and None not in configured
            and (not configured or configured == before.session.configured_sinks or configured == (expected,)))


def send_optical(path, node, operation, validate, gains=(0., 0.), *, observe):
    writer = CURRENT.get()
    if not writer or not node:
        return tr("PipeWire target unavailable.")
    try:
        scope = {"ae9_scope": "sink"} if path.native_model == "ae9" else {}
        with writer.bound(path.generation, *node[:2], *path.device, **scope) as connection:
            revision = writer.watch_route(connection, operation)
            fresh = observe()
            if optical_target(fresh) != path or not validate(fresh):
                return tr("Target, profile or level changed before the command was sent.")
            if path.native_model:
                destination = optical_destination(fresh)
                if (operation != Operation.SET_DEFAULT or not destination
                        or node != (path.optical if destination == "optique" else path.analog)):
                    return tr("Output changed since confirmation.")
            writer.enqueue(connection, revision, operation, path.default, node[2], *gains)
            writer.finish(connection)
    except WriteRefused as error:
        return str(error)


def change_optical_volume(path, *, percent, expected_level=None, observe, send_optical):
    before = observe()
    level = level_readback(before, path, "volume") if isinstance(path, OpticalPath) else None
    if (not level or type(percent) is not int or not 0 <= percent <= 100
            or expected_level is not None and level != expected_level):
        return before, tr("S/PDIF volume unavailable or changed.")
    # Use the software pair as the fader reference. Only a gesture may reconcile the two pairs.
    if percent == volume_percent(level.software):
        return before, None
    gains = scaled_gains(balance_reference(path, level.software, ("FL", "FR")), percent)
    error = send_optical(path, path.optical, Operation.OPTICAL_GAIN,
                         lambda fresh: level_readback(fresh, path, "volume") == level, gains)
    after = observe()
    actual = level_readback(after, path, "volume")
    # pw-dump rounds the floats. Confirm both arrays independently, including small steps.
    if (error or not actual or (actual.mute, actual.soft_mute) != (level.mute, level.soft_mute)
            or any(not math.isclose(value, expected, abs_tol=1e-6)
                   for pair in (actual.software, actual.advertised) for value, expected in zip(pair, gains))):
        return after, error or tr("S/PDIF volume unconfirmed on the original target.")
    return after, None


def change_optical_mute(path, *, muted, expected_level=None, observe, send_optical):
    before = observe()
    level = level_readback(before, path, "mute") if isinstance(path, OpticalPath) else None
    if not level or type(muted) is not bool or expected_level is not None and level != expected_level:
        return before, tr("S/PDIF mute unavailable or changed.")
    wanted = replace(level, mute=muted, soft_mute=muted)
    if wanted == level:
        return before, None
    error = send_optical(path, path.optical, Operation.OPTICAL_MUTE,
                         lambda fresh: level_readback(fresh, path, "mute") == level, (float(muted), 0.))
    after = observe()
    if error or level_readback(after, path, "mute") != wanted:
        return after, error or tr("S/PDIF mute unconfirmed on the original target.")
    return after, None


def change_default(path, *, destination, context, port=None,
                   observe, write_route, mint_profile_observation, send_optical, choices_for, switch_mint_output):
    before = observe()
    if (not path or path != optical_target(before) or context != optical_context(before)
            or not destination or destination != optical_destination(before)
            or port is not None and port not in optical_return_ports(before)):
        return before, tr("Output changed since confirmation.")
    partial = ""
    if not path.optical:
        initial_output = path.analog_route.output
        error = write_route(before.playback_target(), Operation.PROFILE, path.combined,
                            lambda fresh: optical_context(fresh) == context)
        if error:
            return observe(), error
        partial = tr("Profile requested. ")
        deadline = time.monotonic() + 4
        with mint_profile_observation(path.device):
            while True:
                sample = observe()
                candidate = optical_target(sample)
                if (sample.generation != path.generation or not sample.card or sample.card.pci != path.pci
                        or CURRENT.get().closing.is_set() or time.monotonic() >= deadline):
                    return sample, partial + tr("New S/PDIF node unconfirmed.")
                new_default = candidate.optical[2] if candidate and candidate.optical else None
                if not mint_default_compatible(before, sample, new_default):
                    return sample, partial + tr("Device or default output changed during the switch.")
                if candidate:
                    if (not sample.session.wireplumber_seen or candidate.device != path.device or candidate.alsa != path.alsa
                            or candidate.profile not in (path.profile, path.combined)):
                        return sample, partial + tr("Device or default output changed during the switch.")
                    if (candidate.optical and candidate.default in (candidate.analog[2], new_default)
                            and candidate.profile == path.combined and candidate.analog_route):
                        if (initial_output not in DIRECT_PORTS and candidate.analog_route.output != initial_output
                                or sample.session.capture_client_nodes != before.session.capture_client_nodes):
                            return sample, partial + tr("Analog port or capture changed during the switch.")
                        if candidate.default == new_default:
                            return sample, None
                        path = candidate
                        context = optical_context(sample)
                        break
                time.sleep(.05)
    node = path.optical if destination == "optique" else path.analog
    error = send_optical(path, node, Operation.SET_DEFAULT,
                         lambda fresh: optical_context(fresh) == context
                         and (port is None or port in optical_return_ports(fresh)))
    if error:
        return observe(), partial + error
    deadline = time.monotonic() + 3
    default_seen = configured_seen = False
    while True:
        after = observe()
        current = optical_target(after)
        # PCM negotiation can change while WirePlumber publishes the default.
        if (not current or not after.session.wireplumber_seen
                or current.default not in (path.default, node[2])
                or default_seen and current.default != node[2]
                or current != replace(path, default=current.default, pcm=current.pcm, pcm_format=current.pcm_format)):
            state = after.session.default_output if after.session else None
            output = {"analogique": tr("analog"), "optique": tr("optical")}.get(state)
            notice = tr("Target changed. Default read back: {output}. No port change requested.")
            return after, partial + notice.format(output=output or tr("unconfirmed output"))
        if path.native_model:
            configured = after.session.configured_sinks
            if (not mint_default_compatible(before, after, node[2])
                    or configured_seen and configured != (node[2],)
                    or requested_processing(before.card) != requested_processing(after.card)
                    or before.card.driver != after.card.driver
                    or before.card.settings.get("optical") != after.card.settings.get("optical")
                    or before.card.settings.get("mirror") != after.card.settings.get("mirror")
                    or before.card.ae9_optical_pcm_audio != after.card.ae9_optical_pcm_audio):
                return after, tr("Device or default output changed during the switch.")
            configured_seen = configured == (node[2],)
            default_seen = current.default == node[2]
            if default_seen and configured_seen and (
                    destination == "analogique" or not native_optical_blocker(after.card, after.session)):
                return after, None
        elif current.default == node[2]:
            if destination == "optique":
                return after, None
            default_seen = True
            partial = tr("Analog default read back. ")
            fresh = after.playback_target()
            if fresh and fresh.route == current.analog_route:
                if not port:
                    return after, None
                if not zxr_processed_output(after.card):
                    return after, partial + tr("Analog mode changed. No port change requested.")
                if port == fresh.route.output:
                    return after, None
                if port not in choices_for(after, "output"):
                    names = {"Enceintes": tr("Speakers"), "Casque": tr("Headphones")}
                    notice = tr("{port} unavailable. Observed port: {observed}.").format(
                        port=names.get(port, port), observed=names.get(fresh.route.output, fresh.route.output))
                    return after, partial + notice
                result, error = switch_mint_output(after, fresh, port, return_path=current)
                if error:
                    route = result.session.playback_route if result.session else None
                    names = {"Enceintes": tr("Speakers"), "Casque": tr("Headphones")}
                    port = names.get(route.output, route.output) if route else tr("unconfirmed output")
                    return result, partial + tr("Observed port: {port}. ").format(port=port) + error
                return result, None
        if CURRENT.get().closing.is_set() or time.monotonic() >= deadline:
            reason = (tr("PCM 0 target unverified. Port unchanged.") if not path.native_model and current.default == node[2]
                      else tr("Default output requested but unconfirmed by WirePlumber."))
            return after, partial + reason
        time.sleep(.05)


def change_optical_rca(path, *, context, observe, switch_mint_output):
    before = observe()
    if not path or path != optical_rca_target(before) or context != optical_context(before):
        return before, tr("Output changed since confirmation.")
    return switch_mint_output(before, path, RCA_DIRECT)


def profile_default_matches(before, after, route):
    """Only the replacement mapping may supersede the configured analog sink."""
    old, new = before.session, after.session
    return (new.configured_sinks == old.configured_sinks or
            route and route.name == ae9_card.UPSTREAM_OUTPUT_PORT and route.sink_name
            and old.default_output == new.default_output == "analogique"
            and new.configured_sinks == (route.sink_name,))


def wait_ae7_profile(before, target, value, *, observe, report):
    """Wait for the requested Mint port, its ALSA selection and the negotiated layout."""
    route = target.route
    parent = route.device_id, route.device_serial
    port, config = (ae7.SPEAKERS_51, "5.1") if value == 6 else (ae7.SPEAKERS_STEREO, "2.0")
    native = route.name == ae9_card.UPSTREAM_OUTPUT_PORT
    if native:
        port = route.name
    deadline = time.monotonic() + 4
    while True:
        after = observe()
        if report:
            report(after)
        card, session = after.card, after.session
        if (not card or not session or after.generation != target.generation
                or (card.alsa, card.pci) != (target.alsa, target.pci)):
            return after, tr("The card changed during adjustment.")
        if session.ae7_device and (session.ae7_device[:2] != parent
                                   or session.ae7_device[2] not in (None, route.profile, route.alternate_profile)):
            return after, tr("The device or profile changed during the switch.")
        current = session.playback_route
        if native and (current and not profile_default_matches(before, after, current)
                       or requested_processing(card) != requested_processing(before.card)
                       or card.output != route.output):
            return after, tr("Device or default output changed during the switch.")
        if current and ((current.device_id, current.device_serial) != parent
                        or current.profile not in (route.profile, route.alternate_profile)):
            return after, tr("The device or profile changed during the switch.")
        if current and current.profile == route.alternate_profile:
            if (current.profile_name != route.alternate_profile_name or current.name != port
                    or native and current.serial == route.serial):
                return after, tr("The new profile or replacement node is unconfirmed.")
            if (current.profile_confirmed and session.wireplumber_seen and session.default_output == "analogique"
                    and session.ae7_device == (*parent, route.alternate_profile)
                    and session.channels == value and card.output == "Enceintes"
                    # The stock mapping does not set Speaker Config. Only
                    # the local Mint speaker paths set that ALSA control.
                    and (native or card.settings.get("speakers") and card.settings["speakers"].value == config)
                    and card.pcm_confirmed and (not card.pcm or card.pcm[1] == value)
                    and after.playback_target()):
                return after, None
        if time.monotonic() >= deadline or CURRENT.get().closing.is_set():
            return after, tr("Switch unconfirmed: check the profile, port and default output in the system sound settings.")
        time.sleep(.2)


def switch_mint_output(before, target, value, *, return_path=None,
                       write_route, choices_for, observe, mint_profile_observation, wait_mint_output):
    """Keep the default on this device. WirePlumber owns node replacement and stream policy."""
    optical = isinstance(target, OpticalPath)
    route = target.analog_route if optical else target.route
    if route.output == value:
        return before, None
    profile_change = (value in DIRECT_PORTS) != (route.output in DIRECT_PORTS)
    if profile_change:
        index = route.alternate_profile
    else:
        index = next(r.index for r in route.routes if r.output == value)
    error = write_route(target, Operation.PROFILE if profile_change else Operation.ROUTE, index,
                        lambda snap: (optical_rca_target(snap) == target if optical else value in choices_for(snap, "output"))
                        and (return_path is None or optical_target(snap) == return_path
                             and snap.session.wireplumber_seen and zxr_processed_output(snap.card))
                        and mint_default_compatible(before, snap)
                        and mint_context(snap) == mint_context(before))
    if error:
        return observe(), error
    device = (route.device_id, route.device_serial) if profile_change else None
    with mint_profile_observation(device):
        return wait_mint_output(before, target, route, value, index, profile_change=profile_change)


def wait_mint_output(before, target, route, value, index, *, profile_change,
                     observe, choices_for, switch_mint_output):
    deadline = time.monotonic() + 4
    expected_profile = index if profile_change else route.profile
    replacement = candidate = first = None
    destination_seen = profile_seen = False
    while True:
        after = observe()
        fresh = after.playback_target()
        if (not after.card or after.generation != target.generation or
                (after.card.alsa, after.card.pci) != (target.alsa, target.pci)):
            return after, tr("The card changed during the switch.")
        if before.session.zxr_device:
            device = after.session.zxr_device if after.session else None
            if not device or device[:2] != before.session.zxr_device[:2]:
                return after, tr("The device was replaced during the switch.")
            if device[2] not in (None, route.profile, expected_profile) or (
                    profile_seen and device[2] == route.profile):
                return after, tr("The profile changed during the switch.")
            if profile_change and device[2] == index:
                profile_seen = True
        expected = fresh.route.name if fresh and fresh.route.profile == index and profile_change else None
        other_default = bool(after.session and after.session.default_sink
                             and after.session.default_output != "analogique")
        if not mint_default_compatible(before, after, expected) or (other_default and not profile_change):
            return after, tr("The default output changed during the switch.")
        if time.monotonic() >= deadline or CURRENT.get().closing.is_set():
            if other_default:
                return after, tr("The default output changed during the switch.")
            return after, tr("Switch unconfirmed: check the profile, port and default output in the system sound settings.")

        # ACP can lead ALSA. Inspect even an unqualified port to catch a
        # reversal before the original target becomes writable again.
        current = after.session.playback_route if after.session else None
        if not current:
            if not profile_change or replacement:
                return after, tr("The node or profile was replaced during the switch.")
        else:
            if (current.device_id, current.device_serial) != (route.device_id, route.device_serial):
                return after, tr("The device was replaced during the switch.")
            node = current.node_id, current.serial
            if current.profile == route.profile:
                if (replacement or node != (route.node_id, route.serial)
                        or current.profile_name != route.profile_name
                        or current.output not in (route.output, value)):
                    return after, tr("The node or profile was replaced during the switch.")
            elif current.profile == expected_profile:
                if (current.profile_name != route.alternate_profile_name or current.serial == route.serial
                        or replacement and replacement != node):
                    return after, tr("The new profile or replacement node is unconfirmed.")
                replacement = node
            else:
                return after, tr("The profile changed during the switch.")
            if destination_seen and current.output != value:
                return after, tr("Request canceled: the route, profile or setting changed.")
            destination_seen = current.output == value

        if candidate and (fresh != candidate or any(
                after.card.settings.get(key) != first.card.settings.get(key)
                for key in ("sbx_master", "speakers", "sbx_scout"))):
            return after, tr("Request canceled: the route, profile or setting changed.")
        if fresh and fresh.route.profile == expected_profile:
            matched = fresh.route.output == value and (direct_pcm1(after) or (
                zxr_processed_output(after.card) and after.card.requested_output == value))
            # A profile may open on the other PCM 0 port. Confirm that
            # replacement twice before the separately guarded port write.
            select_port = (profile_change and value in ZXR_PORTS and fresh.route.output in ZXR_PORTS
                           and zxr_processed_output(after.card) and fresh.route.output == after.card.requested_output
                           and value in choices_for(after, "output"))
            if matched or select_port:
                if candidate and after is not first:
                    if matched:
                        return after, None
                    return switch_mint_output(after, fresh, value)
                candidate, first = fresh, after
            elif candidate:
                return after, tr("Request canceled: the route, profile or setting changed.")
        time.sleep(.08)


def ae9_switch_basis(snapshot):
    card, session = snapshot.card, snapshot.session
    if card and session:
        return (snapshot.playback_target(), session.ae9_device, session.default_output,
                session.configured_sinks, session.default_capture, session.ae9_defaults, card.requested_output,
                card.settings.get("acm_auto"), card.settings.get("acm_headphones"),
                card.capture_settings.get("mic_jack"), card.settings.get("acm_display"),
                ae9_master_basis(snapshot))


def ae9_same_defaults(before, after, *, profile=False):
    old, new = before.session, after.session
    if (new.configured_sinks != old.configured_sinks and not (
            profile and profile_default_matches(before, after, new.ae9_analog_route))
            or new.default_output != old.default_output or new.default_capture != old.default_capture):
        return False
    if profile and old.default_output == "analogique" and old.ae9_defaults and new.ae9_defaults:
        # The analog sink name changes with the mapping. The capture and
        # configured default source names must still be preserved.
        return old.ae9_defaults[1:] == new.ae9_defaults[1:]
    return old.ae9_defaults == new.ae9_defaults


def refresh_ae9_output(*, follow=True, incremental=False, observe, ae9_setting_request, change_ae9_output):
    """Follow a hardware-originated port change once, on the same ACP mapping."""
    writer = CURRENT.get()
    if writer and not incremental:
        writer.observer.close()
    observer = writer.observer if incremental and writer else None
    now = time.monotonic() if observer else None
    if observer:
        if ae9.reload_notice_active():
            # Release the control fd before any PipeWire roundtrip. The
            # normal driver reload helper waits for observing apps to close.
            observer.close()
            observer.unresponsive = None
        elif not writer.closing.is_set():
            if not follow:
                writer.ae9_output_sample = None
                writer.ae9_follow_pending = False
            if not writer.ae9_follow_pending and not observer.due(now):
                return observer.last_snapshot
    token = OBSERVATION.set(observer)
    try:
        snapshot = observe()
    except BaseException:
        if observer:
            observer.close()
        raise
    finally:
        OBSERVATION.reset(token)
    if observer:
        observer.remember(snapshot, now)
    if not writer:
        return snapshot
    previous, pending = writer.ae9_output_sample, writer.ae9_follow_pending
    writer.ae9_output_sample, writer.ae9_follow_pending = snapshot if follow else None, False
    if not follow or not previous or snapshot.ae9_command_blocker(previous, "identity"):
        return snapshot
    route = snapshot.session.ae9_analog_route
    target = snapshot.playback_target()
    requested = snapshot.card.requested_output
    if (not route or requested == route.output or route != previous.session.ae9_analog_route
            or snapshot.session.ae9_device != previous.session.ae9_device
            or not ae9_same_defaults(previous, snapshot)
            or not ae9_setting_request(snapshot, target, "output", requested)):
        return snapshot
    if previous.card.requested_output == route.output:
        # Wait one observation for ACP/ALSA to converge by themselves.
        writer.ae9_follow_pending = True
        if observer:
            observer.follow_after = now + .4
    elif pending and ae9_switch_basis(previous) == ae9_switch_basis(snapshot):
        if observer and now < observer.follow_after:
            # Faster event delivery must not shorten Mint's convergence window.
            writer.ae9_follow_pending = True
            return snapshot
        writer.observer.close()
        snapshot, error = change_ae9_output(snapshot, target, "output", requested, ae9_switch_basis(snapshot))
        writer.ae9_output_sample = snapshot
        if error:
            LOG.warning("AE-9 · ACM / ACP · %s", error)
    return snapshot


def wait_ae9_output(before, writer, connection, revision, target, index, output, profile, *, observe):
    base = target.route
    parent = (base.device_id, base.device_serial)
    deadline = time.monotonic() + 4
    while True:
        after = observe()
        if writer.closing.is_set() or after.ae9_command_blocker(before, "identity"):
            return after, tr("The card changed during the switch.")
        session = after.session
        device, current = session.ae9_device, session.ae9_analog_route
        if device and (device[:2] != parent or device[2] not in (base.profile, index if profile else base.profile)):
            return after, tr("The device or profile changed during the switch.")
        native = profile and base.name == ae9_card.UPSTREAM_OUTPUT_PORT
        if session.configured_sinks != before.session.configured_sinks and not (
                native and (not current or profile_default_matches(before, after, current))):
            return after, tr("The default output changed during the switch.")
        wanted_profile = index if profile else base.profile
        if current:
            if ((current.device_id, current.device_serial) != parent
                    or not profile and (current.node_id, current.serial) != (base.node_id, base.serial)):
                return after, tr("The node or profile was replaced during the switch.")
            if current.profile == wanted_profile:
                if profile and (current.profile_name != base.alternate_profile_name or current.serial == base.serial):
                    return after, tr("The new profile or replacement node is unconfirmed.")
                count = 6 if current.profile_name in ae9_card.ACP_SURROUND else 2
                if (session.wireplumber_seen and current.output == after.card.requested_output
                        and (not native or current.name == base.name and session.channels == count
                             and after.card.pcm_confirmed and (not after.card.pcm or after.card.pcm[1] == count)
                             and after.playback_target())
                        and (current.output == output or profile
                             and before.card.requested_output != base.output
                             and current.output in (port.output for port in current.routes))
                        and (profile or current.active_index == index)):
                    if not ae9_same_defaults(before, after, profile=profile):
                        return after, tr("The session default changed during the switch.")
                    return after, None
        if time.monotonic() >= deadline:
            return after, tr("Switch unconfirmed: check the profile, port and default output in the system sound settings.")
        revision = writer.wait_route_event(connection, revision)


def change_ae9_output(before, target, key, value, expected, *, observe, ae9_setting_request, wait_ae9_output):
    writer = CURRENT.get()
    route = target.route
    profile = key == "stream_layout"
    if not writer or expected != ae9_switch_basis(before):
        return before, tr("Switch canceled: the session changed since confirmation.")
    if not profile and route.output == value == before.card.requested_output:
        return before, None
    if profile:
        operation, index, output = Operation.AE9_PROFILE, route.alternate_profile, route.output
    else:
        operation, index, output = Operation.AE9_ROUTE, next(p.index for p in route.routes if p.output == value), value
    try:
        with writer.bound(target.generation, route.node_id, route.serial,
                          route.device_id, route.device_serial, ae9_scope="output") as connection:
            revision = writer.watch_route(connection, operation)
            fresh = observe()
            if (not ae9_setting_request(fresh, target, key, value)
                    or fresh.ae9_command_blocker(before, "identity") or ae9_switch_basis(fresh) != expected):
                return fresh, tr("Request canceled: the route, profile or setting changed.")
            writer.enqueue(connection, revision, operation, index, route.profile_device)
            writer.finish(connection)
            return wait_ae9_output(before, writer, connection, revision, target, index, output, profile)
    except WriteRefused as error:
        return observe(), str(error)
