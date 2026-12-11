# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
"""Lambda entry point and the evaluation cycle.

Order of operations per watchlist entry, and the order matters:

1. load durable state;
2. fetch one observation, retrying only transient failures;
3. reset the circuit-breaker counter, because a fetch succeeded;
4. decide (pure function, no I/O);
5. apply the bounded readiness change, if the policy allows one;
6. write the audit record;
7. notify, persist state, emit the metric-shaped log line.

The audit record is written whatever the outcome, including failures. An
evaluation that left no trace never happened as far as a compliance review is
concerned.
"""

from __future__ import annotations

import datetime as dt
import json
import random
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import partial
from typing import Any

from .actions import DeadLetterRouter, Notifier, ReadinessApplier
from .adapters import SignalAdapter, build_adapter
from .approval import (
    APPROVAL_ALREADY_ANSWERED,
    APPROVAL_APPLIED,
    APPROVAL_DISABLED,
    APPROVAL_EXPIRED,
    APPROVAL_INVALID_SIGNATURE,
    APPROVAL_NO_PENDING_REQUEST,
    APPROVAL_OUT_OF_BOUNDS,
    APPROVAL_RECORD_MISMATCH,
    find_pending_approval,
    verify_signature,
)
from .audit import AuditWriter, verify_envelope
from .aws import build_client
from .config import RuntimeConfig, from_environment
from .decision import error_evaluation, evaluate
from .errors import (
    ConfigurationError,
    GuardrailViolation,
    SignalError,
    SurgeGuardError,
    TargetError,
    TransientSignalError,
    TransientTargetError,
)
from .guard import GuardOutcome
from .guard import enforce as enforce_guard
from .logging_utils import StructuredLogger
from .models import (
    Decision,
    Evaluation,
    Observation,
    PendingApproval,
    Severity,
    SurgePolicy,
    WatchlistEntry,
    WatchState,
    approval_window_minutes,
    build_record,
    to_iso8601,
    utcnow,
)
from .retry import retry_call
from .state import StateStore

#: Reused across warm invocations. Built once, never mutated afterwards.
_RUNTIME: Runtime | None = None


class RetryRecorder:
    """Collects retry attempts so they can be reported in the audit record."""

    def __init__(self) -> None:
        self.attempts: list[dict[str, Any]] = []

    def record(self, attempt: int, delay: float, exc: BaseException) -> None:
        self.attempts.append({"attempt": attempt, "delay_seconds": delay, "error": str(exc)})

    def __len__(self) -> int:
        return len(self.attempts)


@dataclass
class Runtime:
    """Fully wired collaborators for one worker process."""

    config: RuntimeConfig
    adapter: SignalAdapter
    audit: AuditWriter
    state: StateStore
    applier: ReadinessApplier
    notifier: Notifier
    dlq: DeadLetterRouter
    logger: StructuredLogger
    approval_secret: str | None = None
    clock: Callable[[], dt.datetime] = utcnow
    sleep: Callable[[float], None] = time.sleep
    rng: Callable[[], float] = random.random


def resolve_secret(secrets_client: Any, secret_arn: str | None) -> str | None:
    """Fetch the signal credential, accepting a bare string or a JSON secret.

    A JSON secret may use any of `token`, `secret` or `api_key`; anything else
    is a configuration error rather than a silent fall-through to unauthenticated
    requests.
    """
    if not secret_arn or secrets_client is None:
        return None
    response = secrets_client.get_secret_value(SecretId=secret_arn)
    raw = response.get("SecretString") if isinstance(response, Mapping) else None
    if raw is None:
        raise ConfigurationError("the signal secret has no SecretString value")
    text = str(raw).strip()
    if not text.startswith("{"):
        return text
    try:
        document = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ConfigurationError("the signal secret is neither a plain string nor valid JSON") from exc
    for key in ("token", "secret", "api_key"):
        if document.get(key):
            return str(document[key])
    raise ConfigurationError("the signal secret JSON has no 'token', 'secret' or 'api_key' key")


