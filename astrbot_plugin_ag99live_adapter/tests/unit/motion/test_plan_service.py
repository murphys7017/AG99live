from __future__ import annotations

from astrbot_plugin_ag99live_adapter.motion.compiler import MotionPlanService


def _profile() -> dict:
    return {
        "schema_version": "ag99.semantic_axis_profile.v3",
        "profile_id": "profile-1",
        "model_id": "model-1",
        "revision": 1,
        "axes": [
            {
                "id": "head_yaw",
                "value_range": [-100, 100],
                "parameter_bindings": [
                    {
                        "parameter_id": "ParamAngleX",
                        "output_range": [-30, 30],
                    }
                ],
            }
        ],
    }


def _plan() -> dict:
    return {
        "schema_version": "engine.parameter_plan.v3",
        "profile_id": "profile-1",
        "profile_revision": 1,
        "model_id": "model-1",
        "mode": "expressive",
        "emotion_label": "agreeable",
        "timing": {
            "duration_ms": 1000,
            "blend_in_ms": 180,
            "hold_ms": 570,
            "blend_out_ms": 250,
        },
        "parameters": [
            {
                "axis_id": "head_yaw",
                "parameter_id": "ParamAngleX",
                "activation_at_ms": 0,
                "target_value": 12,
                "neutral_target_value": 0,
                "weight": 1,
                "input_value": 40,
                "source": "semantic_axis",
                "dynamics": {
                    "max_velocity": 100,
                    "max_acceleration": 300,
                    "max_speech_offset": 3,
                    "response": {"kind": "bounded"},
                },
            }
        ],
    }


def _semantic_motion() -> dict:
    return {
        "schemaVersion": "engine.compiled_semantic_motion.v1",
        "modelId": "model-1",
        "profileId": "profile-1",
        "profileRevision": 1,
    }


def _manual_pose_profile() -> dict:
    profile = {
        "schema_version": "ag99.semantic_axis_profile.v3",
        "profile_id": "profile-1",
        "model_id": "model-1",
        "source_hash": "profile-source-hash",
        "revision": 1,
        "axes": [],
        "relation_graph": {
            "schema_version": "ag99.semantic_axis_relation_graph.v1",
            "edges": [
                {
                    "id": "head-to-body",
                    "source_axis_id": "head_yaw",
                    "target_axis_id": "body_roll",
                    "kind": "derive",
                    "mode": "same_direction",
                    "scale": 0.5,
                    "deadzone": 1,
                    "max_delta": 40,
                }
            ],
        },
    }
    for axis_id, parameter_id, role, semantic_group in (
        ("head_yaw", "ParamAngleX", "primary", "head"),
        ("body_roll", "ParamAngleY", "derived", "body"),
    ):
        profile["axes"].append(
            {
                "id": axis_id,
                "control_role": role,
                "semantic_group": semantic_group,
                "neutral": 0,
                "value_range": [-100, 100],
                "soft_range": [-5, 5],
                "strong_range": [-80, 80],
                "dynamics": {
                    "max_velocity": 100,
                    "max_acceleration": 300,
                    "max_speech_offset_ratio": 0.1,
                },
                "parameter_bindings": [
                    {
                        "parameter_id": parameter_id,
                        "input_range": [-100, 100],
                        "output_range": [-30, 30],
                        "default_weight": 1,
                        "invert": False,
                    }
                ],
            }
        )
    return profile


def _manual_pose_intent() -> dict:
    return {
        "schema_version": "engine.motion_intent.v4",
        "model_id": "model-1",
        "profile_id": "profile-1",
        "profile_revision": 1,
        "mode": "expressive",
        "emotion_label": "curious",
        "intent_tags": ["preview"],
        "axis_values": {"head_yaw": 40},
    }


def test_motion_plan_service_accepts_matching_precompiled_plan() -> None:
    profile = _profile()
    service = MotionPlanService(get_profile_snapshot=lambda: profile)

    result = service.validate_precompiled_plan(
        _plan(),
        semantic_motion=_semantic_motion(),
    )

    assert result.ok
    assert result.plan is not None
    assert result.plan["parameters"][0]["parameter_id"] == "ParamAngleX"


