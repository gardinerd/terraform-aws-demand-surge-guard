# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
"""The approval loop: raising a request, and answering it.

Covers the behaviour behind the `require_manual_approval` gate at runtime
(TC-04): a spike raises a request that carries the digest of the record
behind it, a signed instruction applies it, and every other instruction is
refused for a reason the operator can act on.
"""

from __future__ import annotations

import io
import json

from conftest import NOW_UTC, policy_document, runtime_environment

from surge_guard.approval import (
    APPROVAL_APPLIED,
    APPROVAL_DISABLED,
    APPROVAL_EXPIRED,
    APPROVAL_INVALID_SIGNATURE,
    APPROVAL_NO_PENDING_REQUEST,
    APPROVAL_OUT_OF_BOUNDS,
    APPROVAL_RECORD_MISMATCH,
    expected_signature,
)
from surge_guard.handler import build_runtime, run_approval, run_cycle
from surge_guard.logging_utils import StructuredLogger
from surge_guard.models import Decision, from_iso8601
from surge_guard.testing import (
    FakeS3,
    FakeSecretsManager,
    FakeSNS,
    FakeSQS,
    FakeSSM,
    collecting_sleep,
    frozen_clock,
)

APPROVAL_SECRET = "an-approval-secret-shared-with-the-approver"
APPROVAL_SECRET_ARN = "arn:aws:secretsmanager:ca-central-1:123456789012:secret:surge-guard-approval"

SPIKE_FIXTURE = "fixtures/insurtech_cat_hail_spike.json"


def _runtime(clients, *, policy=None, fixture=SPIKE_FIXTURE, secret=APPROVAL_SECRET):
    document = policy if policy is not None else policy_document()
    env = runtime_environment(document, fixture_file=fixture)
    if secret is not None:
        env["SURGE_GUARD_APPROVAL_SECRET_ARN"] = APPROVAL_SECRET_ARN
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
    if secret is not None:
        runtime.approval_secret = secret
    return runtime, stream


def _clients():
    return {
        "s3": FakeS3(),
        "sns": FakeSNS(),
        "sqs": FakeSQS(),
        "ssm": FakeSSM({}),
        "secretsmanager": FakeSecretsManager({APPROVAL_SECRET_ARN: APPROVAL_SECRET}),
    }


def _raise_request(runtime) -> dict:
    """Run one cycle so that a spike raises an approval request."""
    summary = run_cycle(runtime)
    decisions = {row["query_group"]: row for row in summary["results"]}
    return decisions["cat_hail_flood"]


def _signature(event_id: str) -> str:
    return expected_signature(APPROVAL_SECRET, event_id)


# --- Raising the request ----------------------------------------------------


def test_a_spike_in_approval_mode_raises_a_request():
    clients = _clients()
    runtime, _stream = _runtime(clients)

    row = _raise_request(runtime)

    assert row["decision"] == Decision.APPROVAL_REQUIRED.value
    assert row["desired_capacity"] == 6


def test_the_request_carries_the_digest_of_the_sealed_record():
    clients = _clients()
    runtime, _stream = _runtime(clients)

    row = _raise_request(runtime)
    state = runtime.state.load("default", "cat_hail_flood")

    assert state.pending_approval is not None
    assert state.pending_approval.event_id == row["event_id"]
    assert state.pending_approval.sha256 == row["sha256"]
    assert state.pending_approval.capacity == 6
    # One cooldown window after the request, so the request and the
    # approval that answers it belong to the same window.
    assert state.pending_approval.requested_at_utc == NOW_UTC
    assert state.pending_approval.expires_at_utc == "2026-12-10T15:30:00Z"


# --- Answering the request --------------------------------------------------


def test_a_signed_approval_applies_the_proposed_capacity():
    clients = _clients()
    runtime, _stream = _runtime(clients)

    row = _raise_request(runtime)
    result = run_approval(runtime, {"event_id": row["event_id"], "signature": _signature(row["event_id"])})

    assert result["applied"] is True
    assert result["reason"] == APPROVAL_APPLIED
    assert result["capacity"] == 6
    assert clients["ssm"].put_requests[0]["Value"] == "6"

    state = runtime.state.load("default", "cat_hail_flood")
    assert state.pending_approval is None
    assert state.last_capacity == 6


def test_the_approval_is_recorded_in_the_audit_trail():
    clients = _clients()
    runtime, _stream = _runtime(clients)

    row = _raise_request(runtime)
    run_approval(runtime, {"event_id": row["event_id"], "signature": _signature(row["event_id"])})

    keys = [key for key in clients["s3"].objects if key.startswith("audit/")]
    envelopes = [json.loads(clients["s3"].body_for(key)) for key in keys]
    applied = [e for e in envelopes if e["record"].get("reason") == "approval_applied"]

    assert len(applied) == 1
    assert applied[0]["record"]["decision"] == Decision.WARM_STAGE.value
    assert applied[0]["record"]["action"]["desired_capacity"] == 6


