# SPDX-License-Identifier: GPL-2.0-only
"""Clock proposals, consent and confirmed sample-rate transactions.

Preference persistence belongs to rate_preferences. AudioWriter retains the
native connection, clock ownership, generation and emission locks. The facade
supplies independent observations to the transactions that require them.
"""
from dataclasses import replace
from decimal import Decimal
from functools import partial
import re
import time

from i18n import gettext_text as tr
import rate_preferences as rates
from audio_types import RateConsent, route_binding
from audio_writer import CURRENT, WriteRefused
from cards import ae7, ae9 as ae9_card, zxr as zxr_card
from cards.ae7 import ae7_reported_path
from cards.zxr import uses_pcm1, zxr_speaker_layout_clock_blocked
from .routes import ae9_switch_basis, mint_context
from .targets import (
    PROCESSING_MODES, ae9_format_ready, dsp_waiting_rate, playable_now,
    processing_mode, rate_card_key, rate_choices, requested_processing, zxr_rate_ready, zxr_direct_clock_ready,
)

RATE_AWAITING_PCM = "Horloge réglée · fréquence matérielle à confirmer à la prochaine lecture."
RATE_PCM_INCOMPLETE = "Transition incomplète : horloge réglée, PCM ALSA"
RATE_PREVIEW_CHANGED = "La proposition a changé. Vérifie le nouvel aperçu avant d’autoriser le réglage."


def playback_rate_plan(snapshot, preference, *, use_graph_rates=False, mode=None):
    """Compute a proposal from the current, qualified target. No clock write."""
    card, session = snapshot.card, snapshot.session
    target = snapshot.playback_target()
    if (preference.rate is None or not card or not session
            or not target or not route_binding(target) or not rate_card_key(card)):
        return None
    if card.key == "zxr" and (not zxr_rate_ready(snapshot)
                              or not zxr_card.valid_preference(preference, rate_choices(card))):
        return None
    compatible = playable_now(card, session.channels, mode or requested_processing(card) or processing_mode(card))
    clock = session.graph_clock
    if not clock:
        return None
    if use_graph_rates:
        compatible = tuple(rate for rate in compatible if rate in clock.allowed_rates)
    if not compatible:
        return None
    if card.key == "ae9":
        if (not ae9_format_ready(snapshot) or not snapshot.clock_observation
                or type(preference.rate) is not int or preference.quantum
                or preference.rate and preference.rate not in compatible
                or not snapshot.clock_owner and (clock.forced_rate or clock.forced_quantum)):
            return None
    rate = rates.effective_rate(preference.rate, compatible)
    if rate and rate not in clock.allowed_rates:
        return None
    buffer_rate = rate
    if not rate and card.key == "zxr":
        buffer_rate = zxr_card.auto_buffer_rate(card, session, rate_streams(snapshot))
    elif card.key == "zxr" and rate == clock.forced_rate:
        # A forced rate can be acknowledged before the active PCM follows it.
        buffer_rate = max(rate, zxr_card.observed_rate(card, session))
    quantum = (preference.quantum if card.key == "zxr" and preference.quantum
               else rates.quantum_for(buffer_rate, preference.quantum))
    owner = rates.confirmed_owner(snapshot.clock_owner, target, snapshot.clock_observation, clock)
    if owner and owner.session_quantum:
        quantum = clock.forced_quantum
    if not rates.quantum_allowed(clock, quantum):
        return None
    return rates.RatePlan(rate, quantum)


def zxr_rate_scope(snapshot, plan):
    card = snapshot.card
    route = snapshot.playback_target().route
    mode = requested_processing(card)
    scope = [rate_card_key(card), card.alsa, card.driver, card.module_srcversion,
             card.module_build_id, route.name, route.profile, route.profile_device, card.requested_output,
             mode, plan.rate, plan.quantum]
    if mode in ("DSP", "SBX") and plan.rate > max(rates.ZXR_DSP):
        scope.append(zxr_card.speaker_layout(card))
    return rates.digest(scope)


def zxr_auto_direct_release(snapshot):
    """Only a persistent Auto ceiling owned on the departing PCM 0 can follow the switch."""
    policy, owner = snapshot.rate_policy, snapshot.clock_owner
    if (not policy or not owner or owner.session_quantum or policy.conflict or policy.pending_removal
            or policy.preference.rate != 0 or not policy.preference.restore_at_start
            or not zxr_rate_ready(snapshot) or requested_processing(snapshot.card) not in ("DSP", "SBX")):
        return False
    target, clock = snapshot.playback_target(), snapshot.session.graph_clock
    if not rates.confirmed_owner(owner, target, snapshot.clock_observation, clock):
        return False
    plan = owner.observation[1]
    return bool(plan.rate and plan.rate == zxr_card.automatic_layout_limit(snapshot.card, clock)
                and policy.key == rate_card_key(snapshot.card)
                and policy.scope == zxr_rate_scope(snapshot, plan)
                and rate_request_plan(snapshot, policy.preference, owner=owner)[0] == plan)


def zxr_direct_auto_ready(snapshot):
    """A manual release on PCM 1 requires a confirmed, nonzero force-rate."""
    return bool(snapshot and not snapshot.simulated and snapshot.card and snapshot.card.key == "zxr"
                and snapshot.core_generation is not None and snapshot.clock_observation
                and snapshot.clock_observation[1].rate and zxr_direct_clock_ready(snapshot)
                and snapshot.session.graph_clock
                and snapshot.clock_observation[1] == rates.RatePlan(
                    snapshot.session.graph_clock.forced_rate, snapshot.session.graph_clock.forced_quantum))


def zxr_offer_direct_auto(snapshot):
    """Offer an explicit release when Auto is saved but the DSP limit is unowned."""
    policy = snapshot.rate_policy
    return bool(not snapshot.simulated and not snapshot.clock_owner and policy and policy.preference.rate == 0
                and not policy.conflict and not policy.pending_removal and snapshot.core_generation is not None
                and snapshot.clock_observation and snapshot.clock_observation[1].rate == max(rates.ZXR_DSP)
                and zxr_rate_ready(snapshot) and snapshot.session.graph_clock
                and snapshot.clock_observation[1] == rates.RatePlan(
                    snapshot.session.graph_clock.forced_rate, snapshot.session.graph_clock.forced_quantum))


