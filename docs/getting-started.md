<!--
SPDX-FileCopyrightText: 2026 Daniel Gardiner
SPDX-License-Identifier: Apache-2.0
-->

![terraform-aws-demand-surge-guard: a demand surge guard for bounded, auditable AWS surge readiness](../terraform-aws-demand-surge-guard.jpg)

# Getting started

This guide takes you from a clone to a first decision, then to a deployment in
an AWS account. The first half needs no AWS account at all, because the worker
runs against in-memory doubles and bundled fixtures.

## What you need

| Tool | Version | Why |
| --- | --- | --- |
| Terraform | 1.16 or newer | The module uses the native `terraform test` framework and `check` blocks. |
| Python | 3.11 or newer | The worker and its test suite. The deployed Lambda uses 3.13. |
| make | any | Wraps the verification commands so you and CI run the same thing. |

No AWS credentials are needed for anything in the next two sections.

## Verify the repository

```bash
git clone https://github.com/your-org/terraform-aws-demand-surge-guard.git
cd terraform-aws-demand-surge-guard
make verify
```

That runs every check the CI pipeline runs:

| Layer | What it covers | Cost |
| --- | --- | --- |
| 1 | `terraform fmt -check`, `terraform validate` across the root module, `modules/surge-policy` and both examples, `tflint` | Free |
| 2 | `terraform test` against a mocked AWS provider: input validation, encryption, IAM, the approval gate, the example presets | Free |
| 3 | `ruff` and `pytest` over the worker, plus the local harness over every bundled fixture | Free |

Nothing in those layers reaches AWS, and none of it calls an external trend
API.

## See what it would decide

The local harness runs the production code path: the real configuration
loader, the real adapter, the real decision engine, the real audit writer and
the real notifier, all against in-memory AWS doubles.

```bash
cd src/poller
python -m pip install -r requirements-dev.txt
python -m surge_guard.cli --fixture fixtures/insurtech_cat_hail_spike.json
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

Three variations are worth running, because each exercises a different path:

```bash
# Bounded automated mode, with a signal large enough to hit the ceiling.
python -m surge_guard.cli --fixture fixtures/extreme_surge_above_ceiling.json --auto

# Failure drill: retries, dead-lettering and an ERROR audit record.
python -m surge_guard.cli --fixture fixtures/adapter_transient_failure.json

# Print the sealed audit envelopes and the log lines CloudWatch would receive.
python -m surge_guard.cli --fixture fixtures/insurtech_cat_hail_spike.json \
  --auto --state my-state.json --show-records --show-logs
```

`--state` preloads decision state, so you can reproduce a cooldown or an open
circuit breaker. `--now` pins the clock for output you can diff. The full list
of flags is in the [worker README](../src/poller/README.md).

## Deploy it

### A minimal configuration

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

Three defaults matter before you apply:

- `require_manual_approval` defaults to `true`, so a fresh deployment cannot
  move capacity at all. It publishes an approval request and waits.
- `adapter_mode` defaults to `FIXTURE_REPLAY`, so nothing calls an external
  API. The worker replays `fixtures/normal_baseline.json` from its own
  deployment package, which is a steady state where every watch holds.
- `max_capacity_ceiling` defaults to `10`. It is a hard bound, not a target.

### Apply it

```bash
terraform init
terraform plan
terraform apply
```

The apply creates the control plane and nothing else: an EventBridge
schedule, the poller function and its log group, a customer managed KMS key,
an S3 audit bucket with Object Lock, an SQS dead-letter queue, an SNS topic,
the IAM role and its policies, an SSM parameter holding the resolved policy,
six CloudWatch alarms, three metric filters, and the readiness setpoint
parameter that downstream systems read.

Nothing in your own service is touched. The readiness action is a write to
one SSM parameter, and your service decides what to do with that number. See
[decisions.md](decisions.md) for why the action is deliberately indirect.

### Turn the approval gate off, deliberately

Automated mode is one variable:

```hcl
require_manual_approval = false
```

Before you do that, read a week of audit records from a staging deployment
with the gate on. The worker will not scale in approval mode even if you give
it permission to, so flipping the flag is the only way it changes behaviour.

### Turn on guard mode

Guard mode is one variable, and it is off by default.

```hcl
guard_enabled = true

