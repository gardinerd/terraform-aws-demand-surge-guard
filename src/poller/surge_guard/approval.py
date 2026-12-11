# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
"""Applying a human approval to a pending readiness decision.

The worker raises an approval request when the policy is in approval mode and
the signal is spiking. This module closes that loop: it verifies that a
signed instruction refers to a request the worker itself raised, that the
sealed record behind it is untouched, and that the capacity it proposes is
still inside the policy's bounds. Only then does the setpoint move.

Three things have to hold before a capacity moves:

1. the instruction is signed with the approval secret, so an invocation
   without that secret cannot approve anything at all;
2. a pending request exists for that event id, it has not expired, and it has
   not already been answered;
3. the sealed audit record behind the request still hashes to the digest the
   request recorded when it was raised.

The blast radius of an approval is therefore narrow by construction. It can
apply one capacity that the module itself proposed, once, inside the policy's
own ceiling. It cannot raise the ceiling, cannot approve a capacity nobody
proposed, and cannot be replayed.

The signature is an HMAC-SHA256 over the event id, which is the same shape as
the relay adapter's response signature. One `openssl dgst` command produces
it.
"""

from __future__ import annotations

import hashlib
import hmac
from typing import Any

from .models import PendingApproval, SurgePolicy, WatchState

#: Reasons an approval can be refused. These appear in the log line and in
#: the response, so an operator can tell a stale request from a forged one.
APPROVAL_APPLIED = "approval_applied"
APPROVAL_DISABLED = "approval_disabled"
APPROVAL_INVALID_SIGNATURE = "invalid_signature"
APPROVAL_NO_PENDING_REQUEST = "no_pending_request"
APPROVAL_EXPIRED = "approval_expired"
APPROVAL_RECORD_MISMATCH = "record_mismatch"
APPROVAL_OUT_OF_BOUNDS = "out_of_bounds"
APPROVAL_ALREADY_ANSWERED = "already_answered"


def expected_signature(secret: str, event_id: str) -> str:
    """Hex HMAC-SHA256 of the event id under the approval secret."""
    return hmac.new(secret.encode("utf-8"), event_id.encode("utf-8"), hashlib.sha256).hexdigest()


def verify_signature(secret: str, event_id: str, provided: str | None) -> bool:
    """True when `provided` is the signature the module expects.

    The comparison is constant time, so a wrong signature does not leak how
    much of it was right.
    """
    if not provided:
        return False
    return hmac.compare_digest(provided.strip().lower(), expected_signature(secret, event_id))


def approval_payload(event_id: str, signature: str) -> dict[str, Any]:
    """The event body an approver invokes the worker with."""
    return {"approval": {"event_id": event_id, "signature": signature}}


def find_pending_approval(
    policy: SurgePolicy,
    load_state: Any,
    event_id: str,
) -> tuple[Any, WatchState, PendingApproval] | None:
    """Find the watchlist entry holding a pending approval for `event_id`.

    `load_state` is called as `load_state(policy_name, watch_name)` and returns
    a `WatchState`. The search covers every entry because the approver names
    the event, not the watch.
    """
    for entry in policy.watchlist:
        state = load_state(policy.name, entry.name)
        pending = state.pending_approval
        if pending is not None and pending.event_id == event_id:
            return entry, state, pending
    return None