def release_zxr_direct_limit(before, after, *, observe, apply_rate_plan, explicit=False):
    """The profile replaces the node. Carry the original revision only through this command."""
    writer = CURRENT.get()
    expected = before.clock_observation
    target = after.playback_target()
    try:
        if (not zxr_direct_auto_ready(after) or after.clock_observation != expected
                or after.core_generation != before.core_generation or after.rate_policy != before.rate_policy
                or after.session.graph_clock != before.session.graph_clock
                or zxr_card.speaker_layout(after.card) != zxr_card.speaker_layout(before.card)
                or (writer.clock_owner is not None and writer.clock_owner != before.clock_owner)):
            raise WriteRefused(RATE_PREVIEW_CHANGED)
        plan = replace(expected[1], rate=0)
        confirmed = apply_rate_plan(target, after, expected, plan, mode="Direct",
                                    keep_unowned=explicit and not before.clock_owner)
        owner = rates.confirmed_owner(before.clock_owner, before.playback_target(), expected, before.session.graph_clock)
        if owner and owner.session_quantum and plan.quantum:
            writer.clock_owner = rates.ClockOwnership(target, confirmed, session_quantum=True)
        fresh = observe()
        if fresh.playback_target() != target or fresh.clock_observation != confirmed:
            raise WriteRefused(tr("Clock write unconfirmed or changed concurrently."))
        return fresh, None
    except WriteRefused as error:
        fresh = observe()
        message = tr("Direct selected. Automatic rate release unconfirmed. {error}").format(error=error)
        return fresh, f"{message} {observed_clock_text(fresh)}"


def restore_zxr_direct_limit(before, after, *, observe, apply_rate_plan, wait_rate):
    """Carry only the retained quantum across a confirmed Direct → PCM 0 switch."""
    policy = before.rate_policy
    expected = before.clock_observation
    owner = before.clock_owner
    if (not policy or not policy.scope or policy.conflict or policy.pending_removal
            or policy.preference.rate != 0 or not policy.preference.restore_at_start
            or before.core_generation is None or policy.key != rate_card_key(before.card)
            or not owner or owner.session_quantum or not expected or expected[1].rate or not expected[1].quantum
            or not zxr_direct_clock_ready(before)
            or not rates.confirmed_owner(owner, before.playback_target(), expected, before.session.graph_clock)
            or not after.card or not after.session or not zxr_rate_ready(after)
            or policy.key != rate_card_key(after.card) or after.session.analog_pcm != "0"
            or not after.card.pcm_confirmed or (after.card.pcm and after.card.pcm_endpoint != "pcm0p")
            or after.core_generation != before.core_generation or after.rate_policy != policy
            or after.clock_observation != expected or after.session.graph_clock != before.session.graph_clock
            or zxr_card.speaker_layout(after.card) != zxr_card.speaker_layout(before.card)):
        return after, None
    mode = requested_processing(after.card)
    if mode not in ("DSP", "SBX") or not zxr_card.automatic_layout_limit(after.card, after.session.graph_clock):
        return after, None
    plan = rate_consent(after, policy.preference).plan
    if (not plan or plan.rate != max(rates.ZXR_DSP) or plan.quantum != expected[1].quantum
            or policy.scope != zxr_rate_scope(after, plan)):
        return after, None
    target = after.playback_target()
    writer = CURRENT.get()
    try:
        if writer.clock_owner is not None and writer.clock_owner != owner:
            raise WriteRefused(RATE_PREVIEW_CHANGED)
        confirmed = apply_rate_plan(target, after, expected, plan, mode=mode)
        return wait_rate(target, confirmed, plan, mode=mode, active=bool(after.card.pcm), report=None)
    except WriteRefused as error:
        fresh = observe()
        retain_confirmed_clock(target, fresh)
        return fresh, tr("Adjustment interrupted; settings may have been partially applied. {error} {clock}").format(
            error=error, clock=observed_clock_text(fresh))


def startup_rate_plan(snapshot, preference):
    if snapshot.card and snapshot.card.key == "zxr":
        policy = snapshot.rate_policy
        if (not policy or policy.conflict or not policy.scope or policy.key != rate_card_key(snapshot.card)
                or preference != policy.preference or not snapshot.clock_observation
                or snapshot.clock_observation[1] != rates.RatePlan(0, 0)
                or not snapshot.session or not (clock := snapshot.session.graph_clock)
                or clock.forced_rate or clock.forced_quantum):
            return None
        plan = rate_consent(snapshot, preference).plan
        if (plan and plan != rates.RatePlan(0, 0) and (not plan.rate or plan.rate in clock.allowed_rates)
                and policy.scope == zxr_rate_scope(snapshot, plan)):
            return plan
        return None
    clock = snapshot.session.graph_clock if snapshot.session else None
    if preference.restore_at_start and preference.rate and clock and not (clock.forced_rate or clock.forced_quantum):
        return playback_rate_plan(snapshot, preference)
    return None


def pending_dsp_rate_plan(snapshot, preference):
    if snapshot.card and snapshot.card.key == "ae9":
        # AE-9 clock changes use the separately confirmed Playback request.
        return None
    if waiting := dsp_waiting_rate(snapshot.card):
        # A manual suggestion in Auto uses the actual PCM. It does not turn a
        # temporary DSP adaptation into a new saved Direct preference.
        return playback_rate_plan(snapshot, replace(preference, rate=preference.rate or waiting),
                                  use_graph_rates=True)
    return None


def check_clock(target, snapshot, expected=None):
    writer = CURRENT.get()
    clock = snapshot.session.graph_clock if snapshot.session else None
    if not writer or snapshot.playback_target() != target or not clock or not route_binding(target):
        raise WriteRefused(tr("PipeWire target or clock unconfirmed."))
    observed = writer.read_clock(target)
    if (observed[1] != rates.RatePlan(clock.forced_rate, clock.forced_quantum)
            or (expected is not None and observed != expected)):
        raise WriteRefused(tr("PipeWire clock changed concurrently."))
    return observed


def admit_rate_change(target, snapshot):
    writer = CURRENT.get()
    observed = check_clock(target, snapshot)
    owner = writer.clock_owner
    if owner and not rates.confirmed_owner(owner, target, observed, snapshot.session.graph_clock):
        writer.clock_owner = None
        raise WriteRefused(tr("The PipeWire clock changed since the last Open Blaster adjustment."))
    if not owner and observed[1] != rates.RatePlan(0, 0):
        raise WriteRefused(tr("A sample rate or quantum is forced outside Open Blaster."))
    return observed


