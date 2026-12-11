# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
"""Bounded retry with exponential backoff and jitter.

`sleep` and `rng` are parameters, not imports, so the tests exercise the real
backoff arithmetic without spending wall-clock time (TC-07).
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable, Iterable, Sequence
from typing import TypeVar

T = TypeVar("T")

DEFAULT_BASE_DELAY_SECONDS = 0.5
DEFAULT_MAX_DELAY_SECONDS = 8.0
DEFAULT_JITTER_RATIO = 0.2


def backoff_delay(
    attempt: int,
    *,
    base_delay: float = DEFAULT_BASE_DELAY_SECONDS,
    max_delay: float = DEFAULT_MAX_DELAY_SECONDS,
    jitter_ratio: float = DEFAULT_JITTER_RATIO,
    rng: Callable[[], float] = random.random,
) -> float:
    """Delay before retry `attempt`, counting from zero.

    Exponential growth capped at `max_delay`, then multiplied by a jitter
    factor in [1 - jitter_ratio, 1 + jitter_ratio] so that a fleet of pollers
    recovering from the same upstream outage does not retry in lockstep.
    """
    if attempt < 0:
        raise ValueError("attempt must not be negative")
    if not 0 <= jitter_ratio < 1:
        raise ValueError("jitter_ratio must be in [0, 1)")
    uncapped = base_delay * (2**attempt)
    capped = min(uncapped, max_delay)
    factor = 1.0 - jitter_ratio + (2.0 * jitter_ratio * rng())
    return round(capped * factor, 6)


def retry_call(
    func: Callable[[], T],
    *,
    max_retries: int,
    retry_on: tuple[type[BaseException], ...],
    base_delay: float = DEFAULT_BASE_DELAY_SECONDS,
    max_delay: float = DEFAULT_MAX_DELAY_SECONDS,
    jitter_ratio: float = DEFAULT_JITTER_RATIO,
    sleep: Callable[[float], None] = time.sleep,
    rng: Callable[[], float] = random.random,
    on_retry: Callable[[int, float, BaseException], None] | None = None,
) -> T:
    """Call `func`, retrying listed exceptions up to `max_retries` times.

    Raises the last exception once the budget is exhausted. Exceptions outside
    `retry_on` propagate immediately; a permanent failure must not burn the
    retry budget.
    """
    if max_retries < 0:
        raise ValueError("max_retries must not be negative")
    attempt = 0
    while True:
        try:
            return func()
        except retry_on as exc:
            if attempt >= max_retries:
                raise
            delay = backoff_delay(
                attempt,
                base_delay=base_delay,
                max_delay=max_delay,
                jitter_ratio=jitter_ratio,
                rng=rng,
            )
            if on_retry is not None:
                on_retry(attempt, delay, exc)
            sleep(delay)
            attempt += 1


def sequence_rng(values: Sequence[float]) -> Callable[[], float]:
    """Deterministic stand-in for `random.random`, cycling through `values`."""
    pool: Iterable[float] = values or (0.5,)
    cursor = {"index": 0}
    materialised = list(pool)

    def _next() -> float:
        value = materialised[cursor["index"] % len(materialised)]
        cursor["index"] += 1
        return value

    return _next
