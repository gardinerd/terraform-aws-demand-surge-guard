<!--
SPDX-FileCopyrightText: 2026 Daniel Gardiner
SPDX-License-Identifier: Apache-2.0
-->

![terraform-aws-demand-surge-guard: a demand surge guard for bounded, auditable AWS surge readiness](../../terraform-aws-demand-surge-guard.jpg)

# Example: Insurtech catastrophe claims readiness

Stages claims-platform readiness when regional catastrophe search interest
surges, with a human in the loop.

## What this preset encodes

| Setting | Value | Why |
| --- | --- | --- |
| `vertical` | `insurtech` | Recorded on every audit record and notification. |
| `schedule_expression` | `rate(15 minutes)` | Catastrophe interest builds over hours, not seconds. |
| `window` | `now_7d` | A week-long window separates a storm from ordinary seasonal noise. |
| `min_capacity` / `max_capacity_ceiling` | `3` / `18` | Six times headroom, and a hard stop well short of unbounded scaling. |
| `surge_delta_ratio` | `1.6` | A claim-term index must be 1.6x its own baseline, not merely high. |
| `hysteresis_release_ratio` | `0.75` | Readiness is released only once interest falls to 75% of the spike threshold. |
| `cooldown_minutes` | `45` | One action per 45 minutes per watch, so aftershocks in the signal cannot re-stage the platform. |
| `require_manual_approval` | `true` | Claims capacity changes are reviewed; the poller only asks. |
| Object Lock | COMPLIANCE + 7 years in prod, GOVERNANCE + 7 days elsewhere | Regulatory evidence in prod, disposable deployments in test. |

Two watchlist entries are deliberately different in character:
`cat_hail_flood` tracks damage-claim terms, which spike sharply, while
`claim_filing_intent` tracks process questions, which rise more slowly. A
change that treated every rising signal as a surge would break the second one
and be caught by the test suite.

## Run it

```bash
# Static and mock verification: no credentials, no spend.
terraform init -backend=false
terraform validate

# Full plan against an account (read-only until you apply).
terraform init
terraform plan
```

With `adapter_mode = "FIXTURE_REPLAY"` (the default) no external trend API is
called at all: the worker replays `fixtures/insurtech_cat_hail_spike.json`
from its own deployment package. That makes this example safe to apply in a
sandbox account and safe to re-run as a disaster-recovery drill.

To see the decisions this preset produces without deploying anything:

```bash
cd ../../src/poller
python -m surge_guard.cli --fixture fixtures/insurtech_cat_hail_spike.json
```

## Wiring a real feed

1. Stand up a relay or obtain trend API credentials, and store the credential
   in Secrets Manager.
2. Set `adapter_mode` to `OFFICIAL_API` or `WEBHOOK_RELAY`, and pass
   `signal_endpoint` plus `signal_secret_arn` (see the fintech example).
3. Leave `require_manual_approval = true` until you have reviewed a week of
   audit receipts and agree with the capacity the engine proposes.

## Consuming the decision

The module publishes a bounded integer to the SSM parameter named by
`readiness_parameter_name`. The claims platform reads that value; it is never
greater than `max_capacity_ceiling`. Nothing in this example mutates the
claims platform directly.

## Teardown

```bash
terraform destroy
```

In non-prod this preset uses GOVERNANCE mode with a 7 day retention and sets
`audit_bucket_force_destroy = true`, so teardown is routine. In prod the
audit bucket uses COMPLIANCE mode: objects cannot be deleted until their
retention expires, by anyone, so `terraform destroy` will leave the bucket in
place until then. That is the intended behaviour for regulatory evidence --
see the teardown notes in the repository README before changing it.