def retain_confirmed_clock(target, snapshot):
    writer = CURRENT.get()
    owner = writer.clock_owner if writer else None
    if not owner:
        return
    try:
        check_clock(target, snapshot, owner.observation)
    except WriteRefused:
        writer.clock_owner = None


def observed_clock_text(snapshot):
    clock = snapshot.session.graph_clock if snapshot.session else None
    if clock is None:
        return tr("PipeWire clock unavailable.")
    return tr("Clock read back · forced rate {rate} Hz · forced quantum {quantum}.").format(rate=clock.forced_rate, quantum=clock.forced_quantum)


def rate_mode_matches(snapshot, mode):
    if snapshot.card.key == "zxr":
        return zxr_rate_ready(snapshot) and requested_processing(snapshot.card) == mode
    switch = snapshot.card.settings.get("direct")
    return switch and switch.value == (mode == "Direct")


def zxr_rate_reconfirmed(snapshot, plan):
    rate = zxr_card.observed_rate(snapshot.card, snapshot.session)
    clock = snapshot.session.graph_clock
    return ((not plan.rate or rate <= plan.rate) and clock.forced_quantum == plan.quantum
            and rates.quantum_allowed(clock, plan.quantum))


def clock_consent(snapshot, *, mode=None, quantum=None):
    """One graph-wide action, bound to the exact output, source and clock revision."""
    card, session = snapshot.card, snapshot.session
    target = snapshot.playback_target()
    clock = session.graph_clock if session else None
    observation = snapshot.clock_observation
    if (snapshot.simulated or not target or not route_binding(target) or not rate_card_key(card)
            or not clock or not observation or not card.pcm_confirmed
            or observation[1] != rates.RatePlan(clock.forced_rate, clock.forced_quantum)
            or (mode is None) == (quantum is None)):
        return None
    current = requested_processing(card)
    if not current or not playable_now(card, session.channels, current):
        return None
    if card.key == "zxr":
        if (snapshot.core_generation is None or not (
                zxr_direct_clock_ready(snapshot) if uses_pcm1(snapshot) else zxr_rate_ready(snapshot))):
            return None
    elif card.key == "ae9":
        if not ae9_format_ready(snapshot):
            return None
    elif (card.pcm and (card.pcm[1] != session.channels or card.pcm[0] != session.node_rate)
          or not card.pcm and session.playback_active):
        return None
    owner = rates.confirmed_owner(snapshot.clock_owner, target, observation, clock)
    if snapshot.clock_owner and not owner:
        return None
    if quantum is not None:
        if type(quantum) is not int or quantum not in rates.QUANTA or not rates.quantum_allowed(clock, quantum):
            return None
        plan = replace(observation[1], quantum=quantum)
    else:
        path = "DSP" if mode == "SBX" and card.key == "ae9" else mode
        if mode not in PROCESSING_MODES or not playable_now(card, session.channels, path):
            return None
        rate = 0
        if mode != "Direct":
            policy = snapshot.rate_policy if card.key == "zxr" else None
            if card.key == "zxr" and uses_pcm1(snapshot) and not zxr_card.speaker_layout(card):
                return None
            if policy and (policy.conflict or policy.pending_removal or policy.key != rate_card_key(card)):
                return None
            allowed = policy.allowed if policy and policy.allowed else clock.allowed_rates
            compatible = playable_now(card, session.channels, path)
            rate = next((r for r in (96000, 48000)
                         if r in compatible and r in clock.allowed_rates and r in allowed), None)
            if not rate:
                return None
        plan = replace(observation[1], rate=rate)
    context = (mode, card.driver, card.module_srcversion, card.module_build_id, card.pcm_format,
               card.pcm_endpoint, card.pcm_started, session.node_rate, session.graph_rate,
               session.playback_active, snapshot.core_generation, snapshot.rate_policy,
               frozenset((app.serial, app.rate, app.sink_nodes) for app in session.applications),
               frozenset(session.capture_client_nodes), rate_context(snapshot, owner))
    external = not owner and observation[1] != rates.RatePlan(0, 0)
    return RateConsent(rates.Preference(plan.rate, plan.quantum), target, context, plan, external)


def write_clock_key(target, expected, key, value, validate):
    observed = CURRENT.get().write_clock(target, expected, key, value, validate=validate)
    if observed != (expected[0] + 1, replace(expected[1], **{key: value})):
        raise WriteRefused(tr("Clock write unconfirmed or changed concurrently."))
    return observed


def _single_direct_source(snapshot):
    card, session = snapshot.card, snapshot.session
    streams = rate_streams(snapshot)
    if (card.pcm_endpoint != "pcm0p" or not session.playback_active
            or len(streams) != 1
            or len(session.applications) != 1 or session.capture_client_nodes):
        return False
    stream = streams[0]
    policy = snapshot.rate_policy
    return bool(stream.running and not stream.system_sound and stream.serial
                and zxr_card.zxr_playing_streams(snapshot) == {stream.serial}
                and requested_processing(card) in ("DSP", "SBX")
                and stream.rate in rates.ZXR_DSP
                and stream.rate in session.graph_clock.allowed_rates
                and (not policy or (not policy.conflict and not policy.pending_removal
                                    and policy.key == rate_card_key(card)
                                    and (not policy.allowed or stream.rate in policy.allowed))))


