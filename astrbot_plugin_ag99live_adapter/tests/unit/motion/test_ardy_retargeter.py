from __future__ import annotations

import pytest


def _profile() -> dict:
    return {
        "model_id": "model-1",
        "profile_id": "profile-1",
        "revision": 1,
        "source_hash": "profile-hash",
        "axes": [
            {
                "id": "head_yaw",
                "control_role": "primary",
                "neutral": 0,
                "value_range": [-100, 100],
                "parameter_bindings": [
                    {
                        "parameter_id": "ParamAngleX",
                        "input_range": [-100, 100],
                        "output_range": [-30, 30],
                        "invert": False,
                        "default_weight": 1,
                    }
                ],
            }
        ],
    }


def _features(angle_degrees: float):
    from astrbot_plugin_ag99live_adapter.motion.ardy.normalizer import (
        BODY_MOTION_FEATURE_SCHEMA,
        BodyMotionFeatureTrack,
    )
    from astrbot_plugin_ag99live_adapter.motion.ardy.service_client import (
        ARDY_CHUNK_SCHEMA,
        ARDY_FPS,
        ARDY_FRAME_COUNT,
    )

    values = (0.0,) * (ARDY_FRAME_COUNT - 1) + (angle_degrees,)
    return BodyMotionFeatureTrack(
        schema_version=BODY_MOTION_FEATURE_SCHEMA,
        source_schema=ARDY_CHUNK_SCHEMA,
        source_start_frame=0,
        fps=ARDY_FPS,
        frame_count=ARDY_FRAME_COUNT,
        values_degrees={"head_yaw": values},
        spine_segment_values_degrees={
            joint_name: {
                axis: (0.0,) * ARDY_FRAME_COUNT
                for axis in ("yaw", "pitch", "roll")
            }
            for joint_name in ("Spine", "Spine1", "Spine2", "Spine3")
        },
    )


def _features_with_body_pitch(
    *, body_pitch: float, head_pitch: float
):
    from astrbot_plugin_ag99live_adapter.motion.ardy.normalizer import (
        BODY_MOTION_FEATURE_SCHEMA,
        BodyMotionFeatureTrack,
    )
    from astrbot_plugin_ag99live_adapter.motion.ardy.service_client import (
        ARDY_CHUNK_SCHEMA,
        ARDY_FPS,
        ARDY_FRAME_COUNT,
    )

    values = {
        "body_pitch": (0.0,) * (ARDY_FRAME_COUNT - 1) + (body_pitch,),
        "head_pitch": (0.0,) * (ARDY_FRAME_COUNT - 1) + (head_pitch,),
    }
    return BodyMotionFeatureTrack(
        schema_version=BODY_MOTION_FEATURE_SCHEMA,
        source_schema=ARDY_CHUNK_SCHEMA,
        source_start_frame=0,
        fps=ARDY_FPS,
        frame_count=ARDY_FRAME_COUNT,
        values_degrees=values,
        spine_segment_values_degrees={
            joint_name: {
                axis: (0.0,) * ARDY_FRAME_COUNT
                for axis in ("yaw", "pitch", "roll")
            }
            for joint_name in ("Spine", "Spine1", "Spine2", "Spine3")
        },
    )


def _body_pitch_profile() -> dict:
    profile = _profile()
    profile["model_id"] = "Mk6_1.0"
    profile["axes"].append(
        {
            "id": "body_pitch",
            "control_role": "primary",
            "neutral": 0,
            "value_range": [-100, 100],
            "parameter_bindings": [
                {
                    "parameter_id": "BodyAngleY",
                    "input_range": [-100, 100],
                    "output_range": [-30, 30],
                    "invert": False,
                    "default_weight": 1,
                }
            ],
        }
    )
    return profile


def test_ardy_angle_mapping_scale_changes_conversion_slope_and_clamps_to_profile(
    install_fake_astrbot,
) -> None:
    install_fake_astrbot()
    from astrbot_plugin_ag99live_adapter.motion.ardy.retargeter import (
        retarget_body_motion_features,
    )

    baseline = retarget_body_motion_features(_features(10), _profile())
    unchanged = retarget_body_motion_features(
        _features(10),
        _profile(),
        angle_mapping_scale=1.0,
    )
    amplified = retarget_body_motion_features(
        _features(10),
        _profile(),
        angle_mapping_scale=2.0,
    )
    capped = retarget_body_motion_features(
        _features(100),
        _profile(),
        angle_mapping_scale=3.0,
    )

    baseline_peak = baseline["channels"][0]["values"][-1]
    assert unchanged == baseline
    assert amplified["channels"][0]["values"][-1] == pytest.approx(
        baseline_peak * 2
    )
    assert capped["channels"][0]["values"][-1] == 30


