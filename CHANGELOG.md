<!--
SPDX-FileCopyrightText: 2026 Daniel Gardiner
SPDX-License-Identifier: Apache-2.0
-->

![terraform-aws-demand-surge-guard: a demand surge guard for bounded, auditable AWS surge readiness](terraform-aws-demand-surge-guard.jpg)

# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and this project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] - 2026-12-11

Initial open-source release. The scope is the root module, the `surge-policy`
sub-module, three signal adapters, two vertical reference examples, a public
documentation set and a four-layer verification strategy.

### Added

- **The approval path now closes the loop.** A spike in approval mode raises a
  request that carries the proposed capacity, the digest of the sealed record
  behind it and the moment it stops being answerable. With
  `approval_secret_arn` set, an approver signs the event id and the module
  applies the capacity it proposed, once, inside the policy's own ceiling.
  Without the secret the path is disabled and the operator applies the
  setpoint by hand, which is now documented as a first-class way to run the
  module. See `docs/operations.md`.
- **Hybrid post-quantum TLS**: the module publishes a Lambda layer carrying an
  OpenSSL configuration that widens the TLS group list to include the
  X25519MLKEM768 hybrid key exchange, reusing the AL2023 cipher policy and
  TLS version bounds unchanged. Enabled by default; `pqc_tls_enabled`,
  `pqc_tls_layer_arn` and `pqc_tls_openssl_conf_path` control it. Verified
  against the `python3.13` base image: the ClientHello grows from 517 to 1505
  bytes and offers the hybrid group, with an identical cipher list and
  version bounds either way.
- **Observability**: four new metrics, `ReadinessSetpoint`,
  `ApprovalRequests`, `ApprovalsApplied` and `ApprovalsOutstanding`, plus
  `ApprovalsRefused`, and an alarm on the outstanding backlog. The worker
  publishes the backlog itself rather than deriving it from two counters, so
  an expired request stops counting. A `surge_runtime` log line now reports
  the OpenSSL version, the OpenSSL configuration path, the live setpoint and
  the backlog once per cycle.
- **Guard mode**: `guard_enabled` switches the module from proposing a bound
  to holding one. Every evaluation re-asserts `max_capacity_ceiling` on the
  `readiness_target`, so capacity cannot exceed the ceiling between
  decisions, and the floor is left alone so an autoscaler that owns it stays
  in charge of it. The guard refuses to arm when another scaling policy owns
  the target, when the target cannot be read, or when it is not registered,
  and it records why rather than acting on a faulty reading. A setpoint
  written out of band is corrected. Guard mode is off by default.
- **A CI matrix**: the Terraform jobs run on the declared version floor and
  on the newest release. Testing only the newest one is how this repository
  shipped a configuration that would not validate on its own floor.

- **Control plane** (`main.tf`, `audit.tf`, `guardrails.tf`, `versions.tf`):
  KMS CMK with rotation (or bring your own), S3 audit bucket with Object Lock,
  versioning, SSE-KMS and Block Public Access, KMS-encrypted SQS dead-letter
  queue, SNS approval and alert topic, EventBridge schedule, Lambda worker
  with reserved concurrency of 1, encrypted CloudWatch log group, least
  privilege IAM role, and the resolved policy document in an encrypted SSM
  parameter.
- **`modules/surge-policy`**: reusable binding from a signal watchlist to one
  bounded readiness action, producing a validated policy document, a bounded
  readiness setpoint parameter, and a scoped IAM policy. Optional Application
  Auto Scaling target support.
- **Execution plane** (`src/poller`): three signal adapters
  (`OFFICIAL_API`, `WEBHOOK_RELAY` with HMAC verification, `FIXTURE_REPLAY`),
  signal normalisation with a median baseline, a pure decision engine with
  spike detection, hysteresis, cooldown, ceiling clamping and a per-watch
  circuit breaker, bounded retries with jittered backoff, DLQ routing,
  SHA-256 sealed audit records, S3-backed decision state, and single-line JSON
  logging that feeds CloudWatch metric filters.
