<!--
SPDX-FileCopyrightText: 2026 Daniel Gardiner
SPDX-License-Identifier: Apache-2.0
-->

![terraform-aws-demand-surge-guard: a demand surge guard for bounded, auditable AWS surge readiness](../../terraform-aws-demand-surge-guard.jpg)

# `src/poller` — the execution plane

The worker that turns a demand signal into a bounded, audited readiness
decision. Deployed as a Lambda zip of this directory; runs identically on a
laptop with no AWS account.

```
surge_guard/
├── handler.py         Lambda entry point and the evaluation cycle
├── config.py          Environment + policy document, with a consistency check
├── models.py          Domain types and the canonical audit record
├── decision.py        The decision engine: one pure function
├── guard.py           Guard mode: holding the capacity ceiling between decisions
├── canonical.py       Canonical JSON and SHA-256 digests
├── audit.py           Digest-sealed audit records
├── state.py           Cooldown and circuit-breaker state, stored in S3
├── actions.py         Bounded setpoint writes, notifications, dead-lettering
├── retry.py           Exponential backoff with jitter
├── logging_utils.py   Single-line JSON logging
├── aws.py             Lazy boto3 clients and error-code helpers
├── testing.py         In-memory AWS and HTTP doubles
├── cli.py             Local evaluation harness
└── adapters/          OFFICIAL_API | WEBHOOK_RELAY | FIXTURE_REPLAY
fixtures/              Deterministic signal bundles
tests/                 Unit and fixture tests: no network, no credentials
```

## Design rules

**Nothing reaches for a global.** Every collaborator — AWS clients, the clock,
`sleep`, the random source, the HTTP opener, the logger — is injected. That is
the whole reason the suite runs in a quarter of a second with no credentials,
and it is worth preserving.

**The decision engine is pure.** `decision.py` performs no I/O, reads no clock
and holds no state. Give it a policy, an entry, an observation, a state and a
timestamp, and it returns an `Evaluation`. Its decision table is documented in
its own docstring and in [`docs/decisions.md`](../../docs/decisions.md).

**Standard library only at runtime.** The deployment package imports nothing
beyond the standard library and the `boto3` the Lambda runtime provides, so
there is no `requirements.txt` for the runtime and nothing to keep patched.
CI asserts this by importing the handler in a clean interpreter.

**The ceiling is checked twice.** `decision.py` clamps, and
`actions.ReadinessApplier.apply` refuses anything above the ceiling before it
writes. The second check can only fire if a future change breaks the first,
which is exactly when a hard stop is wanted.

**The guard only acts when it is sure.** `guard.py` re-asserts the ceiling on
the scaling target every cycle, and it refuses to act on anything it cannot
read or cannot reason about: another scaling policy on the target, a throttled
or denied describe, a missing target, a response without capacity bounds. A
guard that guesses is worse than no guard, and a guard that fights another
scaler looks exactly like an incident.

## Running it locally

```bash
python -m pip install -r requirements-dev.txt
python -m pytest
python -m ruff check .
python -m ruff format --check .
```

The local harness runs the production code path against in-memory doubles:

```bash
python -m surge_guard.cli --fixture fixtures/insurtech_cat_hail_spike.json
python -m surge_guard.cli --fixture fixtures/extreme_surge_above_ceiling.json --auto
python -m surge_guard.cli --fixture fixtures/adapter_transient_failure.json
python -m surge_guard.cli --fixture fixtures/normal_baseline.json --show-records --show-logs
```

`--show-records` prints the sealed audit envelopes that would have been
written; `--show-logs` prints the JSON log lines CloudWatch Logs would
receive. `--state` preloads decision state so a cooldown or an open circuit
breaker can be reproduced, and `--now` pins the clock for reproducible output.

## Fixtures

| Bundle | Scenario |
| --- | --- |
| `normal_baseline.json` | Steady state across both verticals; everything holds. |
| `insurtech_cat_hail_spike.json` | A sharp catastrophe-claim spike beside a slower rise in process queries. |
| `fintech_rate_spike.json` | Payment-anxiety and rate searches both surging. |
| `extreme_surge_above_ceiling.json` | A request large enough to be clamped to the ceiling. |
| `adapter_transient_failure.json` | A failing upstream beside a healthy one: retries, DLQ, ERROR record. |

Each bundle carries a `description` and an optional `policy` block that the
CLI uses when you do not pass `--policy`. `tests/test_fixtures.py` checks that
each bundle still produces the decisions its description claims — a fixture
that drifts from its description is worse than no fixture, because CI would
keep passing while the case it covered disappeared.

## Configuration contract

Infrastructure wiring arrives in `SURGE_GUARD_*` environment variables; the
decision policy arrives as a JSON document that Terraform wrote to an
encrypted SSM parameter. The guardrail values appear in both, and
`config.verify_guardrail_consistency` refuses to run when they disagree —
editing a Lambda environment variable must not be a way to raise a ceiling or
switch off an approval gate.

`SURGE_GUARD_CONFIG_JSON` short-circuits the SSM read with an inline document.
That is how the CLI and the test suite exercise the real loader with no AWS
calls.

## Adding an adapter

1. Subclass `adapters.base.SignalAdapter` and implement `fetch(entry)`,
   returning `normalise_payload(...)`.
2. Map failures onto the taxonomy in `errors.py`: `TransientSignalError` for
   anything a retry could fix (429, 5xx, timeouts, network faults),
   `PermanentSignalError` for anything it could not (4xx, malformed payloads,
   failed signature checks). Getting this wrong either burns the retry budget
   on a hopeless request or hides a recoverable outage.
3. Add a case to `adapters.build_adapter`, extend `ADAPTER_MODES` in
   `models.py`, and add the mode to the `adapter_mode` validation in the root
   `variables.tf`.
4. Return only aggregate index values and operational metadata. The zero-PII
   property is structural: `Observation` has nowhere to put a customer
   identifier, and it must stay that way.

No Terraform resource definition changes for a new adapter. That is the
point of the adapter contract: the control plane does not know or care where
the signal comes from.
