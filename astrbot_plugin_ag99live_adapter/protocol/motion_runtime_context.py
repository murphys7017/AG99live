from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from .schema_versions import MOTION_RUNTIME_CONTEXT_SCHEMA_VERSION

_AXIS_ID_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
_MAX_AXES = 256
_MAX_SAFE_INTEGER = 9_007_199_254_740_991
_DIRECTIONS = frozenset({"negative", "positive"})
_FIELDS = frozenset(
    {
        "schema_version",
        "revision",
        "model_id",
        "profile_id",
        "profile_revision",
        "last_plan_axes",
    }
)


def validate_motion_runtime_context(payload: Any) -> None:
    if not isinstance(payload, Mapping) or set(payload) != _FIELDS:
        raise ValueError("motion_runtime_context_fields_invalid")
    if payload.get("schema_version") != MOTION_RUNTIME_CONTEXT_SCHEMA_VERSION:
        raise ValueError("motion_runtime_context_schema_invalid")
    for field_name in ("model_id", "profile_id"):
        value = payload.get(field_name)
        if not isinstance(value, str) or not value.strip() or len(value) > 256:
            raise ValueError(f"motion_runtime_context_{field_name}_invalid")
    for field_name in ("revision", "profile_revision"):
        value = payload.get(field_name)
        if (
            type(value) is not int
            or not 1 <= value <= _MAX_SAFE_INTEGER
        ):
            raise ValueError(f"motion_runtime_context_{field_name}_invalid")

    axes = payload.get("last_plan_axes")
    if not isinstance(axes, Mapping) or len(axes) > _MAX_AXES:
        raise ValueError("motion_runtime_context_axes_invalid")
    for axis_id, direction in axes.items():
        if (
            not isinstance(axis_id, str)
            or not _AXIS_ID_PATTERN.fullmatch(axis_id)
        ):
            raise ValueError("motion_runtime_context_axis_id_invalid")
        if not isinstance(direction, str) or direction not in _DIRECTIONS:
            raise ValueError(
                f"motion_runtime_context_axis_direction_invalid:{axis_id}"
            )
