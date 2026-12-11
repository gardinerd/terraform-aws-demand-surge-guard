<!--
SPDX-FileCopyrightText: 2026 Daniel Gardiner
SPDX-License-Identifier: Apache-2.0
-->

![terraform-aws-demand-surge-guard: a demand surge guard for bounded, auditable AWS surge readiness](../terraform-aws-demand-surge-guard.jpg)

# How the module decides

The decision engine is one pure function. Give it a policy, a watchlist entry,
an observation, the previous state and a timestamp, and it returns a decision.
It reads no clock, performs no I/O and holds no state of its own, which is why
the whole table below can be read in one sitting and tested exhaustively.

The code lives in [`src/poller/surge_guard/decision.py`](../src/poller/surge_guard/decision.py).
Its docstring carries the same table, and the test suite asserts the same
behaviour. Where this document and that file disagree, the file is right.

## The decision table

Evaluated from the top. The first match wins.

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

A decision carries five things a caller acts on: the decision itself, a
reason string, the capacity it wants, whether it may act, and whether it
should notify. The reason string appears in the audit record, the notification
and the log line.

## What counts as a spike

Two conditions have to hold at the same time:

```
current_index >= entry.spike_threshold
AND current_index / baseline_index >= entry.surge_delta_ratio
```

The absolute condition alone is not enough, because a region with a high
baseline is always high. The ratio alone is not enough either, because a tiny
index that happened to quadruple is still a tiny index. Requiring both keeps
ordinary noise in a busy region from tripping the guard, and keeps a small
number from looking like a catastrophe.

`surge_delta_ratio` is set once for the policy and can be overridden per
watchlist entry. The example configuration for catastrophe claims uses 1.6,
because a claim term should be meaningfully above its own baseline rather than
merely high.

## What releases a surge

A surge releases when the index falls below the release threshold:

```
release_threshold = entry.spike_threshold * hysteresis_release_ratio
```

With the default `hysteresis_release_ratio` of `0.8`, readiness is held until
the index drops to 80% of the spike threshold. The catastrophe claims example
uses `0.75`, so it holds longer.

While a surge is still above its release threshold, the decision is `HOLD`
with reason `surge_sustained_hysteresis`. Nothing changes and nobody is
notified. The surge has not ended, but it is not getting worse either.

## What the cooldown does

`cooldown_minutes` sets a minimum dwell time between actions for a given
watch. After any action, the next `cooldown_minutes` window suppresses further
changes for that watch, and the decision becomes `COOLDOWN_ACTIVE`.

Both `WARM_STAGE` and `APPROVAL_REQUIRED` start a cooldown. That matters
more than it first appears: without it, the same spike would page the on-call
engineer on every schedule tick for as long as the signal stayed high.

Cooldowns are tracked per watchlist entry, so a surge in one region does not
hold back another.

## The two approval modes

| | `require_manual_approval = true` | `require_manual_approval = false` |
| --- | --- | --- |
| On a spike | Publishes an approval request, writes a pending record, changes nothing | Raises the setpoint to the bounded capacity, writes the record, publishes a state change |
| Can it move capacity at all? | No | Yes, within the ceiling and the cooldown |
| What a human does | Approves or ignores | Nothing |

The default is `true`, and a fresh deployment therefore cannot move capacity
until someone changes it on purpose.

The guard sits in the decision path rather than in IAM. The worker holds the
permission to write the setpoint in both modes, because an operator flipping
the flag should not have to wait for a second `terraform apply` to re-grant
it. If you want the stronger property, where the role cannot write the
setpoint at all, deploy with `readiness_target = null` and no `surge-policy`
attachment, or attach a permission boundary through `permission_boundary_arn`
that denies `ssm:PutParameter`. That is a choice to make deliberately rather
than a default, because the common case is a staging deployment that will
later be promoted.

## How capacity is calculated

```
base      = max(min_capacity, 1)
requested = ceil(base * max(delta_ratio, 1.0))
capacity  = min(max(requested, min_capacity), max_capacity_ceiling)
clamped   = requested > max_capacity_ceiling
```

