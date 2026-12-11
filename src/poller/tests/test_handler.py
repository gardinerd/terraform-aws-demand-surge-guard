# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
"""End-to-end evaluation cycles against in-memory AWS doubles.

Covers the approval gate (TC-04 behaviour at runtime), ceiling clamping, DLQ
routing, the circuit breaker and the structured log line that the CloudWatch
metric filters in guardrails.tf depend on (TC-06, TC-07, TC-08).
"""

from __future__ import annotations

import io
import json

import pytest
from conftest import (
    ALERT_TOPIC,
    AUDIT_BUCKET,
    DLQ_URL,
    KMS_KEY_ARN,
    NOW_UTC,
    READINESS_PARAMETER,
    policy_document,
    preload_state,
    runtime_environment,
)

from surge_guard import handler as handler_module
from surge_guard.audit import verify_envelope
from surge_guard.errors import ConfigurationError
from surge_guard.handler import build_runtime, lambda_handler, reset_runtime_cache, resolve_secret, run_cycle
from surge_guard.logging_utils import StructuredLogger
from surge_guard.models import Decision, from_iso8601, missing_record_fields, to_iso8601
from surge_guard.state import state_object_key
from surge_guard.testing import FakeClientError, FakeSecretsManager, collecting_sleep, frozen_clock

NOW = from_iso8601(NOW_UTC)

FAILURE_WATCHLIST = [
    {
        "name": "unreachable_signal",
        "keywords": ["unreachable"],
        "geo": "US",
        "baseline_index": 30,
        "spike_threshold": 60,
    },
    {"name": "healthy_signal", "keywords": ["healthy"], "geo": "US", "baseline_index": 30, "spike_threshold": 60},
]


def _runtime(clients, *, policy=None, fixture="fixtures/normal_baseline.json", env_extra=None):
    document = policy if policy is not None else policy_document()
    env = runtime_environment(document, fixture_file=fixture, **(env_extra or {}))
    stream = io.StringIO()
    sleep, delays = collecting_sleep()
    runtime = build_runtime(
        env,
        clients=clients,
        clock=frozen_clock(NOW_UTC),
        sleep=sleep,
        rng=lambda: 0.5,
        logger=StructuredLogger("INFO", stream=stream),
    )
    return runtime, stream, delays


def _log_lines(stream: io.StringIO) -> list[dict]:
    return [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]


def _decision_lines(stream: io.StringIO) -> list[dict]:
    return [line for line in _log_lines(stream) if line.get("log_type") == "surge_decision"]


# --- Quiet cycle -------------------------------------------------------------


def test_a_quiet_cycle_holds_writes_audit_and_touches_nothing_else(clients):
    runtime, stream, _ = _runtime(clients)
    summary = run_cycle(runtime, {"trigger": "schedule"})

    assert summary["evaluated"] == 1
    assert summary["errors"] == 0
    assert summary["decisions"] == {Decision.HOLD.value: 1}
    assert summary["trigger"] == "schedule"

    assert len(clients["s3"].keys_with_prefix("audit/")) == 1
    assert clients["ssm"].put_requests == []
    assert clients["sns"].published == []
    assert clients["sqs"].messages == []

    line = _decision_lines(stream)[0]
    assert line["decision"] == Decision.HOLD.value
    assert line["reason"] == "below_threshold"
    assert line["clamped"] is False


def test_the_audit_object_is_sealed_encrypted_and_verifiable(clients):
    runtime, _stream, _ = _runtime(clients)
    run_cycle(runtime)

    key = clients["s3"].keys_with_prefix("audit/")[0]
    request = clients["s3"].objects[key]
    envelope = json.loads(clients["s3"].body_for(key).decode("utf-8"))

    assert request["ServerSideEncryption"] == "aws:kms"
    assert request["SSEKMSKeyId"] == KMS_KEY_ARN
    assert verify_envelope(envelope) is True
    assert missing_record_fields(envelope["record"]) == ()
    assert envelope["record"]["environment"] == "test"


