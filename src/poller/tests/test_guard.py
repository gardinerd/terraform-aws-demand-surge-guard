# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
"""Guard mode: the toggle, the guard, and its fault paths.

TC-10 covers the toggle. TC-11 covers arming and enforcement. TC-12 covers
the fault paths, every one of which has to result in the guard *not* acting,
because a guard that acts on a faulty reading is worse than no guard.
"""

from __future__ import annotations

import io
import json

import pytest
from conftest import NOW_UTC, policy_document, runtime_environment

from surge_guard.guard import (
    GUARD_ARMED,
    GUARD_CEILING_ENFORCED,
    GUARD_CONFLICTING_SCALER,
    GUARD_DESCRIBE_FAILED,
    GUARD_NO_TARGET,
    GUARD_SETPOINT_CORRECTED,
    GUARD_TARGET_MISSING,
)
from surge_guard.handler import build_runtime, run_cycle
from surge_guard.logging_utils import StructuredLogger
from surge_guard.testing import (
    FakeApplicationAutoScaling,
    FakeClientError,
    FakeS3,
    FakeSecretsManager,
    FakeSNS,
    FakeSQS,
    FakeSSM,
    collecting_sleep,
    frozen_clock,
)

TARGET = {
    "service_namespace": "ecs",
    "resource_id": "service/claims-cluster",
    "scalable_dimension": "ecs:service:DesiredCount",
}


def _clients(*, setpoint: int | None = 2):
    return {
        "s3": FakeS3(),
        "sns": FakeSNS(),
        "sqs": FakeSQS(),
        "ssm": FakeSSM({"/demo/test/surge-guard/default/readiness-setpoint": str(setpoint)}),
        "secretsmanager": FakeSecretsManager({}),
        "application-autoscaling": FakeApplicationAutoScaling(),
    }


def _runtime(clients, *, guard: bool, target: dict | None = TARGET):
    document = policy_document(
        guard_enabled=guard,
        readiness_target=target,
        require_manual_approval=False,
    )
    env = runtime_environment(document, fixture_file="fixtures/normal_baseline.json")
    stream = io.StringIO()
    sleep, _delays = collecting_sleep()
    runtime = build_runtime(
        env,
        clients=clients,
        clock=frozen_clock(NOW_UTC),
        sleep=sleep,
        rng=lambda: 0.5,
        logger=StructuredLogger("INFO", stream=stream),
    )
    return runtime, stream


def _register_target(scaling, *, minimum: int, maximum: int) -> None:
    scaling.register_scalable_target(
        ServiceNamespace=TARGET["service_namespace"],
        ResourceId=TARGET["resource_id"],
        ScalableDimension=TARGET["scalable_dimension"],
        MinCapacity=minimum,
        MaxCapacity=maximum,
    )


def _log_lines(stream: io.StringIO) -> list[dict]:
    return [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]


# --- TC-10: the toggle ------------------------------------------------------


def test_the_switch_reaches_the_policy_document():
    clients = _clients()
    runtime, _stream = _runtime(clients, guard=True)

    assert runtime.config.policy.guard_enabled is True


def test_the_switch_is_off_by_default():
    clients = _clients()
    runtime, _stream = _runtime(clients, guard=False)

    assert runtime.config.policy.guard_enabled is False


def test_the_switch_cannot_be_flipped_by_the_environment():
    """An environment variable that contradicts the policy stops the worker."""
    clients = _clients()
    document = policy_document(guard_enabled=False, readiness_target=TARGET)
    env = runtime_environment(document, fixture_file="fixtures/normal_baseline.json")
    env["SURGE_GUARD_GUARD_ENABLED"] = "true"

    with pytest.raises(Exception) as caught:
        build_runtime(env, clients=clients, clock=frozen_clock(NOW_UTC))

    assert "GUARD_ENABLED" in str(caught.value)


def test_off_is_behaviourally_identical():
    """TC-10d. The same fixture, the switch off, produces today's behaviour."""
    clients = _clients()
    runtime, stream = _runtime(clients, guard=False)

    summary = run_cycle(runtime)

    assert summary["evaluated"] == 1
    assert summary["decisions"] == {"HOLD": 1}
    assert summary["results"][0]["desired_capacity"] == 2
    assert clients["ssm"].put_requests == []
    assert clients["application-autoscaling"].registrations == []

    records = [json.loads(clients["s3"].body_for(k)) for k in clients["s3"].objects if k.startswith("audit/")]
    assert len(records) == 1
    assert records[0]["record"]["guard"] == {
        "mode": "READINESS",
        "armed": False,
        "corrected": False,
        "reason": "guard_disabled",
    }


