# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
"""In-memory test doubles for the AWS and HTTP collaborators.

These live in the package rather than in the test tree for two reasons: the
local CLI uses them to run a real evaluation cycle with no cloud account, and
anyone extending the worker gets the same doubles the shipped tests use. They
raise errors in the shape botocore does, so the production error-handling paths
(`is_not_found`, `is_throttle`) are the ones under test.
"""

from __future__ import annotations

import datetime as dt
import io
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from .models import from_iso8601


class FakeClientError(Exception):
    """Mimics botocore.exceptions.ClientError closely enough for our handling."""

    def __init__(self, code: str, message: str = "", status: int = 400) -> None:
        super().__init__(f"{code}: {message}")
        self.response = {
            "Error": {"Code": code, "Message": message},
            "ResponseMetadata": {"HTTPStatusCode": status},
        }


class FakeS3:
    """Minimal object store that records every request it is given."""

    def __init__(self) -> None:
        self.objects: dict[str, dict[str, Any]] = {}
        self.put_requests: list[dict[str, Any]] = []
        self.fail_put_with: Exception | None = None

    def put_object(self, **request: Any) -> dict[str, Any]:
        if self.fail_put_with is not None:
            raise self.fail_put_with
        self.put_requests.append(dict(request))
        self.objects[request["Key"]] = dict(request)
        return {"ETag": '"fake"', "ServerSideEncryption": request.get("ServerSideEncryption")}

    def get_object(self, *, Bucket: str, Key: str, **_: Any) -> dict[str, Any]:  # noqa: N803 - boto3 casing
        if Key not in self.objects:
            raise FakeClientError("NoSuchKey", f"{Bucket}/{Key}", status=404)
        body = self.objects[Key]["Body"]
        if isinstance(body, str):
            body = body.encode("utf-8")
        return {"Body": io.BytesIO(body)}

    def body_for(self, key: str) -> bytes:
        body = self.objects[key]["Body"]
        return body if isinstance(body, bytes) else str(body).encode("utf-8")

    def keys_with_prefix(self, prefix: str) -> list[str]:
        return sorted(key for key in self.objects if key.startswith(prefix))


class FakeSNS:
    """Captures published messages."""

    def __init__(self) -> None:
        self.published: list[dict[str, Any]] = []

    def publish(self, **request: Any) -> dict[str, Any]:
        self.published.append(dict(request))
        return {"MessageId": f"fake-message-{len(self.published)}"}


class FakeSQS:
    """Captures dead-lettered payloads."""

    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []

    def send_message(self, **request: Any) -> dict[str, Any]:
        self.messages.append(dict(request))
        return {"MessageId": f"fake-dlq-{len(self.messages)}"}


class FakeSSM:
    """Parameter store with the absence semantics the worker relies on."""

    def __init__(self, parameters: Mapping[str, str] | None = None) -> None:
        self.parameters: dict[str, str] = dict(parameters or {})
        self.put_requests: list[dict[str, Any]] = []
        self.fail_put_with: Exception | None = None

    def get_parameter(self, *, Name: str, **_: Any) -> dict[str, Any]:  # noqa: N803 - boto3 casing
        if Name not in self.parameters:
            raise FakeClientError("ParameterNotFound", Name, status=400)
        return {"Parameter": {"Name": Name, "Value": self.parameters[Name], "Type": "String"}}

    def put_parameter(self, **request: Any) -> dict[str, Any]:
        if self.fail_put_with is not None:
            raise self.fail_put_with
        self.put_requests.append(dict(request))
        self.parameters[request["Name"]] = str(request["Value"])
        return {"Version": len(self.put_requests)}


class FakeSecretsManager:
    """Returns a fixed secret string."""

    def __init__(self, secrets: Mapping[str, str] | None = None) -> None:
        self.secrets: dict[str, str] = dict(secrets or {})

    def get_secret_value(self, *, SecretId: str) -> dict[str, Any]:  # noqa: N803 - boto3 casing
        if SecretId not in self.secrets:
            raise FakeClientError("ResourceNotFoundException", SecretId, status=400)
        return {"SecretString": self.secrets[SecretId]}


