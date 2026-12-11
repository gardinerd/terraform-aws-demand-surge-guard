<!--
SPDX-FileCopyrightText: 2026 Daniel Gardiner
SPDX-License-Identifier: Apache-2.0
-->

![terraform-aws-demand-surge-guard: a demand surge guard for bounded, auditable AWS surge readiness](../terraform-aws-demand-surge-guard.jpg)

# Architecture

This document shows the shape of the system: the two planes it is split into,
the states a decision can be in, what happens when a fetch fails, and where
the trust boundaries sit.

The decision rules themselves are in [decisions.md](decisions.md). The controls
are in [security.md](security.md). This document explains the machinery those
two sit on.

- [1. System architecture](#1-system-architecture)
- [2. Control plane and execution plane](#2-control-plane-and-execution-plane)
- [3. One evaluation, end to end](#3-one-evaluation-end-to-end)
- [4. Decision state machine](#4-decision-state-machine)
- [5. Decision table](#5-decision-table)
- [6. Failure, retry and dead-letter paths](#6-failure-retry-and-dead-letter-paths)
- [7. Guard mode](#7-guard-mode)
- [8. Security and audit boundaries](#8-security-and-audit-boundaries)
- [9. Audit record lifecycle](#9-audit-record-lifecycle)
- [10. Signal normalisation](#10-signal-normalisation)
- [11. Where state lives](#11-where-state-lives)

---

## 1. System architecture

![The Terraform control plane above the AWS surge readiness runtime plane, with the signal adapter, the threshold and ceiling check, the audit trail, the dead-letter queue and the readiness setpoint](../diagrams/system-architecture.png)

*Diagram source: [`diagrams/system-architecture.mmd`](../diagrams/system-architecture.mmd).*
## 2. Control plane and execution plane

The split is load bearing. Everything that constrains behaviour is declared in
Terraform and reviewed as code. The worker interprets that declaration and
holds no authority of its own.

![The control plane on the left and the execution plane on the right, with the policy document, the scoped credentials and the schedule crossing between them](../diagrams/control-plane-execution-plane.png)

*Diagram source: [`diagrams/control-plane-execution-plane.mmd`](../diagrams/control-plane-execution-plane.mmd).*
Each side has a different set of powers:

| Concern | Control plane | Execution plane |
| --- | --- | --- |
| Set the capacity ceiling | Yes, in `variables.tf` | No, clamps to it |
| Change the approval mode | Yes | No, reads it |
| Create or widen IAM permissions | Yes | No |
| Set Object Lock retention | Yes, at bucket level | No, relies on the bucket default |
| Delete an audit record | No, while retention holds | No, holds no delete permission |
| Write an audit record | No | Yes, append only |
| Move the readiness setpoint | Sets the initial value only | Yes, within bounds |

`aws_ssm_parameter.readiness` carries `lifecycle { ignore_changes = [value] }`.
Terraform owns the parameter and its starting value. The worker owns every
value after that, and the next `terraform apply` does not fight the worker
over it.

## 3. One evaluation, end to end

![One scheduled evaluation from EventBridge through the policy document, the guard, the signal adapter and the audit record to the notification and the dead-letter queue](../diagrams/evaluation-sequence.png)

*Diagram source: [`diagrams/evaluation-sequence.mmd`](../diagrams/evaluation-sequence.mmd).*
Two orderings in that diagram matter. The audit record is written before the
notification, so an approval request can always be traced back to a sealed
record. The readiness write happens before the record is sealed, and its
outcome is part of the record: if the write fails, the record that gets
written is an `ERROR` record and the dead-letter queue receives the context.

The guard step sits before the per-watch loop, because it acts on the target
rather than on a watchlist entry. By the time any decision lands, the target
is already inside the ceiling.

## 4. Decision state machine

Each watchlist entry carries its own state. `in_surge` and the cooldown
deadline are the only things that survive between evaluations.

![The states a watchlist entry can be in, and the decisions that move it between them](../diagrams/decision-state-machine.png)

*Diagram source: [`diagrams/decision-state-machine.mmd`](../diagrams/decision-state-machine.mmd).*
`Cooling` is not a stored state. It is `Surging` with an unexpired cooldown
deadline, drawn separately so the suppression is visible.

Both `WARM_STAGE` and `APPROVAL_REQUIRED` start a cooldown. If approval
requests did not, the same spike would page the on-call engineer on every
schedule tick.

## 5. Decision table

Evaluated from the top, first match wins. This table is the authoritative
description of `decision.py`, and the function's docstring mirrors it.

| # | Condition | Decision | Reason | Mutates | Notifies | Severity |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | `consecutive_errors >= circuit_breaker_threshold` | `ERROR` | `circuit_breaker_open` | no | yes | HIGH |
| 2 | spike and cooldown active | `COOLDOWN_ACTIVE` | `cooldown_active` | no | no | INFO |
| 3 | spike and capacity already applied | `HOLD` | `already_at_desired_capacity` | no | no | INFO |
| 4 | spike and `require_manual_approval` | `APPROVAL_REQUIRED` | `spike_pending_approval` | no | yes | WARNING |
| 5 | spike, automated mode | `WARM_STAGE` | `spike_bounded_readiness` | yes | yes | WARNING |
| 6 | releasing and cooldown active | `COOLDOWN_ACTIVE` | `cooldown_active` | no | no | INFO |
| 7 | releasing and `require_manual_approval` | `HOLD` | `surge_released_pending_approval` | no | yes | INFO |
| 8 | releasing, automated mode | `HOLD` | `surge_released` | yes | yes | INFO |
| 9 | in surge, above the release threshold | `HOLD` | `surge_sustained_hysteresis` | no | no | INFO |
| 10 | otherwise | `HOLD` | `below_threshold` | no | no | INFO |

A spike needs both of these to hold:

```
current_index >= entry.spike_threshold
AND current_index / baseline_index >= entry.surge_delta_ratio
```

Requiring both stops a region whose baseline is already high from tripping on
ordinary noise, and stops a small absolute index that happened to quadruple
from looking like a catastrophe.

A surge is releasing when `in_surge` holds and
`current_index < spike_threshold * hysteresis_release_ratio`.

Bounded capacity is computed like this:

```
base      = max(min_capacity, 1)
requested = ceil(base * max(delta_ratio, 1.0))
capacity  = min(max(requested, min_capacity), max_capacity_ceiling)
clamped   = requested > max_capacity_ceiling
```

`clamped` appears in the audit record and drives the `CapacityCeilingClamped`
metric. Repeated clamping means demand is outgrowing the blast radius you
configured, and a person should revisit the ceiling.

[decisions.md](decisions.md) walks through these rules with worked examples.

## 6. Failure, retry and dead-letter paths

![The failure paths: transient failures retry with jitter, permanent failures do not, and the circuit breaker blocks mutations](../diagrams/failure-paths.png)

*Diagram source: [`diagrams/failure-paths.mmd`](../diagrams/failure-paths.mmd).*
Four decisions sit behind that diagram.

A permanent failure does not burn the retry budget. An HTTP 404 or an invalid
HMAC signature fails the same way on the next attempt, and retrying it only
delays the alert.

Scheduled invocations are not retried by Lambda. `maximum_retry_attempts` is
`0`, because a blind retry of a whole cycle could re-trigger a readiness
action. Failures go to the dead-letter queue straight away. The function also
carries an async dead-letter configuration as a backstop for a crash before
the handler runs.

Reserved concurrency is `1` by default, so two schedule ticks can never race
on the same setpoint or the same state object.

An error is always audited, not only dead-lettered. An evaluation that left
no trace never happened, as far as a compliance review is concerned.

## 7. Guard mode

With `guard_enabled = true`, the worker holds the ceiling between decisions
rather than only applying it when it writes.

![What the guard checks each cycle, and every path on which it refuses to act](../diagrams/guard-mode.png)

*Diagram source: [`diagrams/guard-mode.mmd`](../diagrams/guard-mode.mmd).*

The order of the checks is the design. The live setpoint is read first,
because it is the one number the worker might act on, and a value above the
ceiling is written back before anything else happens. The target is read
next, then its scaling policies, and only then is anything registered.

Every path that ends in a refusal leaves the target exactly as it was. The
guard refuses to act when it cannot read the target, when another scaling
policy owns it, and when the response does not carry the capacity bounds it
needs. The last of those matters more than it looks: a missing `MaxCapacity`
read as zero would register the target's maximum at zero.

A guard that re-asserts the ceiling against another scaler produces a fight
neither side wins, and the resulting thrash looks exactly like an incident.
That is why the foreign scaling policy is a refusal and not a warning.

[operations.md](operations.md#guard-mode) has the runbook, and
[limitations.md](limitations.md#what-guard-mode-cannot-do) has the boundary.

## 8. Security and audit boundaries

![Trust zones, the single scoped execution identity and the encrypted data plane it can reach](../diagrams/security-boundaries.png)

*Diagram source: [`diagrams/security-boundaries.mmd`](../diagrams/security-boundaries.mmd).*
Each boundary below is stated as a claim you can check.

### The worker cannot destroy evidence

Its policy grants `s3:PutObject` and `s3:GetObject` on two prefixes and
nothing else. No `s3:DeleteObject`, no `s3:PutObjectRetention`, no
`s3:BypassGovernanceRetention`, no `s3:PutBucketVersioning`.
`output.poller_iam_policy_actions` publishes the full action list, and the
test suite asserts those absences.

### No wildcard actions

Every granted action is fully qualified. The one statement that cannot be
scoped to a resource ARN is the optional X-Ray grant, whose API does not
accept one. It is opt in, and it appears in
`output.poller_iam_account_scoped_statements`.

### Secrets stay out of state and out of the environment

Only the ARN of the secret is configured. The value is fetched at runtime and
never logged.

### Transport is enforced in two places

The adapters refuse non-HTTPS endpoints in code and pin a TLS 1.2 floor on
the SSL context. The bucket policy denies `aws:SecureTransport = false` and
`s3:TlsVersion < 1.2`.

### Configuration cannot be weakened out of band

The policy document is an encrypted SSM parameter written by Terraform. The
worker cross-checks it against the guardrail environment variables and
refuses to run if they disagree, so editing a Lambda environment variable by
hand cannot raise a ceiling or switch off an approval gate.

### The signal carries no PII by construction

Adapters may return only an `Observation`, which has fields for aggregate
index values, a region code, a window and operational metadata. There is
nowhere to put a customer identifier.

[security.md](security.md) covers the controls in more detail, and
[SECURITY.md](../SECURITY.md) sets out the threat model.

## 9. Audit record lifecycle

![An evaluation result becoming a canonicalised, digested and sealed audit object](../diagrams/audit-record-lifecycle.png)

*Diagram source: [`diagrams/audit-record-lifecycle.mmd`](../diagrams/audit-record-lifecycle.mmd).*
The object key is partitioned so a query engine can read the trail directly:

```
audit/vertical=insurtech/environment=prod/year=2026/month=12/day=10/<event_id>.json
```

`event_id` is a UUIDv5 derived from the environment, the policy, the watch,
the region, the window and the evaluation minute. Two evaluations of the same
watch in the same minute therefore produce the same key, which makes audit
writes idempotent under an accidental double invocation.

Floats are rounded to six decimal places before serialisation. Without that, a
ratio computed as `88/34` could serialise differently on arm64 and x86_64,
and a digest would stop being reproducible across a runtime change.

The envelope publishes the canonical form as an identifier and as the same
rules in words. The identifier, `json-sorted-keys-compact-utf8-float6`, is
built from the same constant the implementation uses, so the two cannot drift
apart: change the rounding and the identifier changes with it, which is what
tells a reader holding an older record that the recipe moved. The rules
string names the float rounding explicitly, because it is the part an auditor
is most likely to miss and the part that changes the digest for any record
carrying a non-integral float.

[operations.md](operations.md#verifying-a-digest-by-hand) has the procedure
for re-deriving a digest the way an auditor would.

## 10. Signal normalisation

Search interest indices are relative to a query window and a region, not raw
event counts. Every adapter therefore reduces its upstream shape to the same
two numbers before any decision is made.

| Upstream shape | Current index | Baseline index |
| --- | --- | --- |
| `{"current_index": 88, "baseline_index": 34}` | `88` | `34` |
| `{"current_index": 88}` | `88` | the entry's configured `baseline_index` |
| `{"series": [31, 29, 34, 33, 88]}` | `88`, the last point | `32`, the median of the preceding points |
| `{"series": [88]}` | `88` | the entry's configured `baseline_index` |

The baseline taken from a series is the median of the history, not the mean. A
single spike inside the lookback window must not drag the baseline up and mask
the surge that follows it. A reported baseline of zero falls back to the
configured baseline rather than producing an infinite ratio.

[adapters.md](adapters.md) has the adapter contract in full.

## 11. Where state lives

| What | Where | Why there |
| --- | --- | --- |
| Resolved policy | SSM SecureString, written by Terraform | Reviewed as code, too large for Lambda environment variables, encrypted with the module CMK |
| Readiness setpoint | SSM String, `ignore_changes = [value]` | One bounded integer, readable by any downstream system without granting that system access to this module |
| Decision state (cooldown, breaker) | S3 `state/` prefix in the audit bucket | Versioned and retained like the audit trail, so cooldown history is auditable too |
| Decision evidence | S3 `audit/` prefix, Object Lock | Immutable for `audit_retention_days` |
| Decision metrics | CloudWatch Logs metric filters over structured log lines | Avoids granting the worker `cloudwatch:PutMetricData` at all |

There is no DynamoDB table and no external store. The audit bucket is already
versioned, encrypted and retained, and reusing it keeps the resource count and
the IAM surface small. The cost is that state writes accumulate object
versions, which the lifecycle rule in `audit.tf` reaps once their retention
has elapsed.
