# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
"""Decision state, stored beside the audit trail.

Cooldown windows and the circuit-breaker counter have to survive between
invocations. They live in the same versioned, Object Lock protected bucket as
the audit records, under a separate prefix, which has two consequences worth
knowing:

* every state write creates a new object version rather than replacing one, so
  the history of cooldown decisions is itself auditable;
* those versions accumulate, which is why audit.tf expires non-current
  versions once their retention has elapsed.

A missing state object is not an error. It is the expected state the first time
a watchlist entry is evaluated.
"""

from __future__ import annotations

import json
from typing import Any

from .aws import is_not_found
from .models import WatchState


def state_object_key(prefix: str, policy_name: str, watch_name: str) -> str:
    return f"{prefix.strip('/')}/policy={policy_name}/{watch_name}.json"


class StateStore:
    """Loads and persists `WatchState` for each watchlist entry."""

    def __init__(self, s3_client: Any, *, bucket: str, prefix: str = "state", kms_key_arn: str | None = None) -> None:
        self._s3 = s3_client
        self._bucket = bucket
        self._prefix = prefix
        self._kms_key_arn = kms_key_arn

    def load(self, policy_name: str, watch_name: str) -> WatchState:
        key = state_object_key(self._prefix, policy_name, watch_name)
        try:
            response = self._s3.get_object(Bucket=self._bucket, Key=key)
        except Exception as exc:  # noqa: BLE001 - re-raised unless it is a miss
            if is_not_found(exc):
                return WatchState()
            raise
        body = response["Body"].read()
        if isinstance(body, bytes):
            body = body.decode("utf-8")
        return WatchState.from_mapping(json.loads(body))

    def save(self, policy_name: str, watch_name: str, state: WatchState) -> str:
        key = state_object_key(self._prefix, policy_name, watch_name)
        body = json.dumps(state.to_mapping(), sort_keys=True, separators=(",", ":")).encode("utf-8")
        request: dict[str, Any] = {
            "Bucket": self._bucket,
            "Key": key,
            "Body": body,
            "ContentType": "application/json",
        }
        if self._kms_key_arn:
            request["ServerSideEncryption"] = "aws:kms"
            request["SSEKMSKeyId"] = self._kms_key_arn
        self._s3.put_object(**request)
        return key
