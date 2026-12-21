"""Adapter entry point for validated motion plans."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
import math
from typing import Any

from .contracts import MotionCompileResult
from .manual_pose import (
    apply_governed_semantic_axes,
    compile_manual_pose_intent,
    compile_neutral_speech_pose_parameters,
)
from .plan_validation import validate_parameter_plan
from .performance_governor import govern_semantic_motion
from .sequence_tracks import compile_sequence_tracks
from .speech_pose import compile_speech_pose_tracks
from .timing import resolve_motion_timing
from ..motion_intent import normalize_motion_intent_payload
from ...protocol.motion_runtime_context import validate_motion_runtime_context
from ...protocol.schema_versions import MOTION_INTENT_V4_SCHEMA_VERSION

COMPILED_SEMANTIC_MOTION_SCHEMA_VERSION = "engine.compiled_semantic_motion.v1"


class MotionPlanService:
    """Compile raw semantic intents and validate plans against current snapshots."""

    def __init__(
        self,
        *,
        get_profile_snapshot: Callable[[], Mapping[str, Any] | None],
        get_voice_following_profile_snapshot: Callable[
            [], Mapping[str, Any] | None
        ] | None = None,
        get_settings_snapshot: Callable[[], Mapping[str, Any] | None] | None = None,
    ) -> None:
        self._get_profile_snapshot = get_profile_snapshot
        self._get_voice_following_profile_snapshot = (
            get_voice_following_profile_snapshot
        )
        self._get_settings_snapshot = get_settings_snapshot
        self._motion_runtime_context: dict[str, Any] | None = None

    def update_motion_runtime_context(self, payload: Mapping[str, Any]) -> bool:
        try:
            validate_motion_runtime_context(payload)
        except ValueError:
            return False
        current = self._motion_runtime_context
        if current is not None and payload["revision"] <= current["revision"]:
            return False
        self._motion_runtime_context = deepcopy(dict(payload))
        return True

    def clear_motion_runtime_context(self) -> None:
        self._motion_runtime_context = None

    def compile_manual_pose_intent(self, payload: Any) -> MotionCompileResult:
        """Compile the bounded raw pose DTO used by Web Motion Tuning."""
        try:
            current_profile = self._get_profile_snapshot()
        except Exception as exc:  # noqa: BLE001 - Keep preview failure local.
            return _failure(
                f"motion_profile_unavailable:{type(exc).__name__}",
                stage="profile_context",
                input_kind="manual_pose_intent",
            )
        if not isinstance(current_profile, Mapping):
            return _failure(
                "motion_profile_unavailable",
                stage="profile_context",
                input_kind="manual_pose_intent",
            )
        if self._get_settings_snapshot is None:
            return _failure(
                "motion_settings_unavailable",
                stage="settings_context",
                input_kind="manual_pose_intent",
            )
        try:
            current_settings = self._get_settings_snapshot()
        except Exception as exc:  # noqa: BLE001 - Keep preview failure local.
            return _failure(
                f"motion_settings_unavailable:{type(exc).__name__}",
                stage="settings_context",
                input_kind="manual_pose_intent",
            )
        if not isinstance(current_settings, Mapping):
            return _failure(
                "motion_settings_unavailable",
                stage="settings_context",
                input_kind="manual_pose_intent",
            )
        setting = current_settings.get("motion_engine_intensity_scale")
        raw_intensity_scale = (
            setting.get("value") if isinstance(setting, Mapping) else None
        )
        if isinstance(raw_intensity_scale, str):
            try:
                intensity_scale = float(raw_intensity_scale.strip())
            except ValueError:
                intensity_scale = None
        elif type(raw_intensity_scale) in {int, float}:
            intensity_scale = float(raw_intensity_scale)
        else:
            intensity_scale = None
        if intensity_scale is None or not math.isfinite(intensity_scale):
            return _failure(
                "motion_settings_intensity_scale_invalid",
                stage="settings_context",
                input_kind="manual_pose_intent",
            )

        return compile_manual_pose_intent(
            payload,
            profile=deepcopy(dict(current_profile)),
            intensity_scale=intensity_scale,
        )

    def compile_speech_only(
        self,
        *,
        assistant_text: str,
        target_duration_ms: int | None,
        sampling_identity: Mapping[str, str] | None = None,
        speech_cues: tuple[Mapping[str, Any], ...] = (),
        expected_model_id: str | None = None,
        expected_profile_id: str | None = None,
        expected_profile_revision: int | None = None,
    ) -> MotionCompileResult:
        """Compile voice-following motion from the current Profile snapshot."""
        try:
            profile = self._get_profile_snapshot()
        except Exception as exc:  # noqa: BLE001 - Speech motion is optional.
            return _failure(
                f"motion_profile_unavailable:{type(exc).__name__}",
                stage="profile_context",
                input_kind="speech_only",
            )
        if not isinstance(profile, Mapping):
            return _failure(
                "motion_profile_unavailable",
                stage="profile_context",
                input_kind="speech_only",
            )
        if (
            expected_model_id is not None
            and expected_profile_id is not None
            and expected_profile_revision is not None
            and (
                profile.get("model_id") != expected_model_id
                or profile.get("profile_id") != expected_profile_id
                or profile.get("revision") != expected_profile_revision
            )
        ):
            return _failure(
                "motion_intent_profile_identity_mismatch",
                stage="profile_context",
                input_kind="speech_only",
            )

        voice_profile, failure = self._voice_following_snapshot(profile)
        if failure is not None:
            return failure
        if not isinstance(voice_profile, Mapping):
            return _failure(
                "voice_following_profile_unavailable",
                stage="speech_pose",
                input_kind="speech_only",
            )
        channels = voice_profile.get("channels")
        axes = profile.get("axes")
        if not isinstance(channels, Mapping) or not isinstance(axes, list):
            return _failure(
                "voice_following_profile_invalid",
                stage="speech_pose",
                input_kind="speech_only",
            )
        axis_by_id = {
            axis.get("id"): axis
            for axis in axes
            if isinstance(axis, Mapping) and isinstance(axis.get("id"), str)
        }
        axis_values: dict[str, float] = {}
        for channel in channels.values():
            if not isinstance(channel, Mapping):
                continue
            axis_id = channel.get("semantic_axis_id")
            axis = axis_by_id.get(axis_id)
            neutral = axis.get("neutral") if isinstance(axis, Mapping) else None
            if (
                isinstance(axis_id, str)
                and axis_id
                and type(neutral) in {int, float}
                and math.isfinite(neutral)
                and isinstance(axis.get("parameter_bindings"), list)
                and axis["parameter_bindings"]
            ):
                axis_values[axis_id] = float(neutral)
        if not axis_values:
            return _failure(
                "voice_following_axes_unavailable",
                stage="speech_pose",
                input_kind="speech_only",
            )

        intent = {
            "schema_version": MOTION_INTENT_V4_SCHEMA_VERSION,
            "model_id": profile.get("model_id"),
            "profile_id": profile.get("profile_id"),
            "profile_revision": profile.get("revision"),
            "mode": "idle",
            "emotion_label": "speech",
            "intent_tags": ["speech"],
            "motion_steps": [
                {
                    "axis_values": axis_values,
                    "duration_weight": 1,
                }
            ],
        }
        return self.compile_motion_intent(
            intent,
            source="speech_only",
            motion_source="speech_only",
            assistant_text=assistant_text,
            speech_cues=speech_cues,
            target_duration_ms=target_duration_ms,
            speech_active=True,
            sampling_identity=sampling_identity,
        )

    def compile_motion_intent(
        self,
        payload: Any,
        *,
        source: str,
        motion_source: str | None,
        assistant_text: str,
        speech_cues: tuple[Mapping[str, Any], ...] = (),
        target_duration_ms: int | None = None,
        speech_active: bool = False,
        conversation_expression: bool = False,
        expression_intensity: Mapping[str, Any] | None = None,
        sampling_identity: Mapping[str, str] | None = None,
    ) -> MotionCompileResult:
        """Compile a normalized motion_steps intent into a parameter plan."""
        try:
            intent = normalize_motion_intent_payload(payload)
        except ValueError as exc:
            return _failure(
                f"motion_intent_invalid:{exc}",
                stage="intent_validation",
                input_kind="semantic_motion_intent",
            )
        if intent.get("schema_version") != MOTION_INTENT_V4_SCHEMA_VERSION:
            return _failure(
                "motion_intent_invalid_schema_version",
                stage="intent_validation",
                input_kind="semantic_motion_intent",
            )
        if intent.get("motion_resource_id"):
            return _failure(
                "motion_resource_uses_resource_execution_path",
                stage="intent_validation",
                input_kind="motion_resource",
            )

        profile, settings, intensity_scale, failure = self._current_compile_context(
            intent,
            input_kind="semantic_motion_intent",
        )
        if failure is not None:
            return failure
        assert profile is not None and settings is not None
        if intent.get("profile_id") != profile.get("profile_id") or (
            intent.get("model_id") != profile.get("model_id")
        ) or intent.get("profile_revision") != profile.get("revision"):
            return _failure(
                "motion_intent_profile_identity_mismatch",
                stage="profile_context",
                input_kind="semantic_motion_intent",
            )

        raw_steps = intent.get("motion_steps")
        if not isinstance(raw_steps, list) or not raw_steps:
            return _failure(
                "motion_intent_motion_steps_required",
                stage="intent_validation",
                input_kind="semantic_motion_intent",
            )
        if motion_source == "incremental_output" and any(
            "ms" not in step for step in raw_steps if isinstance(step, Mapping)
        ):
            return _failure(
                "incremental_motion_requires_timed_steps",
                stage="incremental_sequence",
                input_kind="semantic_motion_intent",
            )
        normalized_profile = deepcopy(dict(profile))
        try:
            timing, timing_source = resolve_motion_timing(
                mode=str(intent.get("mode") or "expressive"),
                source=source,
                duration_hint_ms=intent.get("duration_hint_ms"),
                target_duration_ms=target_duration_ms,
                speech_active=speech_active,
                performance_curve_hint=intent.get("performance_curve_hint"),
            )
        except (TypeError, ValueError, OverflowError) as exc:
            return _failure(
                f"motion_timing_invalid:{type(exc).__name__}",
                stage="timing",
                input_kind="semantic_motion_intent",
            )

        plans: list[dict[str, Any]] = []
        semantic_steps: list[Mapping[str, Any] | None] = []
        for index, step in enumerate(raw_steps):
            if not isinstance(step, Mapping):
                return _failure(
                    f"motion_sequence_step_invalid:{index}",
                    stage="semantic_sequence",
                    input_kind="semantic_motion_intent",
                )
            axis_values = step.get("axis_values")
            if not isinstance(axis_values, Mapping):
                return _failure(
                    f"motion_sequence_step_invalid:{index}",
                    stage="semantic_sequence",
                    input_kind="semantic_motion_intent",
                )
            if not axis_values:
                plans.append(
                    _empty_step_plan(
                        intent=intent,
                        profile=profile,
                        timing=timing,
                    )
                )
                semantic_steps.append(None)
                continue
            pose_intent = {
                "schema_version": MOTION_INTENT_V4_SCHEMA_VERSION,
                "model_id": profile["model_id"],
                "profile_id": profile["profile_id"],
                "profile_revision": profile["revision"],
                "mode": intent["mode"],
                "emotion_label": intent["emotion_label"],
                "intent_tags": list(intent["intent_tags"]),
                "duration_hint_ms": timing["duration_ms"],
                "axis_values": dict(axis_values),
            }
            compiled = compile_manual_pose_intent(
                pose_intent,
                profile=normalized_profile,
                intensity_scale=intensity_scale,
                expression_intensity=expression_intensity,
            )
            if not compiled.ok or compiled.plan is None:
                return _failure(
                    f"motion_sequence_step_failed:{index}:{compiled.reason}",
                    stage=f"semantic_sequence.step_{index}",
                    input_kind="semantic_motion_intent",
                )
            plans.append(dict(compiled.plan))
            semantic_steps.append(compiled.semantic_motion)

        if not any(semantic_steps):
            return _failure(
                "expression_hold",
                stage="semantic_sequence",
                input_kind="semantic_motion_intent",
            )

        governed, reason = govern_semantic_motion(
            _governor_motion_payload(intent, semantic_steps),
            continuity_envelope=self._continuity_envelope(profile),
        )
        if governed is None:
            return _failure(
                reason,
                stage="performance_governor",
                input_kind="semantic_motion_intent",
            )
        governed_steps = governed["motion"]["steps"]
        plans = plans[:len(governed_steps)]
        semantic_steps = semantic_steps[:len(governed_steps)]
        raw_steps = raw_steps[:len(governed_steps)]
        for index, governed_step in enumerate(governed_steps):
            governed_axes = governed_step.get("axes", [])
            if semantic_steps[index] is None:
                if governed_axes:
                    return _failure(
                        f"performance_governor_step_shape_invalid:{index}",
                        stage="performance_governor",
                        input_kind="semantic_motion_intent",
                    )
                continue
            rebound, reason = apply_governed_semantic_axes(
                plans[index],
                governed_axes,
                profile,
            )
            if rebound is None:
                return _failure(
                    reason,
                    stage=f"performance_governor.step_{index}",
                    input_kind="semantic_motion_intent",
                )
            plans[index] = rebound
            semantic_steps[index] = _replace_semantic_axes(
                semantic_steps[index],
                governed_axes,
            )
        if not any(semantic_steps):
            return _failure(
                "performance_governor_removed_all_axes",
                stage="performance_governor",
                input_kind="semantic_motion_intent",
            )

        voice_profile = None
        if speech_active:
            voice_profile, failure = self._voice_following_snapshot(profile)
            if failure is not None:
                return failure
        excluded_speech_axes = _controlled_axis_ids(semantic_steps)
        voice_axis_ids = (
            _voice_following_axis_ids(voice_profile)
            if speech_active and voice_profile is not None
            else set()
        )
        speech_axis_ids = (
            voice_axis_ids - excluded_speech_axes
            if conversation_expression
            else voice_axis_ids
        )
        if speech_axis_ids:
            neutral_parameters, reason = compile_neutral_speech_pose_parameters(
                profile,
                speech_axis_ids,
                {
                    parameter["parameter_id"]
                    for step_plan in plans
                    for parameter in step_plan["parameters"]
                },
            )
            if neutral_parameters is None:
                return _failure(
                    reason,
                    stage="speech_pose_binding",
                    input_kind="semantic_motion_intent",
                )
            plans[0]["parameters"].extend(neutral_parameters)

        sequence_result, reason = compile_sequence_tracks(
            step_plans=plans,
            motion_steps=raw_steps,
            base_timing=timing,
            profile=profile,
        )
        if sequence_result is None:
            return _failure(
                reason,
                stage="parameter_tracks",
                input_kind="semantic_motion_intent",
            )
        base_plan = next(
            step_plan
            for step_plan, semantic_step in zip(plans, semantic_steps)
            if semantic_step is not None
        )
        plan = {
            **base_plan,
            "timing": sequence_result["timing"],
            "parameters": sequence_result["parameters"],
            "emotion_label": intent["emotion_label"],
            "summary": {
                "axis_count": len(excluded_speech_axes),
                "parameter_count": len(sequence_result["parameters"]),
                "target_duration_ms": sequence_result["timing"]["duration_ms"],
            },
        }
        semantic_motion = _build_semantic_motion(
            intent=intent,
            profile=profile,
            step_results=semantic_steps,
            step_windows=sequence_result["step_windows"],
            timing=sequence_result["timing"],
            timing_source=timing_source,
            performance_governor_diagnostics=governed["diagnostics"],
        )
        if speech_active and voice_profile is not None:
            try:
                modulations = compile_speech_pose_tracks(
                    {
                        "parameters": plan["parameters"],
                        "axes": _semantic_axes_for_speech(
                            semantic_steps,
                            profile,
                        ),
                        "emotion_label": intent["emotion_label"],
                        "intent_tags": intent["intent_tags"],
                        "performance_curve_hint": intent.get(
                            "performance_curve_hint"
                        ),
                    },
                    _speech_semantic_steps(
                        semantic_steps,
                        plans,
                        sequence_result["step_windows"],
                        profile,
                    ),
                    voice_profile,
                    assistant_text,
                    speech_cues,
                    sequence_result["timing"]["duration_ms"],
                    sampling_identity,
                    excluded_axis_ids=(
                        excluded_speech_axes if conversation_expression else None
                    ),
                )
            except (TypeError, ValueError, OverflowError) as exc:
                return _failure(
                    f"speech_pose_compile_failed:{exc}",
                    stage="speech_pose",
                    input_kind="semantic_motion_intent",
                )
            plan["parameters"] = [
                {
                    **parameter,
                    **(
                        {"modulation": modulations[parameter["parameter_id"]]}
                        if parameter["parameter_id"] in modulations
                        else {}
                    ),
                }
                for parameter in plan["parameters"]
                if parameter.get("source") != "speech_pose"
                or parameter["parameter_id"] in modulations
            ]
            speech_warnings = [
                f"speech_gesture_parameter_count:{len(modulations)}"
            ] if modulations else []
            plan["diagnostics"] = {
                **plan.get("diagnostics", {}),
                "warnings": [
                    *plan.get("diagnostics", {}).get("warnings", []),
                    *governed["diagnostics"]["warnings"],
                    *speech_warnings,
                ],
            }
        validated, reason = validate_parameter_plan(plan, profile=profile)
        if validated is None:
            return _failure(
                reason,
                stage="plan_validation",
                input_kind="semantic_motion_intent",
            )
        return MotionCompileResult(
            plan=validated,
            reason="",
            stage="complete",
            diagnostics={
                "input_kind": "semantic_motion_intent",
                "step_count": len(plans),
                "assistant_text_length": len(assistant_text),
                "speech_cue_count": len(speech_cues),
                "speech_active": speech_active,
                "expression_intensity_level": (
                    expression_intensity.get("level")
                    if isinstance(expression_intensity, Mapping)
                    else None
                ),
                "source": source,
                "motion_source": motion_source or "",
                "sampling_identity": dict(sampling_identity or {}),
                "settings_snapshot_present": bool(settings),
                "performance_governor": governed["diagnostics"],
                "speech_parameter_count": len(
                    [
                        parameter
                        for parameter in validated["parameters"]
                        if parameter.get("modulation") is not None
                    ]
                ),
            },
            semantic_motion=semantic_motion,
        )

    def _voice_following_snapshot(
        self,
        profile: Mapping[str, Any],
    ) -> tuple[Mapping[str, Any] | None, MotionCompileResult | None]:
        if self._get_voice_following_profile_snapshot is None:
            return None, None
        try:
            voice_profile = self._get_voice_following_profile_snapshot()
        except Exception as exc:  # noqa: BLE001 - Speech posture is motion-local.
            return None, _failure(
                f"voice_following_profile_unavailable:{type(exc).__name__}",
                stage="speech_pose_context",
                input_kind="semantic_motion_intent",
            )
        if not isinstance(voice_profile, Mapping):
            return None, None
        if voice_profile.get("model_id") != profile.get("model_id"):
            return None, _failure(
                "voice_following_profile_model_mismatch",
                stage="speech_pose_context",
                input_kind="semantic_motion_intent",
            )
        return deepcopy(dict(voice_profile)), None

    def validate_precompiled_plan(
        self,
        payload: Any,
        *,
        semantic_motion: Mapping[str, Any] | None = None,
    ) -> MotionCompileResult:
        try:
            current_profile = self._get_profile_snapshot()
        except Exception as exc:  # noqa: BLE001 - Keep preview failure local.
            return _failure(
                f"motion_profile_unavailable:{type(exc).__name__}",
                stage="profile_context",
            )
        if not isinstance(current_profile, Mapping):
            return _failure("motion_profile_unavailable", stage="profile_context")

        profile = deepcopy(dict(current_profile))
        plan, reason = validate_parameter_plan(payload, profile=profile)
        if plan is None:
            return _failure(reason, stage="plan_validation")

        if semantic_motion is not None:
            reason = _validate_semantic_motion_identity(plan, semantic_motion)
            if reason:
                return _failure(reason, stage="plan_validation")

        return MotionCompileResult(
            plan=plan,
            reason="",
            stage="plan_validation",
            diagnostics={"input_kind": "precompiled_parameter_plan"},
        )

    def _current_compile_context(
        self,
        intent: Mapping[str, Any],
        *,
        input_kind: str,
    ) -> tuple[
        Mapping[str, Any] | None,
        Mapping[str, Any] | None,
        float | None,
        MotionCompileResult | None,
    ]:
        try:
            current_profile = self._get_profile_snapshot()
        except Exception as exc:  # noqa: BLE001 - Compile failures stay in the motion slot.
            return None, None, None, _failure(
                f"motion_profile_unavailable:{type(exc).__name__}",
                stage="profile_context",
                input_kind=input_kind,
            )
        if not isinstance(current_profile, Mapping):
            return None, None, None, _failure(
                "motion_profile_unavailable",
                stage="profile_context",
                input_kind=input_kind,
            )
        if self._get_settings_snapshot is None:
            return None, None, None, _failure(
                "motion_settings_unavailable",
                stage="settings_context",
                input_kind=input_kind,
            )
        try:
            current_settings = self._get_settings_snapshot()
        except Exception as exc:  # noqa: BLE001 - Compile failures stay in the motion slot.
            return None, None, None, _failure(
                f"motion_settings_unavailable:{type(exc).__name__}",
                stage="settings_context",
                input_kind=input_kind,
            )
        if not isinstance(current_settings, Mapping):
            return None, None, None, _failure(
                "motion_settings_unavailable",
                stage="settings_context",
                input_kind=input_kind,
            )
        setting = current_settings.get("motion_engine_intensity_scale")
        raw_scale = setting.get("value") if isinstance(setting, Mapping) else None
        if isinstance(raw_scale, str):
            try:
                intensity_scale = float(raw_scale.strip())
            except ValueError:
                intensity_scale = None
        elif type(raw_scale) in {int, float}:
            intensity_scale = float(raw_scale)
        else:
            intensity_scale = None
        if (
            intensity_scale is None
            or not math.isfinite(intensity_scale)
            or not 0.5 <= intensity_scale <= 2.5
        ):
            return None, None, None, _failure(
                "motion_settings_intensity_scale_invalid",
                stage="settings_context",
                input_kind=input_kind,
            )
        return (
            deepcopy(dict(current_profile)),
            deepcopy(dict(current_settings)),
            intensity_scale,
            None,
        )

    def _continuity_envelope(
        self,
        profile: Mapping[str, Any],
    ) -> Mapping[str, Any] | None:
        context = self._motion_runtime_context
        if context is None or (
            context.get("model_id") != profile.get("model_id")
            or context.get("profile_id") != profile.get("profile_id")
            or context.get("profile_revision") != profile.get("revision")
        ):
            return None
        return {"last_plan_axes": context["last_plan_axes"]}


def _empty_step_plan(
    *,
    intent: Mapping[str, Any],
    profile: Mapping[str, Any],
    timing: Mapping[str, Any],
) -> dict[str, Any]:
    return {
        "schema_version": "engine.parameter_plan.v3",
        "profile_id": profile["profile_id"],
        "profile_revision": profile["revision"],
        "model_id": profile["model_id"],
        "mode": intent["mode"],
        "emotion_label": intent["emotion_label"],
        "timing": dict(timing),
        "parameters": [],
        "diagnostics": {"warnings": []},
        "summary": {
            "axis_count": 0,
            "parameter_count": 0,
            "target_duration_ms": timing["duration_ms"],
        },
    }


def _controlled_axis_ids(
    semantic_steps: list[Mapping[str, Any] | None],
) -> set[str]:
    return {
        axis_id
        for semantic_step in semantic_steps
        if isinstance(semantic_step, Mapping)
        for axis in semantic_step.get("axes", [])
        if isinstance(axis, Mapping)
        for axis_id in [axis.get("axisId")]
        if isinstance(axis_id, str)
    }


def _voice_following_axis_ids(
    voice_profile: Mapping[str, Any],
) -> set[str]:
    channels = voice_profile.get("channels")
    if not isinstance(channels, Mapping):
        return set()
    return {
        axis_id
        for channel in channels.values()
        if isinstance(channel, Mapping)
        for axis_id in [channel.get("semantic_axis_id")]
        if isinstance(axis_id, str) and axis_id.strip()
    }


def _governor_motion_payload(
    intent: Mapping[str, Any],
    semantic_steps: list[Mapping[str, Any] | None],
) -> dict[str, Any]:
    raw_steps = intent["motion_steps"]
    timed = "ms" in raw_steps[0]
    elapsed_ms = 0
    steps: list[dict[str, Any]] = []
    for index, semantic_step in enumerate(semantic_steps):
        raw_step = raw_steps[index]
        axes: list[dict[str, Any]] = []
        if isinstance(semantic_step, Mapping):
            for axis in semantic_step.get("axes", []):
                if not isinstance(axis, Mapping):
                    continue
                governed_axis = {
                    "axis_id": axis.get("axisId"),
                    "value": axis.get("value"),
                    "neutral_value": axis.get("neutralValue"),
                    "source": axis.get("source"),
                }
                if "minimumExpressionTravel" in axis:
                    governed_axis["minimum_expression_travel"] = axis[
                        "minimumExpressionTravel"
                    ]
                axes.append(governed_axis)
        step = {"axes": axes}
        if timed:
            duration = raw_step["ms"]
            step["window"] = {
                "start_ms": elapsed_ms,
                "duration_ms": duration,
            }
            elapsed_ms += duration
        else:
            step["duration_weight"] = raw_step["duration_weight"]
        steps.append(step)
    return {
        "schema_version": COMPILED_SEMANTIC_MOTION_SCHEMA_VERSION,
        "kind": "sequence",
        "steps": steps,
        "diagnostics": {"warnings": []},
    }


def _replace_semantic_axes(
    semantic_step: Mapping[str, Any],
    governed_axes: list[Mapping[str, Any]],
) -> dict[str, Any]:
    axes = [
        {
            "axisId": axis.get("axis_id"),
            "value": axis.get("value"),
            "neutralValue": axis.get("neutral_value"),
            "source": axis.get("source", "semantic_axis"),
            **(
                {"minimumExpressionTravel": axis["minimum_expression_travel"]}
                if "minimum_expression_travel" in axis
                else {}
            ),
        }
        for axis in governed_axes
    ]
    return {**dict(semantic_step), "axes": axes}


def _semantic_axes_for_speech(
    semantic_steps: list[Mapping[str, Any] | None],
    profile: Mapping[str, Any],
) -> list[dict[str, Any]]:
    profile_axes = {
        axis["id"]: axis
        for axis in profile.get("axes", [])
        if isinstance(axis, Mapping) and isinstance(axis.get("id"), str)
    }
    resolved: dict[str, dict[str, Any]] = {}
    for semantic_step in semantic_steps:
        if not isinstance(semantic_step, Mapping):
            continue
        axes = semantic_step.get("axes")
        if not isinstance(axes, list):
            continue
        for axis in axes:
            if not isinstance(axis, Mapping):
                continue
            axis_id = axis.get("axisId")
            value = axis.get("value")
            neutral = axis.get("neutralValue")
            definition = profile_axes.get(axis_id) if isinstance(axis_id, str) else None
            if (
                definition is None
                or not isinstance(definition.get("value_range"), list)
                or len(definition["value_range"]) != 2
            ):
                continue
            resolved[axis_id] = {
                "axis_id": axis_id,
                "value": value,
                "neutral_value": neutral,
                "semantic_group": definition.get("semantic_group", ""),
                "value_range": list(definition["value_range"]),
            }
    return list(resolved.values())


def _speech_semantic_steps(
    semantic_steps: list[Mapping[str, Any] | None],
    plans: list[Mapping[str, Any]],
    step_windows: list[Mapping[str, Any]],
    profile: Mapping[str, Any],
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for index, window in enumerate(step_windows):
        semantic_step = semantic_steps[index]
        result.append(
            {
                "index": index,
                "start_ms": window["start_ms"],
                "end_ms": window["end_ms"],
                "duration_weight": window["duration_weight"],
                "axes": _semantic_axes_for_speech(
                    [semantic_step],
                    profile,
                ),
                "parameters": plans[index]["parameters"],
            }
        )
    return result


def _build_semantic_motion(
    *,
    intent: Mapping[str, Any],
    profile: Mapping[str, Any],
    step_results: list[Mapping[str, Any] | None],
    step_windows: list[Mapping[str, Any]],
    timing: Mapping[str, Any],
    timing_source: str,
    performance_governor_diagnostics: Mapping[str, Any],
) -> dict[str, Any]:
    steps: list[dict[str, Any]] = []
    for index, semantic_step in enumerate(step_results):
        if not isinstance(semantic_step, Mapping):
            continue
        window = step_windows[index]
        step: dict[str, Any] = {
            "durationWeight": window["duration_weight"],
            "axes": semantic_step.get("axes", []),
        }
        if "ms" in intent["motion_steps"][index]:
            step["window"] = {
                "startMs": window["start_ms"],
                "durationMs": window["end_ms"] - window["start_ms"],
            }
        steps.append(step)
    first = next(step for step in step_results if isinstance(step, Mapping))
    first_diagnostics = first.get("diagnostics", {})
    return {
        "schemaVersion": COMPILED_SEMANTIC_MOTION_SCHEMA_VERSION,
        "profileId": profile["profile_id"],
        "profileRevision": profile["revision"],
        "modelId": profile["model_id"],
        "mode": first.get("mode", intent["mode"]),
        "emotionLabel": intent["emotion_label"],
        "intentTags": list(intent["intent_tags"]),
        "performanceCurveHint": intent.get("performance_curve_hint"),
        "kind": "sequence",
        "steps": steps,
        "timing": {
            "timing": dict(timing),
            "resolvedDurationMs": timing["duration_ms"],
            "timingSource": timing_source,
        },
        "diagnostics": {
            "usedActionLibrary": False,
            "compiledParameterCount": 0,
            "timingSource": timing_source,
            "resolvedMode": first.get("mode", intent["mode"]),
            "intensityApplied": any(
                bool(
                    step.get("diagnostics", {}).get("intensityApplied")
                )
                for step in step_results
                if isinstance(step, Mapping)
                and isinstance(step.get("diagnostics"), Mapping)
            ),
            "semanticAxisCount": len(_controlled_axis_ids(step_results)),
            "transformTrace": first_diagnostics.get("transformTrace"),
            "performanceGovernor": dict(performance_governor_diagnostics),
            "warnings": list(performance_governor_diagnostics.get("warnings", [])),
        },
    }


def _validate_semantic_motion_identity(
    plan: Mapping[str, Any],
    semantic_motion: Mapping[str, Any],
) -> str:
    if (
        semantic_motion.get("schemaVersion")
        != COMPILED_SEMANTIC_MOTION_SCHEMA_VERSION
    ):
        return "parameter_plan_v3.semantic_motion_invalid"
    expected_identity = (
        plan.get("model_id"),
        plan.get("profile_id"),
        plan.get("profile_revision"),
    )
    semantic_identity = (
        semantic_motion.get("modelId"),
        semantic_motion.get("profileId"),
        semantic_motion.get("profileRevision"),
    )
    if semantic_identity != expected_identity:
        return "parameter_plan_v3.semantic_motion_identity_mismatch"
    return ""


def _failure(
    reason: str,
    *,
    stage: str,
    input_kind: str = "precompiled_parameter_plan",
) -> MotionCompileResult:
    return MotionCompileResult(
        plan=None,
        reason=reason,
        stage=stage,
        diagnostics={"input_kind": input_kind},
    )