def build_runtime(
    env: Mapping[str, str] | None = None,
    *,
    clients: Mapping[str, Any] | None = None,
    clock: Callable[[], dt.datetime] = utcnow,
    sleep: Callable[[float], None] = time.sleep,
    rng: Callable[[], float] = random.random,
    opener: Any | None = None,
    logger: StructuredLogger | None = None,
) -> Runtime:
    """Wire the worker. Every collaborator can be supplied by the caller."""
    supplied = dict(clients or {})

    def client(service: str) -> Any:
        if service in supplied:
            return supplied[service]
        return build_client(service)  # pragma: no cover - requires boto3

    config = from_environment(env, ssm_client=client("ssm"))
    log = logger if logger is not None else StructuredLogger(config.log_level)

    secret = None
    if config.adapter_mode != "FIXTURE_REPLAY":
        secret = resolve_secret(client("secretsmanager"), config.signal_secret_arn)

    approval_secret = None
    if config.approval_secret_arn:
        approval_secret = resolve_secret(client("secretsmanager"), config.approval_secret_arn)

    adapter = build_adapter(
        mode=config.adapter_mode,
        package_root=config.package_root,
        fixture_file=config.fixture_file,
        endpoint=config.signal_endpoint,
        secret=secret,
        opener=opener,
        clock=clock,
    )

    s3 = client("s3")
    return Runtime(
        config=config,
        adapter=adapter,
        audit=AuditWriter(s3, bucket=config.audit_bucket, prefix=config.audit_prefix, kms_key_arn=config.kms_key_arn),
        state=StateStore(s3, bucket=config.audit_bucket, prefix=config.state_prefix, kms_key_arn=config.kms_key_arn),
        applier=ReadinessApplier(
            client("ssm"),
            parameter_name=config.readiness_parameter,
            max_capacity_ceiling=config.policy.max_capacity_ceiling,
            min_capacity=config.policy.min_capacity,
            application_autoscaling_client=supplied.get("application-autoscaling")
            or (client("application-autoscaling") if config.policy.readiness_target else None),
            readiness_target=config.policy.readiness_target,
        ),
        notifier=Notifier(client("sns"), topic_arn=config.alert_topic_arn),
        dlq=DeadLetterRouter(client("sqs"), queue_url=config.dlq_url),
        logger=log,
        approval_secret=approval_secret,
        clock=clock,
        sleep=sleep,
        rng=rng,
    )


def _finalise(
    runtime: Runtime,
    *,
    policy: SurgePolicy,
    entry: WatchlistEntry,
    observation: Observation | None,
    evaluation: Evaluation,
    evaluated_at: dt.datetime,
    dead_letter: bool,
    setpoint: int | None = None,
    guard: GuardOutcome | None = None,
) -> dict[str, Any]:
    """Write the audit record, notify, persist state and log the decision."""
    approval_expires_at = None
    if evaluation.decision is Decision.APPROVAL_REQUIRED:
        window = approval_window_minutes(policy)
        approval_expires_at = to_iso8601(evaluated_at + dt.timedelta(minutes=window))

    record = build_record(
        policy=policy,
        entry=entry,
        observation=observation,
        evaluation=evaluation,
        environment=runtime.config.environment,
        evaluated_at=evaluated_at,
        adapter_mode=runtime.config.adapter_mode,
        approval_expires_at_utc=approval_expires_at,
        guard=None if guard is None else guard.as_record_fields(),
    )
    written = runtime.audit.write(record)

    if dead_letter:
        runtime.dlq.route(
            {
                "reason": evaluation.reason,
                "error": evaluation.error,
                "policy_name": policy.name,
                "query_group": entry.name,
                "geo": entry.geo,
                "event_id": record["event_id"],
                "audit_key": written["key"],
                "evaluated_at_utc": record["evaluated_at_utc"],
                "retry_attempts": evaluation.retries,
            }
        )

    state = evaluation.state
    if state.pending_approval is not None and state.pending_approval.is_expired(evaluated_at):
        # The window in which it could be answered has closed.
        state = state.with_updates(pending_approval=None)
    if evaluation.decision is Decision.APPROVAL_REQUIRED:
        # The request is now answerable. It carries the digest of the record
        # that was just written, so the approval path can prove later that it
        # is answering this request and not some other one.
        state = state.with_updates(
            pending_approval=PendingApproval(
                event_id=str(record["event_id"]),
                capacity=evaluation.desired_capacity,
                sha256=written["sha256"],
                audit_key=written["key"],
                requested_at_utc=str(record["evaluated_at_utc"]),
                expires_at_utc=str(approval_expires_at),
                current_index=observation.current_index if observation else entry.baseline_index,
                baseline_index=observation.baseline_index if observation else entry.baseline_index,
                delta_ratio=evaluation.delta_ratio,
            )
        )
    elif evaluation.reason == "surge_released":
        # The surge is over, so the request is no longer worth answering.
        state = state.with_updates(pending_approval=None)

    if evaluation.notify:
        runtime.notifier.publish(record, sha256=written["sha256"], audit_key=written["key"])

    runtime.state.save(policy.name, entry.name, state)
    runtime.logger.decision(
        record,
        sha256=written["sha256"],
        audit_key=written["key"],
        setpoint=setpoint,
        pending_approval=state.pending_approval,
    )
    return {"record": record, "audit": written, "state": state}


