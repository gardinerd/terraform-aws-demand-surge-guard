<!--
SPDX-FileCopyrightText: 2026 Daniel Gardiner
SPDX-License-Identifier: Apache-2.0
-->

![terraform-aws-demand-surge-guard: a demand surge guard for bounded, auditable AWS surge readiness](../terraform-aws-demand-surge-guard.jpg)

# Layers

Lambda layers the module publishes. Each one is a build artefact committed
alongside its source, so the layer a deployment runs is the layer in the
repository.

| Layer | Built from | Attached when | Purpose |
| --- | --- | --- | --- |
| [`pqc-tls/`](pqc-tls/openssl.cnf) | `layers/pqc-tls/openssl.cnf` | `pqc_tls_enabled = true` | Widens the TLS group list to include the X25519MLKEM768 hybrid key exchange, without changing anything else about the system's crypto policy. |

## The post-quantum TLS layer

The AL2023 base image behind the Lambda Python runtimes ships an OpenSSL that
understands the X25519MLKEM768 hybrid key exchange, but the system crypto
policy restricts the offered groups to the classical ones. A function
therefore negotiates `x25519` even though its OpenSSL could do better, and
the only symptom is a slightly larger ClientHello that nobody notices.

This layer ships an OpenSSL configuration that reuses the system policy and
widens only the group list:

```ini
[crypto_policy]
.include = /etc/crypto-policies/back-ends/opensslcnf.config
Groups = *X25519MLKEM768:*X25519:*secp256r1:*secp384r1:*secp521r1
```

The `.include` is the point. It carries over the AL2023 cipher string, the
TLS version floor and ceiling, and the signature algorithms. Replacing the
system configuration outright would relax all of those, so the file overrides
one setting in the policy rather than replacing the policy.

The classical groups stay in the list. A peer that does not support the hybrid
still negotiates normally, and an OpenSSL that has never heard of the hybrid
group ignores it rather than failing the handshake. The worst case is a
classical connection, not a broken worker.

The module sets `OPENSSL_CONF` to the path of this file inside the layer and
attaches the layer to the poller function. Nothing else in the module changes.

### What was measured

Verified against `public.ecr.aws/lambda/python:3.13`, the base image for the
default runtime:

| | System policy | With this layer |
| --- | --- | --- |
| OpenSSL | 3.5.8 | 3.5.8 |
| ClientHello size | 517 bytes | 1505 bytes |
| Groups offered | X25519, secp256r1 | X25519MLKEM768, X25519, secp256r1 |
| Cipher list | 18 ciphers | 18 ciphers, identical |
| TLS version bounds | 1.2 to 1.3 | 1.2 to 1.3, identical |

The same result was confirmed for urllib3, which is the transport botocore
uses, so the KMS, S3 and SSM calls the worker makes are covered as well as
the module's own HTTPS client.

### Runtimes that cannot use it

The `python3.13` and `python3.12` base images bundle OpenSSL 3.5, which knows
the hybrid group. The `python3.11` and `python3.10` images bundle OpenSSL
1.1.1, which does not. On those runtimes the configuration loads, the unknown
group is ignored, and the connection stays classical. The module raises a
plan-time warning when it sees that combination.

## Bringing your own layer

Set `pqc_tls_layer_arn` to a layer version ARN and the module attaches that
instead of publishing its own. A layer published in another account needs
`lambda:GetLayerVersion` on the execution role, and the module adds that
grant when it detects a foreign layer. Point `pqc_tls_openssl_conf_path` at
wherever your layer puts the configuration.

## What this does not do

It does not change encryption at rest. S3 SSE-KMS accepts only symmetric keys,
and the AES-256-GCM underneath is already quantum-resistant. See
[`docs/security.md`](../docs/security.md) for the full picture.
