<!--
SPDX-FileCopyrightText: 2026 Daniel Gardiner
SPDX-License-Identifier: Apache-2.0
-->

![terraform-aws-demand-surge-guard: a demand surge guard for bounded, auditable AWS surge readiness](../terraform-aws-demand-surge-guard.jpg)

# Operations

This document covers what happens once the module is deployed: the schedule,
the metrics, the alarms, how to triage a failure, how to check the audit
trail, what it costs and how to remove it.

## The schedule

`schedule_expression` is an EventBridge schedule expression and defaults to
`rate(15 minutes)`. At that cadence the module runs roughly 2,880 evaluations
a month.

`lambda_reserved_concurrency` defaults to `1`, and that default is worth
keeping. Two concurrent evaluations could race on the same setpoint or the
same state object, and the state is what the cooldown and the circuit breaker
are built on.

Set `schedule_enabled = false` to stop the evaluations without tearing the
module down. The Lambda function, the bucket and the alarms all stay in
place.

## The metrics

The worker holds no `cloudwatch:PutMetricData` permission. The metrics come
from log metric filters over the structured JSON lines the worker writes, so
they exist without widening the role.

They live in the namespace `SurgeGuard/<name_prefix>-<environment>`, and
`output.metric_namespace` gives you the exact string.

| Metric | Type | Fires when | What it usually means |
| --- | --- | --- | --- |
| `DecisionErrors` | Count | A decision came back `ERROR` | The signal could not be fetched, or a write failed. Check the DLQ. |
| `CircuitBreakerOpen` | Count | The reason was `circuit_breaker_open` | `circuit_breaker_threshold` consecutive failures on one watch. All readiness mutations are blocked for that watch. |
| `CapacityCeilingClamped` | Count | The requested capacity exceeded `max_capacity_ceiling` | Demand is outgrowing the blast radius you configured. |
| `ReadinessSetpoint` | Gauge | Once per evaluation cycle | Where readiness currently sits. |
| `ApprovalRequests` | Count | A decision came back `APPROVAL_REQUIRED` | A request was raised for a human. |
| `ApprovalsApplied` | Count | An approval was applied | The backlog is going down. |
| `ApprovalsRefused` | Count | An approval instruction was refused | A stale request, or an instruction that did not carry the secret. |
| `ApprovalsOutstanding` | Gauge | Once per evaluation cycle | How many requests are waiting for an answer right now. |
| `GuardArmed` | Count | Once per evaluation cycle | The guard held the target inside the ceiling. |
| `GuardCorrections` | Count | A correction was made | Something moved the target or the setpoint above the ceiling. |
| `GuardConflicts` | Count | Another scaling policy owns the target | The guard could not arm. The ceiling is not being held. |

`ApprovalsOutstanding` is the one to watch when the module is in its default
mode, because in that mode nothing moves until somebody answers. It is
published by the worker rather than computed from the two counters, because a
request that expires leaves no answer behind and a difference of counters
would never come back down.

The log fields behind these filters, `log_type`, `decision`, `reason` and
`clamped`, are a published interface. Renaming one is a breaking change, and
the test suite asserts them.

## The runtime posture line

Once per evaluation cycle the worker writes a `surge_runtime` log line:

```json
{"log_type":"surge_runtime","python_version":"3.13.18","openssl_version":"OpenSSL 3.5.8","openssl_conf":"/opt/openssl.cnf","setpoint":6,"approvals_outstanding":1}
```

It exists because the hybrid post-quantum TLS depends on the runtime's
OpenSSL, and the runtime is not something the module controls. `OpenSSL 3.5`
or later means the X25519MLKEM768 group is known to that runtime; `openssl_conf`
names the configuration that widens the group list, and is null when the layer
is not attached. `setpoint` and `approvals_outstanding` are the two gauges
the metric filters read.

## The alarms

Six alarms are created. All of them are in `output.alarm_arns`.