def test_motion_plan_service_rejects_profile_and_binding_mismatches() -> None:
    profile = _profile()
    service = MotionPlanService(get_profile_snapshot=lambda: profile)
    mismatched_identity = _plan()
    mismatched_identity["profile_revision"] = 2

    identity_result = service.validate_precompiled_plan(
        mismatched_identity,
        semantic_motion=_semantic_motion(),
    )

    assert not identity_result.ok
    assert identity_result.reason == "parameter_plan_v3.profile_identity_mismatch"

    mismatched_binding = _plan()
    mismatched_binding["parameters"][0]["parameter_id"] = "ParamAngleY"
    binding_result = service.validate_precompiled_plan(
        mismatched_binding,
        semantic_motion=_semantic_motion(),
    )

    assert not binding_result.ok
    assert binding_result.reason == "parameter_plan_v3.parameter_not_bound:ParamAngleY"


def test_motion_plan_service_rejects_semantic_record_identity_mismatch() -> None:
    profile = _profile()
    service = MotionPlanService(get_profile_snapshot=lambda: profile)
    semantic_motion = _semantic_motion()
    semantic_motion["profileRevision"] = 2

    result = service.validate_precompiled_plan(
        _plan(),
        semantic_motion=semantic_motion,
    )

    assert not result.ok
    assert result.reason == "parameter_plan_v3.semantic_motion_identity_mismatch"


def test_motion_plan_service_compiles_manual_pose_with_intensity_and_relations() -> None:
    profile = _manual_pose_profile()
    service = MotionPlanService(
        get_profile_snapshot=lambda: profile,
        get_settings_snapshot=lambda: {
            "motion_engine_intensity_scale": {"value": "1.5"}
        },
    )

    result = service.compile_manual_pose_intent(_manual_pose_intent())

    assert result.ok
    assert result.plan is not None
    assert result.semantic_motion is not None
    assert result.plan["timing"]["duration_ms"] == 1000
    assert [item["axis_id"] for item in result.plan["parameters"]] == [
        "body_roll",
        "head_yaw",
    ]
    assert result.plan["parameters"][1]["input_value"] == 60
    assert result.semantic_motion["axes"][1]["value"] == 60
    assert result.semantic_motion["diagnostics"]["transformTrace"]["rawAxisValues"] == {
        "head_yaw": 40
    }


def test_explicit_primary_body_axis_is_not_compressed_by_head_follow_relation() -> None:
    profile = _manual_pose_profile()
    body_axis = next(axis for axis in profile["axes"] if axis["id"] == "body_roll")
    body_axis["control_role"] = "primary"
    profile["relation_graph"]["edges"] = [
        {
            "id": "head-to-body",
            "source_axis_id": "head_yaw",
            "target_axis_id": "body_roll",
            "kind": "bounded_ratio",
            "mode": "same_direction",
            "scale": 0.5,
            "deadzone": 1,
            "max_delta": 40,
        }
    ]
    intent = _manual_pose_intent()
    intent["axis_values"] = {"head_yaw": 40, "body_roll": 70}
    service = MotionPlanService(
        get_profile_snapshot=lambda: profile,
        get_settings_snapshot=lambda: {
            "motion_engine_intensity_scale": {"value": "1.0"}
        },
    )

    result = service.compile_manual_pose_intent(intent)

    assert result.ok
    assert result.semantic_motion is not None
    body_axis_result = next(
        axis for axis in result.semantic_motion["axes"] if axis["axisId"] == "body_roll"
    )
    assert body_axis_result["value"] == 70
    assert body_axis_result["source"] == "semantic_axis"


def test_motion_plan_service_rejects_manual_pose_identity_and_missing_settings() -> None:
    profile = _manual_pose_profile()
    configured_service = MotionPlanService(
        get_profile_snapshot=lambda: profile,
        get_settings_snapshot=lambda: {
            "motion_engine_intensity_scale": {"value": "1.5"}
        },
    )
    missing_settings_service = MotionPlanService(
        get_profile_snapshot=lambda: profile,
        get_settings_snapshot=lambda: {},
    )
    mismatched_intent = _manual_pose_intent()
    mismatched_intent["profile_revision"] = 2

    mismatch_result = configured_service.compile_manual_pose_intent(mismatched_intent)
    settings_result = missing_settings_service.compile_manual_pose_intent(
        _manual_pose_intent()
    )

    assert not mismatch_result.ok
    assert mismatch_result.reason == "motion_intent_profile_identity_mismatch"
    assert not settings_result.ok
    assert settings_result.reason == "motion_settings_intensity_scale_invalid"
