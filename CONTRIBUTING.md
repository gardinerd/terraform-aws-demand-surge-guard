<!--
SPDX-FileCopyrightText: 2026 Daniel Gardiner
SPDX-License-Identifier: Apache-2.0
-->

![terraform-aws-demand-surge-guard: a demand surge guard for bounded, auditable AWS surge readiness](terraform-aws-demand-surge-guard.jpg)

# Contributing

Thanks for taking an interest. This module touches capacity and spend in
regulated environments, so the bar is less "does it work" and more "can a
reviewer convince themselves it is safe".

## Before you open a pull request

```bash
make verify
```

That runs every zero-cost layer: formatting, `terraform validate` across the
root module, sub-module and both examples, `terraform test` against a mocked
AWS provider, and the worker lint and test suites. It needs no AWS
credentials. CI runs the same commands, so a green `make verify` should mean a
green pipeline.

Requirements: Terraform >= 1.16, Python >= 3.11, and `make`. Install the
worker development dependencies once with `make worker-deps`.

## The verification layers

Four layers, and the first three are free. The CI workflow runs exactly the
same commands, so a green `make verify` should mean a green pipeline.

| Layer | Checks | Test cases | Cost |
| --- | --- | --- | --- |
| 1. Static and policy analysis | `terraform fmt -check`, `terraform validate` across the root module, `modules/surge-policy` and both examples, `tflint` | TC-01 | Free |
| 2. Terraform native tests | `terraform test` against a mocked AWS provider: input validation, encryption, audit and IAM guardrails, the approval gate, the example presets | TC-02 to TC-05 | Free |
| 3. Worker and adapter tests | `ruff`, `pytest`, and the local harness over every bundled fixture | TC-06 to TC-08 | Free |
| 4. Live sandbox smoke test | Manual: apply, trigger one evaluation, verify the audit object and the alarm, then destroy | TC-09 | AWS spend, in a disposable account |

The Terraform jobs run twice, once on the version floor the module declares
and once on the newest release. Testing only the newest one is how this
repository shipped a configuration that would not validate on its own floor.
Keep both green.

CodeQL analyses the Python and the workflow files on every push and pull
request, and once a week on its own. It is a separate workflow from the
pipeline above and is not part of `make verify`, because it needs GitHub's
analyser rather than the local toolchain. The Terraform is not in that
analysis: the CodeQL CLI the workflow pins has no Terraform extractor, so
naming the language fails the job before anything is analysed. The module's
own HCL is covered by layer 1, and provider-specific rules for it would need
tflint's AWS ruleset, which CI leaves off so that it needs no network.
Enable it locally, or in a fork, as `.tflint.hcl` describes.

The test cases map to the files that cover them:

| Test case | Where it lives |
| --- | --- |
| TC-01 formatting and validation | `make fmt-check`, `make validate`, the CI `static` job |
| TC-02 input validation rejections | `tests/unit_validation.tftest.hcl` |
| TC-03 encryption, audit and IAM guardrails | `tests/mock_plan.tftest.hcl` |
| TC-04 approval gate toggle | `tests/mock_plan.tftest.hcl`, plus runtime behaviour in `src/poller/tests/test_handler.py` |
| TC-05 vertical example presets | `tests/mock_plan.tftest.hcl` run blocks, plus `terraform validate` on both example directories in CI |
| TC-06 normalisation, threshold, hysteresis | `src/poller/tests/test_decision.py`, `test_adapters.py`, `test_fixtures.py` |
| TC-07 clamping, retry, DLQ, circuit breaker | `src/poller/tests/test_decision.py`, `test_retry.py`, `test_handler.py` |
| TC-08 audit schema and digest | `src/poller/tests/test_audit.py` |
| TC-09 live sandbox smoke and teardown | Manual, before a release. The procedure is below. |

## What a good change looks like

- **A guardrail change comes with a test.** Anything that touches
  `max_capacity_ceiling`, `cooldown_minutes`, the approval gate, Object Lock,
  IAM or the audit record needs a case in `tests/*.tftest.hcl` or
  `src/poller/tests/` that would fail without it.