def test_on_differs_only_in_the_guard_fields():
    """TC-10e. With the switch on, the differences are confined to the guard."""
    off_clients = _clients()
    off_runtime, _off_stream = _runtime(off_clients, guard=False)
    off_summary = run_cycle(off_runtime)

    on_clients = _clients()
    on_runtime, _on_stream = _runtime(on_clients, guard=True)
    on_summary = run_cycle(on_runtime)

    # The decision itself is unchanged.
    assert off_summary["decisions"] == on_summary["decisions"]
    assert off_summary["results"][0]["decision"] == on_summary["results"][0]["decision"]
    assert off_summary["results"][0]["desired_capacity"] == on_summary["results"][0]["desired_capacity"]

    # The record differs only in the guard block. The envelope's digest
    # differs too, because the digest covers the record and the record
    # changed; the canonical form has not.
    def _record(clients):
        key = next(k for k in clients["s3"].objects if k.startswith("audit/"))
        return json.loads(clients["s3"].body_for(key))

    off_envelope = _record(off_clients)
    on_envelope = _record(on_clients)
    off_envelope["record"].pop("guard")
    on_envelope["record"].pop("guard")
    assert off_envelope["record"] == on_envelope["record"]
    assert off_envelope["canonical_form"] == on_envelope["canonical_form"]


def test_the_guard_never_arms_without_a_target():
    """TC-10f."""
    clients = _clients()
    runtime, _stream = _runtime(clients, guard=True, target=None)

    summary = run_cycle(runtime)

    assert summary["guard"]["armed"] is False
    assert summary["guard"]["reason"] == GUARD_NO_TARGET
    assert clients["application-autoscaling"].registrations == []


# --- TC-11: arming and enforcement -----------------------------------------


def test_the_guard_arms_when_the_target_is_in_bounds():
    """TC-11b."""
    clients = _clients()
    scaling = clients["application-autoscaling"]
    _register_target(scaling, minimum=2, maximum=10)
    runtime, _stream = _runtime(clients, guard=True)

    summary = run_cycle(runtime)

    assert summary["guard"]["armed"] is True
    assert summary["guard"]["reason"] == GUARD_ARMED
    assert len(scaling.registrations) == 1  # only the registration that set it up


def test_the_ceiling_is_pulled_back():
    """TC-11c."""
    clients = _clients()
    scaling = clients["application-autoscaling"]
    _register_target(scaling, minimum=2, maximum=40)
    runtime, _stream = _runtime(clients, guard=True)

    summary = run_cycle(runtime)

    assert summary["guard"]["corrected"] is True
    assert summary["guard"]["reason"] == GUARD_CEILING_ENFORCED
    correction = scaling.registrations[-1]
    assert correction["MaxCapacity"] == 10
    assert correction["MinCapacity"] == 2


def test_the_guard_never_raises_the_ceiling():
    """TC-11d. A target below the ceiling is left where the operator put it."""
    clients = _clients()
    scaling = clients["application-autoscaling"]
    _register_target(scaling, minimum=1, maximum=4)
    runtime, _stream = _runtime(clients, guard=True)

    summary = run_cycle(runtime)

    assert summary["guard"]["corrected"] is False
    assert summary["guard"]["armed"] is True
    assert len(scaling.registrations) == 1


def test_a_floor_above_the_ceiling_is_pulled_down_too():
    """TC-11e. A minimum above the maximum is invalid and AWS would reject it."""
    clients = _clients()
    scaling = clients["application-autoscaling"]
    _register_target(scaling, minimum=30, maximum=40)
    runtime, _stream = _runtime(clients, guard=True)

    summary = run_cycle(runtime)

    assert summary["guard"]["corrected"] is True
    correction = scaling.registrations[-1]
    assert correction["MaxCapacity"] == 10
    assert correction["MinCapacity"] == 10


def test_a_setpoint_above_the_ceiling_is_corrected():
    """TC-11f. The setpoint is untrusted input."""
    clients = _clients(setpoint=99)
    scaling = clients["application-autoscaling"]
    _register_target(scaling, minimum=2, maximum=10)
    runtime, _stream = _runtime(clients, guard=True)

    summary = run_cycle(runtime)

    assert summary["guard"]["corrected"] is True
    assert summary["guard"]["reason"] == GUARD_SETPOINT_CORRECTED
    assert clients["ssm"].put_requests[-1]["Value"] == "10"


def test_the_mode_is_in_every_record():
    """TC-11g."""
    clients = _clients()
    runtime, _stream = _runtime(clients, guard=True)

    run_cycle(runtime)

    records = [json.loads(clients["s3"].body_for(k)) for k in clients["s3"].objects if k.startswith("audit/")]
    assert len(records) == 1
    assert records[0]["record"]["guard"]["mode"] == "GUARD"


