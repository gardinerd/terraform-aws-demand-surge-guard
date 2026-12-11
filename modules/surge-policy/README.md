<!--
SPDX-FileCopyrightText: 2026 Daniel Gardiner
SPDX-License-Identifier: Apache-2.0
-->

![terraform-aws-demand-surge-guard: a demand surge guard for bounded, auditable AWS surge readiness](../../terraform-aws-demand-surge-guard.jpg)

# `modules/surge-policy`

Binds one signal watchlist to one **bounded** readiness action, and produces
the policy document the poller worker executes.

The root module instantiates this once. Use it directly when you want several
independent policies against a single control plane, or when you have your own
worker and only need the policy, the setpoint and the scoped permission.

## What it creates

| Resource | Purpose |
| --- | --- |
| `aws_ssm_parameter.readiness` | The bounded readiness setpoint. Terraform owns the parameter and its initial value; the poller owns every value after that, so `lifecycle { ignore_changes = [value] }` keeps the next apply from fighting the worker. |
| `aws_iam_policy.readiness` | Scoped permission to read and write that one parameter, plus — only when `readiness_target` is set — `application-autoscaling:RegisterScalableTarget` restricted to scalable targets in this account and service namespace. |
| `aws_iam_role_policy_attachment.readiness` | Attaches that policy to the poller role named by `poller_role_name`. |

No queue, topic, key or bucket: those belong to the control plane that owns
the worker.

## Why the action is indirect

The default readiness action is a write to one SSM parameter. Downstream
systems read that value and decide what to do with it. The blast radius of a
wrong decision is therefore one integer, not a production service.

Attaching a real Application Auto Scaling target is opt-in. When you do, the
module grants the narrowest useful permission and nothing on the underlying
service: the target must already be registered, and the worker may only raise
its minimum capacity, bounded by `max_capacity_ceiling`.

## Usage

```hcl
module "surge_policy" {
  source = "github.com/your-org/terraform-aws-demand-surge-guard//modules/surge-policy"

  name_prefix      = "surge-guard"
  environment      = "staging"
  policy_name      = "claims-intake"
  vertical         = "insurtech"
  poller_role_name = aws_iam_role.my_poller.name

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
    Owner      = "claims-platform"
    CostCenter = "cc-insurtech-01"
  }
}
```

Hand `module.surge_policy.policy_json` to your worker — by SSM parameter,
environment variable or configuration object — and it has everything it needs:
bounds, thresholds, the resolved per-entry surge ratio and hysteresis release
threshold, the cooldown, the approval mode and the setpoint parameter name.

## Inputs

| Variable | Type | Default | Notes |
| --- | --- | --- | --- |
| `name_prefix` | `string` | — | 2–24 lowercase characters. |
| `environment` | `string` | — | 2–12 lowercase characters. |
| `policy_name` | `string` | `"default"` | Distinguishes policies that share one role. |
| `vertical` | `string` | `"custom"` | `insurtech`, `fintech` or `custom`. |
| `watchlist` | `list(object)` | — | Non-empty; each `spike_threshold` must exceed its `baseline_index`. |
| `min_capacity` | `number` | — | Readiness floor; whole number, >= 0. |
| `max_capacity_ceiling` | `number` | — | Hard upper bound; >= `min_capacity`. |
| `cooldown_minutes` | `number` | `30` | 0–1440. |
| `surge_delta_ratio` | `number` | `1.5` | Default minimum current/baseline ratio; per-entry overrides win. |
| `hysteresis_release_ratio` | `number` | `0.8` | Derives each entry's release threshold. |
| `require_manual_approval` | `bool` | `true` | When true the worker may never mutate capacity. |
| `max_retries` | `number` | `3` | Transient-failure retry budget. |
| `circuit_breaker_threshold` | `number` | `5` | Consecutive failures that halt mutations. |
| `readiness_target` | `object` | `null` | Registered Application Auto Scaling target. |
| `poller_role_name` | `string` | — | Role the scoped policy is attached to. |
| `tags` | `map(string)` | `{}` | Applied to created resources. |

The safety invariants are re-validated here rather than trusted from the
caller, so consuming this sub-module directly is as safe as going through the
root module.

## Outputs

| Output | Notes |
| --- | --- |
| `policy` | The resolved decision policy as an object. |
| `policy_json` | The same document as JSON, for a worker deployed outside this module. |
| `resolved_watchlist` | Watchlist with per-entry surge ratios and release thresholds resolved. |
| `readiness_parameter_name`, `readiness_parameter_arn` | The bounded setpoint. |
| `iam_policy_arn` | The scoped readiness policy. |
| `iam_policy_actions` | Every action this module grants, for policy review and automated assertions. |