- **Validation lives in both planes.** A new input constraint belongs in a
  Terraform `validation` block *and* in `SurgePolicy.from_mapping`. See
  [`docs/decisions.md`](docs/decisions.md#why-the-guardrails-are-checked-twice)
  for why the duplication is deliberate.
- **The decision engine stays pure.** `decision.py` performs no I/O, reads no
  clock and holds no state. Clocks, sleeps, random draws and AWS clients are
  injected. That property is what makes the suite deterministic and fast.
- **New IAM grants are scoped to resource ARNs.** If an API genuinely refuses
  a resource ARN, mark the statement `scope = "account"` in
  `poller_statement_specs`, explain why in a comment, and update the
  assertion in `tests/mock_plan.tftest.hcl` so the exception is visible rather
  than silent.
- **Log field names are an interface.** `log_type`, `decision`, `reason` and
  `clamped` are matched by the metric filter patterns in `guardrails.tf`.
  Renaming one is a breaking change; update both sides and the tests.
- **Fixtures stay honest.** Every bundle in `src/poller/fixtures/` has a
  `description` that `test_fixtures.py` checks the behaviour against. If you
  change the numbers, change the description, and vice versa.
- **An approval can only apply what the module proposed.** The approval path
  verifies a signature, checks that the sealed record behind a request is
  untouched, and re-checks the bounds before it writes. A change that lets an
  approval move anything the module did not propose needs a test that would
  fail without it.
- **The guard only acts when it is sure.** A change to the guard has to keep
  the refusal paths intact: a foreign scaling policy, a throttled describe, a
  denied describe, a missing target and a response without capacity bounds
  all have to result in the guard not touching anything. A guard that acts on
  a faulty reading is worse than no guard.
- **The canonical form identifier is derived, never written.** It is built
  from the precision constant so the published recipe and the implementation
  cannot drift apart. Do not hand-write it.

## What not to include

- Real account ids, ARNs, endpoints, credentials, secrets, internal hostnames
  or customer data, in code, tests, fixtures, documentation, commit messages
  or screenshots. Use `123456789012` and `example.com`.
- Customer-identifying fields in the signal path. The zero-PII property is
  structural: the `Observation` type has nowhere to put an identifier, and it
  should stay that way.
- Generated artefacts: `.terraform/`, lock files, zips, coverage reports.

## Diagrams

Every diagram is written once, as Mermaid source in `diagrams/`, and rendered
to a PNG that the documentation embeds. The source is the thing you edit and
review; the PNG is a build artefact that is committed so GitHub shows the
same picture to every reader.

- Change the `.mmd` file, then run `make diagrams` and commit the PNG with it.
- Use `<br/>` for line breaks inside a node label. GitHub's renderer prints a
  literal `\n` rather than breaking the line.
- Escape comparison operators in labels as HTML entities, `&lt;=`. An
  unescaped `<` truncates the label.
- Node identifiers are SCREAMING_SNAKE_CASE and stable. Labels can be reworded
  without renaming an identifier, which keeps the diff small.
- Subgraph titles name a plane or a trust zone, never a product.
- Every diagram must be reproducible from the prose around it. A diagram is
  not allowed to be the only place a behaviour is documented.

## Layer 4: the pre-release sandbox check (TC-09)

CI cannot cover apply-time behaviour, so before tagging a release run this in
a dedicated sandbox account that holds nothing of value.

```bash
cd examples/insurtech-cat-claims

# Keep the sandbox disposable: GOVERNANCE mode and a short retention. The
# example already does this for any environment that is not "prod".
terraform init
terraform apply -var environment=sandbox

# Trigger one evaluation with the bundled fixture signal.
aws lambda invoke \
  --function-name "$(terraform output -raw poller_function_name)" \
  --payload '{"trigger":"manual-smoke"}' \
  --cli-binary-format raw-in-base64-out /dev/stdout

# Confirm the evidence: one object per watchlist entry, sealed and encrypted.
aws s3 ls "s3://$(terraform output -raw audit_bucket_name)/audit/" --recursive

# Verify a digest the way an auditor would: recompute it from the record.
BUCKET="$(terraform output -raw audit_bucket_name)"
KEY="$(aws s3api list-objects-v2 --bucket "$BUCKET" --prefix audit/ \
  --query 'Contents[0].Key' --output text)"
aws s3 cp "s3://$BUCKET/$KEY" - \
  | python -c "import json,sys; sys.path.insert(0,'../../src/poller'); \
from surge_guard.audit import verify_envelope; \
print('digest verified:', verify_envelope(json.load(sys.stdin)))"

# Confirm the setpoint is at or below the ceiling, and the alarms exist.
aws ssm get-parameter --name "$(terraform output -raw readiness_parameter_name)"

# Confirm the runtime posture line reports the OpenSSL version and the
# configuration path, which is what the hybrid TLS depends on.
aws logs tail "$(terraform output -raw poller_log_group_name)"   --since 15m --format short | grep surge_runtime

# Confirm the hybrid post-quantum key exchange was actually negotiated. This
# has to be read from a call the function made, not from your laptop.
aws cloudtrail lookup-events \
  --lookup-attributes AttributeKey=EventName,AttributeValue=Decrypt \
  --max-results 20 \
  --query 'CloudTrailEvents[].CloudTrailEvent.tlsDetails.keyExchange' \
  --output text

terraform destroy -var environment=sandbox
```

Expected result: clean provisioning, one audit object per watchlist entry with
a verifying digest, a setpoint no greater than `max_capacity_ceiling`, an
`X25519MLKEM768` key exchange on the function's own KMS calls, and a clean
teardown with no orphaned resources. Record the outcome in the pull request
that cuts the release.

If teardown leaves the audit bucket behind, check the Object Lock mode: in
`COMPLIANCE` mode nothing can remove objects before retention expires, by
design. See the teardown notes in the README.

## Cutting a release

Before the first push of a fork, replace the placeholders that cannot be
checked in:

- Add your live CI badge to `README.md`:
  `![CI](https://github.com/<your-org>/terraform-aws-demand-surge-guard/actions/workflows/ci.yml/badge.svg)`
- Replace `your-org` in the `source =` examples in `README.md` and
  `modules/surge-policy/README.md`.
- Update the `SPDX-FileCopyrightText` line in `LICENSE` and in the file
  headers if you are publishing under a different name or organisation.
- Add a `CODEOWNERS` file and a security contact if you want reports routed
  somewhere other than GitHub's private vulnerability reporting.

Then run the Layer 4 check above, tag the release, and add a dated section to
`CHANGELOG.md`.

## Commits and reviews

Small, focused commits with a message that says *why*. Pull requests should
state what a reviewer should look at first, and whether anything about the
security posture changed. If a change makes the module more permissive by
default, say so in the description. That is the single thing most worth a
second pair of eyes.

## License

By contributing you agree that your contribution is licensed under
Apache-2.0, as set out in [LICENSE](LICENSE) and in section 5 of that licence.
There is no separate CLA to sign.

New source files should carry the same two-line header the rest of the
repository uses, in the [REUSE](https://reuse.software/spec/) tag form so that
automated licence scanners can read it:

```
# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
```

Markdown and other files without `#` comments use the same two tags inside an
HTML comment. JSON fixtures carry no header, because JSON has no comment
syntax.
