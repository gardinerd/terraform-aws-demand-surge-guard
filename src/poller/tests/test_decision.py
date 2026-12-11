# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
"""TC-06 and TC-07: signal normalisation, thresholds, hysteresis, cooldown,
ceiling clamping and the circuit breaker."""

from __future__ import annotations

import datetime as dt

import pytest
from conftest import NOW_UTC, make_observation, make_policy

from surge_guard.decision import (
    cooldown_deadline,
    delta_ratio_for,
    desired_capacity_for,
    error_evaluation,
    evaluate,
    is_cooldown_active,
    is_spike,
)
from surge_guard.errors import GuardrailViolation
from surge_guard.models import Decision, Severity, WatchState, from_iso8601, to_iso8601

NOW = from_iso8601(NOW_UTC)


def _evaluate(policy, observation, state=None, now=NOW):
    return evaluate(
        policy=policy,
        entry=policy.watchlist[0],
        observation=observation,
        state=state or WatchState(),
        now=now,
    )


# --- TC-06a: below-threshold traffic holds -------------------------------------


def test_below_threshold_holds_and_takes_no_action():
    policy = make_policy()
    result = _evaluate(policy, make_observation(36, baseline_index=32))

    assert result.decision is Decision.HOLD
    assert result.reason == "below_threshold"
    assert result.mutate is False
    assert result.notify is False
    assert result.desired_capacity == policy.min_capacity
    assert result.state.in_surge is False


def test_absolute_threshold_alone_is_not_a_spike():
    """Index above the threshold but flat against its own baseline: noise in a
    region that always searches these terms, not a surge."""
    policy = make_policy()
    result = _evaluate(policy, make_observation(72, baseline_index=60))

    assert result.delta_ratio == pytest.approx(1.2)
    assert result.decision is Decision.HOLD
    assert result.reason == "below_threshold"


def test_ratio_alone_is_not_a_spike():
    policy = make_policy()
    result = _evaluate(policy, make_observation(40, baseline_index=10))

    assert result.delta_ratio == pytest.approx(4.0)
    assert result.decision is Decision.HOLD


# --- TC-06b: spike outside cooldown ------------------------------------------


def test_spike_in_approval_mode_requests_approval_without_mutating():
    policy = make_policy(require_manual_approval=True)
    result = _evaluate(policy, make_observation(88, baseline_index=32))

    assert result.decision is Decision.APPROVAL_REQUIRED
    assert result.reason == "spike_pending_approval"
    assert result.mutate is False
    assert result.notify is True
    assert result.severity is Severity.WARNING
    assert result.desired_capacity == 6  # ceil(2 * 2.75)
    assert result.clamped is False
    assert result.state.in_surge is True
    # An approval request starts the cooldown; otherwise the same spike would
    # page the on-call engineer again on every schedule tick.
    assert result.state.last_action_at_utc == to_iso8601(NOW)
    assert result.state.last_capacity is None


def test_spike_in_automated_mode_applies_bounded_capacity():
    policy = make_policy(require_manual_approval=False)
    result = _evaluate(policy, make_observation(88, baseline_index=32))

    assert result.decision is Decision.WARM_STAGE
    assert result.reason == "spike_bounded_readiness"
    assert result.mutate is True
    assert result.desired_capacity == 6
    assert result.state.last_capacity == 6
    assert result.state.last_action_at_utc == to_iso8601(NOW)


# --- TC-06c: spike inside the cooldown window --------------------------------


def test_spike_inside_cooldown_is_suppressed():
    policy = make_policy(require_manual_approval=False, cooldown_minutes=30)
    state = WatchState(
        in_surge=True,
        last_decision=Decision.WARM_STAGE.value,
        last_action_at_utc=to_iso8601(NOW - dt.timedelta(minutes=5)),
        last_capacity=6,
    )
    result = _evaluate(policy, make_observation(92, baseline_index=32), state)

    assert result.decision is Decision.COOLDOWN_ACTIVE
    assert result.reason == "cooldown_active"
    assert result.mutate is False
    assert result.notify is False
    assert result.state.last_capacity == 6


