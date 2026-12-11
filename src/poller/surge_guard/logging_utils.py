# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
"""Single-line JSON logging.

Every log line is one JSON object, which is what lets CloudWatch Logs metric
filters turn decisions into metrics without granting the worker any
`cloudwatch:PutMetricData` permission. See guardrails.tf.

Log lines are written with `print`, not the `logging` module, so the Lambda
runtime does not prepend its own text and break JSON parsing.
"""

from __future__ import annotations

import json
import os
import platform
import ssl
import sys
from collections.abc import Mapping
from typing import IO, Any

LEVELS: dict[str, int] = {"DEBUG": 10, "INFO": 20, "WARN": 30, "ERROR": 40}

DECISION_LOG_TYPE = "surge_decision"
APPROVAL_LOG_TYPE = "surge_approval"
RUNTIME_LOG_TYPE = "surge_runtime"


class StructuredLogger:
    """Minimal structured logger with a configurable threshold."""

    def __init__(self, level: str = "INFO", stream: IO[str] | None = None) -> None:
        self.level = level.upper() if level.upper() in LEVELS else "INFO"
        self._threshold = LEVELS[self.level]
        self._stream = stream if stream is not None else sys.stdout

    def _write(self, level: str, message: str, fields: Mapping[str, Any]) -> None:
        payload: dict[str, Any] = {"level": level, "message": message}
        payload.update(fields)
        print(json.dumps(payload, sort_keys=True, default=str), file=self._stream)

    def _emit(self, level: str, message: str, fields: Mapping[str, Any]) -> None:
        if LEVELS[level] < self._threshold:
            return
        self._write(level, message, fields)

    def debug(self, message: str, **fields: Any) -> None:
        self._emit("DEBUG", message, fields)

    def info(self, message: str, **fields: Any) -> None:
        self._emit("INFO", message, fields)

    def warn(self, message: str, **fields: Any) -> None:
        self._emit("WARN", message, fields)

    def error(self, message: str, **fields: Any) -> None:
        self._emit("ERROR", message, fields)

    def decision(
        self,
        record: Mapping[str, Any],
        *,
        sha256: str | None = None,
        audit_key: str | None = None,
        setpoint: int | None = None,
        pending_approval: Any = None,
    ) -> None:
        """Emit the metric-filter-shaped projection of an audit record.

        The field names here are a published interface: the metric filter
        patterns in guardrails.tf match on `log_type`, `decision`, `reason` and
        `clamped`. Renaming any of them is a breaking change.
        """
        action = record.get("action") or {}
        guard = record.get("guard") or {}
        payload = {
            "log_type": DECISION_LOG_TYPE,
            "event_id": record.get("event_id"),
            "environment": record.get("environment"),
            "vertical": record.get("vertical"),
            "policy_name": record.get("policy_name"),
            "query_group": record.get("query_group"),
            "geo": record.get("geo"),
            "window": record.get("window"),
            "decision": record.get("decision"),
            "reason": record.get("reason"),
            "severity": record.get("severity"),
            "current_index": record.get("current_index"),
            "baseline_index": record.get("baseline_index"),
            "delta_ratio": record.get("delta_ratio"),
            "desired_capacity": action.get("desired_capacity"),
            "previous_capacity": action.get("previous_capacity"),
            "applied": action.get("applied"),
            "clamped": bool(action.get("clamped_to_ceiling")),
            "setpoint": setpoint,
            "guard_mode": guard.get("mode"),
            "guard_armed": bool(guard.get("armed")),
            "guard_corrected": bool(guard.get("corrected")),
            "guard_reason": guard.get("reason"),
            "approval_pending": pending_approval is not None,
            "pending_approval_event_id": None if pending_approval is None else pending_approval.event_id,
            "retries": record.get("retries"),
            "sha256": sha256,
            "audit_key": audit_key,
        }
        # Decision lines bypass the level threshold: they are the source of the
        # DecisionErrors, CircuitBreakerOpen and CapacityCeilingClamped metrics,
        # and raising log_level must not silently disable those alarms.
        level = "ERROR" if record.get("decision") == "ERROR" else "INFO"
        self._write(level, "surge decision recorded", payload)

    def approval(self, outcome: Mapping[str, Any]) -> None:
        """Emit the outcome of an approval instruction.

        A refusal is as interesting as an approval: an invalid signature is a
        security event, and a stale request is an operational one.
        """
        payload = {"log_type": APPROVAL_LOG_TYPE, **dict(outcome)}
        level = "INFO" if outcome.get("applied") else "WARN"
        self._write(level, "surge approval processed", payload)

    def runtime_posture(self, **fields: Any) -> None:
        """Emit the transport posture the worker is actually running with.

        The hybrid post-quantum TLS layer depends on the runtime's OpenSSL
        knowing the group, and the runtime is not something the module
        controls. Publishing the version and the configuration path means an
        operator can see the posture without reading CloudTrail.
        """
        payload = {
            "log_type": RUNTIME_LOG_TYPE,
            "python_version": platform.python_version(),
            "openssl_version": ssl.OPENSSL_VERSION,
            "openssl_conf": os.environ.get("OPENSSL_CONF"),
            **fields,
        }
        self._write("INFO", "surge runtime posture", payload)