readiness_target = {
  service_namespace  = "ecs"
  resource_id        = "service/claims-cluster"
  scalable_dimension = "ecs:service:DesiredCount"
}
```

With it on, every evaluation checks that target and pulls it back inside
`max_capacity_ceiling` if something else moved it above the limit. The floor
is left alone, so an autoscaler that owns the floor stays in charge of it.

Two things to know before you turn it on. Guard mode needs a
`readiness_target`; without one there is nothing to hold. And it refuses to
arm if another scaling policy is attached to that target, because a guard
that fights another scaler produces a fight neither side wins.

```bash
# Did the guard arm? The posture line says so once per cycle.
aws logs tail "$(terraform output -raw poller_log_group_name)"   --since 15m --format short | grep surge_runtime
```

[operations.md](operations.md#guard-mode) has the runbook, and
[architecture.md](architecture.md#7-guard-mode) has the diagram.

### Answer the approvals

With the gate on, a spike raises a request instead of moving capacity.
Somebody has to answer it, and there are two ways to do that.

The direct way is to apply the setpoint yourself:

```bash
aws ssm put-parameter --name "$(terraform output -raw readiness_parameter_name)" \
  --value 9 --type String --overwrite
```

The workflow way is to let the module do it. Give it a secret to verify
instructions against:

```hcl
approval_secret_arn = aws_secretsmanager_secret.surge_approval.arn
```

Then the approver holds that value out of band, signs the event id from the
notification, and invokes the worker:

```bash
EVENT_ID="<the event id from the notification>"
SIGNATURE=$(printf '%s' "$EVENT_ID" \
  | openssl dgst -sha256 -hmac "$SECRET" -hex \
  | sed 's/^.* //')

aws lambda invoke \
  --function-name "$(terraform output -raw poller_function_name)" \
  --payload "{\"approval\":{\"event_id\":\"$EVENT_ID\",\"signature\":\"$SIGNATURE\"}}" \
  --cli-binary-format raw-in-base64-out /dev/stdout
```

The module applies the capacity it proposed, once, and records both the
request and the answer in the audit trail.
[operations.md](operations.md#approving-a-readiness-request) has the full
runbook and the list of reasons an approval can be refused.

### Point it at a real signal

```hcl
adapter_mode    = "OFFICIAL_API"    # or WEBHOOK_RELAY
signal_endpoint = "https://trends.example.com/v1/interest"
signal_secret_arn = aws_secretsmanager_secret.trend_credentials.arn
```

The module ships no client for any particular trend provider and makes no
claim about one. You point it at an API or an internal relay you are licensed
to use. See [adapters.md](adapters.md) for the payload contract and
[adapters.md](adapters.md#writing-your-own-adapter) for the steps involved in
writing a new adapter mode.

## The reference examples

Two working configurations ship in [`examples/`](../examples/):

| Example | Shape |
| --- | --- |
| [`insurtech-cat-claims`](../examples/insurtech-cat-claims/) | Approval gated, 7 day window, 45 minute cooldown, ceiling 18, COMPLIANCE retention in prod. |
| [`fintech-payment-surge`](../examples/fintech-payment-surge/) | Bounded automated, 1 day window, 20 minute cooldown, ceiling 24, the HMAC verified relay adapter and an optional Auto Scaling target. |

Both default to `FIXTURE_REPLAY`, so you can apply them in a sandbox and
re-apply them as a drill without an external API or its quota.

## Where to go next

| Next | Read |
| --- | --- |
| What the engine decides, and when | [decisions.md](decisions.md) |
| Whether it is safe in your account | [security.md](security.md) and [SECURITY.md](../SECURITY.md) |
| How to run it day to day | [operations.md](operations.md) |
| What it cannot do | [limitations.md](limitations.md) |