def test_state_is_persisted_for_every_watch(clients):
    runtime, _stream, _ = _runtime(clients)
    run_cycle(runtime)

    key = state_object_key("state", "default", "cat_hail_flood")
    state = json.loads(clients["s3"].body_for(key).decode("utf-8"))

    assert state["last_decision"] == Decision.HOLD.value
    assert state["in_surge"] is False
    assert state["consecutive_errors"] == 0
    assert state["updated_at_utc"] == NOW_UTC


def test_the_live_setpoint_seeds_the_previous_capacity(clients):
    clients["ssm"].parameters[READINESS_PARAMETER] = "7"
    runtime, _stream, _ = _runtime(clients)
    run_cycle(runtime)

    key = clients["s3"].keys_with_prefix("audit/")[0]
    record = json.loads(clients["s3"].body_for(key).decode("utf-8"))["record"]

    assert record["action"]["previous_capacity"] == 7


def test_an_unreadable_setpoint_does_not_fail_the_cycle(clients):
    class Exploding:
        def get_parameter(self, **_):
            raise FakeClientError("AccessDeniedException", "no", status=403)

        def put_parameter(self, **_):
            raise AssertionError("must not be called")

    clients["ssm"] = Exploding()
    runtime, stream, _ = _runtime(clients)
    summary = run_cycle(runtime)

    assert summary["errors"] == 0
    assert any(line["message"] == "readiness setpoint could not be read" for line in _log_lines(stream))


# --- Approval gate -----------------------------------------------------------


def test_approval_mode_notifies_and_never_writes_the_setpoint(clients):
    runtime, stream, _ = _runtime(
        clients,
        policy=policy_document(require_manual_approval=True),
        fixture="fixtures/insurtech_cat_hail_spike.json",
    )
    summary = run_cycle(runtime)

    assert summary["decisions"] == {Decision.APPROVAL_REQUIRED.value: 1}
    assert clients["ssm"].put_requests == []

    published = clients["sns"].published[0]
    assert published["TopicArn"] == ALERT_TOPIC
    assert published["MessageAttributes"]["decision"]["StringValue"] == Decision.APPROVAL_REQUIRED.value
    message = json.loads(published["Message"])
    assert message["record"]["action"]["approval_required"] is True
    assert message["audit"]["sha256"] == summary["results"][0]["sha256"]
    assert len(published["Subject"]) <= 100

    assert _decision_lines(stream)[0]["applied"] is False


def test_automated_mode_applies_the_bounded_capacity(clients):
    runtime, _stream, _ = _runtime(
        clients,
        policy=policy_document(require_manual_approval=False),
        fixture="fixtures/insurtech_cat_hail_spike.json",
    )
    summary = run_cycle(runtime)

    assert summary["decisions"] == {Decision.WARM_STAGE.value: 1}
    assert clients["ssm"].put_requests[0]["Name"] == READINESS_PARAMETER
    assert clients["ssm"].put_requests[0]["Value"] == "6"
    assert clients["ssm"].put_requests[0]["Overwrite"] is True
    assert summary["results"][0]["desired_capacity"] == 6


def test_a_request_above_the_ceiling_is_clamped_and_flagged(clients):
    runtime, stream, _ = _runtime(
        clients,
        policy=policy_document(require_manual_approval=False, min_capacity=2, max_capacity_ceiling=10),
        fixture="fixtures/extreme_surge_above_ceiling.json",
    )
    summary = run_cycle(runtime)

    assert summary["results"][0]["desired_capacity"] == 10
    assert summary["results"][0]["clamped"] is True
    assert clients["ssm"].put_requests[0]["Value"] == "10"
    assert _decision_lines(stream)[0]["clamped"] is True


def test_cooldown_suppresses_a_second_action(clients):
    preload_state(
        clients["s3"],
        "default",
        "cat_hail_flood",
        {
            "in_surge": True,
            "last_decision": Decision.WARM_STAGE.value,
            "last_action_at_utc": to_iso8601(NOW.replace(minute=50, hour=14)),
            "last_capacity": 6,
        },
    )
    runtime, _stream, _ = _runtime(
        clients,
        policy=policy_document(require_manual_approval=False, cooldown_minutes=30),
        fixture="fixtures/insurtech_cat_hail_spike.json",
    )
    summary = run_cycle(runtime)

    assert summary["decisions"] == {Decision.COOLDOWN_ACTIVE.value: 1}
    assert clients["ssm"].put_requests == []
    assert clients["sns"].published == []


