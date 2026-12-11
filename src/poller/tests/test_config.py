# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
"""Configuration loading, policy validation and the guardrail consistency
check that makes a hand-edited environment variable fail closed."""

from __future__ import annotations

import json

import pytest
from conftest import policy_document, runtime_environment

from surge_guard.config import from_environment, load_policy_document, verify_guardrail_consistency
from surge_guard.errors import ConfigurationError
from surge_guard.models import SurgePolicy
from surge_guard.testing import FakeSSM

FIXTURE = "fixtures/normal_baseline.json"


def _env(**overrides):
    env = runtime_environment(policy_document(), fixture_file=FIXTURE)
    env.update(overrides)
    return env


# --- Loading -----------------------------------------------------------------


def test_inline_configuration_avoids_any_ssm_call():
    config = from_environment(_env(), ssm_client=None)

    assert config.environment == "test"
    assert config.adapter_mode == "FIXTURE_REPLAY"
    assert config.policy.max_capacity_ceiling == 10
    assert config.policy.watchlist[0].name == "cat_hail_flood"
    assert config.policy.watchlist[0].release_threshold == pytest.approx(56.0)


def test_configuration_is_read_from_the_parameter_when_no_inline_document_exists():
    document = {
        "schema_version": "1.0",
        "environment": "staging",
        "vertical": "fintech",
        "adapter_mode": "FIXTURE_REPLAY",
        "policy": policy_document(vertical="fintech"),
    }
    env = _env()
    env.pop("SURGE_GUARD_CONFIG_JSON")
    env["SURGE_GUARD_CONFIG_PARAMETER"] = "/demo/test/surge-guard/config"
    ssm = FakeSSM({"/demo/test/surge-guard/config": json.dumps(document)})

    config = from_environment(env, ssm_client=ssm)

    assert config.vertical == "fintech"
    assert config.policy.vertical == "fintech"


def test_a_missing_configuration_source_is_refused():
    env = _env()
    env.pop("SURGE_GUARD_CONFIG_JSON")

    with pytest.raises(ConfigurationError):
        from_environment(env, ssm_client=None)


def test_a_parameter_without_a_json_document_is_refused():
    ssm = FakeSSM({"/p": "not json"})

    with pytest.raises(ConfigurationError):
        load_policy_document({"SURGE_GUARD_CONFIG_PARAMETER": "/p"}, ssm)


def test_a_document_without_a_policy_is_refused():
    with pytest.raises(ConfigurationError):
        load_policy_document({"SURGE_GUARD_CONFIG_JSON": json.dumps({"schema_version": "1.0"})}, None)


def test_the_audit_bucket_is_required():
    env = _env()
    env.pop("SURGE_GUARD_AUDIT_BUCKET")

    with pytest.raises(ConfigurationError):
        from_environment(env, ssm_client=None)


def test_an_unknown_adapter_mode_is_refused():
    with pytest.raises(ConfigurationError):
        from_environment(_env(SURGE_GUARD_ADAPTER_MODE="CARRIER_PIGEON"), ssm_client=None)


def test_blank_environment_variables_are_treated_as_absent():
    config = from_environment(_env(SURGE_GUARD_AUDIT_PREFIX="   "), ssm_client=None)

    assert config.audit_prefix == "audit"


# --- Guardrail consistency ---------------------------------------------------


def test_consistent_guardrails_are_accepted():
    policy = SurgePolicy.from_mapping(policy_document())

    verify_guardrail_consistency(policy, _env())


@pytest.mark.parametrize(
    ("variable", "value"),
    [
        ("SURGE_GUARD_MAX_CAPACITY_CEILING", "500"),
        ("SURGE_GUARD_MIN_CAPACITY", "9"),
        ("SURGE_GUARD_COOLDOWN_MINUTES", "0"),
        ("SURGE_GUARD_REQUIRE_MANUAL_APPROVAL", "false"),
    ],
)
def test_an_environment_variable_that_contradicts_the_policy_fails_closed(variable, value):
    """Raising a ceiling or switching off an approval gate must not be possible
    by editing a Lambda environment variable behind Terraform's back."""
    with pytest.raises(ConfigurationError) as caught:
        from_environment(_env(**{variable: value}), ssm_client=None)

    assert variable in str(caught.value)