def prepare_direct_profile(before, approved, *, observe, wait_rate, report):
    """Release before PCM 1 opens only if the single source also fits PCM 0."""
    if not approved or not before.clock_observation[1].rate or not _single_direct_source(before):
        return before, None
    try:
        ready, expected, _ = prepare_mode_clock(
            before, "Direct", approved, observe=observe, wait_rate=wait_rate, report=report)
        check_clock(approved.target, ready, expected)
        if not clock_consent(ready, mode="Direct") or not _single_direct_source(ready):
            raise WriteRefused(RATE_PREVIEW_CHANGED)
        reference = replace(before, session=replace(before.session, graph_clock=ready.session.graph_clock,
                                                    graph_rate=ready.session.graph_rate),
                            clock_observation=expected, clock_owner=ready.clock_owner)
        # PCM 0 can follow the sole player before the Direct profile opens.
        source, = before.session.applications
        if (before.clock_observation[1].rate == 96000 and before.card.pcm == (96000, 2)
                and source.rate == ready.session.graph_rate == 48000
                and ready.session.node_rate == 48000):
            # Only this renegotiation may restart PCM 0. Keep ALSA's full precision.
            previous, current = before.card.pcm_started, ready.card.pcm_started
            if not all(isinstance(t, str) and re.fullmatch(r"[0-9]+\.[0-9]+", t) for t in (previous, current)):
                raise WriteRefused(RATE_PREVIEW_CHANGED)
            start = Decimal(previous)
            if start <= 0 or (current != previous and Decimal(current) <= start):
                raise WriteRefused(RATE_PREVIEW_CHANGED)
            reference = replace(reference, card=replace(before.card, pcm=(48000, 2), pcm_started=current),
                                session=replace(reference.session, node_rate=48000))
        if (ready.clock_observation != expected
                or mint_context(ready) != mint_context(reference)
                or rate_card_key(ready.card) != rate_card_key(before.card)
                or ready.session.node_format != before.session.node_format
                or ready.session.applications[0].channels != source.channels
                or ready.session.analog_node != before.session.analog_node
                or ready.session.analog_pcm != before.session.analog_pcm
                or ready.core_generation != before.core_generation
                or ready.card.driver != before.card.driver
                or zxr_rate_context(ready) != zxr_rate_context(before)
                or ready.session.graph_clock != replace(before.session.graph_clock, forced_rate=0)):
            raise WriteRefused(RATE_PREVIEW_CHANGED)
        return ready, None
    except WriteRefused as error:
        fresh = observe()
        return fresh, f"{error} {observed_clock_text(fresh)}"


def transfer_profile_clock(before, after):
    """Keep only an owned clock across a confirmed replacement on the same core."""
    target, final = before.playback_target(), after.playback_target()
    old, new = target.route, final.route
    expected = before.clock_observation
    if (final.generation != target.generation or final.pci != target.pci or final.alsa != target.alsa
            or new.device_id != old.device_id or new.device_serial != old.device_serial
            or new.profile != old.alternate_profile or new.profile_name != old.alternate_profile_name
            or new.serial == old.serial or after.core_generation != before.core_generation
            or after.clock_observation != expected or after.rate_policy != before.rate_policy
            or after.session.graph_clock != before.session.graph_clock):
        raise WriteRefused(RATE_PREVIEW_CHANGED)
    owner = rates.confirmed_owner(before.clock_owner, target, expected, before.session.graph_clock)
    writer = CURRENT.get()
    if owner and writer.clock_owner in (None, owner):
        writer.clock_owner = replace(owner, target=final)
        return replace(after, clock_owner=writer.clock_owner)
    return after


def prepare_mode_clock(snapshot, mode, approved, *, observe, wait_rate, report):
    """Prepare the approved clock before a profile or processing change."""
    target, expected = approved.target, snapshot.clock_observation
    plan = approved.plan
    writer = CURRENT.get()
    check_clock(target, snapshot, expected)
    if snapshot.clock_owner and writer.clock_owner != snapshot.clock_owner:
        raise WriteRefused(RATE_PREVIEW_CHANGED)
    if plan != expected[1]:
        def validate():
            fresh = observe()
            if clock_consent(fresh, mode=mode) != approved:
                raise WriteRefused(RATE_PREVIEW_CHANGED)
            check_clock(target, fresh, expected)

        expected = write_clock_key(target, expected, "rate", plan.rate, validate)
        session_quantum = bool(snapshot.clock_owner and snapshot.clock_owner.session_quantum)
        writer.clock_owner = (rates.ClockOwnership(target, expected, session_quantum=session_quantum)
                              if not approved.replace_forcing and plan != rates.RatePlan(0, 0) else None)
    if mode == "Direct":
        return observe(), expected, None
    fresh, error = wait_rate(target, expected, plan, mode=requested_processing(snapshot.card),
                             active=bool(snapshot.card.pcm or snapshot.session.playback_active), report=report,
                             reopening=snapshot if uses_pcm1(snapshot) else None)
    if error and error != RATE_AWAITING_PCM:
        return fresh, expected, error
    renewed = clock_consent(fresh, mode=mode)
    if (fresh.clock_observation != expected or fresh.core_generation != snapshot.core_generation
            or fresh.rate_policy != snapshot.rate_policy or not renewed or renewed.plan != plan
            or requested_processing(fresh.card) != requested_processing(snapshot.card)
            or fresh.card.dsp_rates != snapshot.card.dsp_rates
            or fresh.card.module_srcversion != snapshot.card.module_srcversion
            or fresh.card.module_build_id != snapshot.card.module_build_id
            or fresh.card.driver != snapshot.card.driver
            or replace(fresh.session.graph_clock, forced_rate=snapshot.session.graph_clock.forced_rate)
            != snapshot.session.graph_clock
            or rate_stream_identity(fresh) != rate_stream_identity(snapshot)
            or (target.model == "zxr" and zxr_rate_context(fresh) != zxr_rate_context(snapshot))
            or (target.model == "ae9" and ae9_format_context(fresh) != ae9_format_context(snapshot))):
        raise WriteRefused(RATE_PREVIEW_CHANGED)
    return fresh, expected, None


def change_quantum(target, quantum, approved, *, observe):
    """A session-only quantum change never submits a frequency or a profile command."""
    snapshot = observe()
    writer = CURRENT.get()
    if (not writer or not approved or target != approved.target
            or approved != clock_consent(snapshot, quantum=quantum)):
        return snapshot, RATE_PREVIEW_CHANGED
    expected = snapshot.clock_observation
    if expected[1] == approved.plan:
        return snapshot, None

    def validate():
        fresh = observe()
        if approved != clock_consent(fresh, quantum=quantum):
            raise WriteRefused(RATE_PREVIEW_CHANGED)
        check_clock(target, fresh, expected)

    try:
        confirmed = write_clock_key(target, expected, "quantum", quantum, validate)
        owner = snapshot.clock_owner
        # A retained external frequency is never acquired along with the quantum.
        writer.clock_owner = (rates.ClockOwnership(target, confirmed, session_quantum=True)
                              if (owner or not expected[1].rate) and confirmed[1] != rates.RatePlan(0, 0) else None)
        fresh = observe()
        check_clock(target, fresh, confirmed)
        if fresh.clock_observation != confirmed or not clock_consent(fresh, quantum=quantum):
            raise WriteRefused(RATE_PREVIEW_CHANGED)
        return fresh, None
    except WriteRefused as error:
        fresh = observe()
        retain_confirmed_clock(target, fresh)
        return fresh, tr("Adjustment interrupted; settings may have been partially applied. {error} {clock}").format(
            error=error, clock=observed_clock_text(fresh))


