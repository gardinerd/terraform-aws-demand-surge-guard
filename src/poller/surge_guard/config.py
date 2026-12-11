# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
"""Runtime configuration.

Infrastructure wiring arrives in environment variables; the decision policy
arrives as a signed-off JSON document that Terraform wrote to SSM Parameter
Store. The two overlap on the guardrail values on purpose, and
`verify_guardrail_consistency` fails closed if they disagree: editing a Lambda
environment variable by hand must not be a way to raise a capacity ceiling or
switch off an approval gate behind Terraform's back.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .errors import ConfigurationError
from .models import ADAPTER_MODES, SurgePolicy

ENV_PREFIX = "SURGE_GUARD_"
RATIO_TOLERANCE = 1e-9

#: Guardrails that must agree between the environment and the policy document.
CONSISTENCY_CHECKS: tuple[tuple[str, str], ...] = (
    ("MIN_CAPACITY", "min_capacity"),
    ("MAX_CAPACITY_CEILING", "max_capacity_ceiling"),
    ("COOLDOWN_MINUTES", "cooldown_minutes"),
    ("SURGE_DELTA_RATIO", "surge_delta_ratio"),
    ("HYSTERESIS_RELEASE_RATIO", "hysteresis_release_ratio"),
    ("REQUIRE_MANUAL_APPROVAL", "require_manual_approval"),
    ("GUARD_ENABLED", "guard_enabled"),
    ("MAX_RETRIES", "max_retries"),
    ("CIRCUIT_BREAKER_THRESHOLD", "circuit_breaker_threshold"),
)

TRUTHY = {"1", "true", "yes", "on"}
FALSEY = {"0", "false", "no", "off"}


def _lookup(env: Mapping[str, str], name: str) -> str | None:
    value = env.get(f"{ENV_PREFIX}{name}")
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def _require_env(env: Mapping[str, str], name: str) -> str:
    value = _lookup(env, name)
    if value is None:
        raise ConfigurationError(f"environment variable {ENV_PREFIX}{name} is required")
    return value


def parse_bool(value: str, *, context: str) -> bool:
    lowered = value.strip().lower()
    if lowered in TRUTHY:
        return True
    if lowered in FALSEY:
        return False
    raise ConfigurationError(f"{context} must be a boolean, got '{value}'")


@dataclass(frozen=True)
class RuntimeConfig:
    """Everything the worker needs for one evaluation cycle."""

    environment: str
    vertical: str
    adapter_mode: str
    audit_bucket: str
    audit_prefix: str
    state_prefix: str
    kms_key_arn: str | None
    dlq_url: str | None
    alert_topic_arn: str | None
    readiness_parameter: str | None
    signal_endpoint: str | None
    signal_secret_arn: str | None
    approval_secret_arn: str | None
    fixture_file: str
    log_level: str
    raise_on_persistent_error: bool
    package_root: Path
    policy: SurgePolicy


def load_policy_document(env: Mapping[str, str], ssm_client: Any | None) -> Mapping[str, Any]:
    """Read the resolved configuration document.

    `SURGE_GUARD_CONFIG_JSON` short-circuits the SSM read. That is how the
    local CLI and the test suite run the real code path with no AWS calls.
    """
    inline = env.get(f"{ENV_PREFIX}CONFIG_JSON")
    if inline:
        try:
            document = json.loads(inline)
        except json.JSONDecodeError as exc:
            raise ConfigurationError(f"{ENV_PREFIX}CONFIG_JSON is not valid JSON: {exc}") from exc
    else:
        parameter_name = _lookup(env, "CONFIG_PARAMETER")
        if not parameter_name:
            raise ConfigurationError(f"either {ENV_PREFIX}CONFIG_PARAMETER or {ENV_PREFIX}CONFIG_JSON must be set")
        if ssm_client is None:
            raise ConfigurationError("an SSM client is required to read the configuration parameter")
        response = ssm_client.get_parameter(Name=parameter_name, WithDecryption=True)
        try:
            document = json.loads(response["Parameter"]["Value"])
        except (KeyError, TypeError, json.JSONDecodeError) as exc:
            raise ConfigurationError(
                f"configuration parameter '{parameter_name}' does not hold a JSON document"
            ) from exc

    if not isinstance(document, Mapping):
        raise ConfigurationError("the configuration document must be a JSON object")
    if not isinstance(document.get("policy"), Mapping):
        raise ConfigurationError("the configuration document must contain a 'policy' object")
    return document


def verify_guardrail_consistency(policy: SurgePolicy, env: Mapping[str, str]) -> None:
    """Fail closed when an environment variable contradicts the policy document."""
    mismatches: list[str] = []
    for suffix, attribute in CONSISTENCY_CHECKS:
        raw = _lookup(env, suffix)
        if raw is None:
            continue
        expected = getattr(policy, attribute)
        try:
            if isinstance(expected, bool):
                observed: Any = parse_bool(raw, context=f"{ENV_PREFIX}{suffix}")
                agrees = observed == expected
            elif isinstance(expected, int):
                observed = int(float(raw))
                agrees = observed == expected
            else:
                observed = float(raw)
                agrees = abs(observed - float(expected)) <= RATIO_TOLERANCE
        except (TypeError, ValueError) as exc:
            raise ConfigurationError(f"{ENV_PREFIX}{suffix} is not a valid value: {raw!r}") from exc
        if not agrees:
            mismatches.append(f"{ENV_PREFIX}{suffix}={observed!r} but policy.{attribute}={expected!r}")
    if mismatches:
        raise ConfigurationError(
            "refusing to run with guardrails that disagree with the signed policy document: " + "; ".join(mismatches)
        )


def from_environment(
    env: Mapping[str, str] | None = None,
    *,
    ssm_client: Any | None = None,
    package_root: str | Path | None = None,
) -> RuntimeConfig:
    """Build a `RuntimeConfig` from the environment and the policy document."""
    resolved_env: Mapping[str, str] = os.environ if env is None else env
    document = load_policy_document(resolved_env, ssm_client)
    policy = SurgePolicy.from_mapping(document["policy"])
    verify_guardrail_consistency(policy, resolved_env)

    adapter_mode = _lookup(resolved_env, "ADAPTER_MODE") or str(document.get("adapter_mode") or "")
    if adapter_mode not in ADAPTER_MODES:
        raise ConfigurationError(f"adapter_mode must be one of {ADAPTER_MODES}, got '{adapter_mode}'")

    environment = _lookup(resolved_env, "ENVIRONMENT") or str(document.get("environment") or "")
    if not environment:
        raise ConfigurationError("the deployment environment could not be determined")

    raise_on_error_raw = _lookup(resolved_env, "RAISE_ON_PERSISTENT_ERROR")
    root = Path(package_root) if package_root is not None else Path(__file__).resolve().parent.parent

    return RuntimeConfig(
        environment=environment,
        vertical=policy.vertical,
        adapter_mode=adapter_mode,
        audit_bucket=_require_env(resolved_env, "AUDIT_BUCKET"),
        audit_prefix=_lookup(resolved_env, "AUDIT_PREFIX") or "audit",
        state_prefix=_lookup(resolved_env, "STATE_PREFIX") or "state",
        kms_key_arn=_lookup(resolved_env, "KMS_KEY_ARN"),
        dlq_url=_lookup(resolved_env, "DLQ_URL"),
        alert_topic_arn=_lookup(resolved_env, "ALERT_TOPIC_ARN"),
        readiness_parameter=_lookup(resolved_env, "READINESS_PARAMETER") or policy.readiness_parameter,
        signal_endpoint=_lookup(resolved_env, "SIGNAL_ENDPOINT"),
        signal_secret_arn=_lookup(resolved_env, "SIGNAL_SECRET_ARN"),
        approval_secret_arn=_lookup(resolved_env, "APPROVAL_SECRET_ARN"),
        fixture_file=_lookup(resolved_env, "FIXTURE_FILE") or "fixtures/normal_baseline.json",
        log_level=(_lookup(resolved_env, "LOG_LEVEL") or "INFO").upper(),
        raise_on_persistent_error=False
        if raise_on_error_raw is None
        else parse_bool(raise_on_error_raw, context=f"{ENV_PREFIX}RAISE_ON_PERSISTENT_ERROR"),
        package_root=root,
        policy=policy,
    )
