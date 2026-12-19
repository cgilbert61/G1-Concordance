"""RFC 8785 JSON Canonicalization Scheme (JCS) implementation.

Pure-Python canonical JSON serializer ensuring deterministic byte output for
Ed25519 signing and No-AI mode reproducibility.
"""

from __future__ import annotations

import json
import math
from typing import Any


def _utf16_sort_key(key: str) -> bytes:
    """Sort object property names by UTF-16BE code units per RFC 8785 §3.2.3."""
    return key.encode("utf-16-be")


def _serialize_number(value: int | float) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if math.isnan(value) or math.isinf(value):
        raise ValueError("RFC 8785 JCS forbids NaN and Infinity numbers")
    if value == 0.0:
        return "0"
    # Python repr produces shortest round-trip IEEE-754 decimal representation
    if value.is_integer() and abs(value) < 1e21:
        return str(int(value))
    formatted = repr(value)
    return formatted.replace("e+0", "e+").replace("e-0", "e-")


def _serialize_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _canonicalize(obj: Any) -> str:
    if obj is None:
        return "null"
    if isinstance(obj, bool):
        return "true" if obj else "false"
    if isinstance(obj, (int, float)):
        return _serialize_number(obj)
    if isinstance(obj, str):
        return _serialize_string(obj)
    if isinstance(obj, (list, tuple)):
        return "[" + ",".join(_canonicalize(item) for item in obj) + "]"
    if isinstance(obj, dict):
        keys = sorted(obj.keys(), key=_utf16_sort_key)
        parts = [f"{_serialize_string(str(k))}:{_canonicalize(obj[k])}" for k in keys]
        return "{" + ",".join(parts) + "}"
    raise TypeError(f"Unsupported type for JCS canonicalization: {type(obj).__name__}")


def jcs_dumps(obj: Any) -> str:
    """Return RFC 8785 canonical JSON string."""
    return _canonicalize(obj)


def jcs_dumps_bytes(obj: Any) -> bytes:
    """Return RFC 8785 canonical JSON encoded as UTF-8 bytes."""
    return _canonicalize(obj).encode("utf-8")
