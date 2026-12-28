from __future__ import annotations

import pytest

from astrbot_plugin_ag99live_adapter.motion.ardy.normalizer import (
    BODY_MOTION_FEATURE_SCHEMA,
    BodyMotionFeatureTrack,
)
from astrbot_plugin_ag99live_adapter.motion.ardy.retargeter import (
    retarget_body_motion_features,
)
from astrbot_plugin_ag99live_adapter.motion.ardy.service_client import (
    ARDY_CHUNK_SCHEMA,
    ARDY_FPS,
    ARDY_FRAME_COUNT,
    ArdyMotionError,
    ArdyMotionSettings,
)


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


def _features(angle_degrees: float) -> BodyMotionFeatureTrack:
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


def test_ardy_angle_mapping_scale_changes_conversion_slope_and_clamps_to_profile() -> None:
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


def test_ardy_angle_mapping_scale_is_validated_in_feature_settings() -> None:
    settings = ArdyMotionSettings.from_mapping({"angle_mapping_scale": 1.5})
    assert settings.angle_mapping_scale == 1.5

    with pytest.raises(ArdyMotionError, match="angle_mapping_scale_invalid"):
        ArdyMotionSettings.from_mapping({"angle_mapping_scale": 3.1})