def test_the_scalable_target_is_updated_when_one_is_configured(clients):
    target = {
        "service_namespace": "ecs",
        "resource_id": "service/claims/intake",
        "scalable_dimension": "ecs:service:DesiredCount",
    }
    runtime, _stream, _ = _runtime(
        clients,
        policy=policy_document(require_manual_approval=False, readiness_target=target),
        fixture="fixtures/insurtech_cat_hail_spike.json",
    )
    run_cycle(runtime)

    registration = clients["application-autoscaling"].registrations[0]
    assert registration["ServiceNamespace"] == "ecs"
    assert registration["MinCapacity"] == 6
    assert registration["MaxCapacity"] == 10


# --- Failure handling --------------------------------------------------------


def test_a_persistent_adapter_failure_is_retried_dead_lettered_and_audited(clients):
    runtime, stream, delays = _runtime(
        clients,
        policy=policy_document(watchlist=FAILURE_WATCHLIST, max_retries=2),
        fixture="fixtures/adapter_transient_failure.json",
    )
    summary = run_cycle(runtime)

    assert summary["evaluated"] == 2
    assert summary["errors"] == 1
    assert summary["decisions"] == {Decision.ERROR.value: 1, Decision.HOLD.value: 1}
    assert delays == [0.5, 1.0]

    assert len(clients["sqs"].messages) == 1
    dead_lettered = json.loads(clients["sqs"].messages[0]["MessageBody"])
    assert clients["sqs"].messages[0]["QueueUrl"] == DLQ_URL
    assert dead_lettered["query_group"] == "unreachable_signal"
    assert dead_lettered["reason"] == "adapter_transient_error"
    assert dead_lettered["retry_attempts"] == 2
    assert dead_lettered["audit_key"].startswith("audit/")

    # The failure is audited as well as dead-lettered: an evaluation that left
    # no trace never happened, as far as a compliance review is concerned.
    assert len(clients["s3"].keys_with_prefix("audit/")) == 2
    error_line = [line for line in _decision_lines(stream) if line["decision"] == Decision.ERROR.value][0]
    assert error_line["reason"] == "adapter_transient_error"
    assert error_line["level"] == "ERROR"


def test_consecutive_failures_open_the_circuit_breaker(clients):
    preload_state(clients["s3"], "default", "unreachable_signal", {"consecutive_errors": 2})
    runtime, stream, _ = _runtime(
        clients,
        policy=policy_document(watchlist=FAILURE_WATCHLIST, max_retries=0, circuit_breaker_threshold=3),
        fixture="fixtures/adapter_transient_failure.json",
    )
    run_cycle(runtime)

    error_line = [line for line in _decision_lines(stream) if line["decision"] == Decision.ERROR.value][0]
    assert error_line["reason"] == "circuit_breaker_open"
    assert error_line["severity"] == "HIGH"

    state = json.loads(
        clients["s3"].body_for(state_object_key("state", "default", "unreachable_signal")).decode("utf-8")
    )
    assert state["consecutive_errors"] == 3


def test_a_successful_fetch_clears_an_earlier_failure_streak(clients):
    preload_state(clients["s3"], "default", "cat_hail_flood", {"consecutive_errors": 2})
    runtime, _stream, _ = _runtime(clients)
    run_cycle(runtime)

    state = json.loads(clients["s3"].body_for(state_object_key("state", "default", "cat_hail_flood")).decode("utf-8"))
    assert state["consecutive_errors"] == 0


def test_a_failing_readiness_target_is_recorded_as_an_error(clients):
    clients["ssm"].fail_put_with = FakeClientError("AccessDeniedException", "denied", status=403)
    runtime, stream, _ = _runtime(
        clients,
        policy=policy_document(require_manual_approval=False),
        fixture="fixtures/insurtech_cat_hail_spike.json",
    )
    summary = run_cycle(runtime)

    assert summary["errors"] == 1
    assert summary["decisions"] == {Decision.ERROR.value: 1}
    assert json.loads(clients["sqs"].messages[0]["MessageBody"])["reason"] == "readiness_target_error"
    assert _decision_lines(stream)[0]["reason"] == "readiness_target_error"


