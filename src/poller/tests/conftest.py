# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
"""Shared builders for the worker test suite.

Nothing here touches the network or AWS. Clocks, sleeps and random draws are
injected, so the whole suite is deterministic and runs in well under a second.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from surge_guard.models import Observation, SurgePolicy, to_iso8601
from surge_guard.state import state_object_key
from surge_guard.testing import (
    FakeApplicationAutoScaling,
    FakeS3,
    FakeSecretsManager,
    FakeSNS,
    FakeSQS,
    FakeSSM,
    collecting_sleep,
    frozen_clock,
)

POLLER_ROOT = Path(__file__).resolve().parent.parent
FIXTURES_DIR = POLLER_ROOT / "fixtures"

NOW_UTC = "2026-12-10T15:00:00Z"
READINESS_PARAMETER = "/demo/test/surge-guard/default/readiness-setpoint"
AUDIT_BUCKET = "demo-test-audit-123456789012"
ALERT_TOPIC = "arn:aws:sns:ca-central-1:123456789012:demo-test-surge-alerts"
DLQ_URL = "https://sqs.ca-central-1.amazonaws.com/123456789012/demo-test-poller-dlq"
KMS_KEY_ARN = "arn:aws:kms:ca-central-1:123456789012:key/11111111-2222-3333-4444-555555555555"

BASE_WATCH = {
    "name": "cat_hail_flood",
    "keywords": ["hail damage claim", "flood damage claim"],
    "geo": "CA-ON",
    "window": "now_7d",
    "baseline_index": 34,
    "spike_threshold": 70,
}

BASE_POLICY: dict[str, Any] = {
    "schema_version": "1.0",
    "name": "default",
    "vertical": "insurtech",
    "min_capacity": 2,
    "max_capacity_ceiling": 10,
    "cooldown_minutes": 30,
    "surge_delta_ratio": 1.5,
    "hysteresis_release_ratio": 0.8,
    "require_manual_approval": True,
    "max_retries": 2,
    "circuit_breaker_threshold": 3,
    "readiness_parameter": READINESS_PARAMETER,
    "readiness_target": None,
    "watchlist": [BASE_WATCH],
}


def policy_document(**overrides: Any) -> dict[str, Any]:
    """Policy mapping with `overrides` applied at the top level."""
    document = json.loads(json.dumps(BASE_POLICY))
    document.update(overrides)
    return document


def make_policy(**overrides: Any) -> SurgePolicy:
    return SurgePolicy.from_mapping(policy_document(**overrides))


def make_observation(
    current_index: float,
    *,
    baseline_index: float = 32.0,
    name: str = "cat_hail_flood",
    geo: str = "CA-ON",
    window: str = "now_7d",
    adapter_mode: str = "FIXTURE_REPLAY",
) -> Observation:
    return Observation(
        query_group=name,
        geo=geo,
        window=window,
        current_index=float(current_index),
        baseline_index=float(baseline_index),
        observed_at_utc=NOW_UTC,
        adapter_mode=adapter_mode,
        source="test",
        keywords=("hail damage claim",),
        raw_points=5,
    )


def runtime_environment(policy: dict[str, Any], *, fixture_file: str, **extra: str) -> dict[str, str]:
    """Environment variables matching what Terraform sets on the function."""
    document = {
        "schema_version": "1.0",
        "generated_by": "tests",
        "environment": "test",
        "vertical": policy["vertical"],
        "adapter_mode": "FIXTURE_REPLAY",
        "policy": policy,
    }
    env = {
        "SURGE_GUARD_CONFIG_JSON": json.dumps(document),
        "SURGE_GUARD_ENVIRONMENT": "test",
        "SURGE_GUARD_VERTICAL": policy["vertical"],
        "SURGE_GUARD_ADAPTER_MODE": "FIXTURE_REPLAY",
        "SURGE_GUARD_AUDIT_BUCKET": AUDIT_BUCKET,
        "SURGE_GUARD_AUDIT_PREFIX": "audit",
        "SURGE_GUARD_STATE_PREFIX": "state",
        "SURGE_GUARD_KMS_KEY_ARN": KMS_KEY_ARN,
        "SURGE_GUARD_ALERT_TOPIC_ARN": ALERT_TOPIC,
        "SURGE_GUARD_DLQ_URL": DLQ_URL,
        "SURGE_GUARD_READINESS_PARAMETER": policy["readiness_parameter"],
        "SURGE_GUARD_FIXTURE_FILE": fixture_file,
        "SURGE_GUARD_LOG_LEVEL": "ERROR",
        "SURGE_GUARD_MIN_CAPACITY": str(policy["min_capacity"]),
        "SURGE_GUARD_MAX_CAPACITY_CEILING": str(policy["max_capacity_ceiling"]),
        "SURGE_GUARD_COOLDOWN_MINUTES": str(policy["cooldown_minutes"]),
        "SURGE_GUARD_REQUIRE_MANUAL_APPROVAL": "true" if policy["require_manual_approval"] else "false",
    }
    env.update(extra)
    return env


def preload_state(s3: FakeS3, policy_name: str, watch_name: str, state: dict[str, Any]) -> str:
    key = state_object_key("state", policy_name, watch_name)
    s3.objects[key] = {"Key": key, "Body": json.dumps(state).encode("utf-8")}
    return key


@pytest.fixture
def clients() -> dict[str, Any]:
    return {
        "s3": FakeS3(),
        "sns": FakeSNS(),
        "sqs": FakeSQS(),
        "ssm": FakeSSM({READINESS_PARAMETER: "2"}),
        "secretsmanager": FakeSecretsManager({}),
        "application-autoscaling": FakeApplicationAutoScaling(),
    }


@pytest.fixture
def clock():
    return frozen_clock(NOW_UTC)


@pytest.fixture
def sleeper():
    return collecting_sleep()


@pytest.fixture
def now_iso() -> str:
    return to_iso8601(frozen_clock(NOW_UTC)())