def test_spike_after_cooldown_expires_acts_again():
    policy = make_policy(require_manual_approval=False, cooldown_minutes=30)
    state = WatchState(
        in_surge=True,
        last_action_at_utc=to_iso8601(NOW - dt.timedelta(minutes=31)),
        last_capacity=6,
    )
    result = _evaluate(policy, make_observation(96, baseline_index=28), state)

    assert result.decision is Decision.WARM_STAGE
    assert result.desired_capacity == 7  # ceil(2 * 3.4286)
    assert result.mutate is True


def test_zero_cooldown_never_suppresses():
    policy = make_policy(require_manual_approval=False, cooldown_minutes=0)
    state = WatchState(in_surge=True, last_action_at_utc=to_iso8601(NOW), last_capacity=4)
    result = _evaluate(policy, make_observation(96, baseline_index=32), state)

    assert result.decision is Decision.WARM_STAGE
    assert result.desired_capacity == 6


def test_repeated_identical_spike_does_not_rewrite_the_setpoint():
    policy = make_policy(require_manual_approval=False, cooldown_minutes=0)
    state = WatchState(in_surge=True, last_capacity=6)
    result = _evaluate(policy, make_observation(88, baseline_index=32), state)

    assert result.decision is Decision.HOLD
    assert result.reason == "already_at_desired_capacity"
    assert result.mutate is False


# --- Hysteresis ---------------------------------------------------------------


def test_surge_sustained_above_release_threshold_holds_without_action():
    """Signal has fallen below the spike threshold but not below the release
    threshold (70 * 0.8 = 56), so the surge is held rather than released."""
    policy = make_policy(require_manual_approval=False)
    state = WatchState(in_surge=True, last_capacity=6, last_action_at_utc=None)
    result = _evaluate(policy, make_observation(60, baseline_index=32), state)

    assert result.decision is Decision.HOLD
    assert result.reason == "surge_sustained_hysteresis"
    assert result.mutate is False
    assert result.state.in_surge is True
    assert result.desired_capacity == 6


def test_surge_released_below_release_threshold_returns_to_floor():
    policy = make_policy(require_manual_approval=False)
    state = WatchState(in_surge=True, last_capacity=6)
    result = _evaluate(policy, make_observation(40, baseline_index=32), state)

    assert result.decision is Decision.HOLD
    assert result.reason == "surge_released"
    assert result.mutate is True
    assert result.desired_capacity == policy.min_capacity
    assert result.state.in_surge is False


def test_surge_release_in_approval_mode_notifies_without_mutating():
    policy = make_policy(require_manual_approval=True)
    state = WatchState(in_surge=True, last_capacity=6)
    result = _evaluate(policy, make_observation(40, baseline_index=32), state)

    assert result.decision is Decision.HOLD
    assert result.reason == "surge_released_pending_approval"
    assert result.mutate is False
    assert result.notify is True


def test_surge_release_inside_cooldown_is_suppressed():
    policy = make_policy(require_manual_approval=False, cooldown_minutes=30)
    state = WatchState(
        in_surge=True,
        last_capacity=6,
        last_action_at_utc=to_iso8601(NOW - dt.timedelta(minutes=2)),
    )
    result = _evaluate(policy, make_observation(40, baseline_index=32), state)

    assert result.decision is Decision.COOLDOWN_ACTIVE
    assert result.mutate is False


# --- TC-07: ceiling clamping -------------------------------------------------


def test_capacity_request_above_ceiling_is_clamped():
    policy = make_policy(require_manual_approval=False, min_capacity=2, max_capacity_ceiling=10)
    result = _evaluate(policy, make_observation(95, baseline_index=12))

    assert result.decision is Decision.WARM_STAGE
    assert result.desired_capacity == policy.max_capacity_ceiling
    assert result.clamped is True
    assert result.state.last_capacity == 10


