# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
"""The decision engine.

One pure function, no I/O, no clock of its own. Everything that decides
whether capacity moves lives here so that it can be read in one sitting and
tested exhaustively (TC-06, TC-07).

Decision table, evaluated top to bottom; the first match wins:

    circuit breaker open                          -> ERROR             (no action, HIGH)
    spike and cooldown active                     -> COOLDOWN_ACTIVE   (no action)
    spike and already at desired capacity         -> HOLD              (no action)
    spike and approval required                   -> APPROVAL_REQUIRED (notify only)
    spike and automated mode                      -> WARM_STAGE        (bounded action)
    surge releasing and cooldown active           -> COOLDOWN_ACTIVE   (no action)
    surge releasing and approval required         -> HOLD              (notify only)
    surge releasing and automated mode            -> HOLD              (bounded action, back to floor)
    in surge, still above the release threshold   -> HOLD              (hysteresis, no action)
    otherwise                                     -> HOLD              (below threshold)

A "spike" needs both conditions to hold: the index must reach the entry's
`spike_threshold` *and* the current/baseline ratio must reach its
`surge_delta_ratio`. Requiring both is what stops a region whose baseline is
already high from tripping on ordinary noise.
"""

from __future__ import annotations

import datetime as dt
import math

from .errors import GuardrailViolation
from .models import (
    Decision,
    Evaluation,
    Observation,
    Severity,
    SurgePolicy,
    WatchlistEntry,
    WatchState,
    from_iso8601,
    to_iso8601,
)

#: Capacity is derived from the surge ratio against this floor, so a policy
#: with min_capacity = 0 still produces a meaningful first step.
_SCALE_FLOOR = 1


def delta_ratio_for(current_index: float, baseline_index: float) -> float:
    """Current index relative to baseline, rounded for digest stability."""
    if baseline_index <= 0:
        return 0.0
    return round(float(current_index) / float(baseline_index), 6)


def desired_capacity_for(policy: SurgePolicy, delta_ratio: float) -> tuple[int, bool]:
    """Bounded capacity for a surge of `delta_ratio`, and whether it was clamped.

    Returns the capacity the policy permits, never more than
    `max_capacity_ceiling`. The second element reports whether the unbounded
    request exceeded the ceiling, which is the signal operators actually care
    about: it means demand is outgrowing the configured blast radius.
    """
    base = max(policy.min_capacity, _SCALE_FLOOR)
    requested = int(math.ceil(base * max(delta_ratio, 1.0)))
    requested = max(requested, policy.min_capacity)
    clamped = requested > policy.max_capacity_ceiling
    bounded = min(requested, policy.max_capacity_ceiling)
    if bounded > policy.max_capacity_ceiling or bounded < min(policy.min_capacity, policy.max_capacity_ceiling):
        raise GuardrailViolation(f"computed capacity {bounded} escapes the configured bounds")
    return bounded, clamped


def cooldown_deadline(state: WatchState, cooldown_minutes: int) -> dt.datetime | None:
    """When the current cooldown window ends, or None if no action is recorded."""
    if not state.last_action_at_utc or cooldown_minutes <= 0:
        return None
    return from_iso8601(state.last_action_at_utc) + dt.timedelta(minutes=cooldown_minutes)


def is_cooldown_active(state: WatchState, cooldown_minutes: int, now: dt.datetime) -> bool:
    """True while a previous action still suppresses further readiness changes."""
    deadline = cooldown_deadline(state, cooldown_minutes)
    return deadline is not None and now < deadline


def is_spike(entry: WatchlistEntry, observation: Observation, delta_ratio: float) -> bool:
    """True when both the absolute and the relative surge conditions hold."""
    return observation.current_index >= entry.spike_threshold and delta_ratio >= entry.surge_delta_ratio