| Alarm | Watches | Fires when |
| --- | --- | --- |
| `<name>-poller-invocation-errors` | Lambda `Errors` | The function itself threw |
| `<name>-poller-throttles` | Lambda `Throttles` | Concurrency was exhausted |
| `<name>-poller-dlq-not-empty` | `ApproximateNumberOfMessagesVisible` | A failed evaluation is waiting |
| `<name>-surge-decision-errors` | `DecisionErrors` | A decision came back `ERROR` |
| `<name>-surge-circuit-breaker-open` | `CircuitBreakerOpen` | A watch hit the failure threshold |
| `<name>-surge-ceiling-clamped` | `CapacityCeilingClamped` | A request hit the ceiling |

Alarm evaluation runs over `alarm_period_seconds`, which defaults to 300
seconds, across `alarm_evaluation_periods` periods, which defaults to 1.

## Triage: the dead-letter queue

A failed evaluation lands in the KMS-encrypted SQS queue and raises the
`dlq-not-empty` alarm. The message carries the failure context and the key of
the audit record for that evaluation.

```bash
# What is waiting, and how old is it?
aws sqs get-queue-attributes \
  --queue-url "$(terraform output -raw dlq_url)" \
  --attribute-names ApproximateNumberOfMessages ApproximateAgeOfOldestMessage

# Read one message without removing it.
aws sqs receive-message \
  --queue-url "$(terraform output -raw dlq_url)" \
  --max-number-of-messages 1 --visibility-timeout 30
```

The message body names the watch, the failure and the audit key. The audit
record for the same evaluation holds the full context, including the retry
count and the error text.

Messages are retained for `dlq_message_retention_seconds`, which defaults to
14 days. That is long enough to investigate a slow outage and short enough
that a dead queue does not accumulate forever.

### Why a failure does not retry the whole cycle

Scheduled invocations are not retried by Lambda. `maximum_retry_attempts` is
`0`, because a blind retry of a whole evaluation could re-trigger a readiness
action that already succeeded. Failures go to the queue immediately, and the
function carries an async dead-letter configuration as a backstop for a crash
before the handler runs.

Retries happen inside the fetch, and only for failures a retry could fix: HTTP
429, 5xx, timeouts and network faults. A permanent failure, such as a 404 or
a bad HMAC signature, does not burn the retry budget, because it will fail
identically on the next attempt.

## Guard mode

With `guard_enabled = true`, the module checks the scaling target on every
evaluation and pulls it back inside the ceiling if something else moved it.

```hcl
guard_enabled = true

readiness_target = {
  service_namespace  = "ecs"
  resource_id        = "service/claims-cluster"
  scalable_dimension = "ecs:service:DesiredCount"
}
```

The `surge_runtime` posture line carries the guard's state, so you can see
whether it armed without reading anything else:

```json
{"log_type":"surge_runtime","guard_mode":"GUARD","guard_armed":true,"guard_reason":"guard_armed"}
```

### When the guard did not arm

`guard_reason` says why, and each one has a different fix.

| Reason | What it means | What to do |
| --- | --- | --- |
| `guard_conflicting_scaler` | Another scaling policy owns the target | Remove it, or accept that the module will not hold the ceiling while it is there |
| `guard_target_missing` | A target was configured but is not registered | Register it, or point `readiness_target` somewhere else |
| `guard_no_target` | No `readiness_target` was configured | Set one, or leave guard mode off |
| `guard_describe_failed` | The target could not be read | Check the worker's permissions and the AWS API. A throttled read is transient and the next cycle tries again |
| `guard_disabled` | Guard mode is off | Set `guard_enabled = true` |

The `guard_conflicting_scaler` reason raises an alarm through
`GuardConflicts`. A guard that cannot arm is an operational failure, not a
quiet no-op.

### When the guard corrected something

`GuardCorrections` counts the corrections. A correction is the guard doing
its job, but repeated corrections mean something in the account is fighting
it, and that is worth finding before it looks like an incident.

