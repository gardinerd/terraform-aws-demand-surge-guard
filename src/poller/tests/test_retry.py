# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
"""TC-07: retry budget, exponential growth, jitter bounds and the
transient/permanent split."""

from __future__ import annotations

import pytest

from surge_guard.errors import PermanentSignalError, TransientSignalError
from surge_guard.retry import backoff_delay, retry_call, sequence_rng
from surge_guard.testing import collecting_sleep

NO_JITTER = {"rng": lambda: 0.5}


def test_backoff_grows_exponentially_and_is_capped():
    delays = [backoff_delay(attempt, base_delay=0.5, max_delay=8.0, **NO_JITTER) for attempt in range(7)]

    assert delays == [0.5, 1.0, 2.0, 4.0, 8.0, 8.0, 8.0]


def test_jitter_stays_inside_the_configured_band():
    lowest = backoff_delay(2, base_delay=1.0, max_delay=60.0, jitter_ratio=0.25, rng=lambda: 0.0)
    highest = backoff_delay(2, base_delay=1.0, max_delay=60.0, jitter_ratio=0.25, rng=lambda: 1.0)

    assert lowest == pytest.approx(3.0)
    assert highest == pytest.approx(5.0)


def test_jitter_can_be_disabled():
    assert backoff_delay(3, base_delay=1.0, max_delay=60.0, jitter_ratio=0.0, rng=lambda: 0.0) == 8.0


def test_invalid_backoff_arguments_are_rejected():
    with pytest.raises(ValueError):
        backoff_delay(-1)
    with pytest.raises(ValueError):
        backoff_delay(0, jitter_ratio=1.0)


def test_transient_failures_are_retried_until_the_budget_is_spent():
    sleep, delays = collecting_sleep()
    attempts = {"count": 0}

    def flaky():
        attempts["count"] += 1
        raise TransientSignalError("upstream 503", status=503)

    with pytest.raises(TransientSignalError):
        retry_call(flaky, max_retries=3, retry_on=(TransientSignalError,), sleep=sleep, **NO_JITTER)

    assert attempts["count"] == 4  # the initial call plus three retries
    assert delays == [0.5, 1.0, 2.0]


def test_a_recovering_call_returns_its_value():
    sleep, delays = collecting_sleep()
    attempts = {"count": 0}

    def recovering():
        attempts["count"] += 1
        if attempts["count"] < 3:
            raise TransientSignalError("upstream 429", status=429)
        return "ok"

    assert retry_call(recovering, max_retries=5, retry_on=(TransientSignalError,), sleep=sleep, **NO_JITTER) == "ok"
    assert delays == [0.5, 1.0]


def test_permanent_failures_do_not_burn_the_retry_budget():
    sleep, delays = collecting_sleep()
    attempts = {"count": 0}

    def broken():
        attempts["count"] += 1
        raise PermanentSignalError("upstream 404", status=404)

    with pytest.raises(PermanentSignalError):
        retry_call(broken, max_retries=5, retry_on=(TransientSignalError,), sleep=sleep, **NO_JITTER)

    assert attempts["count"] == 1
    assert delays == []


def test_zero_retries_means_one_attempt():
    sleep, delays = collecting_sleep()

    with pytest.raises(TransientSignalError):
        retry_call(
            lambda: (_ for _ in ()).throw(TransientSignalError("nope")),
            max_retries=0,
            retry_on=(TransientSignalError,),
            sleep=sleep,
            **NO_JITTER,
        )

    assert delays == []


def test_retry_callback_sees_every_attempt():
    sleep, _ = collecting_sleep()
    seen: list[tuple[int, float]] = []

    def flaky():
        raise TransientSignalError("upstream 500", status=500)

    with pytest.raises(TransientSignalError):
        retry_call(
            flaky,
            max_retries=2,
            retry_on=(TransientSignalError,),
            sleep=sleep,
            on_retry=lambda attempt, delay, exc: seen.append((attempt, delay)),
            **NO_JITTER,
        )

    assert [attempt for attempt, _ in seen] == [0, 1]


def test_negative_retry_budget_is_rejected():
    with pytest.raises(ValueError):
        retry_call(lambda: None, max_retries=-1, retry_on=(TransientSignalError,))


def test_sequence_rng_is_deterministic_and_cycles():
    rng = sequence_rng([0.0, 1.0])

    assert [rng(), rng(), rng()] == [0.0, 1.0, 0.0]
