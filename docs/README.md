<!--
SPDX-FileCopyrightText: 2026 Daniel Gardiner
SPDX-License-Identifier: Apache-2.0
-->

![terraform-aws-demand-surge-guard: a demand surge guard for bounded, auditable AWS surge readiness](../terraform-aws-demand-surge-guard.jpg)

# Documentation

This module reads a regional demand signal, decides whether readiness should
change, changes it within a ceiling you set, and writes down what it decided
in a form a reviewer can check. The documents here cover how it behaves, what
it refuses to do, and how to run it.

The [repository README](../README.md) has the short version: architecture,
quickstart, cost and teardown.

## Start from your question

| If you want to know | Read |
| --- | --- |
| Is this safe to run in my account? | [security.md](security.md) for the controls, then [SECURITY.md](../SECURITY.md) for the threat model. |
| What will it decide, and when? | [decisions.md](decisions.md) has the decision table, the threshold arithmetic, the cooldown rules and the guard mode comparison. |
| How do I run it? | [getting-started.md](getting-started.md) takes you from a clone to a first decision, with no AWS account involved. |
| How do I wire in my own signal? | [adapters.md](adapters.md) covers the adapter modes and how to write a new one. |
| How do I operate it once it is deployed? | [operations.md](operations.md) covers metrics, alarms, the dead-letter queue, cost and teardown. |
| What does it not do? | [limitations.md](limitations.md). |
| How is it put together? | [architecture.md](architecture.md) has the two-plane split, the evaluation sequence, the trust boundaries and what guard mode does. |
| How do I extend the worker? | [src/poller/README.md](../src/poller/README.md) covers the code layout and the rules that keep it testable. |

## What each document covers

| Document | Contents | Written for |
| --- | --- | --- |
| [getting-started.md](getting-started.md) | Local verification, the first deployment, the first decision. | Someone about to try it. |
| [architecture.md](architecture.md) | The control plane and the execution plane, the evaluation sequence, the state machine, the failure paths, guard mode, the trust boundaries, where state lives. | Engineers and reviewers. |
| [decisions.md](decisions.md) | The decision table, spike and release thresholds, cooldown, approval modes, the capacity arithmetic. | Anyone whose capacity depends on the answer. |
| [security.md](security.md) | Encryption, audit integrity, least-privilege IAM, configuration integrity, the zero-PII property. | Security reviewers. |
| [operations.md](operations.md) | Metrics, alarms, triage, digest verification, cost, teardown under each Object Lock mode. | On-call and platform teams. |
| [adapters.md](adapters.md) | The three adapter modes, the normalised observation, writing your own adapter. | Anyone with a signal source. |
| [limitations.md](limitations.md) | Known limitations and deliberate non-goals. | Everyone, before they deploy. |

## Where the authority lives

These documents describe the module as it is today. When one of them disagrees
with the code, the code wins, and that is a bug worth reporting.

| Question | Authoritative source |
| --- | --- |
| What inputs exist and what they validate | [`variables.tf`](../variables.tf) |
| What the module produces | [`outputs.tf`](../outputs.tf) |
| How a decision is reached | [`src/poller/surge_guard/decision.py`](../src/poller/surge_guard/decision.py), whose docstring carries the same table as [decisions.md](decisions.md) |
| What a record must contain | `REQUIRED_RECORD_FIELDS` in [`models.py`](../src/poller/surge_guard/models.py), asserted by the test suite |

## Conventions

Diagrams live in [`diagrams/`](../diagrams/) as Mermaid source, and the
documents embed a rendered PNG of each one with a link back to its source
below it. Every diagram is written once, so the README and the architecture
document cannot drift apart. [`diagrams/README.md`](../diagrams/README.md)
explains how to regenerate them.

Inside a Mermaid node label, line breaks use `<br/>` and comparison operators
are escaped as `&lt;=`. GitHub's renderer prints a literal `\n` and truncates
a label at an unescaped `<`.