### What the guard will not do

It will not raise the ceiling, and it will not raise the floor. It corrects
a target that is above the limit and leaves a target that is below it alone.

## Approving a readiness request

When `require_manual_approval = true`, a spike raises a request instead of
moving capacity. Nothing happens until somebody answers it.

A request is published to the alert topic and recorded in the audit trail.
The record carries the proposed capacity, the digest of the record itself, and
the moment at which the request stops being answerable.

### What the module needs before it can apply an approval

Set `approval_secret_arn` to a Secrets Manager secret. The approver holds
the same value out of band, and signs the event id with it. Without the
secret the approval path is disabled and the answer is to apply the setpoint
by hand:

```bash
aws ssm put-parameter --name "$(terraform output -raw readiness_parameter_name)" \
  --value 9 --type String --overwrite
```

That is a legitimate answer and it is what the module does when no secret is
configured. What the secret buys is that the capacity the module applies is
one it proposed, that the record behind it is verified before anything moves,
and that the setpoint write comes from the module rather than from a console.

### Answering a request

The notification names the event id. Sign it and invoke the worker:

```bash
EVENT_ID="<the event id from the notification>"
SECRET="<the approval secret>"

SIGNATURE=$(printf '%s' "$EVENT_ID" \
  | openssl dgst -sha256 -hmac "$SECRET" -hex \
  | sed 's/^.* //')

aws lambda invoke \
  --function-name "$(terraform output -raw poller_function_name)" \
  --payload "{\"approval\":{\"event_id\":\"$EVENT_ID\",\"signature\":\"$SIGNATURE\"}}" \
  --cli-binary-format raw-in-base64-out /dev/stdout
```

The response says what happened:

```json
{"approved": true, "applied": true, "reason": "approval_applied", "capacity": 9, "audit_key": "audit/...", "sha256": "..."}
```

### When an approval is refused

The refusal reasons are distinct, because the operator needs to know whether
to fix something or to look for a problem.

| Reason | What it means | What to do |
| --- | --- | --- |
| `approval_disabled` | No `approval_secret_arn` is configured. | Apply the setpoint by hand, or configure the secret. |
| `invalid_signature` | The signature did not match. | Check the secret and the event id. Repeated refusals of this kind are worth investigating. |
| `no_pending_request` | Nothing is waiting for that event id. It was already answered, expired, or never existed. | Look at the audit trail for the event id. |
| `approval_expired` | The request is older than its window. | The engine raises a fresh request at the next evaluation if the signal is still spiking. Approve that one. |
| `record_mismatch` | The sealed record behind the request no longer hashes to the digest the request recorded. | Treat it as tampering until proven otherwise. The audit trail is append-only, so a mismatch means something wrote to it. |
| `out_of_bounds` | The proposed capacity is outside the policy's bounds. | The request was not one the module made, or the policy changed. |

### How long a request stays answerable

One cooldown window, with a floor of 15 minutes. The request and the approval
that answers it belong to the same window, so a request raised in one window
cannot be answered against a signal that has since moved on.

An expired request stops being answerable and stops counting towards
`ApprovalsOutstanding`. The audit trail keeps the record of it.

### What an approval can and cannot do

An approval can apply one capacity that the module itself proposed, once,
inside the policy's own ceiling. It cannot raise the ceiling, cannot approve
a capacity nobody proposed, and cannot be replayed: applying it clears the
pending request, so the same instruction a second time finds nothing waiting.

## Recovering from a cooldown or an open breaker

Neither needs intervention. Both clear on their own.

A cooldown expires `cooldown_minutes` after the last action for that watch.
Until then, decisions come back `COOLDOWN_ACTIVE` and nothing moves. A watch
that was never in a surge is unaffected, because cooldowns are tracked per
watchlist entry.

