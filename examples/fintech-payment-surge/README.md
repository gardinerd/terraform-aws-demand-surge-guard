<!--
SPDX-FileCopyrightText: 2026 Daniel Gardiner
SPDX-License-Identifier: Apache-2.0
-->

![terraform-aws-demand-surge-guard: a demand surge guard for bounded, auditable AWS surge readiness](../../terraform-aws-demand-surge-guard.jpg)

# Example: Fintech payment and rate-volatility readiness

Raises support and payment-status readiness when payment-anxiety or rate
searches surge, automatically but within hard bounds.

## What this preset encodes

| Setting | Value | Why |
| --- | --- | --- |
| `vertical` | `fintech` | Recorded on every audit record and notification. |
| `schedule_expression` | `rate(5 minutes)` | Payment anxiety spikes within minutes of an incident or an announcement. |
| `window` | `now_1d` | A one-day window keeps the baseline responsive to today's conditions. |
| `min_capacity` / `max_capacity_ceiling` | `4` / `24` | Six times headroom with a hard stop; the ceiling is the cost control. |
| `surge_delta_ratio` | `1.5`, overridden to `1.8` for rate terms | Rate chatter is noisier than payment-failure chatter. |
| `cooldown_minutes` | `20` | The only anti-flapping control in automated mode, so it must not be zero. |
| `require_manual_approval` | `false` | An approval round trip is slower than the incident. |
| Object Lock | COMPLIANCE + 7 years in prod, GOVERNANCE + 7 days elsewhere | Regulatory evidence in prod, disposable deployments in test. |

## Why automated mode is defensible here

Automated mode means exactly one thing: the poller may write a bounded
integer to its own SSM parameter and, if `readiness_target` is set, raise the
minimum capacity of an Application Auto Scaling target that is already
registered. It cannot exceed `max_capacity_ceiling`, it cannot act more than
once per cooldown window, it cannot act at all while the circuit breaker is
open, and every decision -- including the ones where it declined to act -- is
written to an Object Lock protected audit trail with a SHA-256 digest before
the action is taken.

The module never touches the ledger, the payment rails, customer records or
any PII. The signal itself is aggregate regional search interest, which
contains no customer identifiers by construction.

## Run it

```bash
terraform init -backend=false
terraform validate

terraform init
terraform plan
```

To see the decisions without deploying:

```bash
cd ../../src/poller
python -m surge_guard.cli --fixture fixtures/fintech_rate_spike.json --auto
```

## Wiring the relay

```hcl
adapter_mode      = "WEBHOOK_RELAY"
signal_endpoint   = "https://relay.internal.example.com/trends"
signal_secret_arn = "arn:aws:secretsmanager:us-east-1:123456789012:secret:surge/relay-hmac"
```

The relay pattern is preferred in regulated environments: the relay owns the
upstream credential and its rate limit, and signs each response body with
HMAC-SHA256. The worker verifies that signature and treats an unsigned or
wrongly signed body as a permanent failure, because retrying it would not
make it trustworthy.

## Attaching a readiness target

```hcl
readiness_target = {
  service_namespace  = "ecs"
  resource_id        = "service/payments/support-api"
  scalable_dimension = "ecs:service:DesiredCount"
}
```

The target must already be registered with Application Auto Scaling. The
module grants the poller `application-autoscaling:RegisterScalableTarget`
scoped to scalable targets in this account and service namespace, and nothing
on the underlying ECS service. Leave `readiness_target` null to run
setpoint-only and let your own deployment pipeline consume the value.

## Teardown

```bash
terraform destroy
```

Non-prod uses GOVERNANCE mode with a 7 day retention and
`audit_bucket_force_destroy = true`. In prod, COMPLIANCE mode means audit
objects survive until their retention expires; the bucket will remain after a
destroy and that is intentional.