def apply_rate_plan(target, snapshot, expected, plan, *, mode, auto_before_limit=None,
                    approved_plan=None, keep_unowned=False, observe, wait_rate):
    writer = CURRENT.get()
    clock = snapshot.session.graph_clock
    # Increase the buffer before an upward high-rate switch; release it after
    # the downward switch. Each property is separately checked and confirmed.
    current_quantum = expected[1].quantum or clock.quantum
    wait_before_shrink = (target.model == "zxr" and snapshot.card.pcm and plan.rate
                          and plan.rate < zxr_card.observed_rate(snapshot.card, snapshot.session)
                          and (current_quantum is None or plan.quantum < current_quantum))
    if target.model == "ae9" and snapshot.card.pcm and plan.rate:
        wait_before_shrink = (plan.rate < snapshot.card.pcm[0] and plan.quantum < expected[1].quantum)
    keys = (("quantum", "rate") if not wait_before_shrink and plan.quantum > expected[1].quantum
            else ("rate", "quantum"))
    initial = expected
    owner = rates.confirmed_owner(writer.clock_owner, target, expected, clock)
    session_quantum = bool(owner and owner.session_quantum and plan.quantum == expected[1].quantum)
    one_time = keep_unowned or (approved_plan and approved_plan.replace_forcing)
    preparing = approved_plan and approved_plan.prepare_speaker_layout

    def validate():
        fresh = observe()
        check_clock(target, fresh, expected)
        if approved_plan:
            if expected == initial:
                compatible = rate_consent(fresh, approved_plan.preference,
                                          prepare_speaker_layout=preparing) == approved_plan
            elif target.model == "zxr":
                # The acknowledged rate/quantum can change the negotiated PCM.
                # Keep the binding, driver, control values and source identities
                # from the consent. Validate the new cadence separately below.
                compatible = zxr_rate_context(fresh) == zxr_rate_context(snapshot)
            else:
                # The first confirmed key changed the readback and ownership by design.
                # Check that the original decision still applies to the remaining key.
                refreshed, _ = rate_request_plan(fresh, approved_plan.preference, owner=snapshot.clock_owner)
                compatible = refreshed == plan and (
                    rate_stream_identity(fresh) == rate_stream_identity(snapshot)
                )
            if target.model == "ae9" and expected != initial:
                compatible = compatible and ae9_format_context(fresh) == ae9_format_context(snapshot)
            if not compatible:
                raise WriteRefused(RATE_PREVIEW_CHANGED)
        current_clock = fresh.session.graph_clock
        direct_release = (target.model == "zxr" and mode == "Direct" and not plan.rate
                          and zxr_direct_clock_ready(fresh) and fresh.clock_observation == expected
                          and fresh.core_generation == snapshot.core_generation
                          and zxr_rate_context(fresh) == zxr_rate_context(snapshot))
        if (replace(current_clock, forced_rate=clock.forced_rate, forced_quantum=clock.forced_quantum) != clock
                or not rates.quantum_allowed(current_clock, plan.quantum)
                or (plan.rate and (plan.rate not in current_clock.allowed_rates
                                   or plan.rate not in playable_now(fresh.card, fresh.session.channels, mode)))
                or not (direct_release or rate_mode_matches(fresh, mode))
                or (target.model == "zxr" and (fresh.rate_policy != snapshot.rate_policy
                    or zxr_card.speaker_layout(fresh.card) != zxr_card.speaker_layout(snapshot.card)
                    or zxr_rate_scope(fresh, plan) != zxr_rate_scope(snapshot, plan)))):
            raise WriteRefused(tr("Capabilities, profile or requested Direct mode changed before the write."))

    for key in keys:
        value = getattr(plan, key)
        if value == getattr(expected[1], key):
            continue
        if key == "quantum" and wait_before_shrink:
            _, pending = wait_rate(target, expected, expected[1], mode=mode, active=True, report=None,
                                   allow_release=preparing)
            if pending and pending != RATE_AWAITING_PCM:
                raise WriteRefused(pending)
        expected = write_clock_key(target, expected, key, value, validate)
        if one_time:
            # A property that we did not write may still belong to another client.
            continue
        # A confirmed first write remains identifiable if the next is refused
        # without an intervening change. It is never rolled back here.
        writer.clock_owner = rates.ClockOwnership(target, expected, auto_before_limit, session_quantum)
    if one_time:
        return expected
    writer.clock_owner = (rates.ClockOwnership(target, expected, auto_before_limit, session_quantum)
                          if plan != rates.RatePlan(0, 0) else None)
    return expected


def _reopening_pcm1(before, fresh, target, expected):
    """Only wait for a PCM mismatch on the very same route. Never write on this observation."""
    card, session = fresh.card, fresh.session
    if (not card or not session or not session.graph_clock or fresh.simulated
            or fresh.generation != before.generation or fresh.core_generation != before.core_generation
            or fresh.rate_policy != before.rate_policy or card.driver != before.card.driver
            or rate_card_key(card) != rate_card_key(before.card)
            or card.module_srcversion != before.card.module_srcversion
            or card.module_build_id != before.card.module_build_id
            or session.playback_route != target.route or session.analog_pcm != "1"
            or session.analog_node != target.route.node_id or session.default_output != "analogique"
            or session.zxr_device != before.session.zxr_device
            or session.default_sink != before.session.default_sink
            or session.configured_sinks != before.session.configured_sinks
            or not session.wireplumber_seen or session.channels != 2
            or (card.alsa, card.pci) != (target.alsa, target.pci)
            or card.requested_output != before.card.requested_output or requested_processing(card) != "Direct"
            or (card.pcm and card.pcm_endpoint != "pcm1p")
            or (fresh.clock_observation and fresh.clock_observation != expected)
            or session.graph_clock != replace(before.session.graph_clock, forced_rate=expected[1].rate)):
        return False
    return CURRENT.get().read_clock(target) == expected