@pytest.mark.parametrize(
    ("min_capacity", "ceiling", "ratio", "expected", "clamped"),
    [
        (0, 5, 2.0, 2, False),
        (1, 5, 2.4, 3, False),
        (2, 10, 2.75, 6, False),
        (4, 24, 2.18, 9, False),
        (2, 10, 7.92, 10, True),
        (5, 5, 3.0, 5, True),
        (3, 18, 1.0, 3, False),
    ],
)
def test_desired_capacity_is_bounded(min_capacity, ceiling, ratio, expected, clamped):
    policy = make_policy(min_capacity=min_capacity, max_capacity_ceiling=ceiling)
    capacity, was_clamped = desired_capacity_for(policy, ratio)

    assert capacity == expected
    assert was_clamped is clamped
    assert min(min_capacity, ceiling) <= capacity <= ceiling


def test_desired_capacity_never_drops_below_the_floor():
    policy = make_policy(min_capacity=6, max_capacity_ceiling=12)
    capacity, clamped = desired_capacity_for(policy, 0.2)

    assert capacity == 6
    assert clamped is False


# --- TC-07: circuit breaker --------------------------------------------------


def test_open_circuit_breaker_blocks_any_mutation():
    policy = make_policy(require_manual_approval=False, circuit_breaker_threshold=3)
    state = WatchState(in_surge=True, last_capacity=6, consecutive_errors=3)
    result = _evaluate(policy, make_observation(99, baseline_index=12), state)

    assert result.decision is Decision.ERROR
    assert result.reason == "circuit_breaker_open"
    assert result.severity is Severity.HIGH
    assert result.mutate is False
    assert result.notify is True
    assert result.state.consecutive_errors == 3


def test_error_evaluation_increments_the_breaker_counter():
    policy = make_policy(circuit_breaker_threshold=3)
    first = error_evaluation(
        policy=policy,
        state=WatchState(),
        now=NOW,
        error="upstream 503",
        reason="adapter_transient_error",
        retries=2,
    )

    assert first.decision is Decision.ERROR
    assert first.reason == "adapter_transient_error"
    assert first.severity is Severity.WARNING
    assert first.state.consecutive_errors == 1
    assert first.retries == 2


def test_error_evaluation_trips_the_breaker_at_the_threshold():
    policy = make_policy(circuit_breaker_threshold=3)
    tripped = error_evaluation(
        policy=policy,
        state=WatchState(consecutive_errors=2),
        now=NOW,
        error="upstream 503",
        reason="adapter_transient_error",
        retries=3,
    )

    assert tripped.reason == "circuit_breaker_open"
    assert tripped.severity is Severity.HIGH
    assert tripped.state.consecutive_errors == 3
    assert tripped.detail["circuit_breaker_open"] is True


def test_successful_evaluation_clears_the_breaker_counter():
    policy = make_policy()
    state = WatchState(consecutive_errors=2)
    result = _evaluate(policy, make_observation(36, baseline_index=32), state)

    assert result.state.consecutive_errors == 0


# --- Primitives --------------------------------------------------------------


def test_delta_ratio_handles_a_zero_baseline():
    assert delta_ratio_for(50, 0) == 0.0
    assert delta_ratio_for(88, 34) == pytest.approx(2.588235, abs=1e-6)


def test_is_spike_requires_both_conditions():
    policy = make_policy()
    entry = policy.watchlist[0]

    assert is_spike(entry, make_observation(88, baseline_index=32), 2.75) is True
    assert is_spike(entry, make_observation(69, baseline_index=20), 3.45) is False
    assert is_spike(entry, make_observation(88, baseline_index=80), 1.1) is False


def test_cooldown_helpers_agree_on_the_window():
    state = WatchState(last_action_at_utc=to_iso8601(NOW - dt.timedelta(minutes=10)))

    assert cooldown_deadline(state, 30) == NOW + dt.timedelta(minutes=20)
    assert is_cooldown_active(state, 30, NOW) is True
    assert is_cooldown_active(state, 5, NOW) is False
    assert cooldown_deadline(WatchState(), 30) is None
    assert is_cooldown_active(WatchState(), 30, NOW) is False


def test_applier_guardrail_is_the_last_line_of_defence():
    from surge_guard.actions import ReadinessApplier
    from surge_guard.testing import FakeSSM

    applier = ReadinessApplier(FakeSSM(), parameter_name="/p", max_capacity_ceiling=10)
    with pytest.raises(GuardrailViolation):
        applier.apply(11)
