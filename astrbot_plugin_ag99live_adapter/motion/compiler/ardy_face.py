"""Face-only projection and compilation for an ARDY speech segment."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ...prompts.expression_intensity import build_expression_intensity
from ...protocol.schema_versions import MOTION_INTENT_V4_SCHEMA_VERSION
from ..ardy.normalizer import BODY_FEATURE_ROTATIONS
from ..ardy.semantic_intent import MAX_ARDY_FACE_STEPS
from ..payload_validation import find_out_of_range_axis_values
from ..provider_contract import expression_record
from .contracts import MotionCompileResult
from .manual_pose import _normalize_profile_axes, _structural_group
from .service import MotionPlanService
from .timing import MAX_DURATION_MS, MIN_DURATION_MS

# The mixer writes round/wide shapes in addition to the model's lip-sync channel.
_AUDIO_PARAMETERS = frozenset({
    "ParamMouthOpenY", "ParamJawOpen", "ParamMouthFunnel", "ParamMouthPunkerWiden",
})


def ardy_face_axes(profile: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Select writable axes from the same validated snapshot used for compilation."""
    if not profile.get("axes"):
        return {}
    normalized, reason = _normalize_profile_axes(profile)
    if normalized is None:
        raise ValueError(reason)

    # Profile normalization rejects duplicate parameter IDs across all axes,
    # including custom mouth_open bindings, body axes and runtime-only axes.
    result = {}
    for axis in profile["axes"]:
        axis_id = axis["id"]
        item = normalized[axis_id]
        if (
            item["control_role"] not in {"primary", "hint"}
            or _structural_group(item["semantic_group"]) not in {"face", "gaze"}
            or axis_id in BODY_FEATURE_ROTATIONS
            or axis_id in {"mouth_open", "breath", "ms"}
        ):
            continue
        bindings = [
            binding for binding in item["parameter_bindings"]
            if binding["default_weight"] > 0
            and binding["parameter_id"] not in _AUDIO_PARAMETERS
        ]
        if bindings:
            result[axis_id] = {**axis, "parameter_bindings": bindings}
    return result


def ardy_face_record(
    face_steps: Any,
    axes: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Validate nonempty sparse steps at both the provider and compiler boundaries."""
    record = expression_record(face_steps, max_steps=MAX_ARDY_FACE_STEPS)
    steps = record["motion_steps"]
    used = {axis_id for step in steps for axis_id in step["axis_values"]}
    if not used:
        raise ValueError("ardy_face_steps_hold_only")
    if not used.issubset(axes):
        raise ValueError("ardy_face_axis_unavailable")
    if find_out_of_range_axis_values(motion_steps=steps, axis_by_id=axes):
        raise ValueError("ardy_face_axis_out_of_range")
    return record


def _failure(reason: str) -> MotionCompileResult:
    return MotionCompileResult(
        plan=None, reason=reason, stage="ardy_face",
        diagnostics={"input_kind": "ardy_face_steps"},
    )


def compile_ardy_face(
    *,
    face_steps: list[dict[str, Any]],
    profile: Mapping[str, Any],
    settings_snapshot: Mapping[str, Any],
    assistant_text: str,
    target_duration_ms: int,
    segment_intent: Mapping[str, Any] | None = None,
    expression_intensity_settings: Mapping[str, Any] | None = None,
) -> MotionCompileResult:
    """Compile synchronized facial motion without voice-following or body writes."""
    # The generic compiler clamps out-of-range durations or invents a default.
    if (
        type(target_duration_ms) is not int
        or not MIN_DURATION_MS <= target_duration_ms <= MAX_DURATION_MS
    ):
        return _failure("ardy_face_audio_duration_invalid")
    try:
        axes = ardy_face_axes(profile)
        record = ardy_face_record(face_steps, axes)
    except ValueError as exc:
        return _failure(str(exc))

    graph = profile.get("relation_graph")
    if not isinstance(graph, Mapping) or not isinstance(graph.get("edges"), list):
        return _failure("ardy_face_profile_relation_graph_invalid")
    face_profile = {
        **profile,
        "axes": list(axes.values()),
        "relation_graph": {
            **graph,
            "edges": [
                edge for edge in graph["edges"]
                if edge["source_axis_id"] in axes and edge["target_axis_id"] in axes
            ],
        },
    }
    service = MotionPlanService(
        get_profile_snapshot=lambda: face_profile,
        get_settings_snapshot=lambda: settings_snapshot,
    )
    try:
        result = service.compile_motion_intent(
            {
                **record,
                "schema_version": MOTION_INTENT_V4_SCHEMA_VERSION,
                "model_id": profile.get("model_id"),
                "profile_id": profile.get("profile_id"),
                "profile_revision": profile.get("revision"),
                "mode": "expressive",
            },
            source="ardy_face",
            motion_source="independent_provider",
            max_motion_steps=MAX_ARDY_FACE_STEPS,
            assistant_text=assistant_text,
            target_duration_ms=target_duration_ms,
            speech_active=False,
            conversation_expression=True,
            expression_intensity=build_expression_intensity(
                (segment_intent or {}).get("tendency"), expression_intensity_settings,
            ),
        )
    except (KeyError, TypeError, ValueError) as exc:
        return _failure(f"ardy_face_compile_context_invalid:{type(exc).__name__}")
    if not result.ok or result.plan is None:
        return result
    allowed = {
        (axis_id, binding["parameter_id"])
        for axis_id, axis in axes.items()
        for binding in axis["parameter_bindings"]
    }
    for parameter in result.plan["parameters"]:
        if (
            (parameter["axis_id"], parameter["parameter_id"]) not in allowed
            or parameter.get("source") == "speech_pose"
            or parameter.get("modulation") is not None
        ):
            return _failure("ardy_face_parameter_conflict")
    return result