def test_a_throttled_readiness_write_is_retried_then_succeeds(clients):
    class FlakySsm:
        def __init__(self):
            self.calls = 0
            self.put_requests = []
            self.parameters = {READINESS_PARAMETER: "2"}

        def get_parameter(self, **_):
            return {"Parameter": {"Name": READINESS_PARAMETER, "Value": "2"}}

        def put_parameter(self, **request):
            self.calls += 1
            if self.calls == 1:
                raise FakeClientError("ThrottlingException", "slow down", status=429)
            self.put_requests.append(dict(request))
            self.parameters[request["Name"]] = str(request["Value"])
            return {"Version": self.calls}

    clients["ssm"] = FlakySsm()
    runtime, _stream, delays = _runtime(
        clients,
        policy=policy_document(require_manual_approval=False, max_retries=2),
        fixture="fixtures/insurtech_cat_hail_spike.json",
    )
    summary = run_cycle(runtime)

    assert summary["errors"] == 0
    assert summary["decisions"] == {Decision.WARM_STAGE.value: 1}
    assert clients["ssm"].put_requests[0]["Value"] == "6"
    assert delays == [0.5]


# --- Lambda entry point ------------------------------------------------------


def test_lambda_handler_caches_the_runtime_and_returns_the_summary(monkeypatch, clients):
    runtime, _stream, _ = _runtime(clients)
    builds = {"count": 0}

    def fake_build(*_args, **_kwargs):
        builds["count"] += 1
        return runtime

    monkeypatch.setattr(handler_module, "build_runtime", fake_build)
    reset_runtime_cache()
    try:
        first = lambda_handler({"trigger": "schedule"}, None)
        second = lambda_handler({"trigger": "schedule"}, None)
    finally:
        reset_runtime_cache()

    assert builds["count"] == 1
    assert first["evaluated"] == 1
    assert second["evaluated"] == 1


def test_lambda_handler_can_be_asked_to_raise_on_persistent_errors(monkeypatch, clients):
    runtime, _stream, _ = _runtime(
        clients,
        policy=policy_document(watchlist=FAILURE_WATCHLIST, max_retries=0),
        fixture="fixtures/adapter_transient_failure.json",
        env_extra={"SURGE_GUARD_RAISE_ON_PERSISTENT_ERROR": "true"},
    )
    monkeypatch.setattr(handler_module, "build_runtime", lambda *_a, **_k: runtime)
    reset_runtime_cache()
    try:
        with pytest.raises(RuntimeError):
            lambda_handler({"trigger": "schedule"}, None)
    finally:
        reset_runtime_cache()

    assert len(clients["sqs"].messages) == 1


# --- Secret resolution -------------------------------------------------------


def test_a_plain_string_secret_is_used_as_is():
    secrets = FakeSecretsManager({"arn:secret": "  bearer-token  "})

    assert resolve_secret(secrets, "arn:secret") == "bearer-token"


@pytest.mark.parametrize("key", ["token", "secret", "api_key"])
def test_a_json_secret_is_unwrapped(key):
    secrets = FakeSecretsManager({"arn:secret": json.dumps({key: "value-123"})})

    assert resolve_secret(secrets, "arn:secret") == "value-123"


def test_an_unusable_json_secret_is_refused():
    secrets = FakeSecretsManager({"arn:secret": json.dumps({"password": "nope"})})

    with pytest.raises(ConfigurationError):
        resolve_secret(secrets, "arn:secret")


def test_no_secret_configured_means_no_credential():
    assert resolve_secret(FakeSecretsManager({}), None) is None
    assert resolve_secret(None, "arn:secret") is None


def test_the_audit_bucket_and_prefixes_come_from_the_environment(clients):
    runtime, _stream, _ = _runtime(clients)

    assert runtime.audit.bucket == AUDIT_BUCKET
    assert runtime.config.audit_prefix == "audit"
    assert runtime.config.state_prefix == "state"
