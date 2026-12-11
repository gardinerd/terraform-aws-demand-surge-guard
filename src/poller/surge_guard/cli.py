# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
"""Local evaluation harness.

Runs the production code path -- the real config loader, adapter, decision
engine, audit writer and notifier -- against in-memory AWS doubles, so that an
engineer or a reviewer can see exactly what the system would decide without an
AWS account, credentials or spend:

    python -m surge_guard.cli --fixture fixtures/insurtech_cat_hail_spike.json
    python -m surge_guard.cli --fixture fixtures/extreme_surge_above_ceiling.json --auto

Add `--show-records` to print the digest-sealed audit envelopes that would have
been written to the Object Lock bucket.
"""

from __future__ import annotations

import argparse
import io
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .audit import verify_envelope
from .canonical import canonical_json
from .handler import build_runtime, run_cycle
from .logging_utils import StructuredLogger
from .models import utcnow
from .state import state_object_key
from .testing import FakeS3, FakeSNS, FakeSQS, FakeSSM, collecting_sleep, frozen_clock

DEFAULT_ENVIRONMENT = "local"
DEFAULT_BUCKET = "local-verification-bucket"
DEFAULT_TOPIC = "arn:aws:sns:ca-central-1:000000000000:local-surge-alerts"
DEFAULT_QUEUE = "https://sqs.ca-central-1.amazonaws.com/000000000000/local-surge-dlq"
DEFAULT_PARAMETER = "/local/surge-guard/default/readiness-setpoint"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m surge_guard.cli",
        description="Evaluate a fixture bundle locally with no AWS calls.",
    )
    parser.add_argument("--fixture", required=True, help="Path to a FIXTURE_REPLAY bundle.")
    parser.add_argument("--policy", help="Optional policy JSON file; defaults to the bundle's own policy block.")
    parser.add_argument("--state", help="Optional JSON file of {watch_name: state} to preload, for cooldown scenarios.")
    parser.add_argument("--now", help="Pin the clock to an ISO 8601 UTC instant, for reproducible output.")
    parser.add_argument(
        "--environment", default=DEFAULT_ENVIRONMENT, help="Environment name recorded on audit records."
    )
    parser.add_argument(
        "--vertical", choices=["insurtech", "fintech", "custom"], help="Override the bundle's vertical."
    )
    parser.add_argument("--auto", action="store_true", help="Run in bounded automated mode instead of approval mode.")
    parser.add_argument("--min-capacity", type=int, help="Override min_capacity.")
    parser.add_argument("--max-capacity", type=int, help="Override max_capacity_ceiling.")
    parser.add_argument("--cooldown-minutes", type=int, help="Override cooldown_minutes.")
    parser.add_argument("--log-level", default="WARN", choices=["DEBUG", "INFO", "WARN", "ERROR"])
    parser.add_argument("--show-records", action="store_true", help="Print the audit envelopes that would be stored.")
    parser.add_argument("--show-logs", action="store_true", help="Print the structured log lines the worker emitted.")
    parser.add_argument("--fail-on-error", action="store_true", help="Exit non-zero if any evaluation errored.")
    return parser


def _default_policy_for(bundle: Mapping[str, Any]) -> dict[str, Any]:
    """Derive a usable policy when the bundle does not carry one."""
    watchlist = []
    for observation in bundle.get("observations") or []:
        baseline = float(observation.get("baseline_index") or 30)
        watchlist.append(
            {
                "name": observation.get("name"),
                "keywords": observation.get("keywords") or [str(observation.get("name"))],
                "geo": observation.get("geo") or "US",
                "window": observation.get("window") or "now_7d",
                "baseline_index": baseline,
                "spike_threshold": round(baseline * 2, 2),
            }
        )
    return {
        "name": "default",
        "vertical": "custom",
        "min_capacity": 2,
        "max_capacity_ceiling": 10,
        "cooldown_minutes": 30,
        "surge_delta_ratio": 1.5,
        "hysteresis_release_ratio": 0.8,
        "require_manual_approval": True,
        "max_retries": 2,
        "circuit_breaker_threshold": 3,
        "readiness_parameter": DEFAULT_PARAMETER,
        "readiness_target": None,
        "watchlist": watchlist,
    }


def resolve_policy(args: argparse.Namespace, bundle: Mapping[str, Any]) -> dict[str, Any]:
    if args.policy:
        policy = json.loads(Path(args.policy).read_text(encoding="utf-8"))
    elif isinstance(bundle.get("policy"), Mapping):
        policy = dict(bundle["policy"])
    else:
        policy = _default_policy_for(bundle)

    policy.setdefault("readiness_parameter", DEFAULT_PARAMETER)
    policy.setdefault("readiness_target", None)
    if args.vertical:
        policy["vertical"] = args.vertical
    if args.min_capacity is not None:
        policy["min_capacity"] = args.min_capacity
    if args.max_capacity is not None:
        policy["max_capacity_ceiling"] = args.max_capacity
    if args.cooldown_minutes is not None:
        policy["cooldown_minutes"] = args.cooldown_minutes
    policy["require_manual_approval"] = not args.auto
    return policy