def wait_rate(target, expected, plan, *, mode, active, report, allow_release=False, reopening=None, observe):
    deadline = time.monotonic() + 4
    while True:
        snapshot = observe()
        if reopening and not snapshot.playback_target() and _reopening_pcm1(reopening, snapshot, target, expected):
            if time.monotonic() >= deadline:
                return snapshot, RATE_PCM_INCOMPLETE + " " + tr("unavailable") + "."
            time.sleep(.15)
            continue
        check_clock(target, snapshot, expected)
        card, session = snapshot.card, snapshot.session
        direct = target.model == "zxr" and mode == "Direct" and uses_pcm1(snapshot)
        if target.model == "zxr":
            port_matches = direct or card.requested_output == target.route.output
            if requested_processing(card) != mode or not port_matches:
                raise WriteRefused(tr("The ZxR mode or port changed during adjustment."))
        elif not rate_mode_matches(snapshot, mode):
            raise WriteRefused(tr("The requested Direct mode changed during the sample rate adjustment."))
        if report:
            report(snapshot)
        if card.pcm_confirmed:
            if card.pcm:
                frequency, channels = card.pcm
                if target.model == "ae9":
                    path_ready = bool(snapshot.ae9_playback_pcm() and frequency == session.node_rate)
                elif target.model == "zxr":
                    # The PCM confirms the negotiated rate, never the converter.
                    path_ready = zxr_direct_clock_ready(snapshot) if direct else zxr_rate_ready(snapshot)
                else:
                    path = ae7_reported_path(card)
                    path_ready = path == "Direct" if mode == "Direct" else path in ("DSP", "DSP · SBX actif")
                if (channels == session.channels
                        and path_ready
                        and frequency in playable_now(card, channels, mode)
                        and (frequency == plan.rate if plan.rate else frequency == session.node_rate)
                        and (target.model != "zxr" or zxr_rate_reconfirmed(snapshot, plan))):
                    return snapshot, None
            elif (allow_release and card.pcm_released) or not (active or session.playback_active):
                return snapshot, RATE_AWAITING_PCM
        if time.monotonic() >= deadline:
            observed = f"{card.pcm[0] / 1000:g} kHz" if card.pcm else tr("unavailable")
            return snapshot, f"{RATE_PCM_INCOMPLETE} {observed}."
        time.sleep(.15)


def rate_streams(snapshot):
    target, session = snapshot.playback_target(), snapshot.session
    if not target or not session:
        return ()
    return tuple(app for app in session.applications if app.sink_nodes == (target.route.node_id,))


def rate_stream_identity(snapshot):
    return frozenset((app.serial, app.rate, app.sink_nodes) for app in rate_streams(snapshot))


def rate_request_plan(snapshot, preference, *, owner):
    """Immediate clock settings and the settings to restore after a temporary Auto limit."""
    mode = requested_processing(snapshot.card)
    policy = preference if preference.rate is not None else rates.Preference(0)
    card, session = snapshot.card, snapshot.session
    zxr = card and card.key == "zxr"
    if preference.rate == 0 and mode in ("DSP", "SBX") and snapshot.clock_observation:
        action = clock_consent(snapshot, mode=mode)
        if action:
            quantum = action.plan.quantum
            if preference.quantum and not (owner and owner.session_quantum):
                quantum = preference.quantum
            if rates.quantum_allowed(session.graph_clock, quantum):
                return replace(action.plan, quantum=quantum), None
            return None, None
        if not zxr or snapshot.core_generation is not None:
            return None, None
    if zxr and preference.rate == 0 and mode in ("DSP", "SBX") and session and session.graph_clock:
        layout_limit = zxr_card.automatic_layout_limit(card, session.graph_clock)
        if layout_limit:
            return playback_rate_plan(snapshot, replace(policy, rate=layout_limit),
                                      use_graph_rates=True, mode=mode), None
    plan = playback_rate_plan(snapshot, policy, mode=mode)
    if card and card.key == "ae9":
        return plan, None
    if zxr and preference.rate is None:
        return rates.RatePlan(0, 0), None
    if not plan or preference.rate != 0 or mode not in ("DSP", "SBX"):
        return plan, None
    if owner and owner.auto_before_limit is not None:
        return replace(plan, rate=owner.observation[1].rate), plan
    source_rate = max((app.rate for app in rate_streams(snapshot) if app.rate), default=0)
    if zxr:
        source_rate = max(source_rate, zxr_card.observed_rate(card, session))
    elif snapshot.card.pcm:
        source_rate = max(source_rate, snapshot.card.pcm[0])
    if source_rate and source_rate not in playable_now(snapshot.card, snapshot.session.channels, mode):
        temporary = playback_rate_plan(snapshot, replace(policy, rate=source_rate),
                                       use_graph_rates=True, mode=mode)
        if temporary:
            return temporary, plan
    return plan, None


def zxr_rate_context(snapshot):
    card, session = snapshot.card, snapshot.session
    return (card.settings.get("output"), card.settings.get("direct_output"),
            card.settings.get("sbx_master"), card.settings.get("speakers"),
            card.module_srcversion, card.module_build_id, card.requested_output, snapshot.rate_policy,
            snapshot.generation, snapshot.core_generation, session.channels if session else None,
            rate_stream_identity(snapshot),
            frozenset(session.zxr_linked_streams) if session else frozenset())


