# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
"""Domain types and the canonical audit record.

The record shape is the contract in docs/architecture.md section 8. Compliance
tooling reads it, so the required field set is pinned in
`REQUIRED_RECORD_FIELDS` and asserted by the test suite (TC-08).
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any

from .errors import ConfigurationError

RECORD_SCHEMA_VERSION = "1.0"

#: Namespace for deterministic event ids. Two evaluations of the same watch in
#: the same minute produce the same id, which makes audit writes idempotent.
EVENT_ID_NAMESPACE = uuid.UUID("6f1b6d26-2f1a-5f45-9c2e-8f0a2b2a7a11")

#: Fields every audit record must carry, per the record contract.
REQUIRED_RECORD_FIELDS: tuple[str, ...] = (
    "schema_version",
    "event_id",
    "evaluated_at_utc",
    "vertical",
    "adapter_mode",
    "geo",
    "query_group",
    "window",
    "current_index",
    "baseline_index",
    "delta_ratio",
    "decision",
)

VERTICALS = ("insurtech", "fintech", "custom")
ADAPTER_MODES = ("OFFICIAL_API", "WEBHOOK_RELAY", "FIXTURE_REPLAY")
WINDOWS = ("now_1d", "now_7d", "today_1m", "today_3m")

#: Floor on how long a raised approval request stays answerable, so that a
#: zero cooldown does not make every request expire before it can be read.
APPROVAL_MINIMUM_WINDOW_MINUTES = 15


def approval_window_minutes(policy: SurgePolicy) -> int:
    """How long a raised approval request stays answerable.

    One cooldown window, so a request and the approval that answers it belong
    to the same window rather than straddling two. The floor keeps a zero
    cooldown from producing requests that expire immediately.
    """
    return max(policy.cooldown_minutes, APPROVAL_MINIMUM_WINDOW_MINUTES)


class Decision(StrEnum):
    """Terminal decision for one evaluation of one watchlist entry."""

    HOLD = "HOLD"
    WARM_STAGE = "WARM_STAGE"
    APPROVAL_REQUIRED = "APPROVAL_REQUIRED"
    COOLDOWN_ACTIVE = "COOLDOWN_ACTIVE"
    ERROR = "ERROR"


class Severity(StrEnum):
    """Operational severity attached to notifications."""

    INFO = "INFO"
    WARNING = "WARNING"
    HIGH = "HIGH"


def utcnow() -> dt.datetime:
    """Timezone-aware current UTC time. Injected in tests, never called there."""
    return dt.datetime.now(tz=dt.UTC)


def to_iso8601(moment: dt.datetime) -> str:
    """Render `moment` as a second-precision ISO 8601 UTC timestamp."""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=dt.UTC)
    return moment.astimezone(dt.UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def from_iso8601(value: str) -> dt.datetime:
    """Parse an ISO 8601 timestamp, accepting the trailing Z form."""
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = dt.datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.UTC)
    return parsed.astimezone(dt.UTC)


def _require(mapping: Mapping[str, Any], key: str, context: str) -> Any:
    if key not in mapping:
        raise ConfigurationError(f"{context} is missing required key '{key}'")
    return mapping[key]


def _as_number(value: Any, context: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigurationError(f"{context} must be a number, got {value!r}")
    return float(value)


def _as_int(value: Any, context: str) -> int:
    number = _as_number(value, context)
    if number != int(number):
        raise ConfigurationError(f"{context} must be a whole number, got {value!r}")
    return int(number)


@dataclass(frozen=True)
class WatchlistEntry:
    """One keyword group and region bound to a spike threshold."""

    name: str
    keywords: tuple[str, ...]
    geo: str
    window: str
    baseline_index: float
    spike_threshold: float
    surge_delta_ratio: float
    release_threshold: float

    @classmethod
    def from_mapping(
        cls, payload: Mapping[str, Any], *, default_delta_ratio: float, hysteresis_release_ratio: float
    ) -> WatchlistEntry:
        context = "watchlist entry"
        name = str(_require(payload, "name", context))
        keywords = tuple(str(k) for k in payload.get("keywords") or ())
        if not keywords:
            raise ConfigurationError(f"watchlist entry '{name}' declares no keywords")
        window = str(payload.get("window") or "now_7d")
        if window not in WINDOWS:
            raise ConfigurationError(f"watchlist entry '{name}' has unsupported window '{window}'")
        baseline = _as_number(_require(payload, "baseline_index", context), f"watchlist entry '{name}' baseline_index")
        spike = _as_number(_require(payload, "spike_threshold", context), f"watchlist entry '{name}' spike_threshold")
        if baseline <= 0:
            raise ConfigurationError(f"watchlist entry '{name}' baseline_index must be greater than 0")
        if spike <= baseline:
            raise ConfigurationError(f"watchlist entry '{name}' spike_threshold must exceed baseline_index")
        ratio = payload.get("surge_delta_ratio")
        resolved_ratio = (
            default_delta_ratio if ratio is None else _as_number(ratio, f"watchlist entry '{name}' surge_delta_ratio")
        )
        if resolved_ratio <= 1:
            raise ConfigurationError(f"watchlist entry '{name}' surge_delta_ratio must be greater than 1")
        release = payload.get("release_threshold")
        resolved_release = (
            spike * hysteresis_release_ratio
            if release is None
            else _as_number(release, f"watchlist entry '{name}' release_threshold")
        )
        return cls(
            name=name,
            keywords=keywords,
            geo=str(_require(payload, "geo", context)),
            window=window,
            baseline_index=baseline,
            spike_threshold=spike,
            surge_delta_ratio=resolved_ratio,
            release_threshold=resolved_release,
        )


@dataclass(frozen=True)
class SurgePolicy:
    """Resolved, validated policy for one signal-to-readiness binding."""

    name: str
    vertical: str
    min_capacity: int
    max_capacity_ceiling: int
    cooldown_minutes: int
    surge_delta_ratio: float
    hysteresis_release_ratio: float
    require_manual_approval: bool
    guard_enabled: bool
    max_retries: int
    circuit_breaker_threshold: int
    readiness_parameter: str | None
    readiness_target: Mapping[str, Any] | None
    watchlist: tuple[WatchlistEntry, ...]

    @classmethod
    def from_mapping(cls, payload: Mapping[str, Any]) -> SurgePolicy:
        context = "policy"
        vertical = str(payload.get("vertical") or "custom")
        if vertical not in VERTICALS:
            raise ConfigurationError(f"policy vertical must be one of {VERTICALS}, got '{vertical}'")
        min_capacity = _as_int(_require(payload, "min_capacity", context), "policy min_capacity")
        ceiling = _as_int(_require(payload, "max_capacity_ceiling", context), "policy max_capacity_ceiling")
        if min_capacity < 0:
            raise ConfigurationError("policy min_capacity must not be negative")
        if ceiling < 1:
            raise ConfigurationError("policy max_capacity_ceiling must be at least 1")
        if ceiling < min_capacity:
            raise ConfigurationError("policy max_capacity_ceiling must be greater than or equal to min_capacity")
        cooldown = _as_int(payload.get("cooldown_minutes", 30), "policy cooldown_minutes")
        if cooldown < 0:
            raise ConfigurationError("policy cooldown_minutes must not be negative")
        delta_ratio = _as_number(payload.get("surge_delta_ratio", 1.5), "policy surge_delta_ratio")
        if delta_ratio <= 1:
            raise ConfigurationError("policy surge_delta_ratio must be greater than 1")
        release_ratio = _as_number(payload.get("hysteresis_release_ratio", 0.8), "policy hysteresis_release_ratio")
        if not 0 < release_ratio <= 1:
            raise ConfigurationError("policy hysteresis_release_ratio must be greater than 0 and at most 1")
        max_retries = _as_int(payload.get("max_retries", 3), "policy max_retries")
        if max_retries < 0:
            raise ConfigurationError("policy max_retries must not be negative")
        breaker = _as_int(payload.get("circuit_breaker_threshold", 5), "policy circuit_breaker_threshold")
        if breaker < 1:
            raise ConfigurationError("policy circuit_breaker_threshold must be at least 1")

        raw_watchlist = payload.get("watchlist") or ()
        if not isinstance(raw_watchlist, Sequence) or isinstance(raw_watchlist, (str, bytes)) or not raw_watchlist:
            raise ConfigurationError("policy watchlist must be a non-empty list")
        entries = tuple(
            WatchlistEntry.from_mapping(item, default_delta_ratio=delta_ratio, hysteresis_release_ratio=release_ratio)
            for item in raw_watchlist
        )
        names = [entry.name for entry in entries]
        if len(set(names)) != len(names):
            raise ConfigurationError("policy watchlist entry names must be unique")

        approval = payload.get("require_manual_approval", True)
        if not isinstance(approval, bool):
            raise ConfigurationError("policy require_manual_approval must be a boolean")

        guard = payload.get("guard_enabled", False)
        if not isinstance(guard, bool):
            raise ConfigurationError("policy guard_enabled must be a boolean")

        readiness_parameter = payload.get("readiness_parameter")
        return cls(
            name=str(payload.get("name") or "default"),
            vertical=vertical,
            min_capacity=min_capacity,
            max_capacity_ceiling=ceiling,
            cooldown_minutes=cooldown,
            surge_delta_ratio=delta_ratio,
            hysteresis_release_ratio=release_ratio,
            require_manual_approval=approval,
            guard_enabled=guard,
            max_retries=max_retries,
            circuit_breaker_threshold=breaker,
            readiness_parameter=None if readiness_parameter is None else str(readiness_parameter),
            readiness_target=payload.get("readiness_target"),
            watchlist=entries,
        )

    def entry(self, name: str) -> WatchlistEntry:
        for item in self.watchlist:
            if item.name == name:
                return item
        raise KeyError(name)


@dataclass(frozen=True)
class Observation:
    """One normalised signal observation, ready for evaluation."""

    query_group: str
    geo: str
    window: str
    current_index: float
    baseline_index: float
    observed_at_utc: str
    adapter_mode: str
    source: str
    keywords: tuple[str, ...] = ()
    raw_points: int = 0


@dataclass(frozen=True)
class PendingApproval:
    """One outstanding readiness approval, waiting for a human to authorise it.

    Raised by the decision engine when the policy is in approval mode and the
    signal is spiking. It carries everything the approval path needs to act
    later without re-deriving anything: which sealed record it refers to, what
    capacity was proposed, and when the request stops being answerable.

    The `sha256` and `audit_key` tie the request to the exact sealed object
    that was written when it was raised, so an approval cannot be redirected at
    a record that was never produced.
    """

    event_id: str
    capacity: int
    sha256: str
    audit_key: str
    requested_at_utc: str
    expires_at_utc: str
    current_index: float = 0.0
    baseline_index: float = 0.0
    delta_ratio: float = 0.0

    @classmethod
    def from_mapping(cls, payload: Mapping[str, Any] | None) -> PendingApproval | None:
        if not payload:
            return None
        try:
            return cls(
                event_id=str(payload["event_id"]),
                capacity=int(payload["capacity"]),
                sha256=str(payload["sha256"]),
                audit_key=str(payload["audit_key"]),
                requested_at_utc=str(payload["requested_at_utc"]),
                expires_at_utc=str(payload["expires_at_utc"]),
                current_index=float(payload.get("current_index", 0.0)),
                baseline_index=float(payload.get("baseline_index", 0.0)),
                delta_ratio=float(payload.get("delta_ratio", 0.0)),
            )
        except (KeyError, TypeError, ValueError):
            return None

    def to_mapping(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "capacity": self.capacity,
            "sha256": self.sha256,
            "audit_key": self.audit_key,
            "requested_at_utc": self.requested_at_utc,
            "expires_at_utc": self.expires_at_utc,
            "current_index": self.current_index,
            "baseline_index": self.baseline_index,
            "delta_ratio": self.delta_ratio,
        }

    def is_expired(self, now: dt.datetime) -> bool:
        """True once the request is too old to act on."""
        return now >= from_iso8601(self.expires_at_utc)


@dataclass(frozen=True)
class WatchState:
    """Durable decision state for one watchlist entry.

    Persisted as JSON next to the audit trail. Keeping it append-only in the
    same Object Lock bucket means the cooldown and circuit-breaker history is
    itself auditable.
    """

    in_surge: bool = False
    last_decision: str | None = None
    last_action_at_utc: str | None = None
    last_capacity: int | None = None
    consecutive_errors: int = 0
    updated_at_utc: str | None = None
    pending_approval: PendingApproval | None = None

    @classmethod
    def from_mapping(cls, payload: Mapping[str, Any] | None) -> WatchState:
        if not payload:
            return cls()
        return cls(
            in_surge=bool(payload.get("in_surge", False)),
            last_decision=payload.get("last_decision"),
            last_action_at_utc=payload.get("last_action_at_utc"),
            last_capacity=None if payload.get("last_capacity") is None else int(payload["last_capacity"]),
            consecutive_errors=int(payload.get("consecutive_errors", 0) or 0),
            updated_at_utc=payload.get("updated_at_utc"),
            pending_approval=PendingApproval.from_mapping(payload.get("pending_approval")),
        )

    def to_mapping(self) -> dict[str, Any]:
        return {
            "in_surge": self.in_surge,
            "last_decision": self.last_decision,
            "last_action_at_utc": self.last_action_at_utc,
            "last_capacity": self.last_capacity,
            "consecutive_errors": self.consecutive_errors,
            "updated_at_utc": self.updated_at_utc,
            "pending_approval": None if self.pending_approval is None else self.pending_approval.to_mapping(),
        }

    def with_updates(self, **changes: Any) -> WatchState:
        return replace(self, **changes)


@dataclass(frozen=True)
class Evaluation:
    """Outcome of the decision function for one watchlist entry."""

    decision: Decision
    reason: str
    desired_capacity: int
    previous_capacity: int | None
    clamped: bool
    delta_ratio: float
    mutate: bool
    notify: bool
    severity: Severity
    cooldown_until_utc: str | None
    state: WatchState
    retries: int = 0
    error: str | None = None
    detail: Mapping[str, Any] = field(default_factory=dict)


def deterministic_event_id(*parts: Any) -> str:
    """Stable event id for an evaluation, so retries do not fork the audit trail."""
    return str(uuid.uuid5(EVENT_ID_NAMESPACE, "|".join(str(part) for part in parts)))


def build_record(
    *,
    policy: SurgePolicy,
    entry: WatchlistEntry,
    observation: Observation | None,
    evaluation: Evaluation,
    environment: str,
    evaluated_at: dt.datetime,
    adapter_mode: str,
    approval_expires_at_utc: str | None = None,
    guard: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Assemble the canonical audit record for one evaluation.

    When the adapter failed there is no observation, so index values fall back
    to the configured baseline and the record still carries every required
    field. An ERROR record with holes in it is useless to an auditor.
    """
    evaluated_at_utc = to_iso8601(evaluated_at)
    minute_bucket = evaluated_at_utc[:16]
    current_index = entry.baseline_index if observation is None else observation.current_index
    baseline_index = entry.baseline_index if observation is None else observation.baseline_index

    record: dict[str, Any] = {
        "schema_version": RECORD_SCHEMA_VERSION,
        "event_id": deterministic_event_id(
            environment, policy.name, entry.name, entry.geo, entry.window, minute_bucket
        ),
        "evaluated_at_utc": evaluated_at_utc,
        "vertical": policy.vertical,
        "adapter_mode": adapter_mode,
        "geo": entry.geo,
        "query_group": entry.name,
        "window": entry.window,
        "current_index": current_index,
        "baseline_index": baseline_index,
        "delta_ratio": evaluation.delta_ratio,
        "decision": evaluation.decision.value,
        "environment": environment,
        "policy_name": policy.name,
        "reason": evaluation.reason,
        "severity": evaluation.severity.value,
        "keywords": list(entry.keywords),
        "observed_at_utc": None if observation is None else observation.observed_at_utc,
        "signal_source": None if observation is None else observation.source,
        "retries": evaluation.retries,
        "error": evaluation.error,
        "action": {
            "desired_capacity": evaluation.desired_capacity,
            "previous_capacity": evaluation.previous_capacity,
            "clamped_to_ceiling": evaluation.clamped,
            "applied": evaluation.mutate,
            "approval_required": evaluation.decision is Decision.APPROVAL_REQUIRED,
            "readiness_parameter": policy.readiness_parameter,
            "cooldown_until_utc": evaluation.cooldown_until_utc,
        },
        "approval": {
            "requested": evaluation.decision is Decision.APPROVAL_REQUIRED,
            "expires_at_utc": approval_expires_at_utc,
            "window_minutes": approval_window_minutes(policy),
        },
        "guard": {
            "mode": "GUARD" if policy.guard_enabled else "READINESS",
            "armed": bool((guard or {}).get("armed")),
            "corrected": bool((guard or {}).get("corrected")),
            "reason": (guard or {}).get("reason"),
        },
        "guardrails": {
            "min_capacity": policy.min_capacity,
            "max_capacity_ceiling": policy.max_capacity_ceiling,
            "cooldown_minutes": policy.cooldown_minutes,
            "spike_threshold": entry.spike_threshold,
            "surge_delta_ratio": entry.surge_delta_ratio,
            "release_threshold": entry.release_threshold,
            "require_manual_approval": policy.require_manual_approval,
            "circuit_breaker_threshold": policy.circuit_breaker_threshold,
        },
    }
    if evaluation.detail:
        record["detail"] = dict(evaluation.detail)
    return record


def missing_record_fields(record: Mapping[str, Any]) -> tuple[str, ...]:
    """Required record fields that are absent or null."""
    return tuple(name for name in REQUIRED_RECORD_FIELDS if record.get(name) is None)
