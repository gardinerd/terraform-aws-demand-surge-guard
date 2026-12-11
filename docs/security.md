<!--
SPDX-FileCopyrightText: 2026 Daniel Gardiner
SPDX-License-Identifier: Apache-2.0
-->

![terraform-aws-demand-surge-guard: a demand surge guard for bounded, auditable AWS surge readiness](../terraform-aws-demand-surge-guard.jpg)

# Security

This document describes the controls the module implements. For the threat
model, what is and is not in scope, and how to report a vulnerability, see
[SECURITY.md](../SECURITY.md).

Every control below is stated as something you can check rather than as an
intention.

## Encryption at rest

The module creates a customer managed KMS key with
`enable_key_rotation = true`, and uses it for the audit objects, the
dead-letter queue, the alert topic, the CloudWatch log group and the resolved
configuration document.

Bring your own key with `kms_key_arn`. When you do, the module uses your key
and does not create one; `output.kms_key_is_module_managed` tells you which
case you are in. The key deletion window is `kms_deletion_window_days`,
which defaults to 30.

## Encryption in transit

Transport is enforced in two places, and both have to agree before anything
moves.

In code, the adapters refuse any endpoint that is not HTTPS and pin a TLS 1.2
floor on the SSL context. A non-HTTPS `signal_endpoint` fails the worker
before it opens a socket.

In the bucket policy, requests with `aws:SecureTransport = false` are denied,
and so are requests with `s3:TlsVersion < 1.2`.

### Hybrid post-quantum TLS

The module also offers a hybrid post-quantum TLS configuration, enabled by
default.

The Lambda Python runtimes are built on AL2023, whose base image ships an
OpenSSL that understands the X25519MLKEM768 hybrid key exchange. The system
crypto policy restricts the offered groups to the classical ones anyway, so a
function negotiates `x25519` and the only symptom is a slightly larger
ClientHello that nobody notices.

The module attaches a layer carrying an OpenSSL configuration that reuses the
system policy and widens only the group list:

```ini
[crypto_policy]
.include = /etc/crypto-policies/back-ends/opensslcnf.config
Groups = *X25519MLKEM768:*X25519:*secp256r1:*secp384r1:*secp521r1
```

The `.include` is what makes this safe to enable by default. It carries over
the AL2023 cipher string, the TLS version bounds and the signature
algorithms, so the change is confined to key establishment. Measured against
the `python3.13` base image, the cipher list and the version bounds are
identical either way, and the ClientHello grows from 517 to 1505 bytes
because it now carries the hybrid key share.

The classical groups stay in the list. A peer that does not support the
hybrid negotiates normally, and an OpenSSL that has never heard of the hybrid
group ignores it rather than failing the handshake. The worst case is a
classical connection, not a broken worker.

| Input | Effect |
| --- | --- |
| `pqc_tls_enabled = true` | The default. The module publishes the layer and sets `OPENSSL_CONF` on the worker. |
| `pqc_tls_enabled = false` | No layer, no `OPENSSL_CONF`. Transport falls back to whatever the runtime's system policy offers. |
| `pqc_tls_layer_arn` | Use a layer of your own instead of the published one. A foreign layer needs `lambda:GetLayerVersion`, which the module grants when it detects one. |
| `pqc_tls_openssl_conf_path` | Where your layer keeps the configuration. Defaults to `/opt/openssl.cnf`. |

The `python3.13` and `python3.12` base images bundle OpenSSL 3.5, which knows
the hybrid group. The `python3.11` and `python3.10` images bundle OpenSSL
1.1.1, which does not, so on those runtimes the configuration loads and the
connection stays classical. The module raises a plan-time warning for that
combination.

