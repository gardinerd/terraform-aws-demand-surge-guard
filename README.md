<!--
SPDX-FileCopyrightText: 2026 Daniel Gardiner
SPDX-License-Identifier: Apache-2.0
-->

![terraform-aws-demand-surge-guard: a demand surge guard for bounded, auditable AWS surge readiness](terraform-aws-demand-surge-guard.jpg)

# terraform-aws-demand-surge-guard

**Demand sometimes arrives before your own systems notice it. This Terraform
module for AWS watches for that early warning and decides how much extra
capacity to hold: never more than a limit you set, never without a record of
what was decided, and sometimes only after a person says yes.**

[![Terraform](https://img.shields.io/badge/terraform-%3E%3D%201.16-7B42BC)](https://developer.hashicorp.com/terraform)
[![AWS Provider](https://img.shields.io/badge/aws%20provider-~%3E%206.0-FF9900)](https://registry.terraform.io/providers/hashicorp/aws/latest)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)
[![Tests](https://img.shields.io/badge/tests-terraform%20test%20%2B%20pytest-brightgreen)](src/poller/tests)
[![Zero-cost CI](https://img.shields.io/badge/CI-no%20AWS%20credentials-success)](.github/workflows/ci.yml)

---

## The problem

A storm rolls through. A rate announcement lands. A marketing campaign
starts. Demand climbs, and nothing inside your own estate reacts, because
your dashboards measure traffic you are already receiving. This demand has
not arrived yet, so nothing has moved.

Somebody still has to decide how much extra capacity to hold. Most teams
leave that to autoscaling, and get three consequences they did not ask for.
The bill moves with the peak rather than against it. Capacity climbs and falls
and climbs again, because the signal is noisy and the reaction is instant.
And six months later, when someone asks why the system did what it did on the
worst day of the year, the answer is a graph in a dashboard that nobody still
has.

The other common answer is a person on a rota, reading the same graphs. That
is slower and safer, and it leaves the same gap in the record.

This pattern is sharpest in fintech and insurtech: a hailstorm sends people
searching for claim help the same day, and a rate announcement sends people
searching for payment status straight away, while the queues behind both are
still quiet. That is why those two verticals have worked examples.

The mechanism underneath is not vertical-specific. It takes a keyword group, a
region and a threshold, so a retail, travel, healthcare or public-sector team
uses the same module with `vertical = "custom"` and its own watchlist.

## What this module does

It is a Terraform module, so it lives in your infrastructure-as-code
repository, is reviewed alongside everything else in it, and runs on AWS.

It watches an early warning and turns it into a decision about how much extra
capacity to hold. The warning can be regional search interest, or anything
else you can express as a number measured against a baseline.

Every decision it makes has the same properties:

| Property | What that means in practice |
| --- | --- |
| It cannot ask for more than you allowed | You set a ceiling. The module clamps to it and checks it again immediately before anything is written, so a value above the ceiling is unreachable rather than merely unlikely. |
| It does not react twice to the same moment | A cooldown window suppresses further changes for a while, so a noisy signal cannot produce a series of adjustments. |
| It leaves a record you can check yourself | Every decision, including the ones that did nothing, is written to storage that cannot be edited afterwards, with a fingerprint anyone can recompute from the record alone. |
| It can put a person in the loop | Where the change would be consequential, the module can require someone to say yes before anything moves. That is the default. |

The decisions it can reach are deliberately few:

| Decision | In plain terms |
| --- | --- |
| `HOLD` | Nothing changes. The warning is below the threshold, or the surge is already staged. |
| `WARM_STAGE` | Capacity moves, within the limit you set. |
| `APPROVAL_REQUIRED` | A person has to say yes first. |
| `COOLDOWN_ACTIVE` | It acted recently and is still waiting out the cooldown. |
| `ERROR` | The signal could not be read, so nothing moved. |

Each decision is written to the audit trail with its fingerprint before the
action is applied, so the evidence exists whether or not the action did.

To be plain about what this module is not: **it does not scale your service.**
It writes a number to one configuration parameter, and your platform decides
what to do with it. The blast radius of a wrong decision is therefore one
value, not a production service. If you want the module to drive an
Application Auto Scaling target directly, `readiness_target` does that
instead, and the ceiling still applies.

### Guard mode

By default the module proposes a bound. It writes a ceiling-bounded number
when it has a decision to make, and moves on. Guard mode makes it hold the
bound instead.

```hcl
guard_enabled = true
```

With it on, every evaluation checks the scaling target you point the module
at and pulls it back if something else moved it above `max_capacity_ceiling`.
The floor is left alone, so an autoscaler that owns the floor stays in charge
of it. The guard lowers the floor only when the floor is above the ceiling,
because a target whose minimum exceeds its maximum is invalid.

The guard refuses to arm if another scaling policy is attached to that
target. A guard that re-asserts the ceiling against another scaler produces a
fight neither side wins, and the thrash looks exactly like an incident. When
that happens the module records it, alarms, and leaves the target alone.

Guard mode needs a `readiness_target`. Without one there is nothing to hold,
and the module says so rather than pretending.

| | Readiness mode, the default | Guard mode |
| --- | --- | --- |
| Ceiling at the target | Applied when the module writes | Applied when the module writes, and re-checked every evaluation |
| Another scaler on the target | Not checked | Checked. The guard refuses to arm and alarms |
| The setpoint | Advisory | Advisory, and corrected if something writes a value above the ceiling |

What guard mode does not do is make the setpoint exclusive to the module. SSM
parameters have no resource policies, so there is no way for a Terraform
module to stop another principal writing one. If you need that, it takes an
organization service control policy or an account-level IAM deny, and neither
belongs in a module.

### Why not the obvious alternative

Reactive autoscaling already works, on a metric you own. This module is for
the case where the metric does not exist yet, and where the question is not
"how much" but "how much is safe, and who says so".

| What most teams reach for | What it does not give you |
| --- | --- |
| Autoscaling on a metric you already collect, such as KEDA or the Kubernetes HPA on Prometheus | The metric has to exist before the demand does. The interesting moment is before your own telemetry moves. |
| Predictive scaling, which forecasts from the resource's own history | It cannot react to something happening outside the service, and its ceiling is a target rather than a limit the decision engine re-checks before every write. |
| A CloudWatch alarm wired to a Lambda that scales | It works, but the limit, the cooldown and the evidence end up in three separate places, none of them reviewed together. A reviewer has to take them on trust. |
| A person on an on-call rota | It is slower, and the decision leaves no record. A regulator asks what happened six months later, and a pager does not answer that. |

The difference is that here the limit, the cooldown, the approval rule and
the evidence are one reviewed change to your infrastructure, and every
decision they produce is sealed with a fingerprint an auditor can re-derive.

## Getting started

### Verify it locally

You can watch it decide without an AWS account and without spending anything.

```bash
git clone https://github.com/your-org/terraform-aws-demand-surge-guard.git
cd terraform-aws-demand-surge-guard
make verify
```

That runs formatting, schema validation across the root module, the
sub-module and both examples, the native Terraform tests against a mocked
AWS provider, and the worker test suite. Then you can watch the production
code path make a decision against a bundled fixture:

```bash
cd src/poller
python -m pip install -r requirements-dev.txt
python -m surge_guard.cli --fixture fixtures/insurtech_cat_hail_spike.json \
  --now 2026-12-10T15:00:00Z
```

```text
evaluated_at_utc      2026-12-10T15:00:00Z
policy                default (insurtech, local)
mode                  approval required
bounds                min=3 ceiling=18 cooldown=45m

watch                       decision            reason                             capacity  clamped
----------------------------------------------------------------------------------------------------
cat_hail_flood              APPROVAL_REQUIRED   spike_pending_approval                    9  no
claim_filing_intent         HOLD                below_threshold                           3  no

audit records written 2 (sha256 verified: 2/2)
notifications         1
dead-lettered         0
setpoint writes       0 -> 3
```

The two watches in that fixture are different on purpose. `cat_hail_flood`
tracks damage-claim terms and has tripled. `claim_filing_intent` tracks
process questions and has drifted up a little, which is not the same thing.

### Deploy it

```hcl
module "surge_guard" {
  source = "github.com/your-org/terraform-aws-demand-surge-guard"

  name_prefix = "surge-guard"
  environment = "staging"
  vertical    = "insurtech"

  watchlist = [
    {
      name            = "cat_hail_flood"
      keywords        = ["hail damage claim", "flood damage claim"]
      geo             = "CA-ON"
      window          = "now_7d"
      baseline_index  = 34
      spike_threshold = 70
    },
  ]

  min_capacity            = 3
  max_capacity_ceiling    = 18
  cooldown_minutes        = 45
  require_manual_approval = true

  tags = {
    Owner              = "platform-engineering"
    CostCenter         = "cc-4821"
    DataClassification = "internal"
  }
}
```

Three defaults matter before you apply. `require_manual_approval` defaults to
`true`, so a fresh deployment cannot move capacity until someone changes it
on purpose. `adapter_mode` defaults to `FIXTURE_REPLAY`, so nothing calls an
external API. `max_capacity_ceiling` defaults to `10`, and it is a hard
bound rather than a target.

[`docs/getting-started.md`](docs/getting-started.md) walks through the rest.

### Examples

Two working configurations ship with the module, and both are worth
reading before you write your own watchlist.

| Example | Shape | What it demonstrates |
| --- | --- | --- |
| [`examples/insurtech-cat-claims/`](examples/insurtech-cat-claims/) | Approval gated, 7 day window, 45 minute cooldown, ceiling 18 | Catastrophe claims readiness with a human in the loop, a mixed watchlist of sharp damage-claim terms and slower process terms, and COMPLIANCE-mode retention in prod. |
| [`examples/fintech-payment-surge/`](examples/fintech-payment-surge/) | Bounded automated, 1 day window, 20 minute cooldown, ceiling 24 | Payment and rate-volatility readiness where an approval round trip is slower than the incident, including the HMAC-verified relay adapter and an optional Application Auto Scaling target. |

Both default to `FIXTURE_REPLAY`, so both can be planned, applied and
re-applied as drills without an external trend API or its quota.

## How it works

### Architecture

The module is split into two planes, and the contract between them is the
whole design. Terraform owns what the module is allowed to do. The worker
carries that out, one scheduled evaluation at a time, and may not go beyond it.

![The Terraform control plane above the AWS surge readiness runtime plane, with the signal adapter, the threshold and ceiling check, the audit trail, the dead-letter queue and the readiness setpoint](diagrams/system-architecture.png)

*Diagram source: [`diagrams/system-architecture.mmd`](diagrams/system-architecture.mmd).*

Terraform owns identity, encryption, the schedule, the audit bucket and the
resolved policy document. The worker owns one scheduled evaluation at a time
and may only act within that document.

The ceiling is enforced three times: validated at plan time, clamped by the
decision engine, and re-checked immediately before any write. A capacity
above `max_capacity_ceiling` is unreachable, not merely unlikely.

Evidence comes before action. Every evaluation, including the ones that
decided to do nothing, writes a sealed record before the action is applied.

Failure is a first-class path. Transient failures retry with jittered
backoff, persistent ones route to a KMS-encrypted dead-letter queue and raise
an alarm, and after `circuit_breaker_threshold` consecutive failures the
breaker opens and all readiness mutations stop.

Transport is hybrid post-quantum by default. The Lambda runtime's OpenSSL
understands the X25519MLKEM768 key exchange, but the system's crypto policy
does not offer it, so the module attaches a layer that widens the group list
and leaves the cipher policy and version bounds alone.

[`docs/architecture.md`](docs/architecture.md) has the state transitions, the
failure paths and the trust boundaries in full.

### Controls for regulated environments

The properties set out earlier are only worth what the implementation
behind them is worth. In short:

- The records cannot be edited or deleted once written, not even by the
  account owner, for as long as the retention period runs.
- Every record carries a fingerprint that anyone can recompute, so a reviewer
  can prove a record has not been altered since it was written.
- Everything is encrypted with a key you control, and that key rotates
  automatically.
- The worker holds narrow permissions, and they are published as an output so
  they can be reviewed and asserted in CI.
- A hard limit caps how much extra capacity the module can ever ask for, and
  it is checked three times.

The table maps each control to the mechanism behind it and to the objective
it serves.

| Control | How it is implemented | Objective it serves |
| --- | --- | --- |
| Customer-managed encryption | Dedicated KMS CMK with `enable_key_rotation = true`, encrypting audit objects, the DLQ, the alert topic, the log group and the resolved configuration. BYO key via `kms_key_arn`. | Key custody and rotation evidence, separate from AWS-managed keys. |
| Immutable audit trail | S3 bucket created with Object Lock, versioning, SSE-KMS, Block Public Access and ACLs disabled; default retention of `audit_retention_days` in `GOVERNANCE` or `COMPLIANCE` mode. | Tamper-evident decision records for audit and dispute resolution. |
| Record integrity | Each object is an envelope carrying the record, its SHA-256 digest and the canonical form used to compute it, plus an S3 `ChecksumSHA256`. | An auditor can re-derive the digest from the record alone, years later. |
| Least-privilege IAM | Dedicated execution role; every statement scoped to explicit resource ARNs; no wildcard actions; no `s3:Delete*`, `s3:PutObjectRetention` or `s3:BypassGovernanceRetention`; optional `permission_boundary_arn`. Granted actions are published as an output and asserted in CI. | Blast-radius limitation, demonstrable segregation of duties. |
| Human approval gate | `require_manual_approval` routes every upward decision to SNS with a pending audit record instead of mutating capacity. With `approval_secret_arn` set, a signed instruction answers the request and the module applies the capacity it proposed. | Human-in-the-loop control over regulated capacity changes. |
| Hard capacity ceiling | `max_capacity_ceiling` validated at plan time, clamped in the decision engine, re-checked before every write; clamping emits a CloudWatch metric. | Cost control, and protection against a bad or manipulated signal. |
| Cooldown and hysteresis | `cooldown_minutes` suppresses repeat actions; `hysteresis_release_ratio` requires a real decline before readiness is released. | Operational stability, with no oscillation on noisy signals. |
| Failure containment | Bounded retries with jitter, KMS-encrypted SQS DLQ, CloudWatch alarms, and a circuit breaker that halts mutations. | Predictable degradation, with no silent failure. |
| Configuration integrity | The policy document lives in an encrypted SSM parameter written by Terraform; the worker refuses to start if an environment variable contradicts it. | A hand-edited ceiling or approval flag cannot take effect. |
| Zero-PII signal design | Only aggregate regional index values and operational metadata are processed. The `Observation` type has nowhere to put a customer identifier. | Keeps the readiness pipeline out of scope for PII controls. |
| Encryption in transit | HTTPS enforced in code for every adapter, TLS 1.2 floor on the SSL context, and bucket policy denial of `aws:SecureTransport = false` and `s3:TlsVersion < 1.2`. | Transport security for signal and evidence. |
| Hybrid post-quantum TLS | A layer widens the TLS group list to include the X25519MLKEM768 hybrid key exchange, reusing the AL2023 cipher policy and version bounds unchanged. On by default. | Key establishment that survives a future quantum adversary, without relaxing the system's crypto policy. |
| Cost guardrail | Optional AWS Budgets limit scoped to the module's cost-allocation tag, with actual and forecast notifications. | A spend ceiling independent of the capacity ceiling. |
| Tagging governance | `tags` must contain every key in `required_tag_keys`, validated at plan time. | Ownership and cost allocation are not optional. |

[`docs/security.md`](docs/security.md) explains each control in more detail,
and [`SECURITY.md`](SECURITY.md) sets out the threat model, including what is
deliberately out of scope.

## Reference

### Configuration

The tables below cover the inputs most deployments set and the outputs they
read. [`variables.tf`](variables.tf) carries the full list, with every
validation rule.

#### Core inputs

| Variable | Type | Default | Purpose |
| --- | --- | --- | --- |
| `name_prefix` | `string` | (required) | Resource name prefix; 2 to 24 lowercase characters. |
| `environment` | `string` | (required) | Environment short name, recorded on every audit record. |
| `tags` | `map(string)` | (required) | Must contain every key in `required_tag_keys`. |
| `watchlist` | `list(object)` | (required) | Keyword groups, regions, baselines and spike thresholds. |
| `adapter_mode` | `string` | `FIXTURE_REPLAY` | `OFFICIAL_API`, `WEBHOOK_RELAY` or `FIXTURE_REPLAY`. |
| `schedule_expression` | `string` | `rate(15 minutes)` | EventBridge evaluation cadence. |
| `min_capacity` | `number` | `2` | Readiness floor. |
| `max_capacity_ceiling` | `number` | `10` | **Hard upper bound. The primary blast-radius and cost control.** |
| `cooldown_minutes` | `number` | `30` | Minimum dwell time between actions per watch. |
| `surge_delta_ratio` | `number` | `1.5` | Minimum current/baseline ratio for a surge. |
| `hysteresis_release_ratio` | `number` | `0.8` | Fraction of the spike threshold that releases a surge. |
| `require_manual_approval` | `bool` | `true` | Approval gate; `true` means the worker can never mutate capacity. |
| `max_retries` | `number` | `3` | Retries for transient failures, with jittered backoff. |
| `circuit_breaker_threshold` | `number` | `5` | Consecutive failures that halt all mutations. |
| `audit_retention_days` | `number` | `365` | Object Lock default retention. |
| `audit_object_lock_mode` | `string` | `GOVERNANCE` | `GOVERNANCE` or `COMPLIANCE`. |
| `kms_key_arn` | `string` | `null` | Bring your own CMK; one is created when null. |
| `permission_boundary_arn` | `string` | `null` | Optional enterprise IAM boundary. |
| `readiness_target` | `object` | `null` | Optional registered Application Auto Scaling target. |
| `monthly_budget_limit_usd` | `number` | `null` | Optional AWS Budgets limit. |
| `approval_secret_arn` | `string` | `null` | Secret an approver signs a readiness approval with. Null disables the approval path. |
| `guard_enabled` | `bool` | `false` | Hold the capacity ceiling on the target every evaluation, rather than applying it once. |
| `pqc_tls_enabled` | `bool` | `true` | Attach the hybrid post-quantum TLS layer to the worker. |
| `pqc_tls_layer_arn` | `string` | `null` | Bring your own layer instead of the published one. |
| `pqc_tls_openssl_conf_path` | `string` | `/opt/openssl.cnf` | Where your layer keeps the OpenSSL configuration. |

[`variables.tf`](variables.tf) is the authoritative list. Every entry carries
a description and its validation rules.

The defaults are conservative on purpose: approval required, a ceiling of 10,
a 30 minute cooldown, fixtures instead of a live feed, and one reserved
concurrent execution so two schedule ticks can never race on the same
setpoint.

#### Key outputs

| Output | Use |
| --- | --- |
| `audit_bucket_name`, `audit_bucket_arn` | Where decision evidence lands. |
| `audit_object_lock_posture` | Effective retention mode and window, for change records. |
| `readiness_parameter_name` | The bounded setpoint downstream systems read. |
| `alert_topic_arn` | Subscribe approvals and alerts. |
| `dlq_url`, `dlq_arn` | Failed evaluations, for triage. |
| `poller_role_arn`, `kms_key_arn` | Identity and key custody. |
| `alarm_arns`, `metric_namespace` | Wire into an existing observability stack. |
| `surge_policy`, `guardrail_defaults` | The resolved policy and effective guardrails. |
| `poller_iam_policy_actions`, `poller_iam_account_scoped_statements` | Policy hygiene review, asserted in CI. |

### Operations

The module reports on itself through the structured log lines the worker
already writes, so the execution role never needs `cloudwatch:PutMetricData`. `DecisionErrors`
counts failed evaluations, `CircuitBreakerOpen` counts watches whose
mutations are blocked, and `CapacityCeilingClamped` counts requests that hit
the ceiling.

Two more matter when the module is in its default mode, which is to ask a
human: `ApprovalsOutstanding` is how many requests are waiting for an answer
right now, and `ReadinessSetpoint` is where readiness currently sits. Eight
alarms watch the set.

[`docs/operations.md`](docs/operations.md) covers approving a request,
triage, digest verification, cost and teardown.

#### Cost

At the default `rate(15 minutes)` the module runs about 2,880 evaluations a
month. The standing cost is dominated by fixed per-resource charges rather
than usage: a customer-managed KMS key at roughly 1 USD per month, six
CloudWatch alarms at about 0.10 USD each per month, and S3 storage for audit
records of a few hundred bytes each. Lambda, EventBridge, SQS, SNS and SSM
Standard usage at this cadence falls inside or near the always-free tiers. A
small single-policy deployment typically lands in the low single digits of
USD per month, before whatever capacity the readiness decisions cause your own
platform to hold.

Raising the cadence, raising `audit_retention_days` and moving the
configuration parameter to the Advanced tier all change that materially. Set
`monthly_budget_limit_usd` to get told rather than surprised.

#### Teardown

```bash
terraform destroy
```

Everything is destroyed cleanly except audit objects whose Object Lock
retention has not yet elapsed. That is what Object Lock is for, and it
behaves differently per mode.

In `GOVERNANCE` mode, a principal holding `s3:BypassGovernanceRetention` can
remove objects before retention expires. Set `audit_bucket_force_destroy =
true` in non-prod so `terraform destroy` can empty the bucket.

In `COMPLIANCE` mode, nobody can delete or overwrite a locked object version
before its retention expires. Not the role that wrote it, not an
administrator, not the account root. A `terraform destroy` leaves the bucket
and its objects in place until the retention window ends.

So use short `GOVERNANCE` retention in sandboxes and test accounts, and
reserve `COMPLIANCE` with a long window for production, where that permanence
is the feature. Both examples encode exactly that split. Setting `COMPLIANCE`
with a seven-year retention in a sandbox is the most common way to end up
with a bucket you cannot remove for seven years.

### Further documentation

The documents in `docs/` go deeper on the questions above. The set is short,
and each document answers one thing. Start at
[`docs/README.md`](docs/README.md) to read it by question rather than by
document.

| # | Document | What it answers |
| --- | --- | --- |
| 1 | [`docs/getting-started.md`](docs/getting-started.md) | How do I run this for the first time, with no AWS account? |
| 2 | [`docs/architecture.md`](docs/architecture.md) | How is it built, and where do the trust boundaries sit? |
| 3 | [`docs/decisions.md`](docs/decisions.md) | What exactly will it decide, and when? |
| 4 | [`docs/security.md`](docs/security.md) | Which controls are implemented, and how do I check them? |
| 5 | [`docs/operations.md`](docs/operations.md) | How do I monitor it, triage it, and take it away? |
| 6 | [`docs/adapters.md`](docs/adapters.md) | How do I wire in my own signal source? |
| 7 | [`docs/limitations.md`](docs/limitations.md) | What does it not do, and what should I know first? |

Two more documents sit beside the module itself:
[`src/poller/README.md`](src/poller/README.md) covers the worker code and
how to extend it, and [`modules/surge-policy/README.md`](modules/surge-policy/README.md)
covers the sub-module for binding several policies to one control plane.

The diagrams live in [`diagrams/`](diagrams/) as Mermaid source, and
[`diagrams/README.md`](diagrams/README.md) explains how to regenerate them.
The Lambda layer the module publishes lives in [`layers/`](layers/), with
[`layers/README.md`](layers/README.md) explaining what it changes and how it
was measured.

## About this project

### The signal source

This module ships no client for any particular trend provider and makes no
claim about one. You point `signal_endpoint` at an API or internal relay you
are licensed to use, or you run `FIXTURE_REPLAY` against the bundled
fixtures. Check the terms of whatever source you choose before you automate
requests against it.

### Contributing and security

See [CONTRIBUTING.md](CONTRIBUTING.md), [SECURITY.md](SECURITY.md) and the
[code of conduct](CODE_OF_CONDUCT.md). Please do not include real account
ids, ARNs, endpoints or credentials in issues, pull requests or fixtures.

### License

Apache-2.0. See [LICENSE](LICENSE).

<!-- REUSE-IgnoreStart -->
Every source file carries an `SPDX-License-Identifier: Apache-2.0` header, so
the licence travels with any file you copy out of this repository.
<!-- REUSE-IgnoreEnd --> Apache-2.0
was chosen over MIT for its express patent grant, its patent retaliation
clause and its explicit inbound contribution terms, all of which matter to the
regulated-industry teams this module is aimed at.

There is deliberately no `NOTICE` file. Apache-2.0 only obliges a downstream
user to carry one if it exists, and not shipping one keeps adoption friction
at zero.