The result is always between `min_capacity` and `max_capacity_ceiling`. There
is no path through the engine that produces a number outside those bounds, and
`actions.ReadinessApplier.apply` checks the ceiling again immediately before
it writes. The second check can only fire if a future change breaks the
first, which is exactly when you want a hard stop.

### A worked example

The catastrophe claims example, with `min_capacity = 3`,
`max_capacity_ceiling = 18`, `surge_delta_ratio = 1.6` and a watch with
`baseline_index = 34` and `spike_threshold = 70`.

The observation is a series of `[31, 29, 34, 33, 88]`.

| Step | Value | Where it comes from |
| --- | --- | --- |
| Current index | `88` | The last point in the series |
| Baseline index | `32` | The median of the preceding points `[31, 29, 34, 33]` |
| Ratio | `2.75` | `88 / 32` |
| Spike? | Yes | `88 >= 70` and `2.75 >= 1.6` |
| Requested capacity | `9` | `ceil(3 * 2.75)` |
| Bounded capacity | `9` | Below the ceiling of `18`, so no clamp |

The second watch in the same fixture, `claim_filing_intent`, has a series of
`[27, 26, 29, 28, 41]`. Its baseline is `27.5`, so its ratio is `1.49`, which
is below the `1.6` the policy requires. It is not a spike, it is not a
release, and it was never in a surge, so the decision is `HOLD` with reason
`below_threshold` and the capacity stays at the floor.

Run it yourself:

```bash
cd src/poller
python -m surge_guard.cli --fixture fixtures/insurtech_cat_hail_spike.json \
  --now 2026-12-10T15:00:00Z
```

### What clamping looks like

The `extreme_surge_above_ceiling` fixture uses `min_capacity = 2`,
`max_capacity_ceiling = 10` and a series of `[12, 11, 13, 12, 95]`. The
baseline is `12`, so the ratio is `7.92` and the unbounded request is
`ceil(2 * 7.92) = 16`. The ceiling is `10`, so the applied capacity is `10`,
`clamped` is `true`, and the `CapacityCeilingClamped` metric fires.

Repeated clamping means demand is outgrowing the blast radius you configured.
That is a signal to raise the ceiling deliberately, with a plan for the cost,
rather than to raise it reflexively.

## How an approval is answered

A spike in approval mode raises a request rather than moving capacity. The
request records the proposed capacity, the digest of the sealed audit record
behind it, and the moment it stops being answerable.

Answering it is a separate step, and it is deliberately not something the
engine does on its own. An approver signs the event id with the secret named
by `approval_secret_arn` and invokes the worker with it. The worker checks
the signature, checks that the request is still open, checks that the sealed
record behind it is untouched, and checks that the capacity is inside the
policy's bounds. Then it applies the capacity and writes a second record, with
reason `approval_applied`, so the audit trail shows both the request and the
answer.

The approval window is one cooldown window, with a floor of 15 minutes, so a
request and the approval that answers it belong to the same window.

| Outcome | Reason | Meaning |
| --- | --- | --- |
| Applied | `approval_applied` | The capacity moved and the request is closed. |
| Refused | `approval_disabled` | No approval secret is configured. Apply the setpoint by hand. |
| Refused | `invalid_signature` | The instruction did not carry the secret. |
| Refused | `no_pending_request` | Nothing is waiting for that event id. It was answered, expired, or never existed. |
| Refused | `approval_expired` | The window has closed. The engine raises a fresh request if the signal is still spiking. |
| Refused | `record_mismatch` | The sealed record no longer hashes to the digest the request recorded. Treat it as tampering until proven otherwise. |
| Refused | `out_of_bounds` | The proposed capacity is outside the policy's bounds, so it was not one the module made under this policy. |