class FakeApplicationAutoScaling:
    """Records scalable target registrations, and can be read back.

    The guard reads the target before it touches it, so the double has to
    hold the registered target rather than only recording the calls. It can
    also be scripted to fail, to omit its capacity bounds, or to report a
    scaling policy that belongs to something else.
    """

    def __init__(self) -> None:
        self.registrations: list[dict[str, Any]] = []
        self.fail_with: Exception | None = None
        self.describe_fail_with: Exception | None = None
        self.scaling_policies: list[dict[str, Any]] = []
        self.target: dict[str, Any] | None = None
        self.malformed = False

    def register_scalable_target(self, **request: Any) -> dict[str, Any]:
        if self.fail_with is not None:
            raise self.fail_with
        self.registrations.append(dict(request))
        self.target = {
            "ServiceNamespace": request["ServiceNamespace"],
            "ResourceId": request["ResourceId"],
            "ScalableDimension": request["ScalableDimension"],
            "MinCapacity": request["MinCapacity"],
            "MaxCapacity": request["MaxCapacity"],
        }
        return {}

    def describe_scalable_targets(self, **request: Any) -> dict[str, Any]:
        if self.describe_fail_with is not None:
            raise self.describe_fail_with
        if self.target is None:
            return {"ScalableTargets": []}
        target = dict(self.target)
        if self.malformed:
            target.pop("MaxCapacity", None)
        return {"ScalableTargets": [target]}

    def describe_scaling_policies(self, **request: Any) -> dict[str, Any]:
        if self.describe_fail_with is not None:
            raise self.describe_fail_with
        return {"ScalingPolicies": [dict(policy) for policy in self.scaling_policies]}


class FakeHttpResponse:
    """Context-manager response with the surface `fetch_json` touches."""

    def __init__(self, body: bytes | str, *, headers: Mapping[str, str] | None = None, status: int = 200) -> None:
        self._body = body.encode("utf-8") if isinstance(body, str) else body
        self.headers = dict(headers or {})
        self.status = status

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> FakeHttpResponse:
        return self

    def __exit__(self, *_: Any) -> bool:
        return False


def fake_opener(
    responses: Sequence[Any],
    *,
    requests: list[Any] | None = None,
) -> Callable[..., Any]:
    """Opener that yields `responses` in order, raising any that are exceptions.

    Lets a test script a 429, then a 500, then a success and assert the retry
    arithmetic in between.
    """
    queue = list(responses)
    sink = requests if requests is not None else []

    def _open(request: Any, timeout: float | None = None) -> Any:
        sink.append({"url": getattr(request, "full_url", str(request)), "timeout": timeout})
        if not queue:
            raise AssertionError("fake_opener ran out of scripted responses")
        nxt = queue.pop(0)
        if isinstance(nxt, BaseException):
            raise nxt
        return nxt

    return _open


def frozen_clock(moment: str | dt.datetime) -> Callable[[], dt.datetime]:
    """Clock that always returns `moment`."""
    fixed = from_iso8601(moment) if isinstance(moment, str) else moment

    def _now() -> dt.datetime:
        return fixed

    return _now


def stepping_clock(moments: Iterable[str | dt.datetime]) -> Callable[[], dt.datetime]:
    """Clock that advances through `moments`, repeating the last one."""
    values = [from_iso8601(m) if isinstance(m, str) else m for m in moments]
    if not values:
        raise ValueError("stepping_clock needs at least one moment")
    cursor = {"index": 0}

    def _now() -> dt.datetime:
        index = min(cursor["index"], len(values) - 1)
        cursor["index"] += 1
        return values[index]

    return _now


def collecting_sleep() -> tuple[Callable[[float], None], list[float]]:
    """A `sleep` that records its delays instead of spending them."""
    recorded: list[float] = []

    def _sleep(seconds: float) -> None:
        recorded.append(seconds)

    return _sleep, recorded
