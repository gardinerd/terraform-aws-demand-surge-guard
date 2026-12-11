<!--
SPDX-FileCopyrightText: 2026 Daniel Gardiner
SPDX-License-Identifier: Apache-2.0
-->

![terraform-aws-demand-surge-guard: a demand surge guard for bounded, auditable AWS surge readiness](../terraform-aws-demand-surge-guard.jpg)

# Limitations and non-goals

Read this before you deploy. Some of it is a matter of how the signal works,
some of it is a deliberate boundary around what the module does, and some of
it is an AWS behaviour you need to know about before the first apply.

## How the signal behaves

### It is a leading indicator, not a measurement

Search momentum correlates with demand. It does not predict volume, and an
index of 88 does not mean 88 of anything. The capacity ceiling exists
because the signal can be wrong, and in principle because it can be
manipulated. Treat a surge decision as a prompt to look, not as a forecast.

### Search indices are relative

An index is relative to a query window and a region. A value of 88 means
"high for this region and this window", so baselines are set per watchlist
entry, and comparing raw indices across regions is meaningless. The same
keyword behaves differently in Ontario and in Texas, and the watchlist is
where you encode that.

### There is no backfill

`FIXTURE_REPLAY` replays a bundle, which covers drills, but there is no
mechanism to re-evaluate a past window against a policy that has since
changed. If you need to answer "what would this policy have done last week",
you need to keep the records, and the module keeps them for you: the audit
trail is the record of what did happen.

## How the deployment behaves

### One policy per deployment

The root module instantiates `modules/surge-policy` once. Several independent
policies in one account means several deployments of the root module, or
consuming the sub-module directly. The runtime configuration document and the
worker loop are already shaped for several policies; only the root wiring is
single-policy.

### Decision state lives in the audit bucket

Cooldown windows and the circuit-breaker counter survive between invocations
by being stored under the `state/` prefix in the audit bucket. There is no
DynamoDB table.

Two consequences follow, and both are intended. State writes create new
object versions rather than replacing values, so the history of cooldown
decisions is auditable in its own right. Those versions accumulate, and a
lifecycle rule expires the non-current ones at `audit_retention_days + 1`,
which is the earliest point Object Lock permits.

At one evaluation every 15 minutes with a handful of watchlist entries, that
is a few tens of kilobytes a month. A deployment with hundreds of entries on
a one-minute cadence should move state to DynamoDB, and the `StateStore` class
is the only thing that would need to change.

### `aws_budgets_budget` is a global resource

Deploying the same `name_prefix` and `environment` into two regions of one
account will collide on the budget name.

### Budget filtering needs an activated tag

The optional AWS Budgets resource filters on `user:<tag>`, and that only
matches anything once the tag is activated for cost allocation in the payer
account. Until then the budget is real but the filter is empty.

## What guard mode cannot do

**It cannot make the setpoint exclusive to the module.** SSM parameters have
no resource policies. There is no `PutParameterPolicy` in the SSM API, no
resource in the Terraform AWS provider, and nothing in the AWS CLI, so a
module cannot stop another principal writing the readiness parameter. Guard
mode corrects a setpoint that was written out of band, but it cannot prevent
the write.

Making the setpoint exclusive takes an organization service control policy
or an account-level IAM deny. Both are account-wide decisions, and neither
belongs in a module.

**It cannot hold a target that something else is scaling.** The guard
refuses to arm when it finds another scaling policy on the target, because
re-asserting the ceiling against another scaler produces a fight neither
side wins. If you want the module to own the target's capacity outright,
remove the other scaling policy.

**It cannot hold a service it does not scale.** The ceiling is enforced on
the Application Auto Scaling target you point it at. A service that scales by
some other route, such as a Kubernetes horizontal pod autoscaler on a
deployment that is not behind that target, is not covered.

## AWS behaviour worth knowing before the first apply

### Post-quantum TLS depends on the runtime

The hybrid post-quantum TLS layer widens the TLS group list to include
X25519MLKEM768, and it works only where the runtime's OpenSSL knows that
group. The `python3.13` and `python3.12` base images bundle OpenSSL 3.5 and
support it. The `python3.11` and `python3.10` images bundle OpenSSL 1.1.1
and do not, so on those runtimes the configuration loads, the unknown group is
ignored, and the connection stays classical with no error anywhere.

The module raises a plan-time warning for that combination, but a warning is
not a guarantee. Confirm the negotiated group from inside the function, not
from your laptop, because the runtime's crypto policy is what decides the
answer.
[operations.md](operations.md#verifying-the-post-quantum-key-exchange) has
the procedure.

### Post-quantum TLS does not change encryption at rest

It does not, and it cannot. S3 SSE-KMS accepts only symmetric keys, and the
post-quantum key types AWS KMS offers are asymmetric. The data encryption
underneath is already quantum-resistant, so the residual exposure was in
key establishment rather than in the stored objects. That part is now
covered.

### A layer version cannot be deleted while something else uses it

The module publishes one Lambda layer version. Terraform deletes it on
`terraform destroy` once the worker that used it is gone, but if you have
attached the same layer to another function outside this module, the delete
fails and the destroy stops. Detach it first, or set
`pqc_tls_enabled = false` and apply before tearing down.

### COMPLIANCE mode is irreversible

In `COMPLIANCE` mode nobody can delete a locked object version before its
retention expires. That is the point, and it is also the easiest way to
create a bucket you cannot remove for years. Both reference examples use
COMPLIANCE only when `environment` is `prod`, and use short GOVERNANCE
retention everywhere else.

### Object Lock makes teardown conditional

`terraform destroy` removes everything except audit objects whose retention
has not elapsed. In `GOVERNANCE` mode a principal holding
`s3:BypassGovernanceRetention` can remove them, and
`audit_bucket_force_destroy = true` lets the destroy empty the bucket. In
`COMPLIANCE` mode it cannot be done by anyone. [operations.md](operations.md#teardown)
covers the details.

## What this module is not

It does not replace real-time core transaction monitoring, a fraud engine, or
live weather and catastrophe telemetry feeds. Those systems observe what is
happening; this one reacts to a leading signal, with a ceiling, and leaves the
deciding to you.

It does not guarantee a customer traffic volume from an index score on its
own. It is an early-warning readiness mechanism with strict bounds.

It does not embed proprietary secrets or hardcoded account identifiers. Only
the ARN of your secret is configured.

## Deliberately out of scope for the first release

| Not included | Why |
| --- | --- |
| Multi-cloud implementations | The control plane is written against AWS primitives. A second cloud would be a second module, not a flag. |
| A dashboard or interactive console | The module publishes metrics, alarms and an audit trail, and leaves presentation to your existing tooling. |
| Forecasting models inside the worker | The decision engine is one pure function over a threshold and a ratio. A model would make it unauditable. |

## Known limitations of the signal path

A readiness write that fails for any reason other than throttling is not
retried. It produces an `ERROR` evaluation with reason
`readiness_target_error` and a warning-severity notification, and it counts
towards the circuit breaker like any other error.

The worker writes one audit record per watchlist entry per evaluation. A
watchlist of several hundred entries on a one-minute cadence produces a
corresponding volume of objects, which is one of the reasons the state
lifecycle rule matters.

The `WEBHOOK_RELAY` signature check compares a hex HMAC-SHA256 digest in the
`X-Signature` header. It does not check a timestamp, so a captured response
can be replayed within its retention window. The relay is expected to be
internal and to control its own transport.
