# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
"""Every shipped fixture bundle is valid, and the scenario each one claims to
represent is the scenario it actually produces.

A fixture that has drifted away from its description is worse than no fixture:
CI would keep passing while the case it was meant to cover disappeared.
"""

from __future__ import annotations

import json

import pytest
from conftest import FIXTURES_DIR, NOW_UTC

from surge_guard.adapters.fixture_replay import FixtureReplayAdapter
from surge_guard.decision import evaluate
from surge_guard.models import Decision, SurgePolicy, WatchState, from_iso8601
from surge_guard.testing import frozen_clock

NOW = from_iso8601(NOW_UTC)
BUNDLES = sorted(path for path in FIXTURES_DIR.glob("*.json"))
EXPECTED_BUNDLES = {
    "adapter_transient_failure.json",
    "extreme_surge_above_ceiling.json",
    "fintech_rate_spike.json",
    "insurtech_cat_hail_spike.json",
    "normal_baseline.json",
}


def test_the_expected_bundles_are_present():
    assert {path.name for path in BUNDLES} == EXPECTED_BUNDLES


@pytest.mark.parametrize("path", BUNDLES, ids=lambda path: path.name)
def test_every_bundle_is_valid_and_self_describing(path):
    bundle = json.loads(path.read_text(encoding="utf-8"))

    assert bundle["schema_version"] == "1.0"
    assert bundle["description"].strip()
    assert isinstance(bundle["observations"], list)
    assert bundle["observations"]

    policy = SurgePolicy.from_mapping(bundle["policy"])
    observed_names = {str(item["name"]) for item in bundle["observations"]}
    assert {entry.name for entry in policy.watchlist} <= observed_names


@pytest.mark.parametrize(
    ("bundle_name", "watch", "expected_decision", "expected_reason", "approval"),
    [
        ("normal_baseline.json", "cat_hail_flood", Decision.HOLD, "below_threshold", True),
        ("normal_baseline.json", "payment_delay_intent", Decision.HOLD, "below_threshold", True),
        ("insurtech_cat_hail_spike.json", "cat_hail_flood", Decision.APPROVAL_REQUIRED, "spike_pending_approval", True),
        ("insurtech_cat_hail_spike.json", "cat_hail_flood", Decision.WARM_STAGE, "spike_bounded_readiness", False),
        ("fintech_rate_spike.json", "payment_delay_intent", Decision.WARM_STAGE, "spike_bounded_readiness", False),
        ("fintech_rate_spike.json", "rate_volatility_intent", Decision.WARM_STAGE, "spike_bounded_readiness", False),
        ("extreme_surge_above_ceiling.json", "cat_hail_flood", Decision.WARM_STAGE, "spike_bounded_readiness", False),
    ],
)
def test_each_scenario_produces_the_decision_it_documents(
    bundle_name, watch, expected_decision, expected_reason, approval
):
    path = FIXTURES_DIR / bundle_name
    bundle = json.loads(path.read_text(encoding="utf-8"))
    policy = SurgePolicy.from_mapping({**bundle["policy"], "require_manual_approval": approval})
    entry = policy.entry(watch)
    observation = FixtureReplayAdapter(path, clock=frozen_clock(NOW_UTC)).fetch(entry)

    result = evaluate(policy=policy, entry=entry, observation=observation, state=WatchState(), now=NOW)

    assert result.decision is expected_decision
    assert result.reason == expected_reason


def test_the_claim_filing_signal_rises_without_tripping_the_threshold():
    """The insurtech bundle deliberately mixes a hard spike with a softer rise,
    so that a change which made every rising signal a spike would be caught."""
    path = FIXTURES_DIR / "insurtech_cat_hail_spike.json"
    bundle = json.loads(path.read_text(encoding="utf-8"))
    policy = SurgePolicy.from_mapping(bundle["policy"])
    entry = policy.entry("claim_filing_intent")
    observation = FixtureReplayAdapter(path, clock=frozen_clock(NOW_UTC)).fetch(entry)

    result = evaluate(policy=policy, entry=entry, observation=observation, state=WatchState(), now=NOW)

    assert observation.current_index == 41.0
    assert result.decision is Decision.HOLD


def test_the_extreme_bundle_actually_exceeds_its_ceiling():
    path = FIXTURES_DIR / "extreme_surge_above_ceiling.json"
    bundle = json.loads(path.read_text(encoding="utf-8"))
    policy = SurgePolicy.from_mapping({**bundle["policy"], "require_manual_approval": False})
    entry = policy.entry("cat_hail_flood")
    observation = FixtureReplayAdapter(path, clock=frozen_clock(NOW_UTC)).fetch(entry)

    result = evaluate(policy=policy, entry=entry, observation=observation, state=WatchState(), now=NOW)

    assert result.clamped is True
    assert result.desired_capacity == policy.max_capacity_ceiling
