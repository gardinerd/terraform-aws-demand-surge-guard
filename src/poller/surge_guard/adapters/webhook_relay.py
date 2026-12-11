# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
"""WEBHOOK_RELAY adapter.

Reads normalised payloads from an internal relay that owns the upstream quota
and credentials. When a shared secret is configured the relay must sign the
response body with HMAC-SHA256 and send the hex digest in `X-Signature`; an
unsigned or wrongly signed body is a permanent failure, because retrying it
would not make it trustworthy.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
from collections.abc import Callable

from ..errors import PermanentSignalError
from ..models import Observation, WatchlistEntry, utcnow
from .base import SignalAdapter, normalise_payload
from .http_signal import DEFAULT_TIMEOUT_SECONDS, Opener, build_url, fetch_json, require_https

SIGNATURE_HEADER = "x-signature"


def expected_signature(secret: str, body: bytes) -> str:
    """Hex HMAC-SHA256 of `body` under `secret`."""
    return hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


class WebhookRelayAdapter(SignalAdapter):
    """Reads index observations from an internal relay endpoint."""

    mode = "WEBHOOK_RELAY"

    def __init__(
        self,
        endpoint: str,
        *,
        hmac_secret: str | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        opener: Opener,
        clock: Callable[[], dt.datetime] = utcnow,
    ) -> None:
        self._endpoint = require_https(endpoint)
        self._hmac_secret = hmac_secret
        self._timeout = timeout
        self._opener = opener
        self._clock = clock

    def fetch(self, entry: WatchlistEntry) -> Observation:
        url = build_url(
            self._endpoint,
            {
                "name": entry.name,
                "geo": entry.geo,
                "window": entry.window,
            },
        )
        payload, body, headers = fetch_json(url, headers={}, timeout=self._timeout, opener=self._opener)

        if self._hmac_secret:
            provided = headers.get(SIGNATURE_HEADER, "")
            if not provided:
                raise PermanentSignalError("relay response is missing the X-Signature header")
            if not hmac.compare_digest(provided.strip().lower(), expected_signature(self._hmac_secret, body)):
                raise PermanentSignalError("relay response signature did not verify")

        return normalise_payload(
            payload,
            entry,
            mode=self.mode,
            source=f"webhook_relay:{entry.geo}:{entry.window}",
            clock=self._clock,
        )