def run(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    fixture_path = Path(args.fixture).resolve()
    bundle = json.loads(fixture_path.read_text(encoding="utf-8"))
    policy = resolve_policy(args, bundle)

    document = {
        "schema_version": "1.0",
        "generated_by": "surge_guard.cli",
        "environment": args.environment,
        "vertical": policy.get("vertical", "custom"),
        "adapter_mode": "FIXTURE_REPLAY",
        "policy": policy,
    }
    env = {
        "SURGE_GUARD_CONFIG_JSON": json.dumps(document),
        "SURGE_GUARD_ENVIRONMENT": args.environment,
        "SURGE_GUARD_ADAPTER_MODE": "FIXTURE_REPLAY",
        "SURGE_GUARD_AUDIT_BUCKET": DEFAULT_BUCKET,
        "SURGE_GUARD_ALERT_TOPIC_ARN": DEFAULT_TOPIC,
        "SURGE_GUARD_DLQ_URL": DEFAULT_QUEUE,
        "SURGE_GUARD_READINESS_PARAMETER": policy["readiness_parameter"],
        "SURGE_GUARD_FIXTURE_FILE": str(fixture_path),
        "SURGE_GUARD_LOG_LEVEL": args.log_level,
    }

    s3 = FakeS3()
    if args.state:
        preloaded = json.loads(Path(args.state).read_text(encoding="utf-8"))
        for watch_name, state in preloaded.items():
            key = state_object_key("state", policy["name"], watch_name)
            s3.objects[key] = {"Key": key, "Body": json.dumps(state).encode("utf-8")}

    clients = {
        "s3": s3,
        "sns": FakeSNS(),
        "sqs": FakeSQS(),
        "ssm": FakeSSM({policy["readiness_parameter"]: str(policy["min_capacity"])}),
    }
    sleep, delays = collecting_sleep()
    clock = frozen_clock(args.now) if args.now else utcnow

    # The worker's own log lines go to a buffer so that the summary below is
    # the first thing a reader sees. `--show-logs` prints them verbatim, which
    # is what CloudWatch Logs would receive in a deployed environment.
    log_buffer = io.StringIO()
    runtime = build_runtime(
        env,
        clients=clients,
        clock=clock,
        sleep=sleep,
        rng=lambda: 0.5,
        logger=StructuredLogger(args.log_level, stream=log_buffer),
    )
    summary = run_cycle(runtime, {"trigger": "cli"})

    print(f"evaluated_at_utc      {summary['evaluated_at_utc']}")
    print(f"policy                {summary['policy_name']} ({document['vertical']}, {args.environment})")
    print(f"mode                  {'automated (bounded)' if args.auto else 'approval required'}")
    bounds = (
        f"min={policy['min_capacity']} ceiling={policy['max_capacity_ceiling']} cooldown={policy['cooldown_minutes']}m"
    )
    print(f"bounds                {bounds}")
    print("")
    header = f"{'watch':<28}{'decision':<20}{'reason':<34}{'capacity':>9}  clamped"
    print(header)
    print("-" * len(header))
    for result in summary["results"]:
        capacity = result.get("desired_capacity")
        print(
            f"{str(result['query_group']):<28}"
            f"{str(result['decision']):<20}"
            f"{str(result['reason']):<34}"
            f"{'-' if capacity is None else capacity:>9}"
            f"  {'yes' if result.get('clamped') else 'no'}"
        )
    print("")

    audit_keys = s3.keys_with_prefix("audit/")
    verified = 0
    for key in audit_keys:
        envelope = json.loads(s3.body_for(key).decode("utf-8"))
        if verify_envelope(envelope):
            verified += 1
        if args.show_records:
            print(f"--- {key}")
            print(canonical_json(envelope))
    print(f"audit records written {len(audit_keys)} (sha256 verified: {verified}/{len(audit_keys)})")
    print(f"notifications         {len(clients['sns'].published)}")
    print(f"dead-lettered         {len(clients['sqs'].messages)}")
    setpoint = clients["ssm"].parameters[policy["readiness_parameter"]]
    print(f"setpoint writes       {len(clients['ssm'].put_requests)} -> {setpoint}")
    if delays:
        print(f"retry backoff         {', '.join(f'{d:.3f}s' for d in delays)}")
    if summary["errors"]:
        print(f"errors                {summary['errors']}")

    if args.show_logs:
        print("")
        print("--- structured log lines (as CloudWatch Logs would receive them)")
        print(log_buffer.getvalue().rstrip())

    if verified != len(audit_keys):
        print("audit digest verification FAILED", file=sys.stderr)
        return 2
    if summary["errors"] and args.fail_on_error:
        return 1
    return 0


def main() -> None:  # pragma: no cover - thin wrapper
    raise SystemExit(run())


if __name__ == "__main__":  # pragma: no cover - module entry point
    main()
