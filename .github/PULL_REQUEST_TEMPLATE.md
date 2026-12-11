<!--
SPDX-FileCopyrightText: 2026 Daniel Gardiner
SPDX-License-Identifier: Apache-2.0
-->

## What this changes

<!-- One or two sentences. What a reviewer should look at first. -->

## Why

<!-- The problem, or the issue this closes. -->

## Verification

```
make verify
```

- [ ] `terraform fmt -check -recursive` and `terraform validate` pass across the root module, sub-module and both examples
- [ ] `terraform test` passes
- [ ] Worker tests and lint pass (`make worker-test worker-lint`)
- [ ] A guardrail or behaviour change comes with a test that would fail without it
- [ ] Ran the Layer 4 sandbox check (TC-09) — only needed for a release

## Safety posture

Tick anything this change touches, and say a word about it below.

- [ ] Capacity bounds (`min_capacity`, `max_capacity_ceiling`, clamping)
- [ ] Cooldown or hysteresis
- [ ] The approval gate
- [ ] IAM permissions or the permission boundary
- [ ] KMS, Object Lock or the audit record schema
- [ ] Failure handling (retries, DLQ, circuit breaker)
- [ ] The structured log field names the metric filters match on
- [ ] None of the above

**Does this make the module more permissive by default?**
<!-- If yes, say so plainly. It is the single thing most worth a second pair
     of eyes, and a reviewer should not have to work it out from the diff. -->

## Notes for the reviewer

<!-- Anything you are unsure about, or deliberately left out of scope. -->