An open circuit breaker resets on the first successful fetch for that watch.
While it is open, every decision for that watch comes back `ERROR` with
reason `circuit_breaker_open` and no capacity moves, whatever the signal says.
One dead keyword group does not freeze the others.

If a breaker keeps re-opening, the signal source is broken rather than the
module. Fix the upstream, then confirm the counter has reset by checking that
`CircuitBreakerOpen` stops firing.

## Reading the audit trail

Audit objects are partitioned by vertical, environment and date:

```
audit/vertical=insurtech/environment=prod/year=2026/month=12/day=10/<event_id>.json
```

Decision state lives under a separate `state/` prefix in the same bucket, so
you can read one without the other. Both are subject to the same Object Lock
retention, and a lifecycle rule expires non-current versions once their
retention has elapsed, which keeps the append-only history bounded.

```bash
# List the records for one day.
aws s3 ls "s3://$(terraform output -raw audit_bucket_name)/audit/vertical=insurtech/environment=prod/year=2026/month=12/day=10/" --recursive

# Pull one record down.
aws s3 cp "s3://<bucket>/<key>" record.json
```

### Verifying a digest by hand

An auditor should not have to trust this module's code to check a record.
Recompute the digest from the record and compare it with the one in the
envelope.

```bash
aws s3 cp "s3://<bucket>/<key>" - \
  | python -c "import json,sys; sys.path.insert(0,'src/poller'); \
from surge_guard.audit import verify_envelope; \
print('digest verified:', verify_envelope(json.load(sys.stdin)))"
```

`verify_envelope` applies the canonical form the envelope publishes: sorted
keys, a compact separator, UTF-8, and floats rounded to six decimal places.
Anyone applying that recipe by hand gets the same digest, which is the point
of publishing it.

## Verifying the post-quantum key exchange

The module attaches a layer that widens the TLS group list to include the
X25519MLKEM768 hybrid key exchange, and sets `OPENSSL_CONF` so the worker's
OpenSSL picks it up. Whether it actually took effect is worth confirming,
and it has to be confirmed from inside the function rather than from your
laptop, because the runtime's crypto policy is what decides the answer.

### From CloudTrail

AWS records the negotiated key exchange on KMS and S3 calls in the
`tlsDetails.keyExchange` field. Find one the worker made and look at it.

```bash
aws cloudtrail lookup-events \
  --lookup-attributes AttributeKey=EventName,AttributeValue=Decrypt \
  --max-results 20 \
  --query 'CloudTrailEvents[].CloudTrailEvent.tlsDetails.keyExchange' \
  --output text
```

`X25519MLKEM768` means the hybrid group was used. `X25519` or
`secp256r1` means the connection was classical, and the layer is either not
attached or the runtime does not support the group.

### From inside the function

The runtime has no shell, but it does have Python. Invoke the function once
and read the OpenSSL version and the configuration path out of the logs:

```bash
aws lambda invoke \
  --function-name "$(terraform output -raw poller_function_name)" \
  --payload '{"trigger":"manual-smoke"}' \
  --cli-binary-format raw-in-base64-out /dev/stdout
```

The worker's decision log line carries the environment it ran in. What it
does not carry is the negotiated group, so for a direct answer, capture the
ClientHello. The following reads the groups the worker offers, and works in
any Python 3.9 or newer:

```python
import socket, ssl, struct, threading

srv = socket.socket()
srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
srv.bind(("127.0.0.1", 18443))
srv.listen(1)
box = {}

def server():
    conn, _ = srv.accept()
    box["hello"] = conn.recv(8192)
    conn.close()

threading.Thread(target=server, daemon=True).start()

ctx = ssl.create_default_context()
ctx.check_hostname = False
ctx.verify_mode = ssl.CERT_NONE
s = socket.create_connection(("127.0.0.1", 18443), timeout=10)
ss = ctx.wrap_socket(s, server_hostname="localhost", do_handshake_on_connect=False)
try:
    ss.do_handshake()
except Exception:
    pass
ss.close()

hello = box.get("hello", b"")
for group_id, name in ((0x11EC, "X25519MLKEM768"), (0x001D, "X25519"), (0x0017, "secp256r1")):
    if struct.pack(">H", group_id) in hello:
        print("offers:", name)
print("openssl:", ssl.OPENSSL_VERSION)
```

