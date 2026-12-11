# SPDX-FileCopyrightText: 2026 Daniel Gardiner
# SPDX-License-Identifier: Apache-2.0
"""Canonical serialisation and digests.

Audit integrity depends on two parties computing the same bytes for the same
record, so the canonical form is fixed here and nowhere else:

* UTF-8, no BOM
* object keys sorted lexicographically at every depth
* no insignificant whitespace
* NaN and Infinity rejected, because they are not valid JSON
* floats rounded to FLOAT_PRECISION decimal places before serialisation

The last rule is what keeps a digest reproducible across architectures: a
ratio computed as 88/34 must serialise identically on arm64 and x86_64.

The identifier published in every envelope is derived from the precision
constant rather than written beside it, so the two cannot drift apart. Change
``FLOAT_PRECISION`` and the published identifier changes with it, which is
what tells a reader holding an old record that the recipe moved.
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
from typing import Any

#: Decimal places a float is rounded to before serialisation.
FLOAT_PRECISION = 6

#: Published identifier for the canonical form. Derived, never hand-written.
CANONICAL_FORM = f"json-sorted-keys-compact-utf8-float{FLOAT_PRECISION}"

#: The same rules in words, for a reader who has to reimplement them.
CANONICAL_FORM_RULES = (
    "utf-8-without-bom;"
    "object-keys-sorted-lexicographically-at-every-depth;"
    "no-insignificant-whitespace;"
    f"floats-rounded-to-{FLOAT_PRECISION}-decimal-places-and-whole-floats-collapsed-to-integers;"
    "nan-and-infinity-rejected"
)

DIGEST_ALGORITHM = "SHA-256"


def normalise(value: Any) -> Any:
    """Return `value` with every float rounded to the canonical precision."""
    if isinstance(value, bool):
        return value
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            raise ValueError("NaN and Infinity cannot be represented canonically")
        rounded = round(value, FLOAT_PRECISION)
        # Collapse -0.0 and whole floats so 2.0 and 2 digest identically.
        if rounded == int(rounded):
            return int(rounded)
        return rounded
    if isinstance(value, dict):
        return {str(k): normalise(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [normalise(v) for v in value]
    return value


def canonical_json(payload: Any) -> str:
    """Serialise `payload` to its canonical JSON string."""
    return json.dumps(
        normalise(payload),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def canonical_bytes(payload: Any) -> bytes:
    """Serialise `payload` to its canonical UTF-8 bytes."""
    return canonical_json(payload).encode("utf-8")


def sha256_hex(payload: Any) -> str:
    """Hex SHA-256 digest of the canonical bytes of `payload`."""
    return hashlib.sha256(canonical_bytes(payload)).hexdigest()


def sha256_b64_of_bytes(raw: bytes) -> str:
    """Base64 SHA-256 digest of `raw`, in the form S3 expects for ChecksumSHA256."""
    return base64.b64encode(hashlib.sha256(raw).digest()).decode("ascii")
