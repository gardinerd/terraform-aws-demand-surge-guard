# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
"""Lazy AWS client construction and client-error helpers.

boto3 is imported inside the factory, not at module scope. That keeps the test
suite free of the SDK and of any credential lookup: nothing in the decision,
audit or adapter path needs it.
"""

from __future__ import annotations

from typing import Any

#: Error codes S3 and SSM use for "this object does not exist yet", which is
#: the normal state on the first evaluation of a new watchlist entry.
NOT_FOUND_CODES = frozenset(
    {
        "404",
        "NoSuchKey",
        "NoSuchBucket",
        "NotFound",
        "ParameterNotFound",
        "ResourceNotFoundException",
    }
)

#: Codes worth retrying when talking to a readiness target or the audit trail.
THROTTLE_CODES = frozenset(
    {
        "ThrottlingException",
        "Throttling",
        "TooManyRequestsException",
        "RequestLimitExceeded",
        "SlowDown",
        "ServiceUnavailable",
        "InternalError",
        "InternalFailure",
        "RequestThrottled",
    }
)


def error_code(exc: BaseException) -> str | None:
    """Best-effort AWS error code for `exc`, or None if it is not an API error."""
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        error = response.get("Error")
        if isinstance(error, dict):
            code = error.get("Code")
            if code is not None:
                return str(code)
        status = response.get("ResponseMetadata")
        if isinstance(status, dict) and status.get("HTTPStatusCode") is not None:
            return str(status["HTTPStatusCode"])
    code = getattr(exc, "code", None)
    return None if code is None else str(code)


def is_not_found(exc: BaseException) -> bool:
    """True when `exc` reports a missing object, key or parameter."""
    return error_code(exc) in NOT_FOUND_CODES


def is_throttle(exc: BaseException) -> bool:
    """True when `exc` reports throttling or a retryable server-side fault."""
    return error_code(exc) in THROTTLE_CODES


def build_client(service: str, **kwargs: Any) -> Any:  # pragma: no cover - needs boto3
    """Create a boto3 client with conservative, explicit retry behaviour."""
    import boto3  # imported lazily on purpose
    from botocore.config import Config

    config = Config(
        retries={"max_attempts": 3, "mode": "standard"},
        connect_timeout=3,
        read_timeout=10,
        user_agent_extra="terraform-aws-demand-surge-guard",
    )
    return boto3.client(service, config=config, **kwargs)