def zxr_speaker_layout_preparation(snapshot, quantum):
    """Return a live PCM 0 proposal or the reason preparation is unavailable."""
    card, session = snapshot.card, snapshot.session
    clock = session.graph_clock if session else None
    policy = snapshot.rate_policy
    if not zxr_speaker_layout_clock_blocked(snapshot):
        return None, None
    setting = card.settings.get("speakers")
    if not setting or setting.value is None or not setting.writable:
        return None, tr("The ALSA speaker layout control is unconfirmed or read-only.")
    if not clock or not snapshot.clock_observation or not zxr_rate_ready(snapshot) or uses_pcm1(snapshot):
        return None, tr("PCM 0 route or clock revision unconfirmed.")
    if not policy or policy.conflict or policy.pending_removal:
        return None, tr("Clock consent unavailable for the current configuration.")
    forced = snapshot.clock_observation[1]
    if forced != rates.RatePlan(clock.forced_rate, clock.forced_quantum):
        return None, tr("PCM 0 route or clock revision unconfirmed.")
    allowed = (rate for rate in rates.ZXR_DSP
               if rate in clock.allowed_rates and rate in (policy.allowed or rates.ZXR_DIRECT))
    rate = max(allowed, default=0)
    if not rate:
        return None, tr("The current graph and rate policy share no supported rate up to 96 kHz.")
    if quantum not in rates.QUANTA or not rates.quantum_allowed(clock, quantum or forced.quantum):
        return None, tr("The quantum is outside the current PipeWire bounds.")
    plan = rates.RatePlan(rate, quantum or forced.quantum)
    if plan == forced:
        return None, tr("A compatible clock is already set. Waiting for PCM 0 to follow.")
    return plan, None


def rate_context(snapshot, owner):
    card, session = snapshot.card, snapshot.session
    context = (
        rate_card_key(card), requested_processing(card),
        (card.processing, card.pcm, card.pcm_confirmed, card.dsp_rates) if card else None,
        session.channels if session else None, session.graph_clock if session else None,
        snapshot.clock_observation, owner,
        frozenset((app.serial, app.rate) for app in rate_streams(snapshot)),
    )
    if card and card.key == "ae9":
        context += (ae9_format_basis(snapshot),)
    if card and card.key == "zxr":
        context += (zxr_rate_context(snapshot), card.pcm_started, card.pcm_format, card.pcm_endpoint,
                    (session.graph_rate, session.node_rate, session.playback_active) if session else None)
    return context


def rate_consent(snapshot, preference, *, prepare_speaker_layout=False):
    card, session = snapshot.card, snapshot.session
    owner = rates.confirmed_owner(snapshot.clock_owner, snapshot.playback_target(),
                                  snapshot.clock_observation, session.graph_clock if session else None)
    context = rate_context(snapshot, owner)
    if card and card.key == "zxr":
        if prepare_speaker_layout:
            plan, _ = zxr_speaker_layout_preparation(snapshot, preference.quantum)
            replace_forcing = bool(plan and not owner and snapshot.clock_observation[1] != rates.RatePlan(0, 0))
            return RateConsent(preference, snapshot.playback_target(), context, plan, replace_forcing, True)
        plan = None
        if preference.rate is None and snapshot.rate_policy:
            plan = rates.RatePlan(0, 0)
        elif snapshot.clock_observation and zxr_rate_ready(snapshot) and session.graph_clock:
            forced = snapshot.clock_observation[1]
            if (not owner and forced != rates.RatePlan(0, 0) and snapshot.rate_policy
                    and not snapshot.rate_policy.conflict and not snapshot.rate_policy.pending_removal
                    and (requested_processing(card) in ("DSP", "SBX") or preference.quantum)
                    and not uses_pcm1(snapshot)
                    and forced == rates.RatePlan(session.graph_clock.forced_rate, session.graph_clock.forced_quantum)):
                proposal, _ = rate_request_plan(snapshot, preference, owner=None)
                if (proposal and preference.rate == 0 and preference.quantum and not proposal.rate
                        and forced.rate in playable_now(card, session.channels, requested_processing(card))
                        and forced.rate in session.graph_clock.allowed_rates):
                    proposal = replace(proposal, rate=forced.rate)
                if zxr_card.replacement_compatible(proposal, forced, snapshot.rate_policy.allowed):
                    return RateConsent(preference, snapshot.playback_target(), context, proposal, True)
            elif (owner or forced == rates.RatePlan(0, 0)) and snapshot.rate_policy:
                policy = snapshot.rate_policy
                plan, _ = rate_request_plan(snapshot, preference, owner=owner)
                # No live broadening of a graph. Offer a deferred application
                # only when the persistent list will permit it on restart.
                if not plan and not owner and preference.rate:
                    future = replace(session.graph_clock, allowed_rates=policy.allowed or rates.ZXR_DIRECT)
                    pending = replace(snapshot, session=replace(session, graph_clock=future))
                    plan = playback_rate_plan(pending, preference)
                if policy.conflict or (plan and plan.rate and plan.rate not in (policy.allowed or rates.ZXR_DIRECT)):
                    plan = None
        return RateConsent(preference, snapshot.playback_target(), context, plan)
    plan = pending_dsp_rate_plan(snapshot, preference)
    if plan is None and preference.rate is not None:
        plan, _ = rate_request_plan(snapshot, preference, owner=owner)
    return RateConsent(preference, snapshot.playback_target(), context, plan)


