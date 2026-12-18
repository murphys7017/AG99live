from __future__ import annotations

import json
from collections.abc import Mapping
from math import isfinite
from types import MappingProxyType
from typing import Any


_MAX_VALUE_DEPTH = 12
_MAX_VALUE_NODES = 4096
_MAX_VALUE_BYTES = 64 * 1024
_MAX_STRING_BYTES = 32 * 1024


def snapshot_json_value(value: Any, *, immutable: bool = False) -> Any:
    node_count = 0

    def normalize(item: Any, depth: int) -> Any:
        nonlocal node_count
        node_count += 1
        if node_count > _MAX_VALUE_NODES or depth > _MAX_VALUE_DEPTH:
            raise ValueError("feature_value_complexity_exceeded")
        if item is None or isinstance(item, (bool, int)):
            return item
        if isinstance(item, float):
            if not isfinite(item):
                raise ValueError("feature_value_number_invalid")
            return item
        if isinstance(item, str):
            if len(item.encode("utf-8")) > _MAX_STRING_BYTES:
                raise ValueError("feature_value_string_too_large")
            return item
        if isinstance(item, Mapping):
            if len(item) > _MAX_VALUE_NODES:
                raise ValueError("feature_value_complexity_exceeded")
            normalized: dict[str, Any] = {}
            for key, child in item.items():
                if not isinstance(key, str) or not key.strip():
                    raise ValueError("feature_value_key_invalid")
                normalized[key] = normalize(child, depth + 1)
            return MappingProxyType(normalized) if immutable else normalized
        if isinstance(item, list | tuple):
            if len(item) > _MAX_VALUE_NODES:
                raise ValueError("feature_value_complexity_exceeded")
            normalized = [normalize(child, depth + 1) for child in item]
            return tuple(normalized) if immutable else normalized
        raise TypeError("feature_value_must_be_json_compatible")

    result = normalize(value, 0)
    if _value_size_bytes(result) > _MAX_VALUE_BYTES:
        raise ValueError("feature_value_too_large")
    return result


def _value_size_bytes(value: Any) -> int:
    if value is None:
        return 4
    if isinstance(value, bool):
        return 5 if value else 4
    if isinstance(value, int | float):
        return len(
            json.dumps(value, separators=(",", ":"), allow_nan=False).encode("utf-8")
        )
    if isinstance(value, str):
        return len(
            json.dumps(
                value,
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
        )
    if isinstance(value, Mapping):
        if not value:
            return 2
        return 2 + sum(
            len(
                json.dumps(
                    key,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
            )
            + 1
            + _value_size_bytes(item)
            + (1 if index < len(value) - 1 else 0)
            for index, (key, item) in enumerate(value.items())
        )
    if isinstance(value, tuple | list):
        if not value:
            return 2
        return 2 + sum(
            _value_size_bytes(item) + (1 if index < len(value) - 1 else 0)
            for index, item in enumerate(value)
        )
    raise TypeError("feature_value_must_be_json_compatible")


__all__ = ["snapshot_json_value"]
