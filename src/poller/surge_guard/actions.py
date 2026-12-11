# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
"""Side effects: readiness setpoint, notifications and dead-lettering.

The readiness action is deliberately small. The default path writes a bounded
integer to one SSM parameter; downstream systems decide what to do with it.
Only when an operator configures `readiness_target` does the worker touch
Application Auto Scaling, and even then it may only raise the minimum capacity
of an already-registered target, never create one.

`apply` re-checks the ceiling before every write. The decision engine already
clamps, so this can only fire if a future change breaks that invariant, which
is exactly when you want a hard stop rather than a scaling event.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from .aws import is_not_found, is_throttle
from .canonical import canonical_json
from .errors import GuardrailViolation, TargetError, TransientTargetError

SUBJECT_MAX_LENGTH = 100


class ReadinessApplier:
    """Applies bounded readiness capacity changes."""

    def __init__(
        self,
        ssm_client: Any,
        *,
        parameter_name: str | None,
        max_capacity_ceiling: int,
        min_capacity: int = 0,
        application_autoscaling_client: Any | None = None,
        readiness_target: Mapping[str, Any] | None = None,
    ) -> None:
        self._ssm = ssm_client
        self._parameter_name = parameter_name
        self._ceiling = int(max_capacity_ceiling)
        self._floor = int(min_capacity)
        self._app_autoscaling = application_autoscaling_client
        self._target = dict(readiness_target) if readiness_target else None

    @property
    def parameter_name(self) -> str | None:
        return self._parameter_name

    @property
    def target_configured(self) -> bool:
        """True when a scaling target has been configured to guard.

        The guard needs to tell "no target was configured" apart from "a
        target was configured but is not registered", because the two are
        different problems with different fixes.
        """
        return self._target is not None and self._app_autoscaling is not None

    def current_capacity(self) -> int | None:
        """Read the live setpoint, or None if it is absent or unreadable.

        A missing or malformed setpoint must not stop an evaluation: the audit
        record simply records that the previous value was unknown.
        """
        if not self._parameter_name or self._ssm is None:
            return None
        try:
            response = self._ssm.get_parameter(Name=self._parameter_name)
        except Exception as exc:  # noqa: BLE001 - absence is normal, other faults are logged by the caller
            if is_not_found(exc):
                return None
            raise
        try:
            return int(str(response["Parameter"]["Value"]).strip())
        except (KeyError, TypeError, ValueError):
            return None

    def apply(self, capacity: int) -> dict[str, Any]:
        """Write `capacity` to the setpoint, and to the optional scaling target."""
        applied = self.write_setpoint(capacity)

        if self._target and self._app_autoscaling is not None:
            try:
                self._app_autoscaling.register_scalable_target(
                    ServiceNamespace=self._target["service_namespace"],
                    ResourceId=self._target["resource_id"],
                    ScalableDimension=self._target["scalable_dimension"],
                    MinCapacity=capacity,
                    MaxCapacity=self._ceiling,
                )
            except Exception as exc:  # noqa: BLE001 - mapped onto the retry split
                if is_throttle(exc):
                    raise TransientTargetError(f"scalable target update was throttled: {exc}") from exc
                raise TargetError(f"scalable target update failed: {exc}") from exc
            applied["scalable_target"] = dict(self._target)

        return applied

    def write_setpoint(self, capacity: int) -> dict[str, Any]:
        """Write `capacity` to the setpoint only, without touching the target.

        Guard mode uses this to pull a setpoint that something else raised
        above the ceiling back down, without disturbing the target.
        """
        if capacity > self._ceiling:
            raise GuardrailViolation(f"refusing to write capacity {capacity} above the ceiling of {self._ceiling}")
        if capacity < 0:
            raise GuardrailViolation(f"refusing to write negative capacity {capacity}")
        if not self._parameter_name or self._ssm is None:
            raise TargetError("no readiness parameter is configured")

        try:
            self._ssm.put_parameter(
                Name=self._parameter_name,
                Value=str(capacity),
                Type="String",
                Overwrite=True,
            )
        except Exception as exc:  # noqa: BLE001 - mapped onto the retry split
            if is_throttle(exc):
                raise TransientTargetError(f"readiness setpoint write was throttled: {exc}") from exc
            raise TargetError(f"readiness setpoint write failed: {exc}") from exc
        return {"parameter_name": self._parameter_name, "capacity": capacity}

    # --- Guard mode --------------------------------------------------------
    #
    # The guard needs to read the target before it touches it, so that it can
    # tell an out-of-band scale-up from a target that was already in bounds.

    def describe_target(self) -> dict[str, Any] | None:
        """The registered target's current MinCapacity and MaxCapacity.

        Returns None when there is no target configured, or when the target is
        not registered. A missing `MaxCapacity` in the response is an error
        rather than a value of zero, because reading it as zero would make the
        guard register the target's maximum at zero.
        """
        if self._target is None or self._app_autoscaling is None:
            return None
        response = self._app_autoscaling.describe_scalable_targets(
            ServiceNamespace=self._target["service_namespace"],
            ResourceIds=[self._target["resource_id"]],
            ScalableDimension=self._target["scalable_dimension"],
        )
        targets = list(response.get("ScalableTargets") or []) if isinstance(response, Mapping) else []
        if not targets:
            return None
        target = targets[0]
        if "MaxCapacity" not in target or "MinCapacity" not in target:
            raise TargetError("the scaling target response carried no capacity bounds")
        return {
            "min_capacity": int(target["MinCapacity"]),
            "max_capacity": int(target["MaxCapacity"]),
        }

    def describe_scaling_policies(self) -> list[dict[str, Any]]:
        """The scaling policies attached to the target.

        Any policy found here belongs to something other than this module, and
        a guard cannot hold a line against another scaler.
        """
        if self._target is None or self._app_autoscaling is None:
            return []
        response = self._app_autoscaling.describe_scaling_policies(
            ServiceNamespace=self._target["service_namespace"],
            ResourceId=self._target["resource_id"],
            ScalableDimension=self._target["scalable_dimension"],
        )
        if not isinstance(response, Mapping):
            return []
        return list(response.get("ScalingPolicies") or [])

    def hold_ceiling(self, observed_min: int, observed_max: int) -> dict[str, Any]:
        """Pin the target's maximum to the ceiling, and its floor to match.

        The floor is lowered too when it is above the ceiling, because a
        scalable target whose minimum exceeds its maximum is invalid and AWS
        would reject the registration. The floor is never raised.
        """
        if self._target is None or self._app_autoscaling is None:
            raise TargetError("no readiness target is configured")
        floor = min(observed_min, self._ceiling)
        try:
            self._app_autoscaling.register_scalable_target(
                ServiceNamespace=self._target["service_namespace"],
                ResourceId=self._target["resource_id"],
                ScalableDimension=self._target["scalable_dimension"],
                MinCapacity=floor,
                MaxCapacity=self._ceiling,
            )
        except Exception as exc:  # noqa: BLE001 - mapped onto the retry split
            if is_throttle(exc):
                raise TransientTargetError(f"guard ceiling write was throttled: {exc}") from exc
            raise TargetError(f"guard ceiling write failed: {exc}") from exc
        return {
            "min_capacity": floor,
            "max_capacity": self._ceiling,
            "previous_min_capacity": observed_min,
            "previous_max_capacity": observed_max,
        }


class Notifier:
    """Publishes approval requests, state changes and operational alerts."""

    def __init__(self, sns_client: Any, *, topic_arn: str | None) -> None:
        self._sns = sns_client
        self._topic_arn = topic_arn

    @staticmethod
    def subject_for(record: Mapping[str, Any]) -> str:
        subject = (
            f"[{record.get('severity')}] {record.get('decision')} "
            f"{record.get('query_group')}@{record.get('geo')} ({record.get('environment')})"
        )
        return subject[:SUBJECT_MAX_LENGTH]

    def publish(
        self, record: Mapping[str, Any], *, sha256: str | None = None, audit_key: str | None = None
    ) -> str | None:
        """Publish `record` to the alert topic. Returns the message id, if any."""
        if not self._topic_arn or self._sns is None:
            return None
        message = {
            "decision": record.get("decision"),
            "reason": record.get("reason"),
            "severity": record.get("severity"),
            "audit": {"key": audit_key, "sha256": sha256},
            "record": dict(record),
        }
        response = self._sns.publish(
            TopicArn=self._topic_arn,
            Subject=self.subject_for(record),
            Message=canonical_json(message),
            MessageAttributes={
                "decision": {"DataType": "String", "StringValue": str(record.get("decision"))},
                "severity": {"DataType": "String", "StringValue": str(record.get("severity"))},
                "environment": {"DataType": "String", "StringValue": str(record.get("environment"))},
            },
        )
        return None if not isinstance(response, Mapping) else response.get("MessageId")


class DeadLetterRouter:
    """Routes evaluations that could not be completed to the DLQ for triage."""

    def __init__(self, sqs_client: Any, *, queue_url: str | None) -> None:
        self._sqs = sqs_client
        self._queue_url = queue_url

    def route(self, payload: Mapping[str, Any]) -> str | None:
        """Send `payload` to the DLQ. Returns the message id, if any."""
        if not self._queue_url or self._sqs is None:
            return None
        response = self._sqs.send_message(
            QueueUrl=self._queue_url,
            MessageBody=json.dumps(payload, sort_keys=True, default=str),
        )
        return None if not isinstance(response, Mapping) else response.get("MessageId")
