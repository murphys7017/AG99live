"""Adapter entry point for validated motion plans."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
import math
from typing import Any

from .contracts import MotionCompileResult
from .manual_pose import compile_manual_pose_intent
from .plan_validation import validate_parameter_plan

COMPILED_SEMANTIC_MOTION_SCHEMA_VERSION = "engine.compiled_semantic_motion.v1"


class MotionPlanService:
    """Compile manual pose inputs and validate plans against current snapshots."""

    def __init__(
        self,
        *,
        get_profile_snapshot: Callable[[], Mapping[str, Any] | None],
        get_settings_snapshot: Callable[[], Mapping[str, Any] | None] | None = None,
    ) -> None:
        self._get_profile_snapshot = get_profile_snapshot
        self._get_settings_snapshot = get_settings_snapshot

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