def evaluate(
    *,
    policy: SurgePolicy,
    entry: WatchlistEntry,
    observation: Observation,
    state: WatchState,
    now: dt.datetime,
) -> Evaluation:
    """Decide what, if anything, should happen for one watchlist entry."""
    delta_ratio = delta_ratio_for(observation.current_index, observation.baseline_index)
    now_utc = to_iso8601(now)
    cooldown_until = cooldown_deadline(state, policy.cooldown_minutes)
    cooldown_until_utc = None if cooldown_until is None else to_iso8601(cooldown_until)
    cooldown_active = is_cooldown_active(state, policy.cooldown_minutes, now)
    previous_capacity = state.last_capacity

    def settle(
        decision: Decision,
        reason: str,
        *,
        desired: int,
        clamped: bool = False,
        mutate: bool = False,
        notify: bool = False,
        severity: Severity = Severity.INFO,
        in_surge: bool | None = None,
        start_cooldown: bool = False,
    ) -> Evaluation:
        next_state = state.with_updates(
            in_surge=state.in_surge if in_surge is None else in_surge,
            last_decision=decision.value,
            last_action_at_utc=now_utc if start_cooldown else state.last_action_at_utc,
            last_capacity=desired if mutate else state.last_capacity,
            consecutive_errors=0 if decision is not Decision.ERROR else state.consecutive_errors,
            updated_at_utc=now_utc,
        )
        return Evaluation(
            decision=decision,
            reason=reason,
            desired_capacity=desired,
            previous_capacity=previous_capacity,
            clamped=clamped,
            delta_ratio=delta_ratio,
            mutate=mutate,
            notify=notify,
            severity=severity,
            cooldown_until_utc=to_iso8601(now + dt.timedelta(minutes=policy.cooldown_minutes))
            if start_cooldown
            else cooldown_until_utc,
            state=next_state,
        )

    # Circuit breaker. Defence in depth: the caller resets the counter after a
    # successful fetch, so reaching this branch means the signal path is still
    # failing and no capacity may move whatever the observation says.
    if state.consecutive_errors >= policy.circuit_breaker_threshold:
        return Evaluation(
            decision=Decision.ERROR,
            reason="circuit_breaker_open",
            desired_capacity=state.last_capacity if state.last_capacity is not None else policy.min_capacity,
            previous_capacity=previous_capacity,
            clamped=False,
            delta_ratio=delta_ratio,
            mutate=False,
            notify=True,
            severity=Severity.HIGH,
            cooldown_until_utc=cooldown_until_utc,
            state=state.with_updates(last_decision=Decision.ERROR.value, updated_at_utc=now_utc),
            error=(
                f"{state.consecutive_errors} consecutive signal failures reached the "
                f"circuit breaker threshold of {policy.circuit_breaker_threshold}"
            ),
        )

    if is_spike(entry, observation, delta_ratio):
        desired, clamped = desired_capacity_for(policy, delta_ratio)

        if cooldown_active:
            return settle(
                Decision.COOLDOWN_ACTIVE,
                "cooldown_active",
                desired=desired,
                clamped=clamped,
                in_surge=True,
            )

        if state.in_surge and state.last_capacity == desired:
            return settle(
                Decision.HOLD,
                "already_at_desired_capacity",
                desired=desired,
                clamped=clamped,
                in_surge=True,
            )

        if policy.require_manual_approval:
            return settle(
                Decision.APPROVAL_REQUIRED,
                "spike_pending_approval",
                desired=desired,
                clamped=clamped,
                notify=True,
                severity=Severity.WARNING,
                in_surge=True,
                start_cooldown=True,
            )

        return settle(
            Decision.WARM_STAGE,
            "spike_bounded_readiness",
            desired=desired,
            clamped=clamped,
            mutate=True,
            notify=True,
            severity=Severity.WARNING,
            in_surge=True,
            start_cooldown=True,
        )

    if state.in_surge and observation.current_index < entry.release_threshold:
        if cooldown_active:
            return settle(
                Decision.COOLDOWN_ACTIVE,
                "cooldown_active",
                desired=state.last_capacity if state.last_capacity is not None else policy.min_capacity,
                in_surge=True,
            )
        if policy.require_manual_approval:
            return settle(
                Decision.HOLD,
                "surge_released_pending_approval",
                desired=policy.min_capacity,
                notify=True,
                in_surge=False,
            )
        return settle(
            Decision.HOLD,
            "surge_released",
            desired=policy.min_capacity,
            mutate=True,
            notify=True,
            in_surge=False,
            start_cooldown=True,
        )

    if state.in_surge:
        return settle(
            Decision.HOLD,
            "surge_sustained_hysteresis",
            desired=state.last_capacity if state.last_capacity is not None else policy.min_capacity,
            in_surge=True,
        )

    return settle(
        Decision.HOLD,
        "below_threshold",
        desired=policy.min_capacity,
        in_surge=False,
    )


def error_evaluation(
    *,
    policy: SurgePolicy,
    state: WatchState,
    now: dt.datetime,
    error: str,
    reason: str,
    retries: int,
) -> Evaluation:
    """Evaluation for a watch whose signal could not be obtained.

    Increments the consecutive-error counter that feeds the circuit breaker and
    escalates to HIGH severity once the breaker trips.
    """
    now_utc = to_iso8601(now)
    errors = state.consecutive_errors + 1
    breaker_open = errors >= policy.circuit_breaker_threshold
    return Evaluation(
        decision=Decision.ERROR,
        reason="circuit_breaker_open" if breaker_open else reason,
        desired_capacity=state.last_capacity if state.last_capacity is not None else policy.min_capacity,
        previous_capacity=state.last_capacity,
        clamped=False,
        delta_ratio=0.0,
        mutate=False,
        notify=True,
        severity=Severity.HIGH if breaker_open else Severity.WARNING,
        cooldown_until_utc=None,
        state=state.with_updates(
            last_decision=Decision.ERROR.value,
            consecutive_errors=errors,
            updated_at_utc=now_utc,
        ),
        retries=retries,
        error=error,
        detail={"consecutive_errors": errors, "circuit_breaker_open": breaker_open},
    )
