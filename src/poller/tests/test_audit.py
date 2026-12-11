# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
"""TC-08: audit record schema, canonical form and SHA-256 integrity."""

from __future__ import annotations

import json

import pytest
from conftest import AUDIT_BUCKET, KMS_KEY_ARN, NOW_UTC, make_observation, make_policy

from surge_guard.audit import AuditWriter, audit_object_key, build_envelope, verify_envelope
from surge_guard.canonical import (
    CANONICAL_FORM,
    CANONICAL_FORM_RULES,
    FLOAT_PRECISION,
    canonical_bytes,
    canonical_json,
    normalise,
    sha256_b64_of_bytes,
    sha256_hex,
)
from surge_guard.decision import evaluate
from surge_guard.models import (
    REQUIRED_RECORD_FIELDS,
    Decision,
    WatchState,
    build_record,
    from_iso8601,
    missing_record_fields,
)
from surge_guard.testing import FakeS3

NOW = from_iso8601(NOW_UTC)


def _record(**policy_overrides):
    policy = make_policy(**policy_overrides)
    entry = policy.watchlist[0]
    observation = make_observation(88, baseline_index=32)
    evaluation = evaluate(policy=policy, entry=entry, observation=observation, state=WatchState(), now=NOW)
    return policy, build_record(
        policy=policy,
        entry=entry,
        observation=observation,
        evaluation=evaluation,
        environment="test",
        evaluated_at=NOW,
        adapter_mode="FIXTURE_REPLAY",
    )


# --- Canonical form ----------------------------------------------------------


def test_canonical_json_is_sorted_and_compact():
    assert canonical_json({"b": 1, "a": {"d": 2, "c": 3}}) == '{"a":{"c":3,"d":2},"b":1}'


def test_canonical_form_is_stable_across_key_order():
    left = {"alpha": 1, "beta": {"x": 1.5, "y": [1, 2]}}
    right = {"beta": {"y": [1, 2], "x": 1.5}, "alpha": 1}

    assert sha256_hex(left) == sha256_hex(right)


def test_float_normalisation_collapses_equivalent_numbers():
    assert normalise(2.0) == 2
    assert normalise(2.5882352941176) == 2.588235
    assert sha256_hex({"ratio": 2.0}) == sha256_hex({"ratio": 2})


def test_non_finite_numbers_are_refused():
    with pytest.raises(ValueError):
        canonical_json({"ratio": float("inf")})
    with pytest.raises(ValueError):
        canonical_json({"ratio": float("nan")})


# --- Record schema -----------------------------------------------------------


def test_record_carries_every_required_field():
    _policy, record = _record()

    assert missing_record_fields(record) == ()
    for name in REQUIRED_RECORD_FIELDS:
        assert record[name] is not None, name


def test_record_reports_the_decision_and_the_bounded_action():
    policy, record = _record(require_manual_approval=False)

    assert record["decision"] == Decision.WARM_STAGE.value
    assert record["vertical"] == "insurtech"
    assert record["query_group"] == "cat_hail_flood"
    assert record["geo"] == "CA-ON"
    assert record["window"] == "now_7d"
    assert record["delta_ratio"] == pytest.approx(2.75)
    assert record["action"]["desired_capacity"] == 6
    assert record["action"]["applied"] is True
    assert record["action"]["clamped_to_ceiling"] is False
    assert record["guardrails"]["max_capacity_ceiling"] == policy.max_capacity_ceiling
    assert record["guardrails"]["require_manual_approval"] is False


def test_event_id_is_deterministic_for_the_same_evaluation_minute():
    _policy, first = _record()
    _policy, second = _record()

    assert first["event_id"] == second["event_id"]


def test_record_without_an_observation_still_validates():
    policy = make_policy()
    entry = policy.watchlist[0]
    from surge_guard.decision import error_evaluation

    evaluation = error_evaluation(
        policy=policy,
        state=WatchState(),
        now=NOW,
        error="upstream 503",
        reason="adapter_transient_error",
        retries=2,
    )
    record = build_record(
        policy=policy,
        entry=entry,
        observation=None,
        evaluation=evaluation,
        environment="test",
        evaluated_at=NOW,
        adapter_mode="OFFICIAL_API",
    )

    assert missing_record_fields(record) == ()
    assert record["decision"] == Decision.ERROR.value
    assert record["current_index"] == entry.baseline_index
    assert record["error"] == "upstream 503"
    assert record["retries"] == 2


