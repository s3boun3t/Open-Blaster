# SPDX-License-Identifier: GPL-2.0-only
"""Clock proposals, consent and confirmed sample-rate transactions.

Preference persistence belongs to rate_preferences. AudioWriter retains the
native connection, clock ownership, generation and emission locks. The facade
supplies independent observations to the transactions that require them.
"""
from dataclasses import replace
from functools import partial
import time

from i18n import gettext_text as tr
import rate_preferences as rates
from audio_types import RateConsent, route_binding
from audio_writer import CURRENT, WriteRefused
from cards import ae7, ae9 as ae9_card, zxr as zxr_card
from cards.ae7 import ae7_reported_path
from cards.zxr import uses_pcm1, zxr_speaker_layout_clock_blocked
from .routes import ae9_switch_basis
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
    if (not policy or not owner or policy.conflict or policy.pending_removal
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


def release_zxr_direct_limit(before, after, *, observe, apply_rate_plan):
    """The profile replaces the node. Carry the original revision only through this command."""
    writer = CURRENT.get()
    expected = before.clock_observation
    target = after.playback_target()
    try:
        if (not zxr_direct_clock_ready(after) or after.clock_observation != expected
                or after.core_generation != before.core_generation or after.rate_policy != before.rate_policy
                or after.session.graph_clock != before.session.graph_clock
                or zxr_card.speaker_layout(after.card) != zxr_card.speaker_layout(before.card)
                or (writer.clock_owner is not None and writer.clock_owner != before.clock_owner)):
            raise WriteRefused(RATE_PREVIEW_CHANGED)
        plan = replace(expected[1], rate=0)
        confirmed = apply_rate_plan(target, after, expected, plan, mode="Direct")
        fresh = observe()
        if fresh.playback_target() != target or fresh.clock_observation != confirmed:
            raise WriteRefused(tr("Clock write unconfirmed or changed concurrently."))
        return fresh, None
    except WriteRefused as error:
        return observe(), tr("Direct selected. Automatic rate release unconfirmed. {error}").format(error=error)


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


def apply_rate_plan(target, snapshot, expected, plan, *, mode, auto_before_limit=None,
                    approved_plan=None, observe, wait_rate):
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
    one_time = approved_plan and approved_plan.replace_forcing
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
                    {app.serial for app in rate_streams(fresh)}
                    == {app.serial for app in rate_streams(snapshot)}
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
        observed = writer.write_clock(target, expected, key, value, validate=validate)
        wanted = replace(expected[1], **{key: value})
        if observed != (expected[0] + 1, wanted):
            raise WriteRefused(tr("Clock write unconfirmed or changed concurrently."))
        expected = observed
        if one_time:
            # A property that we did not write may still belong to another client.
            continue
        # A confirmed first write remains identifiable if the next is refused
        # without an intervening change. It is never rolled back here.
        writer.clock_owner = rates.ClockOwnership(target, expected, auto_before_limit)
    if one_time:
        return expected
    writer.clock_owner = (rates.ClockOwnership(target, expected, auto_before_limit)
                          if plan != rates.RatePlan(0, 0) else None)
    return expected


def wait_rate(target, expected, plan, *, mode, active, report, allow_release=False, observe):
    deadline = time.monotonic() + 4
    while True:
        snapshot = observe()
        check_clock(target, snapshot, expected)
        card, session = snapshot.card, snapshot.session
        direct = target.model == "zxr" and mode == "Direct" and uses_pcm1(snapshot)
        if target.model == "zxr":
            port_matches = zxr_direct_clock_ready(snapshot) if direct else card.requested_output == target.route.output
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
                    path_ready = direct or zxr_rate_ready(snapshot)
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


def rate_request_plan(snapshot, preference, *, owner):
    """Immediate clock settings and the settings to restore after a temporary Auto limit."""
    mode = requested_processing(snapshot.card)
    policy = preference if preference.rate is not None else rates.Preference(0)
    card, session = snapshot.card, snapshot.session
    zxr = card and card.key == "zxr"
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
            frozenset((app.serial, app.rate) for app in rate_streams(snapshot)),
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


def rate_consent(snapshot, preference, *, prepare_speaker_layout=False):
    card, session = snapshot.card, snapshot.session
    owner = rates.confirmed_owner(snapshot.clock_owner, snapshot.playback_target(),
                                  snapshot.clock_observation, session.graph_clock if session else None)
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
                if restoring:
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
