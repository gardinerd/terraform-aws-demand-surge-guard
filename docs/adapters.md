<!--
SPDX-FileCopyrightText: 2026 Daniel Gardiner
SPDX-License-Identifier: Apache-2.0
-->

![terraform-aws-demand-surge-guard: a demand surge guard for bounded, auditable AWS surge readiness](../terraform-aws-demand-surge-guard.jpg)

# Signal adapters

An adapter is the only part of the worker that talks to the outside world. It
turns whatever shape your signal source returns into two numbers: the current
index and a baseline to compare it against. Everything after that is the
decision engine, which never sees the upstream shape at all.

## The three modes

| Mode | Where the signal comes from | Use it when |
| --- | --- | --- |
| `OFFICIAL_API` | A configured trend endpoint, called directly with a bearer token | You have a provider you are licensed to call and are comfortable with its quota |
| `WEBHOOK_RELAY` | An internal relay that owns the upstream credential and quota | You are in a regulated environment, or you want the upstream credential to stay inside your network |
| `FIXTURE_REPLAY` | A JSON bundle inside the deployment package | You are verifying locally, running CI, or rehearsing a drill |

`FIXTURE_REPLAY` is the default. A fresh deployment therefore calls nothing
outside your account, and can be applied, re-applied and used as a
disaster-recovery drill without an external API or its quota.

The module ships no client for any particular trend provider and makes no
claim about one. You point `signal_endpoint` at an API or an internal relay
you are licensed to use, and check the terms of whatever source you choose
before you automate requests against it.

## What each mode sends and expects

### OFFICIAL_API

A GET to `signal_endpoint` with the watch's parameters appended:

```
GET <signal_endpoint>?q=<comma-joined keywords>&geo=<geo>&window=<window>
Accept: application/json
Authorization: Bearer <token>     # only when a secret is configured
```

The token comes from the Secrets Manager secret named by `signal_secret_arn`.
Only the ARN is configured; the value is fetched at runtime and never logged.

### WEBHOOK_RELAY

The same request shape, with the watch's `name`, `geo` and `window`:

```
GET <signal_endpoint>?name=<watch name>&geo=<geo>&window=<window>
Accept: application/json
```

When a secret is configured, the relay must sign the response body with
HMAC-SHA256 and send the hex digest in the `X-Signature` header. An unsigned
or wrongly signed body is a permanent failure, because retrying it would not
make it trustworthy.

### FIXTURE_REPLAY

A JSON bundle read from disk inside the deployment package. `fixture_file`
names it, and the path must point at a `.json` file under `fixtures/`.

```json
{
  "schema_version": "1.0",
  "description": "Severe hail across southern Ontario.",
  "observations": [
    {"name": "cat_hail_flood", "series": [31, 29, 34, 33, 88]},
    {"name": "payment_delay_intent", "current_index": 12, "baseline_index": 30},
    {"name": "broken", "error": "transient", "message": "upstream 503"}
  ]
}
```

An observation carrying an `error` key fails on purpose. `error` is either
`transient` or `permanent`, which is how the failure drill fixture simulates
an outage.

## The normalised observation

Whatever the upstream returns, the adapter reduces it to an `Observation`:

| Field | Meaning |
| --- | --- |
| `query_group` | The watchlist entry name |
| `geo` | The region code |
| `window` | The query window, such as `now_7d` |
| `current_index` | The index right now |
| `baseline_index` | The index to compare it against |
| `observed_at_utc` | When the observation was taken |
| `adapter_mode` | Which adapter produced it |
| `source` | A short string naming the source, such as `official_api:CA-ON:now_7d` |
| `keywords` | The watch's keywords |
| `raw_points` | How many points the upstream series had |

There is nowhere in that type to put a customer identifier. The zero-PII
property is a property of the type, not a rule the adapters are asked to
follow, and adapters must not add fields to it.

### The payload shapes

`normalise_payload` accepts four shapes:

| Upstream payload | Current index | Baseline index |
| --- | --- | --- |
| `{"current_index": 88, "baseline_index": 34}` | `88` | `34` |
| `{"current_index": 88}` | `88` | The entry's configured `baseline_index` |
| `{"series": [31, 29, 34, 33, 88]}` | `88`, the last point | `32`, the median of the preceding points |
| `{"series": [88]}` | `88` | The entry's configured `baseline_index` |

The series is ordered oldest to newest. The current index is the last point
and the baseline is the median of everything before it.

The median matters. A single spike inside the lookback window must not drag
the baseline up and mask the surge that follows it, and the mean would let it
do exactly that. A series of fewer than two points, or a reported baseline of
zero, falls back to the configured baseline rather than producing an infinite
ratio.

A payload with neither `current_index` nor `series`, with non-numeric values
or with negative values is a permanent failure.

## Transport

Both network adapters share the same HTTP plumbing, and it is strict on
purpose.

- The endpoint must be HTTPS. A non-HTTPS URL is rejected before a socket is
  opened.
- The SSL context pins TLS 1.2 as the floor, checks the hostname and requires
  a valid certificate.
- The default timeout is 5 seconds.
- Status codes are mapped to the transient and permanent split: 408, 425, 429,
  500, 502, 503, 504, 507 and 509 are worth retrying. Everything else in the
  4xx range is a bug in the request or the credential, and retrying it only
  burns the budget and delays the alert.

## Writing your own adapter

Four steps, and the third one is the part people get wrong.

1. Subclass `adapters.base.SignalAdapter` and implement `fetch(entry)`,
   returning `normalise_payload(...)` with your upstream shape.
2. Map failures onto the taxonomy in `errors.py`. `TransientSignalError` is
   for anything a retry could fix: 429, 5xx, timeouts, network faults.
   `PermanentSignalError` is for anything it could not: 4xx, malformed
   payloads, failed signature checks. Getting this wrong either burns the
   retry budget on a hopeless request or hides a recoverable outage.
3. Return only aggregate index values and operational metadata. The
   zero-PII property is structural, and it has to stay that way.
4. Add the mode to `ADAPTER_MODES` in `models.py`, add a case to
   `adapters.build_adapter`, and add the mode to the `adapter_mode` validation
   in the root `variables.tf`.

No Terraform resource definition changes for a new adapter. That is the
point: `adapter_mode` is the only switch, and adding a mode does not mean
re-planning the control plane.

The [worker README](../src/poller/README.md) covers the rest of the package
layout and the rules that keep the test suite fast and free of credentials.
