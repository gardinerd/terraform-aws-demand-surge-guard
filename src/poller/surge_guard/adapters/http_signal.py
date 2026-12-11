# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
"""Shared HTTP plumbing for the two network adapters.

TLS 1.2 is the floor, set on the SSL context rather than hoped for. Status
codes are mapped to the transient/permanent split that `retry_call` depends
on: 408, 425, 429 and 5xx are worth retrying, everything else in the 4xx range
is a bug in the request or the credential and must not burn the retry budget.
"""

from __future__ import annotations

import json
import ssl
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any

from ..errors import PermanentSignalError, TransientSignalError

DEFAULT_TIMEOUT_SECONDS = 5.0
RETRYABLE_STATUSES = frozenset({408, 425, 429, 500, 502, 503, 504, 507, 509})
USER_AGENT = "terraform-aws-demand-surge-guard/0.1 (+https://github.com/)"

#: A callable with the shape of `urllib.request.OpenerDirector.open`.
Opener = Callable[..., Any]


def build_https_opener() -> Opener:  # pragma: no cover - exercised only with a live endpoint
    """Opener that refuses anything below TLS 1.2 and will not follow redirects
    to a different scheme."""
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED
    return urllib.request.build_opener(urllib.request.HTTPSHandler(context=context)).open


def require_https(url: str) -> str:
    """Reject any endpoint that is not HTTPS before a request is made."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https":
        raise PermanentSignalError(f"signal endpoint must use https, got '{parsed.scheme or 'none'}'")
    if not parsed.netloc:
        raise PermanentSignalError("signal endpoint has no host")
    return url


def build_url(endpoint: str, params: Mapping[str, Any]) -> str:
    """Append `params` to `endpoint`, preserving any query it already carries."""
    require_https(endpoint)
    parsed = urllib.parse.urlsplit(endpoint)
    merged = dict(urllib.parse.parse_qsl(parsed.query, keep_blank_values=True))
    merged.update({key: str(value) for key, value in params.items() if value is not None})
    return urllib.parse.urlunsplit(parsed._replace(query=urllib.parse.urlencode(merged, doseq=True)))


def fetch_json(
    url: str,
    *,
    headers: Mapping[str, str],
    timeout: float,
    opener: Opener,
) -> tuple[Mapping[str, Any], bytes, Mapping[str, str]]:
    """GET `url` and decode a JSON object, mapping failures to the error split.

    Returns the decoded payload, the raw body (needed for signature checks) and
    the response headers.
    """
    request = urllib.request.Request(url, method="GET")
    for name, value in {"Accept": "application/json", "User-Agent": USER_AGENT, **dict(headers)}.items():
        request.add_header(name, value)

    try:
        with opener(request, timeout=timeout) as response:
            body = response.read()
            response_headers = {str(k).lower(): str(v) for k, v in dict(getattr(response, "headers", {}) or {}).items()}
    except urllib.error.HTTPError as exc:  # HTTPError is a subclass of URLError
        status = int(getattr(exc, "code", 0) or 0)
        detail = f"signal endpoint returned HTTP {status}"
        if status in RETRYABLE_STATUSES:
            raise TransientSignalError(detail, status=status) from exc
        raise PermanentSignalError(detail, status=status) from exc
    except urllib.error.URLError as exc:
        raise TransientSignalError(f"signal endpoint unreachable: {exc.reason}") from exc
    except TimeoutError as exc:
        raise TransientSignalError("signal endpoint timed out") from exc

    if isinstance(body, str):
        body = body.encode("utf-8")
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PermanentSignalError("signal endpoint returned a body that is not JSON") from exc
    if not isinstance(payload, Mapping):
        raise PermanentSignalError("signal endpoint returned JSON that is not an object")
    return payload, body, response_headers
