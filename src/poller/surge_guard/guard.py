# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
"""Guard mode: holding the capacity ceiling, rather than proposing it.

In readiness mode the module writes a bounded setpoint when it has a
decision to make. In guard mode it also holds the ceiling: every evaluation
it checks the scaling target and pulls it back if something else moved it
above the limit.

Two rules shape everything here.

**The guard refuses to act on a faulty reading.** A throttled describe, a
missing target, a response without capacity bounds, or another scaling policy
attached to the target all mean the guard cannot prove it is safe to act. In
every one of those cases it does not act, and it says why. A guard that
guesses is worse than no guard.

**The guard holds the ceiling and leaves the floor alone.** It lowers the
target's maximum to the ceiling and never raises it. It lowers the floor only
when the floor is above the ceiling, because a target whose minimum exceeds
its maximum is invalid. It never scales the floor up, so an autoscaler that
legitimately owns the floor stays in charge of the floor.

The setpoint is untrusted input. The break-glass path and any other writer
can put a number above the ceiling in it, so the guard reads it back and
corrects it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from .aws import is_throttle
from .errors import TargetError

#: Reasons the guard can report. They appear in the audit record, in the log
#: line and in the alarm, so an operator can tell a conflict from a fault.
GUARD_DISABLED = "guard_disabled"
GUARD_ARMED = "guard_armed"
GUARD_NO_TARGET = "guard_no_target"
GUARD_TARGET_MISSING = "guard_target_missing"
GUARD_CONFLICTING_SCALER = "guard_conflicting_scaler"
GUARD_DESCRIBE_FAILED = "guard_describe_failed"
GUARD_MALFORMED_TARGET = "guard_malformed_target"
GUARD_CEILING_ENFORCED = "guard_ceiling_enforced"
GUARD_SETPOINT_CORRECTED = "guard_setpoint_corrected"


@dataclass(frozen=True)
class GuardOutcome:
    """What the guard did, or why it did nothing."""

    armed: bool = False
    corrected: bool = False
    reason: str = GUARD_DISABLED
    capacity: int | None = None
    transient: bool = False
    detail: Mapping[str, Any] = field(default_factory=dict)

    def as_record_fields(self) -> dict[str, Any]:
        """The projection that goes into the audit record."""
        return {
            "armed": self.armed,
            "corrected": self.corrected,
            "reason": self.reason,
            "capacity": self.capacity,
            "transient": self.transient,
        }


def enforce(
    *,
    applier: Any,
    ceiling: int,
    live_setpoint: int | None,
    logger: Any = None,
) -> GuardOutcome:
    """Hold the ceiling for one evaluation cycle.

    `applier` is a `ReadinessApplier`. The function never raises for a
    fault it can describe; it returns the reason instead, so that one broken
    watch does not stop the cycle.
    """
    # The setpoint is untrusted. Anything above the ceiling is corrected
    # before the target is looked at, because a wrong number here is a wrong
    # number the module would otherwise act on.
    if live_setpoint is not None and live_setpoint > ceiling:
        try:
            applier.write_setpoint(ceiling)
        except TargetError as exc:
            return GuardOutcome(
                reason=GUARD_DESCRIBE_FAILED,
                transient=is_throttle(exc),
                detail={"error": str(exc), "setpoint": live_setpoint},
            )
        return GuardOutcome(
            corrected=True,
            reason=GUARD_SETPOINT_CORRECTED,
            capacity=ceiling,
            detail={"previous_setpoint": live_setpoint},
        )

    if not applier.target_configured:
        return GuardOutcome(reason=GUARD_NO_TARGET)

    try:
        target = applier.describe_target()
    except TargetError as exc:
        return GuardOutcome(
            reason=GUARD_DESCRIBE_FAILED,
            transient=is_throttle(exc),
            detail={"error": str(exc)},
        )
    except Exception as exc:  # noqa: BLE001 - a fault we can describe is not a crash
        return GuardOutcome(
            reason=GUARD_DESCRIBE_FAILED,
            transient=is_throttle(exc),
            detail={"error": str(exc)},
        )

    if target is None:
        # A target was configured but is not registered, which is a different
        # problem from not configuring one at all.
        return GuardOutcome(reason=GUARD_TARGET_MISSING)

    try:
        policies = applier.describe_scaling_policies()
    except TargetError as exc:
        return GuardOutcome(
            reason=GUARD_DESCRIBE_FAILED,
            transient=is_throttle(exc),
            detail={"error": str(exc)},
        )
    except Exception as exc:  # noqa: BLE001
        return GuardOutcome(
            reason=GUARD_DESCRIBE_FAILED,
            transient=is_throttle(exc),
            detail={"error": str(exc)},
        )

    if policies:
        # Something else can scale this target. A guard that re-asserts the
        # ceiling against another scaler produces a fight neither side wins,
        # and the thrash looks exactly like an incident.
        return GuardOutcome(
            reason=GUARD_CONFLICTING_SCALER,
            detail={"policy_names": [str(p.get("PolicyName")) for p in policies]},
        )

    observed_min = int(target["min_capacity"])
    observed_max = int(target["max_capacity"])

    if observed_max <= ceiling and observed_min <= ceiling:
        return GuardOutcome(
            armed=True,
            reason=GUARD_ARMED,
            capacity=observed_max,
            detail={"min_capacity": observed_min, "max_capacity": observed_max},
        )

    try:
        applied = applier.hold_ceiling(observed_min, observed_max)
    except TargetError as exc:
        return GuardOutcome(
            reason=GUARD_DESCRIBE_FAILED,
            transient=is_throttle(exc),
            detail={"error": str(exc)},
        )

    outcome = GuardOutcome(
        armed=True,
        corrected=True,
        reason=GUARD_CEILING_ENFORCED,
        capacity=int(applied["max_capacity"]),
        detail=dict(applied),
    )
    if logger is not None:
        logger.info(
            "surge guard enforced the capacity ceiling",
            previous_max_capacity=observed_max,
            previous_min_capacity=observed_min,
            max_capacity=outcome.capacity,
        )
    return outcome
