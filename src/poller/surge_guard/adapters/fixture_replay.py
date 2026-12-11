# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
"""FIXTURE_REPLAY adapter.

Reads a deterministic JSON bundle from the deployment package. This is what
makes the whole system verifiable with no cloud spend and no external API
quota, and it doubles as the drill mode for disaster-recovery
rehearsals: replay a known catastrophe-week bundle and confirm the control
plane still produces the decisions and audit records you expect.

Fixture format:

    {
      "schema_version": "1.0",
      "description": "...",
      "observations": [
        {"name": "cat_hail_flood", "series": [31, 29, 34, 88]},
        {"name": "other", "current_index": 12, "baseline_index": 30},
        {"name": "broken", "error": "transient", "message": "upstream 503"}
      ]
    }
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from ..errors import ConfigurationError, PermanentSignalError, TransientSignalError
from ..models import Observation, WatchlistEntry, utcnow
from .base import SignalAdapter, normalise_payload

ERROR_KINDS = {"transient": TransientSignalError, "permanent": PermanentSignalError}


class FixtureReplayAdapter(SignalAdapter):
    """Replays observations from a JSON bundle on disk."""

    mode = "FIXTURE_REPLAY"

    def __init__(self, fixture_path: str | Path, *, clock: Callable[[], dt.datetime] = utcnow) -> None:
        self._path = Path(fixture_path)
        self._clock = clock
        self._bundle: dict[str, Any] | None = None

    @property
    def path(self) -> Path:
        return self._path

    def _load(self) -> dict[str, Any]:
        if self._bundle is not None:
            return self._bundle
        try:
            raw = self._path.read_text(encoding="utf-8")
        except OSError as exc:
            raise ConfigurationError(f"fixture bundle '{self._path}' could not be read: {exc}") from exc
        try:
            bundle = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ConfigurationError(f"fixture bundle '{self._path}' is not valid JSON: {exc}") from exc
        if not isinstance(bundle, Mapping) or not isinstance(bundle.get("observations"), list):
            raise ConfigurationError(f"fixture bundle '{self._path}' must contain an 'observations' list")
        self._bundle = dict(bundle)
        return self._bundle

    def _observation_for(self, name: str) -> Mapping[str, Any]:
        bundle = self._load()
        for item in bundle["observations"]:
            if isinstance(item, Mapping) and str(item.get("name")) == name:
                return item
        raise PermanentSignalError(f"fixture bundle '{self._path.name}' has no observation for watch '{name}'")

    def fetch(self, entry: WatchlistEntry) -> Observation:
        payload = self._observation_for(entry.name)
        kind = payload.get("error")
        if kind:
            error_cls = ERROR_KINDS.get(str(kind))
            if error_cls is None:
                raise ConfigurationError(f"fixture observation '{entry.name}' declares unknown error kind '{kind}'")
            raise error_cls(str(payload.get("message") or f"simulated {kind} failure for '{entry.name}'"))
        return normalise_payload(
            payload,
            entry,
            mode=self.mode,
            source=f"fixture:{self._path.name}",
            clock=self._clock,
        )