def change_zxr_rate(snapshot, target, preference, approved, restoring, report, *, replace_forcing=False,
                    observe, apply_rate_plan, wait_rate):
    """Serialize a consent, its bound clock writes and the per-card grant."""
    policy = snapshot.rate_policy
    writer = CURRENT.get()
    if (not policy or not approved or not approved.plan or approved.preference != preference
            or snapshot.simulated or not snapshot.card or snapshot.card.key != "zxr"
            or target != snapshot.playback_target()
            or approved != rate_consent(snapshot, preference, prepare_speaker_layout=approved.prepare_speaker_layout)
            or policy.key != rate_card_key(snapshot.card) or writer.closing.is_set()):
        return snapshot, RATE_PREVIEW_CHANGED
    plan = approved.plan
    preparing = approved.prepare_speaker_layout
    if approved.replace_forcing != replace_forcing or (restoring and (replace_forcing or preparing)):
        return snapshot, tr("Replacing the override once requires separate confirmation.")
    revoking = preference.rate is None and not preparing
    if restoring and startup_rate_plan(snapshot, preference) != plan:
        return snapshot, RATE_PREVIEW_CHANGED
    if not revoking and not preparing and (policy.conflict or preference.restore_at_start is not True):
        return snapshot, tr("Conflicting PipeWire configuration or missing authorization.")
    clock = snapshot.session.graph_clock if snapshot.session else None
    owner = rates.confirmed_owner(writer.clock_owner, target, snapshot.clock_observation, clock)
    message = None
    saving = False
    try:
        if revoking and not owner:
            # Even an identical inherited value is not ours to clear.
            message = tr("Authorization revoked. The clock was left as it was because ownership was unconfirmed.")
        else:
            if replace_forcing:
                if owner:
                    raise WriteRefused(RATE_PREVIEW_CHANGED)
                expected = check_clock(target, snapshot, snapshot.clock_observation)
                writer.clock_owner = None
            else:
                expected = admit_rate_change(target, snapshot)
            if expected != snapshot.clock_observation:
                raise WriteRefused(RATE_PREVIEW_CHANGED)
            if plan.rate and plan.rate not in clock.allowed_rates:
                if restoring or owner:
                    raise WriteRefused(tr("The current graph does not allow this sample rate."))
                message = tr("Preference saved. Waiting for PipeWire to next start.")
            else:
                mode = requested_processing(snapshot.card)
                expected = apply_rate_plan(target, snapshot, expected, plan, mode=mode, approved_plan=approved)
                fresh, message = wait_rate(target, expected, plan, mode=mode,
                                           active=bool(snapshot.card.pcm or snapshot.session.playback_active),
                                           report=report, allow_release=preparing)
                if not revoking and message and message.startswith(RATE_PCM_INCOMPLETE):
                    return fresh, message
                if (fresh.rate_policy != policy or fresh.clock_observation != expected
                        or zxr_card.speaker_layout(fresh.card) != zxr_card.speaker_layout(snapshot.card)
                        or zxr_rate_scope(fresh, plan) != zxr_rate_scope(snapshot, plan)):
                    raise WriteRefused(RATE_PREVIEW_CHANGED)
                if preparing:
                    return fresh, message or tr("Compatible rate read back. Choose the speaker layout now.")
                if replace_forcing:
                    return fresh, message or tr("One-time override confirmed. Persistent authorizations are unchanged.")
                if restoring or owner and owner.session_quantum and not revoking:
                    return fresh, message
        if writer.closing.is_set():
            raise WriteRefused(tr("Closing."))
        saving = True
        rates.commit_policy(policy, preference, "" if revoking else zxr_rate_scope(snapshot, plan))
        return observe(), message
    except (OSError, ValueError) as error:
        # A failed release must not silently re-arm startup. Only retire the
        # exact local grant confirmed in the dialog, never retry a clock key.
        status = ""
        if revoking and not saving:
            try:
                rates.commit_policy(policy, preference, "")
                status = tr("Authorization revoked. ")
            except (OSError, ValueError):
                status = tr("Local revocation unconfirmed. ")
        fresh = observe()
        retain_confirmed_clock(target, fresh)
        return fresh, tr("{status}Adjustment interrupted; settings may have been partially applied. {error} {clock}").format(status=status, error=error, clock=observed_clock_text(fresh))


def change_playback_rate(target, preference, *, approved_clock=None, approved_plan=None, report=None,
                         restoring=False, replace_forcing=False,
                         observe, change_zxr_rate, apply_rate_plan, wait_rate):
    """Apply a choice explicitly confirmed for the current graph by the user."""
    snapshot = observe()
    writer = CURRENT.get()
    mode = requested_processing(snapshot.card)
    if not writer:
        return snapshot, tr("Sample rate adjustment unavailable for this output.")
    if (target and target.model == "zxr") or (snapshot.card and snapshot.card.key == "zxr"):
        return change_zxr_rate(snapshot, target, preference, approved_plan, restoring, report,
                               replace_forcing=replace_forcing)
    if target and target.model == "ae9" and (
            not approved_plan or not approved_plan.plan or approved_plan.target != target
            or restoring or replace_forcing or preference.rate is None):
        return snapshot, RATE_PREVIEW_CHANGED
    if approved_plan and (approved_plan.preference != preference
                          or approved_plan != rate_consent(snapshot, preference)):
        return snapshot, RATE_PREVIEW_CHANGED
    if approved_clock and (not snapshot.session or snapshot.session.graph_clock != approved_clock):
        return snapshot, tr("The clock changed since confirmation. The session setting is preserved.")
    try:
        expected = admit_rate_change(target, snapshot)
        plan, auto_before_limit = rate_request_plan(snapshot, preference, owner=writer.clock_owner)
        if not plan:
            return snapshot, tr("Sample rate adjustment unavailable for this output.")
        if approved_plan and plan != approved_plan.plan:
            raise WriteRefused(RATE_PREVIEW_CHANGED)
        expected = apply_rate_plan(target, snapshot, expected, plan, mode=mode,
                                   auto_before_limit=auto_before_limit, approved_plan=approved_plan)
        return wait_rate(target, expected, plan, mode=mode,
                         active=bool(snapshot.card.pcm or snapshot.session.playback_active), report=report)
    except WriteRefused as error:
        fresh = observe()
        retain_confirmed_clock(target, fresh)
        return fresh, tr("Adjustment interrupted; settings may have been partially applied. {error} {clock}").format(error=error, clock=observed_clock_text(fresh))


def processing_rate_plan(snapshot, mode, preference, *, owner):
    """Propose an AE-7 clock change. Admission and fresh readback belong to the writer."""
    target = snapshot.playback_target()
    if (not target or not route_binding(target) or not rate_card_key(snapshot.card)
            or mode not in PROCESSING_MODES or preference is None or preference.rate is None):
        return None, None
    clock = snapshot.session.graph_clock
    owner = rates.confirmed_owner(owner, target, snapshot.clock_observation, clock)
    return ae7.processing_rate_plan(
        mode, preference, snapshot.card.pcm, clock,
        compatible=playable_now(snapshot.card, snapshot.session.channels, mode),
        restore=owner.auto_before_limit if owner else None,
        propose=partial(playback_rate_plan, snapshot, mode=mode),
    )


def ae9_format_basis(snapshot):
    if snapshot.card and snapshot.session:
        return (ae9_format_context(snapshot), snapshot.card.pcm, snapshot.card.pcm_format,
                snapshot.clock_observation)


def ae9_format_context(snapshot):
    """Invariants across the two acknowledged clock writes, even if PCM reopens."""
    card, session = snapshot.card, snapshot.session
    if card and session:
        return (ae9_switch_basis(snapshot), card.ae9_rates, card.ae9_surround, session.channels,
                tuple(card.settings.get(key) for key in ae9_card.FORMAT_CHOICES),
                frozenset((app.serial, app.rate, app.sink_nodes) for app in session.applications))
