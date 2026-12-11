<!--
SPDX-FileCopyrightText: 2026 Daniel Gardiner
SPDX-License-Identifier: Apache-2.0
-->

![terraform-aws-demand-surge-guard: a demand surge guard for bounded, auditable AWS surge readiness](terraform-aws-demand-surge-guard.jpg)

# Security policy

## Reporting a vulnerability

Please do not open a public issue for a security problem. Use GitHub's private
vulnerability reporting on this repository: **Security → Advisories → Report a
vulnerability**. That channel is private to the maintainers and works without
any additional contact details.

If you have forked this repository, enable private vulnerability reporting
under Settings → Code security, and add your own contact route here.

Include the module version or commit, the configuration that triggers the
issue with any account identifiers redacted, and what an attacker would gain.
Expect an acknowledgement within a few working days.

## What this module does and does not protect

It is worth being precise, because "surge readiness" sits next to things that
matter.

**In the threat model.** A wrong, stale or manipulated demand signal. The
answer is structural rather than clever: `max_capacity_ceiling` is validated
at plan time, clamped by the decision engine and re-checked before every
write; `cooldown_minutes` limits how often anything can happen;
`require_manual_approval` can remove the worker's ability to act entirely;
and the circuit breaker stops all mutations after
`circuit_breaker_threshold` consecutive signal failures. The worst outcome of
a hostile signal is that readiness sits at the ceiling until an operator
intervenes, with every decision recorded.

**In the threat model.** Tampering with the evidence. The execution role can
append to two S3 prefixes and read one of them. It holds no `s3:Delete*`, no
`s3:PutObjectRetention`, no `s3:BypassGovernanceRetention` and no
`s3:PutBucketVersioning`. In `COMPLIANCE` mode no principal at all, including
the account root, can remove a locked object version before its retention
expires. `enable_object_lock_tamper_protection` additionally denies Object
Lock and versioning configuration changes to everyone outside
`audit_admin_principal_arns`.

**In the threat model.** Configuration drift as an attack path. The policy
document is an encrypted SSM parameter written by Terraform, and the worker
refuses to start when a Lambda environment variable contradicts it. Editing an
environment variable in the console cannot raise a ceiling or disable an
approval gate.

**In the threat model.** Credential exposure. No secret value is ever stored
in Terraform state, in an environment variable or in a log line — only the ARN
of a Secrets Manager secret, resolved at runtime.

**Not in the threat model.** An attacker who already holds administrative IAM
permissions in the account. Nothing in a Terraform module defends against
that; it can only make the resulting changes visible, which Object Lock and
the audit trail do.

**Not in the threat model.** Correctness of the upstream signal. This is an
early-warning readiness tool. It is explicitly not a fraud engine, not
transaction monitoring, and not a catastrophe telemetry feed.

## Operating it securely

- Deploy with `require_manual_approval = true` first. Read a week of audit
  receipts before you consider automated mode.
- Use `COMPLIANCE` mode with a retention that matches your regulatory
  obligation in production, and short `GOVERNANCE` retention everywhere else.
  Setting `COMPLIANCE` in a sandbox is the usual way to create a bucket that
  cannot be deleted for years.
- Prefer `WEBHOOK_RELAY` over `OFFICIAL_API` in regulated environments: the
  relay owns the upstream credential and rate limit, and signs each response
  body with HMAC-SHA256, which the worker verifies.
- Set `permission_boundary_arn` if your organisation mandates boundaries.
- Subscribe a real rotation to `alert_topic_arn`. An approval gate with
  nobody reading the notifications is not a control.
- Review `output.poller_iam_policy_actions` and
  `output.poller_iam_account_scoped_statements` during change review. The
  second should be empty unless X-Ray tracing is deliberately enabled.
- Keep `lambda_reserved_concurrency = 1` unless you have a specific reason;
  it is what guarantees two evaluations cannot race on one setpoint.

## Supported versions

This is a pre-1.0 module. Fixes land on `main` and are released as a new
tag; there is no long-term support branch yet.