def test_an_unsigned_approval_is_refused():
    clients = _clients()
    runtime, _stream = _runtime(clients)

    row = _raise_request(runtime)
    result = run_approval(runtime, {"event_id": row["event_id"], "signature": "not-the-signature"})

    assert result["applied"] is False
    assert result["reason"] == APPROVAL_INVALID_SIGNATURE
    assert clients["ssm"].put_requests == []


def test_an_approval_without_a_signature_is_refused():
    clients = _clients()
    runtime, _stream = _runtime(clients)

    row = _raise_request(runtime)
    result = run_approval(runtime, {"event_id": row["event_id"]})

    assert result["reason"] == APPROVAL_INVALID_SIGNATURE
    assert clients["ssm"].put_requests == []


def test_a_signature_for_another_event_is_refused():
    clients = _clients()
    runtime, _stream = _runtime(clients)

    row = _raise_request(runtime)
    result = run_approval(runtime, {"event_id": row["event_id"], "signature": _signature("some-other-event")})

    assert result["reason"] == APPROVAL_INVALID_SIGNATURE
    assert clients["ssm"].put_requests == []


def test_an_unknown_event_is_refused():
    clients = _clients()
    runtime, _stream = _runtime(clients)

    _raise_request(runtime)
    result = run_approval(runtime, {"event_id": "no-such-event", "signature": _signature("no-such-event")})

    assert result["reason"] == APPROVAL_NO_PENDING_REQUEST
    assert clients["ssm"].put_requests == []


def test_an_expired_request_is_refused():
    clients = _clients()
    runtime, _stream = _runtime(clients)

    row = _raise_request(runtime)

    # Move the clock past the approval window.
    later = from_iso8601("2026-12-10T18:00:00Z")
    runtime.clock = frozen_clock(later)

    result = run_approval(runtime, {"event_id": row["event_id"], "signature": _signature(row["event_id"])})

    assert result["reason"] == APPROVAL_EXPIRED
    assert clients["ssm"].put_requests == []


def test_an_approval_cannot_be_replayed():
    clients = _clients()
    runtime, _stream = _runtime(clients)

    row = _raise_request(runtime)
    signature = _signature(row["event_id"])

    first = run_approval(runtime, {"event_id": row["event_id"], "signature": signature})
    second = run_approval(runtime, {"event_id": row["event_id"], "signature": signature})

    assert first["applied"] is True
    assert second["applied"] is False
    assert second["reason"] == APPROVAL_NO_PENDING_REQUEST
    assert len(clients["ssm"].put_requests) == 1


def test_the_approval_path_is_disabled_without_a_secret():
    clients = _clients()
    runtime, _stream = _runtime(clients, secret=None)

    row = _raise_request(runtime)
    result = run_approval(runtime, {"event_id": row["event_id"], "signature": _signature(row["event_id"])})

    assert result["reason"] == APPROVAL_DISABLED
    assert clients["ssm"].put_requests == []


def test_a_tampered_record_stops_the_approval():
    clients = _clients()
    runtime, _stream = _runtime(clients)

    row = _raise_request(runtime)
    state = runtime.state.load("default", "cat_hail_flood")
    key = state.pending_approval.audit_key

    # Rewrite the sealed record behind the request.
    envelope = json.loads(clients["s3"].body_for(key))
    envelope["record"]["action"]["desired_capacity"] = 99
    clients["s3"].objects[key]["Body"] = json.dumps(envelope).encode("utf-8")

    result = run_approval(runtime, {"event_id": row["event_id"], "signature": _signature(row["event_id"])})

    assert result["reason"] == APPROVAL_RECORD_MISMATCH
    assert clients["ssm"].put_requests == []


def test_a_capacity_outside_the_bounds_is_refused():
    clients = _clients()
    runtime, _stream = _runtime(clients)

    row = _raise_request(runtime)
    state = runtime.state.load("default", "cat_hail_flood")

    # Raise the proposed capacity above the ceiling, as a tampered state would.
    tampered = state.with_updates(
        pending_approval=state.pending_approval.__class__(
            **{
                **state.pending_approval.to_mapping(),
                "capacity": 999,
            }
        )
    )
    runtime.state.save("default", "cat_hail_flood", tampered)

    result = run_approval(runtime, {"event_id": row["event_id"], "signature": _signature(row["event_id"])})

    assert result["reason"] == APPROVAL_OUT_OF_BOUNDS
    assert clients["ssm"].put_requests == []


def test_the_approval_outcome_is_logged():
    clients = _clients()
    runtime, stream = _runtime(clients)

    row = _raise_request(runtime)
    run_approval(runtime, {"event_id": row["event_id"], "signature": _signature(row["event_id"])})

    lines = [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]
    approvals = [line for line in lines if line.get("log_type") == "surge_approval"]

    assert len(approvals) == 1
    assert approvals[0]["applied"] is True
    assert approvals[0]["capacity"] == 6