- **Guardrails**: 70 input validation rules across 72 variables, cross-variable
  validation of the capacity bounds, posture `check` blocks, eleven
  log-derived decision metrics, eight CloudWatch alarms, an optional AWS
  Budgets limit, and a configuration consistency check that fails closed when
  an environment variable contradicts the signed policy document.
- **Verification**: `tests/unit_validation.tftest.hcl` (37 validation
  rejections plus a positive control), `tests/mock_plan.tftest.hcl` (23 run
  blocks against a mocked AWS provider, including both vertical presets), and
  216 worker tests covering TC-06 to TC-12.
- **Local harness**: `python -m surge_guard.cli` runs the production code path
  against in-memory AWS doubles, with no credentials and no spend.
- **Examples**: `examples/insurtech-cat-claims` (approval gated catastrophe
  claims readiness) and `examples/fintech-payment-surge` (bounded automated
  payment and rate-volatility readiness).
- **Documentation**: `README.md` with the control mapping table and cost and
  teardown notes, and a public `docs/` set covering getting started,
  architecture, decisions, security, operations, adapters and limitations,
  plus `CONTRIBUTING.md` and `SECURITY.md`.
- **Diagrams**: every diagram is written once as Mermaid source in
  `diagrams/` and rendered to a committed PNG, so the README and the
  documentation cannot drift apart. `make diagrams` regenerates them.
- **Licensing**: `LICENSES/Apache-2.0.txt` and a `REUSE.toml` cover the
  binary and JSON files, so the repository passes `reuse lint` in full.
- **Line endings**: a `.gitattributes` pins LF for every text file, so a
  Windows checkout does not commit CRLF into a Linux CI.
- **CI**: GitHub Actions workflow running all three zero-cost verification
  layers with no AWS credentials configured.
<!-- REUSE-IgnoreStart -->
- **Licensing**: Apache-2.0, with an `SPDX-License-Identifier: Apache-2.0`
  header on every source file and no `NOTICE` obligation for adopters.
<!-- REUSE-IgnoreEnd -->

### Changed

- The published canonical form identifier is now
  `json-sorted-keys-compact-utf8-float6`, derived from the precision constant
  so the published recipe and the implementation cannot drift apart. The
  envelope also carries `canonical_form_rules`, which names the float
  rounding explicitly. Records written by an earlier version name the older
  identifier and remain verifiable against it.
- The worker may read the audit prefix, so that an approval can be checked
  against the sealed record behind it. The audit trail holds aggregate index
  values and operational metadata only.
- Every audit record now carries a `guard` block, naming the mode it was
  produced under and whether the guard armed. The field is additive, the
  required field set is unchanged at twelve, and the canonical form is
  unchanged, so records written by an earlier version remain verifiable.

### Fixed

- The root module and the `surge-policy` sub-module failed to validate on
  Terraform 1.16 and later. The sub-module's optional IAM statements shared
  a conditional whose tuple held objects with different attribute sets, which
  Terraform cannot unify with an empty tuple. The two statements are now
  separate conditionals.
- The poller function could not be planned with the default configuration.
  `coalesce(var.signal_endpoint, "")` fails when the variable is null,
  because Terraform's `coalesce` skips empty strings as well as nulls. Both
  occurrences now use an explicit null check.
- The dead-letter queue named both `kms_master_key_id` and
  `sqs_managed_sse_enabled`. From AWS provider v6 the two are mutually
  exclusive at the configuration level, so the plan failed. Naming the CMK is
  what selects customer-managed encryption.
- A test assertion compared the worker's `architectures` set against a list,
  which is never equal, and would have failed once the earlier errors stopped
  the run blocks from executing.
- The IAM hygiene test asserted against the author's own `scope` annotation
  rather than the rendered policy, so a statement could acquire a wildcard
  resource without CI noticing. It now reads the rendered policy, and the
  ARNs it names are pinned in the mocked provider so the assertion can run at
  plan time.


Initial open-source release. The scope is the root module, the `surge-policy`
sub-module, three signal adapters, two vertical reference examples and a
four-layer verification strategy.