# --- Envelope and digest -----------------------------------------------------


def test_envelope_digest_matches_the_canonical_record():
    _policy, record = _record()
    envelope = build_envelope(record)

    assert envelope["digest_algorithm"] == "SHA-256"
    assert envelope["canonical_form"] == CANONICAL_FORM
    assert envelope["sha256"] == sha256_hex(record)
    assert verify_envelope(envelope) is True


def test_the_published_canonical_form_cannot_drift_from_the_implementation():
    """The identifier an auditor follows must describe what the code does.

    The float rounding is the part that is easy to miss and the part that
    changes the digest, so the identifier names it and the rules spell it out.
    """
    assert CANONICAL_FORM == f"json-sorted-keys-compact-utf8-float{FLOAT_PRECISION}"
    assert str(FLOAT_PRECISION) in CANONICAL_FORM_RULES
    assert "rounded" in CANONICAL_FORM_RULES
    assert "sorted" in CANONICAL_FORM_RULES

    _policy, record = _record()
    envelope = build_envelope(record)
    assert envelope["canonical_form_rules"] == CANONICAL_FORM_RULES


def test_the_rounding_rule_is_load_bearing_for_the_digest():
    """A different precision is a different canonical form, and says so.

    The identifier is derived from the precision constant at import time, so
    changing the constant changes the identifier on the next import. This
    asserts the half that can be checked at runtime: that the digest really
    does depend on the precision, which is why the identifier has to name it.
    """
    import surge_guard.canonical as canonical_module

    record = {"current_index": 88, "baseline_index": 34, "delta_ratio": 88 / 34}
    first = sha256_hex(record)

    original = canonical_module.FLOAT_PRECISION
    try:
        canonical_module.FLOAT_PRECISION = 3
        assert sha256_hex(record) != first
    finally:
        canonical_module.FLOAT_PRECISION = original

    assert sha256_hex(record) == first


def test_a_tampered_record_fails_verification():
    _policy, record = _record()
    envelope = build_envelope(record)
    envelope["record"]["action"]["desired_capacity"] = 9999

    assert verify_envelope(envelope) is False


def test_envelope_without_a_record_fails_verification():
    assert verify_envelope({"sha256": "abc"}) is False


def test_digest_can_be_reproduced_from_the_stored_object():
    """An auditor reading the object years later can re-derive the digest from
    the record alone, using only the recipe the envelope states."""
    _policy, record = _record()
    stored = json.loads(canonical_bytes(build_envelope(record)).decode("utf-8"))

    assert sha256_hex(stored["record"]) == stored["sha256"]


# --- Writer ------------------------------------------------------------------


def test_writer_puts_an_encrypted_checksummed_object():
    _policy, record = _record()
    s3 = FakeS3()
    writer = AuditWriter(s3, bucket=AUDIT_BUCKET, prefix="audit", kms_key_arn=KMS_KEY_ARN)

    written = writer.write(record)
    request = s3.put_requests[0]

    assert written["bucket"] == AUDIT_BUCKET
    assert request["Bucket"] == AUDIT_BUCKET
    assert request["ServerSideEncryption"] == "aws:kms"
    assert request["SSEKMSKeyId"] == KMS_KEY_ARN
    assert request["ContentType"] == "application/json"
    assert request["ChecksumSHA256"] == sha256_b64_of_bytes(request["Body"])
    assert request["Metadata"]["record-sha256"] == written["sha256"]
    assert request["Metadata"]["decision"] == record["decision"]


def test_writer_omits_encryption_headers_when_no_key_is_configured():
    _policy, record = _record()
    s3 = FakeS3()
    AuditWriter(s3, bucket=AUDIT_BUCKET, prefix="audit", kms_key_arn=None).write(record)

    assert "ServerSideEncryption" not in s3.put_requests[0]


def test_object_key_is_partitioned_for_query_engines():
    _policy, record = _record()
    key = audit_object_key("audit", record)

    assert key.startswith("audit/vertical=insurtech/environment=test/year=2026/month=12/day=10/")
    assert key.endswith(f"{record['event_id']}.json")


def test_object_key_tolerates_a_malformed_timestamp():
    key = audit_object_key(
        "audit", {"evaluated_at_utc": "", "vertical": "custom", "environment": "test", "event_id": "x"}
    )

    assert key == "audit/vertical=custom/environment=test/year=0000/month=00/day=00/x.json"
