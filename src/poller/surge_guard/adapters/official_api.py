# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
"""OFFICIAL_API adapter.

Calls a configured regional trend endpoint. The credential, when there is one,
is resolved at runtime from Secrets Manager by the caller and handed in as a
string; it is never written to Terraform state, to an environment variable or
to a log line.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable

from ..models import Observation, WatchlistEntry, utcnow
from .base import SignalAdapter, normalise_payload
from .http_signal import DEFAULT_TIMEOUT_SECONDS, Opener, build_url, fetch_json, require_https


class OfficialApiAdapter(SignalAdapter):
    """Reads regional index series from an official trend API."""

    mode = "OFFICIAL_API"

    def __init__(
        self,
        endpoint: str,
        *,
        token: str | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        opener: Opener,
        clock: Callable[[], dt.datetime] = utcnow,
    ) -> None:
        self._endpoint = require_https(endpoint)
        self._token = token
        self._timeout = timeout
        self._opener = opener
        self._clock = clock

    def fetch(self, entry: WatchlistEntry) -> Observation:
        url = build_url(
            self._endpoint,
            {
                "q": ",".join(entry.keywords),
                "geo": entry.geo,
                "window": entry.window,
            },
        )
        headers = {"Authorization": f"Bearer {self._token}"} if self._token else {}
        payload, _body, _headers = fetch_json(url, headers=headers, timeout=self._timeout, opener=self._opener)
        return normalise_payload(
            payload,
            entry,
            mode=self.mode,
            source=f"official_api:{entry.geo}:{entry.window}",
            clock=self._clock,
        )