[operations.md](operations.md#approving-a-readiness-request) has the
commands.

## Guard mode

`guard_enabled` adds a second responsibility on top of the decision table:
holding the ceiling between decisions.

| | Readiness mode | Guard mode |
| --- | --- | --- |
| Ceiling at the target | Applied when the module writes | Applied when the module writes, and re-checked every evaluation |
| Another scaling policy on the target | Not checked | Checked. The guard refuses to arm and alarms |
| The setpoint | Advisory | Advisory, and corrected if something writes a value above the ceiling |

The guard lowers the target's maximum to the ceiling when it finds it above,
and never raises it. It lowers the floor only when the floor is above the
ceiling, because a target whose minimum exceeds its maximum is invalid and
AWS would reject the registration. It never scales the floor up, so an
autoscaler that legitimately owns the floor stays in charge of it.

It refuses to arm when it cannot prove it is safe to act. Another scaling
policy on the target, a throttled describe, a denied describe, a missing
target and a response without capacity bounds all mean the same thing: do
not touch anything, and say why.

| Reason | What it means |
| --- | --- |
| `guard_armed` | The target is within bounds and the guard is holding it. |
| `guard_ceiling_enforced` | The target was above the ceiling and has been pulled back. |
| `guard_setpoint_corrected` | The live setpoint was above the ceiling and has been written back down. |
| `guard_conflicting_scaler` | Another scaling policy owns the target. The guard did not arm. |
| `guard_target_missing` | A target was configured but is not registered. |
| `guard_no_target` | No `readiness_target` was configured, so there is nothing to hold. |
| `guard_describe_failed` | The target could not be read. The guard did not act. |
| `guard_disabled` | Guard mode is off. |

## What happens when a surge releases

Release is bounded and conservative. When the index falls below the release
threshold, the decision is `HOLD` with reason `surge_released` and, in
automated mode, the setpoint is written back to `min_capacity`.

In approval mode nothing is written at all, even downwards. The rule that the
worker never mutates capacity in approval mode has no exceptions, because an
exception is the kind of thing that gets generalised later.

## Why the readiness action is indirect

The module promises a bounded "target scaling or readiness hook" without
naming a mechanism, and the default implementation publishes a bounded integer
to an SSM parameter that downstream systems read. Attaching a real
Application Auto Scaling target is opt in through `readiness_target`.

A search trend is an early warning, not a measurement of load. The blast
radius of a wrong decision should be one parameter value by default, not a
production service. The setpoint pattern also works for consumers who have no
Auto Scaling target at all: an ECS deployment pipeline, a
provisioned-concurrency script, a warm pool configuration, or a person
watching a dashboard.

When `readiness_target` is set, the module grants
`application-autoscaling:RegisterScalableTarget` scoped to scalable targets
in the account and service namespace, and nothing on the underlying service.
The target must already be registered. Raising `MinCapacity` on a registered
target is the narrowest useful action available, and it cannot create
infrastructure.

## Why the guardrails are checked twice

`max_capacity_ceiling`, `min_capacity`, `cooldown_minutes`, `adapter_mode` and
the shape of the watchlist are validated by Terraform `validation` blocks, and
validated again by `SurgePolicy.from_mapping` in the worker.

That duplication is deliberate. The Terraform validation catches a bad change
at review time. The worker validation means the execution plane stays safe
even when it is handed a policy document from somewhere else: a different root
module, a hand-written test, a future control plane.

The consistency check goes one step further and fails closed when a Lambda
environment variable contradicts the policy document. Editing an environment
variable in the console is a plausible way to try to raise a ceiling or turn
off an approval gate. It does not work.

## Why event ids are deterministic

`event_id` is a UUIDv5 over the environment, the policy name, the watch name,
the region, the window and the evaluation minute, rather than a random UUID.
Two evaluations of the same watch in the same minute produce the same id and
therefore the same object key, so an accidental double invocation overwrites
instead of forking the audit trail. Under Object Lock the overwrite creates a
new version and the original remains, which is the right outcome for an audit
store.

## Why floats are rounded before digesting

Canonical JSON rounds every float to six decimal places and collapses whole
floats to integers before serialising. Without that, a ratio computed as
`88/34` could serialise differently on arm64 and x86_64, and an audit digest
would stop being reproducible across a runtime or architecture change. The
rounding is part of the published canonical form, so an auditor applying the
stated recipe gets the same digest.

[architecture.md](architecture.md#9-audit-record-lifecycle) has the record
layout, and [operations.md](operations.md#verifying-a-digest-by-hand) has the
procedure for checking one.
