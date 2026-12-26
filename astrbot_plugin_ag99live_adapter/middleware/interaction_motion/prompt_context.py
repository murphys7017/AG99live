from __future__ import annotations

import math
from typing import Any

from .prompt_references import (
    _normalize_axis_text_list,
    _project_reference_examples_for_prompt,
    _truncate_text,
)
from .shared import (
    _MotionRuntimeBundle,
    _call_event_method,
    _normalize_optional_string,
    _resolve_frontend_identity_snapshot,
)
from ...motion.motion_intent import resolve_selected_semantic_axis_profile
from ...motion.observation import record_motion_observation
from ...motion.payload_validation import (
    build_prompt_axis_lookup,
    describe_axis_descriptor,
    resolve_axis_neutral_value,
)
from ...motion.resource_catalog import build_motion_resource_candidates
from ...prompts.motion_selector import resolve_motion_reference_examples
from ...prompts.semantic_axis_prompt import (
    format_profile_axis_prompt_line,
    profile_prompt_axes,
)

def _record_motion_prompt_reference_observation(
    *,
    bundle: _MotionRuntimeBundle,
    event: Any,
    capability_payload: dict[str, Any],
    runtime_payload: dict[str, Any],
    reference_diagnostics: list[str],
    source_route: str = "persona_effect",
    segment_index: int | None = None,
) -> None:
    semantic_profile = capability_payload.get("semantic_profile")
    profile = semantic_profile if isinstance(semantic_profile, dict) else {}
    identity = _resolve_frontend_identity_snapshot(event)
    reference_examples = runtime_payload.get("reference_examples")
    record_motion_observation(
        getattr(bundle.runtime_state, "motion_lab_recorder", None),
        event_type="motion.prompt_reference_examples_resolved",
        conversation_uid=identity.event_frontend_turn_id,
        turn_id=identity.event_frontend_turn_id,
        frontend_turn_id=identity.event_frontend_turn_id,
        source_route=source_route,
        phase="prompt",
        model_name=str(profile.get("model_id") or "").strip(),
        profile_id=str(profile.get("profile_id") or "").strip(),
        profile_revision=profile.get("profile_revision"),
        user_text=_extract_motion_prompt_input_text(event),
        payload_kind="motion_reference_examples.v1",
        raw={
            "reference_examples": reference_examples
            if isinstance(reference_examples, list)
            else [],
            "reference_example_diagnostics": list(reference_diagnostics),
            "segment_index": segment_index,
        },
    )

def _build_motion_runtime_reference_examples(
    *,
    event: Any,
    runtime_state: Any,
    capability_payload: dict[str, Any],
) -> dict[str, Any]:
    semantic_profile = capability_payload.get("semantic_profile")
    prompt_axes = (
        semantic_profile.get("prompt_axes")
        if isinstance(semantic_profile, dict)
        else None
    )
    if not isinstance(prompt_axes, list):
        raise RuntimeError("semantic_motion_prompt_axes_unavailable")
    allowed_axis_ids = {
        str(axis.get("id") or "").strip()
        for axis in prompt_axes
        if isinstance(axis, dict) and str(axis.get("id") or "").strip()
    }
    value_ranges_by_axis = {
        str(axis.get("id") or "").strip(): (
            float(axis["value_range"][0]),
            float(axis["value_range"][1]),
        )
        for axis in prompt_axes
        if isinstance(axis, dict)
        and str(axis.get("id") or "").strip()
        and isinstance(axis.get("value_range"), (list, tuple))
        and len(axis["value_range"]) == 2
        and all(isinstance(bound, (int, float)) for bound in axis["value_range"])
    }
    if not allowed_axis_ids:
        raise RuntimeError("semantic_motion_prompt_axes_empty")
    resolution = resolve_motion_reference_examples(
        runtime_state=runtime_state,
        request_text=_extract_motion_prompt_input_text(event),
    )
    resource_candidates = build_motion_resource_candidates(
        runtime_state=runtime_state,
    )
    return {
        "examples": _project_reference_examples_for_prompt(
            resolution["examples"],
            allowed_axis_ids=allowed_axis_ids,
            value_ranges_by_axis=value_ranges_by_axis,
            resource_candidates=resource_candidates,
        ),
        "diagnostics": list(resolution["diagnostics"]),
    }

def _extract_motion_prompt_input_text(event: Any) -> str:
    original_text = _normalize_optional_string(
        _call_event_method(event, "get_extra", "ag99live_original_message_str", "")
    )
    if original_text:
        return original_text
    message_text = _normalize_optional_string(getattr(event, "message_str", None))
    if message_text:
        return message_text
    message_obj = getattr(event, "message_obj", None)
    return _normalize_optional_string(getattr(message_obj, "message_str", None)) or ""

