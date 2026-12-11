# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
"""Signal adapters.

Adding a mode means adding a class here and a case in `build_adapter`. No
Terraform resource definition changes. That is the point of the adapter
contract: the control plane does not know or care where the signal comes from.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from pathlib import Path

from ..errors import ConfigurationError
from ..models import ADAPTER_MODES, utcnow
from .base import SignalAdapter, normalise_payload
from .fixture_replay import FixtureReplayAdapter
from .http_signal import DEFAULT_TIMEOUT_SECONDS, Opener, build_https_opener
from .official_api import OfficialApiAdapter
from .webhook_relay import WebhookRelayAdapter

__all__ = [
    "FixtureReplayAdapter",
    "OfficialApiAdapter",
    "SignalAdapter",
    "WebhookRelayAdapter",
    "build_adapter",
    "normalise_payload",
]


def build_adapter(
    *,
    mode: str,
    package_root: str | Path,
    fixture_file: str | None = None,
    endpoint: str | None = None,
    secret: str | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    opener: Opener | None = None,
    clock: Callable[[], dt.datetime] = utcnow,
) -> SignalAdapter:
    """Construct the adapter named by `mode`.

    `package_root` anchors fixture paths so that the same configuration works
    inside a Lambda package, in a container and on a developer's machine.
    """
    if mode not in ADAPTER_MODES:
        raise ConfigurationError(f"adapter_mode must be one of {ADAPTER_MODES}, got '{mode}'")

    if mode == "FIXTURE_REPLAY":
        if not fixture_file:
            raise ConfigurationError("FIXTURE_REPLAY requires a fixture file path")
        candidate = Path(fixture_file)
        resolved = candidate if candidate.is_absolute() else Path(package_root) / candidate
        return FixtureReplayAdapter(resolved, clock=clock)

    if not endpoint:
        raise ConfigurationError(f"{mode} requires a signal endpoint")
    resolved_opener = opener if opener is not None else build_https_opener()

    if mode == "OFFICIAL_API":
        return OfficialApiAdapter(endpoint, token=secret, timeout=timeout, opener=resolved_opener, clock=clock)
    return WebhookRelayAdapter(endpoint, hmac_secret=secret, timeout=timeout, opener=resolved_opener, clock=clock)