[operations.md](operations.md#verifying-the-post-quantum-key-exchange) has
the procedure for confirming that the hybrid group was actually negotiated.
The layer's own documentation is in [`layers/README.md`](../layers/README.md).

### What post-quantum TLS does not change

It does not change encryption at rest, and it is worth being precise about
why.

S3 SSE-KMS accepts only symmetric keys. The post-quantum key types AWS KMS
offers, ML-KEM and ML-DSA, are asymmetric and are rejected for
`x-amz-server-side-encryption-aws-kms-key-id`, so there is no key to swap in
and no setting to flip.

More to the point, the data encryption underneath is already quantum
resistant. KMS wraps the S3 data key with AES-256, and the object body is
encrypted with AES-256-GCM. Against a quantum adversary, Grover's algorithm
reduces that to roughly 128-bit security, which NIST and CNSA 2.0 treat as
acceptable. A "harvest now, decrypt later" attack on the stored audit objects
is a brute-force search nobody can carry out.

What the hybrid TLS protects is the path rather than the payload: the key
establishment between the worker and KMS, S3 and SSM, and between the worker
and your signal endpoint. That is where a future adversary would have to
break something, and it is now a hybrid exchange rather than a classical
one.

## Immutable audit trail

The audit bucket is created with Object Lock enabled, versioning on,
server-side encryption with the module CMK, Block Public Access on and ACLs
disabled. Its default retention is `audit_retention_days`, in
`audit_object_lock_mode`.

| Mode | What it means |
| --- | --- |
| `GOVERNANCE` | A principal holding `s3:BypassGovernanceRetention` can remove an object before its retention expires. Everyone else cannot. |
| `COMPLIANCE` | Nobody can remove or overwrite a locked object version before its retention expires. Not the account root, not an administrator, not the role that wrote it. |

`enable_object_lock_tamper_protection` adds a bucket policy that denies
`s3:PutBucketObjectLockConfiguration`, `s3:PutBucketVersioning`,
`s3:BypassGovernanceRetention`, `s3:PutObjectRetention` and
`s3:PutObjectLegalHold` to everyone except the principals you list in
`audit_admin_principal_arns`. Enabling it requires that list to be non-empty.

The retention mode and window are published as
`output.audit_object_lock_posture`, so a change record can carry the posture
rather than a claim about it.

## Record integrity

Each audit object is an envelope rather than a bare record. It carries:

| Field | Purpose |
| --- | --- |
| `record` | The decision, with every required field |
| `sha256` | The digest of the canonical form of that record |
| `digest_algorithm` | The algorithm used, so the recipe never has to be guessed |
| `canonical_form` | The identifier for the canonical form, derived from the implementation |
| `canonical_form_rules` | The same rules in words, so a reader never has to guess what the identifier means |

The object is written with `ChecksumSHA256` and carries the digest in its
metadata as well. Canonical JSON sorts the keys, uses a compact separator,
encodes as UTF-8 and rounds every float to six decimal places, which is what
makes the digest reproducible across architectures.

The record itself always contains the twelve required fields, plus the action
taken and the guardrails in force at the time. A record written after a failed
fetch still contains every field, with the index values falling back to the
configured baseline. An error record with holes in it is useless to an
auditor.

[operations.md](operations.md#verifying-a-digest-by-hand) has the procedure
for re-deriving a digest yourself.

## The approval path

With `require_manual_approval = true`, the worker publishes a request and
writes a pending record instead of moving capacity. An approval is what turns
that request into a capacity change, and the path is deliberately narrow.

An approval instruction carries an event id and an HMAC-SHA256 signature over
that id, computed with the secret named by `approval_secret_arn`. Before
anything moves, the worker checks three things:

1. the signature verifies against the event id, so an invocation without the
   secret cannot approve anything;
2. a pending request exists for that event id, has not expired, and has not
   already been answered;
3. the sealed audit record behind the request still hashes to the digest the
   request recorded when it was raised.

The capacity it then applies is the one the module itself proposed, once,
inside the policy's own ceiling. The comparison is constant time, so a wrong
signature does not leak how much of it was right, and applying an approval
clears the pending request, so the same instruction cannot be replayed.

Without `approval_secret_arn` the path is disabled and the answer is to apply
the setpoint by hand. That is a legitimate way to run the module, and it is
what the operator does when the approval is a human judgement rather than a
workflow.

The worker can read back the audit prefix so that it can check a request
against the record behind it. The audit trail holds aggregate index values
and operational metadata only, so reading it discloses nothing the worker did
not write.

## The guard

Guard mode holds the capacity ceiling rather than proposing it. Two things
make it a control rather than a suggestion.

The ceiling is re-asserted on the scaling target every evaluation, not only
when the module has a decision to write. Anything that scaled the target past
the limit between two decisions is pulled back within one interval. The floor
is left alone, so an autoscaler that owns the floor stays in charge of it,
and the guard only lowers it when the floor is above the ceiling.

The guard refuses to arm when it cannot prove it is safe to act. Another
scaling policy on the target, a throttled or denied describe, a missing
target and a response without capacity bounds all result in the same thing:
the guard does not touch anything, and it records why. A guard that guesses
is worse than no guard, and a guard that fights another scaler looks exactly
like an incident.

The setpoint is treated as untrusted input. Anything above the ceiling found
in it is written back down, because the number in it may have been put there
by something other than the module.

What the guard cannot do is make the setpoint exclusive to the module. SSM
parameters have no resource policies, so a Terraform module cannot stop
another principal writing one. See
[limitations.md](limitations.md#what-guard-mode-cannot-do).

## Least-privilege IAM

The worker runs under one role, and the role's policy is assembled from
statements that are each scoped to explicit resource ARNs.

| Statement | Actions | Scope |
| --- | --- | --- |
| `WriteOwnLogStreams` | `logs:CreateLogStream`, `logs:PutLogEvents` | The poller log group |
| `WriteImmutableAuditRecords` | `s3:PutObject` | The `audit/` and `state/` prefixes |
| `ReadDecisionState` | `s3:GetObject`, `s3:GetObjectVersion` | The `state/` prefix |
| `ReadOwnAuditRecords` | `s3:GetObject` | The `audit/` prefix, so the approval path can check a request against the record behind it |
| `UseModuleCmk` | `kms:Encrypt`, `kms:Decrypt`, `kms:GenerateDataKey`, `kms:DescribeKey` | The module CMK |
| `RouteFailuresToDlq` | `sqs:SendMessage`, `sqs:GetQueueAttributes` | The dead-letter queue |
| `PublishApprovalAndAlertEvents` | `sns:Publish` | The alert topic |
| `ReadResolvedConfiguration` | `ssm:GetParameter` | The configuration parameter |
| `ReadSignalCredential` | `secretsmanager:GetSecretValue` | The signal secret, when one is configured |
| `ReadApprovalCredential` | `secretsmanager:GetSecretValue` | The approval secret, when one is configured |

The `surge-policy` sub-module attaches a second, separate policy holding
`ssm:GetParameter` and `ssm:PutParameter` on the readiness parameter, plus
`application-autoscaling:RegisterScalableTarget` scoped to scalable targets
in your service namespace when `readiness_target` is set.

What the worker role cannot do matters as much as what it can:

- It cannot delete an audit object.
- It cannot change Object Lock retention or versioning on the bucket.
- It cannot bypass governance retention.
- It cannot write anything outside the two prefixes.
- It cannot read the audit trail of another policy, another environment or
  another account.
- It holds no `cloudwatch:PutMetricData`. The decision metrics come from log
  metric filters over the structured log lines the worker already writes.

Two outputs exist so that this can be reviewed as code rather than as a
promise. `output.poller_iam_policy_actions` lists every granted action, and
`output.poller_iam_account_scoped_statements` lists the statement ids that
cannot be scoped to a resource ARN because the AWS API does not accept one.
The second should be empty unless you have enabled X-Ray tracing.

## Configuration integrity

The resolved policy is written by Terraform into an encrypted SSM parameter.
The worker reads that document at startup and cross-checks the guardrail
values against the environment variables on the Lambda function. If the two
disagree, the worker refuses to run.

That check exists because editing a Lambda environment variable in the console
is a plausible way to try to raise a ceiling or switch off an approval gate.
It does not work: the environment variable and the policy document have to
agree, and the policy document is under Terraform's control.

The guardrails are also validated in two languages. Terraform `validation`
blocks catch a bad change at review time, and `SurgePolicy.from_mapping`
validates the same values again in the worker, so the execution plane stays
safe even if it is handed a policy document from elsewhere.

## Secrets

No secret value is written to Terraform state, to an environment variable or
to a log line. Only the ARN of the Secrets Manager secret is configured, and
the value is fetched at runtime. The credential never appears in an audit
record either, because the record carries the signal source, not the secret.

## The zero-PII property

The signal path carries aggregate regional index values and operational
metadata. Nothing else.

This is structural rather than a policy statement. An adapter may only return
an `Observation`, and `Observation` has fields for a query group, a region, a
window, the current index, the baseline index, a timestamp, the adapter mode,
a source string and the keyword list. There is nowhere to put a customer
identifier, and the test suite pins the record's required field set so a new
field cannot be added by accident.

## What the module does not defend against

An attacker who already holds administrative IAM permissions in the account.
No Terraform module defends against that, and this one does not try to. What
it does do is make the resulting changes visible, through Object Lock and the
audit trail.

See [SECURITY.md](../SECURITY.md) for the full threat model, including the
cases that are deliberately out of scope.
