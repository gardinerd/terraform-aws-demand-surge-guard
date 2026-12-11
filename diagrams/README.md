<!--
SPDX-FileCopyrightText: 2026 Daniel Gardiner
SPDX-License-Identifier: Apache-2.0
-->

![terraform-aws-demand-surge-guard: a demand surge guard for bounded, auditable AWS surge readiness](../terraform-aws-demand-surge-guard.jpg)

# Diagrams

Every diagram in this repository is written once, here, as Mermaid source, and
rendered to a PNG that the documentation embeds. The source is the thing you
edit; the PNG is a build artefact that is committed so that GitHub renders the
same picture for everyone without asking the reader to run anything.

| Source | Shows | Used in |
| --- | --- | --- |
| [`system-architecture.mmd`](system-architecture.mmd) | The Terraform control plane and the AWS runtime plane | `README.md`, [`docs/architecture.md`](../docs/architecture.md) |
| [`control-plane-execution-plane.mmd`](control-plane-execution-plane.mmd) | What each plane may do | [`docs/architecture.md`](../docs/architecture.md) |
| [`evaluation-sequence.mmd`](evaluation-sequence.mmd) | One evaluation, end to end | [`docs/architecture.md`](../docs/architecture.md) |
| [`decision-state-machine.mmd`](decision-state-machine.mmd) | The states a watchlist entry can be in | [`docs/architecture.md`](../docs/architecture.md) |
| [`failure-paths.mmd`](failure-paths.mmd) | Retries, the dead-letter queue and the circuit breaker | [`docs/architecture.md`](../docs/architecture.md) |
| [`guard-mode.mmd`](guard-mode.mmd) | What the guard checks each cycle, and every path on which it refuses to act | [`docs/architecture.md`](../docs/architecture.md) |
| [`security-boundaries.mmd`](security-boundaries.mmd) | Trust zones and the execution identity | [`docs/architecture.md`](../docs/architecture.md) |
| [`audit-record-lifecycle.mmd`](audit-record-lifecycle.mmd) | From an evaluation to a sealed record | [`docs/architecture.md`](../docs/architecture.md) |

## Regenerating the PNGs

```bash
make diagrams
```

That target runs `mmdc` from `@mermaid-js/mermaid-cli` over every `.mmd` file
in this directory and writes a PNG next to it, using
[`mermaid.config.json`](mermaid.config.json) for the theme and the
`useMaxWidth` settings. It needs Node and network access the first time,
because `npx` fetches the package.

To render one diagram by hand:

```bash
npx -y @mermaid-js/mermaid-cli \
  -i diagrams/system-architecture.mmd \
  -o diagrams/system-architecture.png \
  -c diagrams/mermaid.config.json \
  -b white -s 2
```

## Rules for the source

- Use `<br/>` for line breaks inside a node label. GitHub's renderer prints a
  literal `\n` rather than breaking the line.
- Escape comparison operators in labels as HTML entities, `&lt;=`. An
  unescaped `<` truncates the label.
- Keep node identifiers SCREAMING_SNAKE_CASE and stable. Labels can be reworded
  without renaming an identifier, which keeps the diff small.
- Comments use `%%` and must carry text on the line. A bare `%%` line makes
  Mermaid's parser swallow the diagram type that follows it, and the file
  fails to render. The SPDX header at the top of each source is a `%%` comment
  for that reason.
- Name a subgraph after a plane or a trust zone, never a product.
- Keep every diagram reproducible from the prose around it. A diagram is not
  allowed to be the only place a behaviour is documented.

When you change a `.mmd` file, run `make diagrams` and commit the PNG with it.