def test_ardy_angle_mapping_scale_is_validated_in_feature_settings(
    install_fake_astrbot,
) -> None:
    install_fake_astrbot()
    from astrbot_plugin_ag99live_adapter.motion.ardy.service_client import (
        ArdyMotionError,
        ArdyMotionSettings,
    )

    settings = ArdyMotionSettings.from_mapping({"angle_mapping_scale": 1.5})
    assert settings.angle_mapping_scale == 1.5

    with pytest.raises(ArdyMotionError, match="angle_mapping_scale_invalid"):
        ArdyMotionSettings.from_mapping({"angle_mapping_scale": 3.1})


def test_mk6_axis_scale_and_head_body_coupling_are_applied_before_profile_mapping(
    install_fake_astrbot, monkeypatch
) -> None:
    install_fake_astrbot()
    from astrbot_plugin_ag99live_adapter.motion.ardy.retargeter import (
        retarget_body_motion_features_with_diagnostics,
    )

    profile = _body_pitch_profile()
    features = _features_with_body_pitch(body_pitch=10, head_pitch=20)

    baseline, diagnostics = retarget_body_motion_features_with_diagnostics(
        features, profile
    )
    assert baseline["channels"][0]["values"][-1] == pytest.approx(20 / 3)
    assert diagnostics["body_pitch"]["head_body_coupling"] == 0.0

    # The model mapping is the pre-Profile calibration layer. Keep these values
    # local to this test so no unpreviewed gain is shipped as a default.
    from astrbot_plugin_ag99live_adapter.motion.ardy import retargeter

    monkeypatch.setattr(
        retargeter,
        "get_model_ardy_body_mapping",
        lambda _: {
            "schema_version": "ag99.ardy_live2d_mapping.v1",
            "axis_scales": {"body_pitch": 1.5},
            "head_body_coupling": {"body_pitch_from_head_pitch": 0.5},
        },
    )
    mapped, mapped_diagnostics = retarget_body_motion_features_with_diagnostics(
        features, profile
    )

    assert mapped["channels"][0]["values"][-1] == pytest.approx(20)
    assert mapped_diagnostics["body_pitch"]["mapping_scale"] == 1.5
    assert mapped_diagnostics["body_pitch"]["head_body_coupling"] == 0.5


@pytest.mark.parametrize(
    ("mapping", "error"),
    [
        ({"schema_version": "wrong"}, "mapping_schema_invalid"),
        (
            {
                "schema_version": "ag99.ardy_live2d_mapping.v1",
                "axis_scales": {"unknown_axis": 1.0},
                "head_body_coupling": {},
            },
            "mapping_axis_invalid",
        ),
        (
            {
                "schema_version": "ag99.ardy_live2d_mapping.v1",
                "axis_scales": {"body_pitch": 4.0},
                "head_body_coupling": {},
            },
            "mapping_axis_scale_invalid",
        ),
        (
            {
                "schema_version": "ag99.ardy_live2d_mapping.v1",
                "axis_scales": {"body_pitch": -0.1},
                "head_body_coupling": {},
            },
            "mapping_axis_scale_invalid",
        ),
        (
            {
                "schema_version": "ag99.ardy_live2d_mapping.v1",
                "axis_scales": {},
                "head_body_coupling": {"body_pitch_from_head_pitch": 1.1},
            },
            "mapping_head_body_coupling_invalid",
        ),
    ],
)
def test_invalid_model_body_mapping_is_rejected(
    install_fake_astrbot, monkeypatch, mapping, error
) -> None:
    install_fake_astrbot()
    from astrbot_plugin_ag99live_adapter.motion.ardy import retargeter
    from astrbot_plugin_ag99live_adapter.motion.ardy.retargeter import (
        retarget_body_motion_features,
    )
    from astrbot_plugin_ag99live_adapter.motion.ardy.service_client import (
        ArdyMotionError,
    )

    monkeypatch.setattr(retargeter, "get_model_ardy_body_mapping", lambda _: mapping)
    with pytest.raises(ArdyMotionError, match=error):
        retarget_body_motion_features(_features(10), _profile())