`X25519MLKEM768` in the output is the answer you want. Note that Python 3.13
has no `SSLSocket.group()` method, which is why this reads the ClientHello
rather than asking the socket.

### What to do when it did not take effect

Check the runtime first. The `python3.13` and `python3.12` base images bundle
OpenSSL 3.5 and support the hybrid group; `python3.11` and `python3.10`
bundle OpenSSL 1.1.1 and do not. The module raises a plan-time warning for
that combination.

Then check the wiring. `terraform output pqc_tls_openssl_conf_path` gives the
path the worker was pointed at, and `terraform output pqc_tls_layer_arn`
gives the layer that was attached.

## Cost

At the default `rate(15 minutes)` the module runs about 2,880 evaluations a
month. The standing cost is dominated by fixed per-resource charges rather
than by usage:

| Item | Rough cost |
| --- | --- |
| Customer managed KMS key | About 1 USD per month |
| CloudWatch alarms | Six of them, about 0.10 USD each per month |
| S3 audit storage | A few hundred bytes per record |
| Lambda, EventBridge, SQS, SNS, SSM Standard | Within or near the always-free tiers at this cadence |

A small single-policy deployment tends to land in the low single digits of
USD per month, before whatever capacity the readiness decisions cause your own
platform to hold.

Three things change that materially:

- Raising the cadence. Every evaluation scales with it.
- Raising `audit_retention_days`. Object Lock means those objects cannot be
  deleted early, so the storage cost persists.
- `config_parameter_tier = "Advanced"`, which is billed per parameter per
  month. The Standard tier is free and caps the document at 4 KB.

`monthly_budget_limit_usd` sets an AWS Budgets limit scoped to the module's
cost-allocation tag, with notifications on actual and forecast spend. Set it
so you get told rather than surprised.

Budget filtering needs the tag to be activated for cost allocation in the
payer account, otherwise the filter matches nothing.

## Teardown

```bash
terraform destroy
```

Everything is destroyed cleanly except audit objects whose Object Lock
retention has not yet elapsed. That is what Object Lock is for, and it
behaves differently per mode.

In `GOVERNANCE` mode, a principal holding `s3:BypassGovernanceRetention` can
remove objects before their retention expires. Set
`audit_bucket_force_destroy = true` in non-prod so `terraform destroy` can
empty the bucket.

In `COMPLIANCE` mode, nobody can delete or overwrite a locked object version
before its retention expires. Not the role that wrote it, not an
administrator, not the account root. A `terraform destroy` leaves the bucket
and its objects in place until the retention window ends.

The practical guidance is to use short `GOVERNANCE` retention in sandboxes and
test accounts, and to reserve `COMPLIANCE` with a long window for production,
where that permanence is the feature. Both reference examples encode exactly
that split. Setting `COMPLIANCE` with a seven-year retention in a sandbox is
the most common way to end up with a bucket you cannot remove for seven years.

The `state/` prefix is subject to the same retention, and the same lifecycle
rule expires its non-current versions once their retention has elapsed.

The post-quantum TLS layer is a versioned Lambda resource. Terraform deletes
it once the worker that used it is gone, and it goes with the layer if it was
the last version. If you have attached the same layer to a function outside
this module, the delete fails and the destroy stops there. Set
`pqc_tls_enabled = false` and apply before tearing down if you want the layer
gone without touching it.

One more thing to know before you deploy: `aws_budgets_budget` is a global
resource. Deploying the same `name_prefix` and `environment` into two regions
of one account will collide on the budget name.
