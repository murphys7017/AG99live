from __future__ import annotations

import json
from types import SimpleNamespace


def _profile() -> dict:
    from astrbot_plugin_ag99live_adapter.live2d.semantic_axis_profile import (
        build_default_semantic_axis_profile,
    )

    return build_default_semantic_axis_profile(
        model_name="test-model",
        model_payload={
            "parameter_scan": {
                "standard_channels": {
                    "gaze_x": {"primary_parameter_id": "ParamEyeBallX"},
                },
                "parameters": [
                    {"id": "ParamEyeBallX", "name": "Eye Ball X"},
                ],
            }
        },
        source_hash="test-hash",
    )


def _body_axis() -> dict:
    return {
        "id": "head_yaw",
        "control_role": "primary",
        "neutral": 50,
        "value_range": [0, 100],
        "strong_range": [20, 80],
        "parameter_bindings": [
            {"parameter_id": "ParamAngleX", "default_weight": 1},
        ],
    }


def _body_features():
    from astrbot_plugin_ag99live_adapter.motion.ardy.normalizer import (
        BODY_MOTION_FEATURE_SCHEMA,
        BodyMotionFeatureTrack,
    )
    from astrbot_plugin_ag99live_adapter.motion.ardy.service_client import (
        ARDY_CHUNK_SCHEMA,
        ARDY_FPS,
        ARDY_FRAME_COUNT,
    )

    yaw_values = (0.0,) * (ARDY_FRAME_COUNT - 1) + (45.0,)
    return BodyMotionFeatureTrack(
        schema_version=BODY_MOTION_FEATURE_SCHEMA,
        source_schema=ARDY_CHUNK_SCHEMA,
        source_start_frame=0,
        fps=ARDY_FPS,
        frame_count=ARDY_FRAME_COUNT,
        values_degrees={"head_yaw": yaw_values},
        spine_segment_values_degrees={},
    )


def test_ardy_expression_converts_flat_timed_axes_to_runtime_motion_steps(
    install_fake_astrbot,
    monkeypatch,
) -> None:
    install_fake_astrbot()
    from astrbot_plugin_ag99live_adapter.middleware.interaction_motion import (
        ardy_expression,
    )
    from astrbot_plugin_ag99live_adapter.motion.ardy.semantic_intent import (
        build_ardy_motion_intent,
    )

    async def read_model_output(*_args, **_kwargs) -> str:
        return json.dumps({
            "body_prompt": None,
            "face_steps": [{"ms": 180, "gaze_x": 65}],
        })

    monkeypatch.setattr(ardy_expression, "read_text_chat_stream", read_model_output)
    plan = ardy_expression.plan_ardy_expression

    import asyncio

    result = asyncio.run(
        plan(
            provider=object(),
            prepared_context=SimpleNamespace(
                current_user_text="看向左边。",
                persona_guidance={},
                contexts=(),
            ),
            profile=_profile(),
            assistant_text="我看一下。",
            segment_intent={"actions": [], "tendency": {}},
            timeout_seconds=1,
        )
    )

    assert result.face_error == ""
    assert result.face_steps == [{"ms": 180, "gaze_x": 65}]
    profile = _profile()
    profile["axes"].append(_body_axis())
    intent = build_ardy_motion_intent(
        profile=profile,
        body_features=_body_features(),
        face_steps=result.face_steps,
        tendency={},
    )
    assert intent["schema_version"] == "engine.motion_intent.v4"
    assert intent["motion_steps"][-1]["axis_values"] == {
        "gaze_x": 65.0,
        "head_yaw": 80.0,
    }
