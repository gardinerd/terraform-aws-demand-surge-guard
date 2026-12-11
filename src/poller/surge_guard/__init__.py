# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
"""Execution plane for terraform-aws-demand-surge-guard.

The worker is deliberately boring: it reads a resolved policy, asks a signal
adapter for one observation per watchlist entry, runs a deterministic decision
function, writes an immutable audit record and only then -- if the policy
allows it -- applies a bounded readiness change.

Nothing in this package reaches for a global AWS client at import time. Every
collaborator is injected, which is what makes the whole decision path testable
with no cloud credentials and no network.
"""

__all__ = ["__version__"]

__version__ = "0.1.0"
