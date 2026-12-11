# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
"""Signal adapter contract and payload normalisation.

Search interest indices are relative to a query window and region, not raw
event counts, so every adapter must reduce whatever shape its upstream returns
to the same two numbers: a current index and a baseline to compare it against.
That reduction happens here, once, rather than in each adapter.

Zero-PII guarantee: adapters are only permitted to return aggregate index
values and operational metadata. Nothing in the `Observation` type can carry a
customer identifier, and adapters must not add fields to it.
"""

from __future__ import annotations

import abc
import datetime as dt
import statistics
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from ..errors import PermanentSignalError
from ..models import Observation, WatchlistEntry, to_iso8601, utcnow


class SignalAdapter(abc.ABC):
    """Fetches one normalised observation for one watchlist entry."""

    mode: str = "UNKNOWN"

    @abc.abstractmethod
    def fetch(self, entry: WatchlistEntry) -> Observation:
        """Return the current observation for `entry`.

        Raises:
            TransientSignalError: upstream is rate limited, unavailable or slow.
            PermanentSignalError: the request or payload is wrong and a retry
                would fail the same way.
        """


def baseline_from_series(series: Sequence[float], entry: WatchlistEntry) -> float:
    """Baseline index for `entry` given a time series ending at the present.

    The median of the preceding points is used rather than the mean: a single
    spike inside the lookback window should not drag the baseline up and mask
    the surge that follows it. Series shorter than two points fall back to the
    configured baseline.
    """
    history = [float(value) for value in series[:-1]]
    if not history:
        return float(entry.baseline_index)
    median = statistics.median(history)
    return float(median) if median > 0 else float(entry.baseline_index)


def normalise_payload(
    payload: Mapping[str, Any],
    entry: WatchlistEntry,
    *,
    mode: str,
    source: str,
    clock: Callable[[], dt.datetime] = utcnow,
) -> Observation:
    """Reduce an upstream payload to an `Observation`.

    Accepts either an explicit `current_index` (optionally with
    `baseline_index`) or a `series` of index values ordered oldest to newest.
    """
    series_raw = payload.get("series")
    current = payload.get("current_index")
    baseline = payload.get("baseline_index")

    if (
        current is None
        and isinstance(series_raw, Sequence)
        and not isinstance(series_raw, (str, bytes))
        and len(series_raw) > 0
    ):
        try:
            series = [float(value) for value in series_raw]
        except (TypeError, ValueError) as exc:
            raise PermanentSignalError(f"signal series for '{entry.name}' is not numeric") from exc
        current = series[-1]
        if baseline is None:
            baseline = baseline_from_series(series, entry)
        points = len(series)
    else:
        points = 1 if current is not None else 0

    if current is None:
        raise PermanentSignalError(f"signal payload for '{entry.name}' carries neither current_index nor series")

    try:
        current_value = float(current)
        baseline_value = float(entry.baseline_index if baseline is None else baseline)
    except (TypeError, ValueError) as exc:
        raise PermanentSignalError(f"signal payload for '{entry.name}' has non-numeric index values") from exc

    if current_value < 0 or baseline_value < 0:
        raise PermanentSignalError(f"signal payload for '{entry.name}' has negative index values")
    if baseline_value == 0:
        baseline_value = float(entry.baseline_index)

    observed_at = payload.get("observed_at_utc")
    return Observation(
        query_group=entry.name,
        geo=str(payload.get("geo") or entry.geo),
        window=str(payload.get("window") or entry.window),
        current_index=current_value,
        baseline_index=baseline_value,
        observed_at_utc=str(observed_at) if observed_at else to_iso8601(clock()),
        adapter_mode=mode,
        source=source,
        keywords=entry.keywords,
        raw_points=points,
    )