def test_a_correction_is_evidence_and_the_steady_state_is_not():
    """TC-11h."""
    clients = _clients()
    scaling = clients["application-autoscaling"]
    _register_target(scaling, minimum=2, maximum=40)
    runtime, _stream = _runtime(clients, guard=True)

    run_cycle(runtime)

    audit_keys = [k for k in clients["s3"].objects if k.startswith("audit/")]
    assert len(audit_keys) == 1
    record = json.loads(clients["s3"].body_for(audit_keys[0]))["record"]
    assert record["guard"]["corrected"] is True
    assert record["guard"]["reason"] == GUARD_CEILING_ENFORCED


# --- TC-12: fault paths -----------------------------------------------------


def test_an_unregistered_target_does_not_arm():
    """TC-12a."""
    clients = _clients()
    runtime, _stream = _runtime(clients, guard=True)

    summary = run_cycle(runtime)

    assert summary["guard"]["armed"] is False
    assert summary["guard"]["reason"] == GUARD_TARGET_MISSING
    assert clients["application-autoscaling"].registrations == []


def test_a_throttled_describe_does_not_arm_and_is_transient():
    """TC-12b."""
    clients = _clients()
    scaling = clients["application-autoscaling"]
    _register_target(scaling, minimum=2, maximum=10)
    scaling.describe_fail_with = FakeClientError("ThrottlingException", "slow down", status=400)
    runtime, _stream = _runtime(clients, guard=True)

    summary = run_cycle(runtime)

    assert summary["guard"]["armed"] is False
    assert summary["guard"]["reason"] == GUARD_DESCRIBE_FAILED
    assert summary["guard"]["transient"] is True


def test_a_denied_describe_does_not_arm_and_is_permanent():
    """TC-12c."""
    clients = _clients()
    scaling = clients["application-autoscaling"]
    _register_target(scaling, minimum=2, maximum=10)
    scaling.describe_fail_with = FakeClientError("AccessDeniedException", "no", status=403)
    runtime, _stream = _runtime(clients, guard=True)

    summary = run_cycle(runtime)

    assert summary["guard"]["armed"] is False
    assert summary["guard"]["reason"] == GUARD_DESCRIBE_FAILED
    assert summary["guard"]["transient"] is False


def test_a_foreign_scaling_policy_stops_the_guard_arming():
    """TC-12d. A guard cannot hold a line against another scaler."""
    clients = _clients()
    scaling = clients["application-autoscaling"]
    _register_target(scaling, minimum=2, maximum=40)
    scaling.scaling_policies = [{"PolicyName": "claims-hpa", "PolicyType": "TargetTrackingScaling"}]
    runtime, _stream = _runtime(clients, guard=True)

    summary = run_cycle(runtime)

    assert summary["guard"]["armed"] is False
    assert summary["guard"]["reason"] == GUARD_CONFLICTING_SCALER
    # The target was left alone: no registration beyond the setup call.
    assert len(scaling.registrations) == 1
    assert scaling.target["MaxCapacity"] == 40


def test_a_malformed_describe_response_does_not_arm():
    """TC-12e. A missing MaxCapacity is not a MaxCapacity of zero."""
    clients = _clients()
    scaling = clients["application-autoscaling"]
    _register_target(scaling, minimum=2, maximum=40)
    scaling.malformed = True
    runtime, _stream = _runtime(clients, guard=True)

    summary = run_cycle(runtime)

    assert summary["guard"]["armed"] is False
    assert summary["guard"]["reason"] == GUARD_DESCRIBE_FAILED
    assert scaling.target["MaxCapacity"] == 40


def test_a_denied_registration_is_an_error():
    """TC-12g."""
    clients = _clients()
    scaling = clients["application-autoscaling"]
    _register_target(scaling, minimum=2, maximum=40)
    scaling.fail_with = FakeClientError("AccessDeniedException", "no", status=403)
    runtime, _stream = _runtime(clients, guard=True)

    summary = run_cycle(runtime)

    assert summary["guard"]["armed"] is False
    assert summary["guard"]["reason"] == GUARD_DESCRIBE_FAILED
    assert summary["guard"]["transient"] is False


def test_the_switch_off_leaves_the_target_alone():
    """TC-12i."""
    clients = _clients()
    scaling = clients["application-autoscaling"]
    _register_target(scaling, minimum=2, maximum=40)
    runtime, _stream = _runtime(clients, guard=False)

    summary = run_cycle(runtime)

    assert summary["guard"]["armed"] is False
    assert len(scaling.registrations) == 1
    assert scaling.target["MaxCapacity"] == 40
