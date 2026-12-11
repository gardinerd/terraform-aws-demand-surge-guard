# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
"""Error taxonomy.

The split that matters is transient versus permanent: transient errors are
retried with jittered backoff, permanent ones are not. Everything else is a
configuration problem, which fails closed before any readiness action.
"""

from __future__ import annotations


class SurgeGuardError(Exception):
    """Base class for every error raised by this package."""


class ConfigurationError(SurgeGuardError):
    """Configuration is missing, malformed or internally inconsistent."""


class SignalError(SurgeGuardError):
    """A signal could not be obtained or normalised."""


class TransientSignalError(SignalError):
    """Retryable signal failure, for example HTTP 429 or 5xx, or a timeout."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class PermanentSignalError(SignalError):
    """Non-retryable signal failure, for example HTTP 404 or a bad payload."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class TargetError(SurgeGuardError):
    """A readiness target rejected a bounded capacity change."""


class TransientTargetError(TargetError):
    """Retryable readiness target failure, for example throttling."""


class GuardrailViolation(SurgeGuardError):
    """A computed action would breach a hard guardrail. Never surfaced to a
    caller in normal operation: the decision engine clamps first and this is
    the last line of defence if a future change breaks that invariant."""
