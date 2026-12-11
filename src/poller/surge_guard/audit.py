# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
"""Immutable audit trail writer.

Every evaluation produces one object in the Object Lock protected bucket. The
object is an envelope: the record, plus the SHA-256 digest of its canonical
form and a statement of how that digest was computed. An auditor can therefore
re-derive the digest from the record alone, years later, without this code.

Object Lock retention is applied by the bucket's default retention rule rather
than per request, so the worker never needs `s3:PutObjectRetention`.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from .aws import is_not_found
from .canonical import (
    CANONICAL_FORM,
    CANONICAL_FORM_RULES,
    DIGEST_ALGORITHM,
    canonical_bytes,
    sha256_b64_of_bytes,
    sha256_hex,
)

ENVELOPE_VERSION = "1.0"


def build_envelope(record: Mapping[str, Any]) -> dict[str, Any]:
    """Wrap `record` with its digest and the recipe for reproducing it.

    The recipe travels with the record in two forms: an identifier, which is
    derived from the implementation so it cannot drift from it, and the same
    rules in words, so a reader never has to guess what the identifier means.
    """
    return {
        "envelope_version": ENVELOPE_VERSION,
        "schema_version": record.get("schema_version"),
        "digest_algorithm": DIGEST_ALGORITHM,
        "canonical_form": CANONICAL_FORM,
        "canonical_form_rules": CANONICAL_FORM_RULES,
        "sha256": sha256_hex(record),
        "record": dict(record),
    }


def verify_envelope(envelope: Mapping[str, Any]) -> bool:
    """Recompute the digest of `envelope["record"]` and compare it."""
    record = envelope.get("record")
    if not isinstance(record, Mapping):
        return False
    return sha256_hex(record) == envelope.get("sha256")


def audit_object_key(prefix: str, record: Mapping[str, Any]) -> str:
    """Hive-style key so Athena or Glue can partition the trail directly."""
    evaluated_at = str(record.get("evaluated_at_utc") or "")
    date_part = evaluated_at[:10] if len(evaluated_at) >= 10 else "0000-00-00"
    year, month, day = (date_part.split("-") + ["00", "00"])[:3]
    return "/".join(
        [
            prefix.strip("/"),
            f"vertical={record.get('vertical')}",
            f"environment={record.get('environment')}",
            f"year={year}",
            f"month={month}",
            f"day={day}",
            f"{record.get('event_id')}.json",
        ]
    )


class AuditWriter:
    """Writes digest-sealed audit records to S3."""

    def __init__(self, s3_client: Any, *, bucket: str, prefix: str = "audit", kms_key_arn: str | None = None) -> None:
        self._s3 = s3_client
        self._bucket = bucket
        self._prefix = prefix
        self._kms_key_arn = kms_key_arn

    @property
    def bucket(self) -> str:
        return self._bucket

    def write(self, record: Mapping[str, Any]) -> dict[str, Any]:
        """Persist `record` and return where it went and what it hashes to."""
        envelope = build_envelope(record)
        body = canonical_bytes(envelope)
        key = audit_object_key(self._prefix, record)
        request: dict[str, Any] = {
            "Bucket": self._bucket,
            "Key": key,
            "Body": body,
            "ContentType": "application/json",
            "ChecksumSHA256": sha256_b64_of_bytes(body),
            "Metadata": {
                "record-sha256": envelope["sha256"],
                "decision": str(record.get("decision")),
                "event-id": str(record.get("event_id")),
                "schema-version": str(record.get("schema_version")),
            },
        }
        if self._kms_key_arn:
            request["ServerSideEncryption"] = "aws:kms"
            request["SSEKMSKeyId"] = self._kms_key_arn
        self._s3.put_object(**request)
        return {"bucket": self._bucket, "key": key, "sha256": envelope["sha256"], "bytes": len(body)}

    def read(self, key: str) -> dict[str, Any] | None:
        """Read a sealed envelope back, or None when the key holds nothing.

        The approval path uses this to check that the record behind a pending
        request is still the record that was written when the request was
        raised.
        """
        try:
            response = self._s3.get_object(Bucket=self._bucket, Key=key)
        except Exception as exc:  # noqa: BLE001 - re-raised unless it is a miss
            if is_not_found(exc):
                return None
            raise
        body = response["Body"].read()
        if isinstance(body, bytes):
            body = body.decode("utf-8")
        return json.loads(body)