def _build_motion_variation_payload(
    turn_coordinator: Any,
    *,
    runtime_state: Any,
    semantic_profile: dict[str, Any] | None = None,
) -> dict[str, Any]:
    history = _resolve_prompt_motion_history(
        turn_coordinator,
        semantic_profile=semantic_profile,
    )
    if not history:
        return {}
    snapshot = history[-1]
    variation_axis_ids = _resolve_prompt_variation_axis_ids(
        runtime_state,
        history,
    )
    variation_axis_id_set = set(variation_axis_ids)

    axis_values = _resolve_snapshot_axis_values(snapshot)
    motion_steps = snapshot.get("motion_steps")
    expression_resource_id = str(snapshot.get("expression_resource_id") or "").strip()
    motion_resource_id = str(snapshot.get("motion_resource_id") or "").strip()
    has_motion_shape = bool(
        axis_values
        or motion_steps
        or expression_resource_id
        or motion_resource_id
    )
    if not has_motion_shape:
        return {}

    try:
        semantic_profile = resolve_selected_semantic_axis_profile(runtime_state=runtime_state)
        axis_by_id = build_prompt_axis_lookup(semantic_profile)
    except Exception:  # noqa: BLE001
        axis_by_id = {}

    key_axes: list[dict[str, Any]] = []
    key_axis_values: dict[str, float] = {}
    for axis_id in variation_axis_ids:
        axis_value = axis_values.get(axis_id) if isinstance(axis_values, dict) else None
        if not isinstance(axis_value, (int, float)) or isinstance(axis_value, bool):
            continue
        axis = axis_by_id.get(axis_id)
        descriptor = describe_axis_descriptor(axis_id, float(axis_value), axis=axis)
        if not descriptor:
            descriptor = "neutral_center"
        neutral = resolve_axis_neutral_value(axis) if isinstance(axis, dict) else 50.0
        key_axes.append(
            {
                "axis_id": axis_id,
                "value": round(float(axis_value), 2),
                "descriptor": descriptor,
                "neutral": round(neutral, 2),
            }
        )
        key_axis_values[axis_id] = round(float(axis_value), 3)

    if not key_axes and not (motion_steps or expression_resource_id or motion_resource_id):
        return {}
    recent_motion_history: list[dict[str, Any]] = []
    repeated_directions: dict[tuple[str, int], int] = {}
    sequence_count = 0
    for history_snapshot in history:
        history_values = _resolve_snapshot_axis_values(history_snapshot)
        key_values = {
            axis_id: value
            for axis_id, value in history_values.items()
            if axis_id in variation_axis_id_set
        }
        directions = {
            axis_id: 1 if value > resolve_axis_neutral_value(
                axis_by_id.get(axis_id, {})
            ) else -1
            for axis_id, value in key_values.items()
            if abs(value - resolve_axis_neutral_value(axis_by_id.get(axis_id, {}))) > 1e-6
        }
        for axis_id, direction in directions.items():
            repeated_directions[(axis_id, direction)] = (
                repeated_directions.get((axis_id, direction), 0) + 1
            )
        is_sequence = isinstance(history_snapshot.get("motion_steps"), list)
        if is_sequence:
            sequence_count += 1
        intent_tags = history_snapshot.get("intent_tags")
        recent_motion_history.append(
            {
                "shape": "sequence" if is_sequence else "motion_resource",
                "axis_directions": directions,
                "intent_tags": [
                    str(tag).strip()
                    for tag in intent_tags[:2]
                    if str(tag).strip()
                ] if isinstance(intent_tags, list) else [],
            }
        )

    repeated_direction_summary = [
        {
            "axis_id": axis_id,
            "direction": direction,
            "count": count,
        }
        for (axis_id, direction), count in sorted(repeated_directions.items())
        if count >= 2
    ]
    previous_motion = {
        "key_axis_values": key_axis_values,
        "key_axes": key_axes,
        "expression_resource_id": expression_resource_id,
        "motion_resource_id": motion_resource_id,
        "was_sequence": bool(motion_steps),
        "guidance": "参考上一动作，但按本轮语义重新选择方向、幅度和身体重心，避免机械复刻。",
    }
    payload: dict[str, Any] = {
        "recent_motion_summary": {
            "recent_actions": recent_motion_history,
            "sequence_count": sequence_count,
            "sample_count": len(recent_motion_history),
            "repeated_directions": repeated_direction_summary,
            "guidance": (
                "优先根据本轮语义选择动作；语义允许时避免连续复用 repeated_directions 中的方向，"
                "可在幅度、节奏、身体参与度和细节轴之间做自然变化。不要为了多样性强行切换 pose/sequence 或反转语义方向。"
            ),
        },
    }
    if key_axes or motion_steps or expression_resource_id or motion_resource_id:
        payload["previous_motion"] = {
            key: value
            for key, value in previous_motion.items()
            if value not in (None, "", [], {}) or key in {"was_sequence", "guidance"}
        }
    return payload