def _run_guard(runtime: Runtime, live_capacity: int | None) -> GuardOutcome:
    """Hold the capacity ceiling for this cycle, if guard mode is on."""
    policy = runtime.config.policy
    if not policy.guard_enabled:
        return GuardOutcome()
    outcome = enforce_guard(
        applier=runtime.applier,
        ceiling=policy.max_capacity_ceiling,
        live_setpoint=live_capacity,
        logger=runtime.logger,
    )
    if outcome.corrected:
        runtime.logger.warn(
            "surge guard corrected a capacity outside the ceiling",
            reason=outcome.reason,
            capacity=outcome.capacity,
        )
    elif not outcome.armed:
        runtime.logger.warn(
            "surge guard did not arm",
            reason=outcome.reason,
            transient=outcome.transient,
        )
    return outcome


def run_cycle(runtime: Runtime, event: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Evaluate every watchlist entry once and return a summary."""
    policy = runtime.config.policy
    evaluated_at = runtime.clock()
    outstanding: list[str] = []
    summary: dict[str, Any] = {
        "policy_name": policy.name,
        "environment": runtime.config.environment,
        "adapter_mode": runtime.config.adapter_mode,
        "evaluated_at_utc": to_iso8601(evaluated_at),
        "evaluated": 0,
        "errors": 0,
        "decisions": {},
        "results": [],
        "trigger": None if event is None else event.get("trigger"),
    }

    live_capacity: int | None
    try:
        live_capacity = runtime.applier.current_capacity()
    except Exception as exc:  # noqa: BLE001 - never fail a cycle over a setpoint read
        runtime.logger.warn("readiness setpoint could not be read", error=str(exc))
        live_capacity = None

    # The guard holds the ceiling before any decision writes a capacity, so
    # the target is already inside the bound by the time a decision lands.
    guard = _run_guard(runtime, live_capacity)

    for entry in policy.watchlist:
        state = runtime.state.load(policy.name, entry.name)
        if live_capacity is not None and state.last_capacity != live_capacity:
            state = state.with_updates(last_capacity=live_capacity)

        recorder = RetryRecorder()
        observation: Observation | None = None
        try:
            observation = retry_call(
                partial(runtime.adapter.fetch, entry),
                max_retries=policy.max_retries,
                retry_on=(TransientSignalError,),
                sleep=runtime.sleep,
                rng=runtime.rng,
                on_retry=recorder.record,
            )
        except SignalError as exc:
            reason = "adapter_transient_error" if isinstance(exc, TransientSignalError) else "adapter_permanent_error"
            evaluation = error_evaluation(
                policy=policy,
                state=state,
                now=evaluated_at,
                error=str(exc),
                reason=reason,
                retries=len(recorder),
            )
            _finalise(
                runtime,
                policy=policy,
                entry=entry,
                observation=None,
                evaluation=evaluation,
                evaluated_at=evaluated_at,
                dead_letter=True,
                setpoint=live_capacity,
                guard=guard,
            )
            summary["errors"] += 1
            summary["evaluated"] += 1
            summary["decisions"][Decision.ERROR.value] = summary["decisions"].get(Decision.ERROR.value, 0) + 1
            summary["results"].append({"query_group": entry.name, "decision": Decision.ERROR.value, "reason": reason})
            continue

        # A successful fetch closes the circuit breaker for this entry.
        state = state.with_updates(consecutive_errors=0)

        evaluation = evaluate(policy=policy, entry=entry, observation=observation, state=state, now=evaluated_at)

        if evaluation.mutate:
            apply_recorder = RetryRecorder()
            try:
                retry_call(
                    partial(runtime.applier.apply, evaluation.desired_capacity),
                    max_retries=policy.max_retries,
                    retry_on=(TransientTargetError,),
                    sleep=runtime.sleep,
                    rng=runtime.rng,
                    on_retry=apply_recorder.record,
                )
            except (TargetError, GuardrailViolation) as exc:
                evaluation = error_evaluation(
                    policy=policy,
                    state=state,
                    now=evaluated_at,
                    error=str(exc),
                    reason="readiness_target_error",
                    retries=len(apply_recorder),
                )
                _finalise(
                    runtime,
                    policy=policy,
                    entry=entry,
                    observation=observation,
                    evaluation=evaluation,
                    evaluated_at=evaluated_at,
                    dead_letter=True,
                    setpoint=live_capacity,
                    guard=guard,
                )
                summary["errors"] += 1
                summary["evaluated"] += 1
                summary["decisions"][Decision.ERROR.value] = summary["decisions"].get(Decision.ERROR.value, 0) + 1
                summary["results"].append(
                    {"query_group": entry.name, "decision": Decision.ERROR.value, "reason": "readiness_target_error"}
                )
                continue
            live_capacity = evaluation.desired_capacity

        outcome = _finalise(
            runtime,
            policy=policy,
            entry=entry,
            observation=observation,
            evaluation=evaluation,
            evaluated_at=evaluated_at,
            dead_letter=False,
            setpoint=live_capacity,
            guard=guard,
        )
        summary["evaluated"] += 1
        if outcome["state"].pending_approval is not None:
            outstanding.append(entry.name)
        key = evaluation.decision.value
        summary["decisions"][key] = summary["decisions"].get(key, 0) + 1
        summary["results"].append(
            {
                "query_group": entry.name,
                "decision": key,
                "reason": evaluation.reason,
                "desired_capacity": evaluation.desired_capacity,
                "clamped": evaluation.clamped,
                "event_id": outcome["record"]["event_id"],
                "audit_key": outcome["audit"]["key"],
                "sha256": outcome["audit"]["sha256"],
            }
        )

    # Published once per cycle, so the setpoint metric is a gauge of where
    # readiness sits rather than a count of decisions, and the backlog is the
    # exact number of unanswered requests rather than a difference of counters.
    runtime.logger.runtime_posture(
        environment=runtime.config.environment,
        policy_name=policy.name,
        adapter_mode=runtime.config.adapter_mode,
        setpoint=live_capacity,
        approvals_outstanding=len(outstanding),
        guard_mode="GUARD" if policy.guard_enabled else "READINESS",
        guard_armed=guard.armed,
        guard_reason=guard.reason,
    )
    summary["approvals_outstanding"] = len(outstanding)
    summary["guard"] = guard.as_record_fields()

    return summary


def run_approval(runtime: Runtime, request: Mapping[str, Any]) -> dict[str, Any]:
    """Apply a signed approval to a pending readiness request.

    The refusal reasons are deliberately distinct, so an operator can tell a
    forged instruction from a stale request from a request that was never
    raised. A refusal never raises: it is a normal outcome, and the caller
    gets a structured answer either way.
    """
    policy = runtime.config.policy
    now = runtime.clock()
    event_id = str(request.get("event_id") or "").strip()
    signature = request.get("signature")

    def refuse(reason: str, **extra: Any) -> dict[str, Any]:
        outcome: dict[str, Any] = {
            "approved": False,
            "applied": False,
            "reason": reason,
            "event_id": event_id or None,
            "evaluated_at_utc": to_iso8601(now),
        }
        outcome.update(extra)
        runtime.logger.approval(outcome)
        return outcome

    if not event_id:
        return refuse(APPROVAL_NO_PENDING_REQUEST)

    secret = runtime.approval_secret
    if not secret:
        return refuse(APPROVAL_DISABLED)

    if not verify_signature(secret, event_id, signature):
        return refuse(APPROVAL_INVALID_SIGNATURE)

    found = find_pending_approval(policy, runtime.state.load, event_id)
    if found is None:
        return refuse(APPROVAL_NO_PENDING_REQUEST)
    entry, state, pending = found

    if pending.is_expired(now):
        return refuse(APPROVAL_EXPIRED, query_group=entry.name, capacity=pending.capacity)

    envelope = runtime.audit.read(pending.audit_key)
    if envelope is None or not verify_envelope(envelope) or envelope.get("sha256") != pending.sha256:
        return refuse(APPROVAL_RECORD_MISMATCH, query_group=entry.name, capacity=pending.capacity)

    sealed = envelope.get("record") or {}
    if sealed.get("decision") != Decision.APPROVAL_REQUIRED.value:
        return refuse(APPROVAL_ALREADY_ANSWERED, query_group=entry.name, capacity=pending.capacity)

    capacity = pending.capacity
    if not policy.min_capacity <= capacity <= policy.max_capacity_ceiling:
        return refuse(APPROVAL_OUT_OF_BOUNDS, query_group=entry.name, capacity=capacity)

    observation = Observation(
        query_group=entry.name,
        geo=entry.geo,
        window=entry.window,
        current_index=pending.current_index,
        baseline_index=pending.baseline_index,
        observed_at_utc=pending.requested_at_utc,
        adapter_mode=runtime.config.adapter_mode,
        source="approval",
        keywords=entry.keywords,
    )

    try:
        runtime.applier.apply(capacity)
    except (TargetError, GuardrailViolation) as exc:
        evaluation = error_evaluation(
            policy=policy,
            state=state,
            now=now,
            error=str(exc),
            reason="readiness_target_error",
            retries=0,
        )
        _finalise(
            runtime,
            policy=policy,
            entry=entry,
            observation=observation,
            evaluation=evaluation,
            evaluated_at=now,
            dead_letter=True,
        )
        return refuse(APPROVAL_OUT_OF_BOUNDS, query_group=entry.name, capacity=capacity, error=str(exc))

    next_state: WatchState = state.with_updates(
        pending_approval=None,
        in_surge=True,
        last_decision=Decision.WARM_STAGE.value,
        last_action_at_utc=to_iso8601(now),
        last_capacity=capacity,
        consecutive_errors=0,
        updated_at_utc=to_iso8601(now),
    )
    evaluation = Evaluation(
        decision=Decision.WARM_STAGE,
        reason=APPROVAL_APPLIED,
        desired_capacity=capacity,
        previous_capacity=state.last_capacity,
        clamped=False,
        delta_ratio=pending.delta_ratio,
        mutate=True,
        notify=True,
        severity=Severity.INFO,
        cooldown_until_utc=None,
        state=next_state,
    )
    outcome = _finalise(
        runtime,
        policy=policy,
        entry=entry,
        observation=observation,
        evaluation=evaluation,
        evaluated_at=now,
        dead_letter=False,
        setpoint=capacity,
    )

    result = {
        "approved": True,
        "applied": True,
        "reason": APPROVAL_APPLIED,
        "event_id": event_id,
        "query_group": entry.name,
        "capacity": capacity,
        "evaluated_at_utc": to_iso8601(now),
        "audit_key": outcome["audit"]["key"],
        "sha256": outcome["audit"]["sha256"],
    }
    runtime.logger.approval(result)
    return result


def lambda_handler(event: Mapping[str, Any] | None = None, context: Any = None) -> dict[str, Any]:  # noqa: ARG001 - Lambda contract
    """AWS Lambda entry point."""
    global _RUNTIME
    if _RUNTIME is None:
        _RUNTIME = build_runtime()
    runtime = _RUNTIME

    approval = event.get("approval") if isinstance(event, Mapping) else None
    if isinstance(approval, Mapping):
        return run_approval(runtime, approval)

    try:
        summary = run_cycle(runtime, event)
    except SurgeGuardError as exc:
        runtime.logger.error("evaluation cycle failed", error=str(exc), error_type=type(exc).__name__)
        raise

    if summary["errors"]:
        runtime.logger.warn(
            "evaluation cycle completed with errors",
            errors=summary["errors"],
            evaluated=summary["evaluated"],
        )
        if runtime.config.raise_on_persistent_error:
            raise RuntimeError(
                f"{summary['errors']} of {summary['evaluated']} evaluations failed; see the DLQ and audit trail"
            )
    else:
        runtime.logger.info(
            "evaluation cycle completed", evaluated=summary["evaluated"], decisions=summary["decisions"]
        )

    return summary


def reset_runtime_cache() -> None:
    """Drop the cached runtime. Used by tests and by the local CLI."""
    global _RUNTIME
    _RUNTIME = None