def test_a_malformed_guardrail_variable_is_refused():
    with pytest.raises(ConfigurationError):
        from_environment(_env(SURGE_GUARD_MAX_CAPACITY_CEILING="ten"), ssm_client=None)

    with pytest.raises(ConfigurationError):
        from_environment(_env(SURGE_GUARD_REQUIRE_MANUAL_APPROVAL="maybe"), ssm_client=None)


# --- Policy validation -------------------------------------------------------


@pytest.mark.parametrize(
    "overrides",
    [
        {"min_capacity": -1},
        {"max_capacity_ceiling": 0},
        {"max_capacity_ceiling": 1, "min_capacity": 5},
        {"cooldown_minutes": -5},
        {"surge_delta_ratio": 1.0},
        {"hysteresis_release_ratio": 0},
        {"hysteresis_release_ratio": 1.5},
        {"max_retries": -1},
        {"circuit_breaker_threshold": 0},
        {"vertical": "healthtech"},
        {"require_manual_approval": "yes"},
        {"watchlist": []},
        {"min_capacity": 2.5},
    ],
)
def test_invalid_policies_are_refused(overrides):
    with pytest.raises(ConfigurationError):
        SurgePolicy.from_mapping(policy_document(**overrides))


@pytest.mark.parametrize(
    "watch",
    [
        {"name": "no_keywords", "keywords": [], "geo": "US", "baseline_index": 30, "spike_threshold": 60},
        {
            "name": "bad_window",
            "keywords": ["k"],
            "geo": "US",
            "window": "now_9y",
            "baseline_index": 30,
            "spike_threshold": 60,
        },
        {"name": "zero_baseline", "keywords": ["k"], "geo": "US", "baseline_index": 0, "spike_threshold": 60},
        {
            "name": "threshold_below_baseline",
            "keywords": ["k"],
            "geo": "US",
            "baseline_index": 60,
            "spike_threshold": 30,
        },
        {
            "name": "flat_ratio",
            "keywords": ["k"],
            "geo": "US",
            "baseline_index": 30,
            "spike_threshold": 60,
            "surge_delta_ratio": 0.9,
        },
        {"keywords": ["k"], "geo": "US", "baseline_index": 30, "spike_threshold": 60},
    ],
)
def test_invalid_watchlist_entries_are_refused(watch):
    with pytest.raises(ConfigurationError):
        SurgePolicy.from_mapping(policy_document(watchlist=[watch]))


def test_duplicate_watchlist_names_are_refused():
    watch = {"name": "same", "keywords": ["k"], "geo": "US", "baseline_index": 30, "spike_threshold": 60}

    with pytest.raises(ConfigurationError):
        SurgePolicy.from_mapping(policy_document(watchlist=[watch, dict(watch)]))


def test_per_entry_surge_ratio_overrides_the_policy_default():
    policy = SurgePolicy.from_mapping(
        policy_document(
            surge_delta_ratio=1.5,
            watchlist=[
                {"name": "a", "keywords": ["k"], "geo": "US", "baseline_index": 30, "spike_threshold": 60},
                {
                    "name": "b",
                    "keywords": ["k"],
                    "geo": "US",
                    "baseline_index": 30,
                    "spike_threshold": 60,
                    "surge_delta_ratio": 3.0,
                },
            ],
        )
    )

    assert policy.entry("a").surge_delta_ratio == 1.5
    assert policy.entry("b").surge_delta_ratio == 3.0


def test_entry_lookup_raises_for_an_unknown_name():
    with pytest.raises(KeyError):
        SurgePolicy.from_mapping(policy_document()).entry("absent")