def _resolve_prompt_variation_axis_ids(
    runtime_state: Any,
    history: list[dict[str, Any]],
    *,
    limit: int = 8,
) -> list[str]:
    """Choose variation axes from the active profile, retaining recent custom axes."""
    latest_axis_ids: list[str] = []
    latest = history[-1] if history else {}
    motion_steps = latest.get("motion_steps")
    latest_values = {
        axis_id: value
        for step in motion_steps or []
        if isinstance(step, dict)
        for axis_id, value in (step.get("axis_values") or {}).items()
    }
    for raw_axis_id in latest_values:
        axis_id = str(raw_axis_id or "").strip()
        if axis_id and axis_id not in latest_axis_ids:
            latest_axis_ids.append(axis_id)

    profile_axis_ids: list[str] = []
    try:
        semantic_profile = resolve_selected_semantic_axis_profile(
            runtime_state=runtime_state,
        )
        prompt_axes = profile_prompt_axes(semantic_profile)
    except Exception:  # noqa: BLE001
        prompt_axes = []
    ranked_axes = sorted(
        (
            axis
            for axis in prompt_axes
            if isinstance(axis, dict) and str(axis.get("id") or "").strip()
        ),
        key=lambda axis: (
            0
            if str(axis.get("semantic_group") or "").strip().lower()
            in {"head", "body", "gaze"}
            else 1,
            0 if str(axis.get("control_role") or "").strip() == "primary" else 1,
        ),
    )
    profile_axis_ids = [
        str(axis.get("id") or "").strip()
        for axis in ranked_axes
    ]

    result: list[str] = []
    for axis_id in (*latest_axis_ids, *profile_axis_ids):
        if axis_id and axis_id not in result:
            result.append(axis_id)
        if len(result) >= max(0, limit):
            break
    return result

def _resolve_prompt_motion_history(
    turn_coordinator: Any,
    *,
    semantic_profile: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    observations = getattr(turn_coordinator, "motion_observations", None)
    get_history = getattr(observations, "get_prompt_motion_history", None)
    if not callable(get_history):
        return []
    history = get_history()
    snapshots = [snapshot for snapshot in history if isinstance(snapshot, dict)]
    if not isinstance(semantic_profile, dict):
        return snapshots
    model_id = str(semantic_profile.get("model_id") or "").strip()
    profile_id = str(semantic_profile.get("profile_id") or "").strip()
    profile_revision = semantic_profile.get(
        "profile_revision",
        semantic_profile.get("revision"),
    )
    if not model_id or not profile_id or type(profile_revision) is not int:
        return []
    return [
        snapshot
        for snapshot in snapshots
        if (
            str(snapshot.get("model_id") or "").strip() == model_id
            and str(snapshot.get("profile_id") or "").strip() == profile_id
            and snapshot.get("profile_revision") == profile_revision
        )
    ]


def _resolve_snapshot_axis_values(snapshot: dict[str, Any]) -> dict[str, float]:
    motion_steps = snapshot.get("motion_steps")
    if isinstance(motion_steps, list) and motion_steps:
        resolved_values: dict[str, float] = {}
        for step in motion_steps:
            step_values = step.get("axis_values") if isinstance(step, dict) else None
            if not isinstance(step_values, dict):
                continue
            for axis_id, value in step_values.items():
                normalized_axis_id = str(axis_id).strip()
                if (
                    normalized_axis_id
                    and isinstance(value, (int, float))
                    and not isinstance(value, bool)
                    and math.isfinite(float(value))
                ):
                    resolved_values[normalized_axis_id] = float(value)
        return resolved_values
    return {}

def _summarize_semantic_profile(
    runtime_state: Any,
) -> dict[str, Any]:
    semantic_profile = resolve_selected_semantic_axis_profile(runtime_state=runtime_state)
    prompt_axes = profile_prompt_axes(semantic_profile)
    return {
        "profile_id": str(semantic_profile.get("profile_id") or "").strip(),
        "profile_revision": int(semantic_profile.get("revision") or 0),
        "model_id": str(semantic_profile.get("model_id") or "").strip(),
        "axis_count": len(prompt_axes),
        "raw_profile": semantic_profile,
        "prompt_axes": [
            {
                "id": str(axis.get("id") or "").strip(),
                "label": str(axis.get("label") or axis.get("id") or "").strip(),
                "description": _truncate_text(
                    str(axis.get("description") or "").strip(), 160
                ),
                "control_role": str(axis.get("control_role") or "").strip(),
                "value_range": _normalize_axis_range(axis.get("value_range"), [0.0, 100.0]),
                "neutral": _normalize_axis_neutral(axis.get("neutral")),
                "negative_semantics": _normalize_axis_text_list(axis.get("negative_semantics")),
                "positive_semantics": _normalize_axis_text_list(axis.get("positive_semantics")),
                "usage_notes": _truncate_text(str(axis.get("usage_notes") or "").strip(), 160),
            }
            for axis in prompt_axes
            if str(axis.get("id") or "").strip()
        ],
        "axis_prompt": _build_middleware_axis_prompt(
            prompt_axes,
        ),
    }

def _build_middleware_axis_prompt(
    prompt_axes: list[dict[str, Any]],
) -> str:
    return "\n".join(
        format_profile_axis_prompt_line(
            axis,
            truncate_text=_truncate_text,
        )
        for axis in prompt_axes
    )

def _normalize_axis_range(value: Any, fallback: list[float] | None) -> list[float] | None:
    if (
        isinstance(value, list)
        and len(value) == 2
        and isinstance(value[0], (int, float))
        and isinstance(value[1], (int, float))
    ):
        return [float(value[0]), float(value[1])]
    return fallback


def _normalize_axis_neutral(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)
