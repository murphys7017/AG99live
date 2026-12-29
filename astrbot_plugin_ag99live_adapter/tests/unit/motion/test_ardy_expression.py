from __future__ import annotations

import asyncio
import json
import math
from types import SimpleNamespace

import pytest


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


def _body_features(yaw_values=None):
    from astrbot_plugin_ag99live_adapter.motion.ardy.normalizer import (
        BODY_MOTION_FEATURE_SCHEMA,
        BodyMotionFeatureTrack,
    )
    from astrbot_plugin_ag99live_adapter.motion.ardy.service_client import (
        ARDY_CHUNK_SCHEMA,
        ARDY_FPS,
        ARDY_FRAME_COUNT,
    )

    if yaw_values is None:
        yaw_values = (0.0,) * (ARDY_FRAME_COUNT - 1) + (100.0,)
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
        "head_yaw": 100.0,
    }


def test_ardy_expression_prompt_preserves_bidirectional_body_sequence(
    install_fake_astrbot,
    monkeypatch,
) -> None:
    install_fake_astrbot()
    from astrbot_plugin_ag99live_adapter.middleware.interaction_motion import (
        ardy_expression,
    )

    captured: dict[str, str] = {}

    async def read_model_output(*_args, **kwargs) -> str:
        captured["system_prompt"] = kwargs["system_prompt"]
        captured["prompt"] = kwargs["prompt"]
        return json.dumps({
            "body_prompt": (
                "A person smoothly turns their head to the left, passes through "
                "center, then turns to the right in one continuous motion and "
                "settles near center."
            ),
            "face_steps": [],
        })

    monkeypatch.setattr(ardy_expression, "read_text_chat_stream", read_model_output)
    result = asyncio.run(
        ardy_expression.plan_ardy_expression(
            provider=object(),
            prepared_context=SimpleNamespace(
                current_user_text="左右扭头。",
                persona_guidance={},
                contexts=(),
            ),
            profile=_profile(),
            assistant_text="好，我来左右转一下。",
            segment_intent={"actions": ["左右扭头"], "tendency": {}},
            timeout_seconds=1,
            turn_id="turn-sequence",
            segment_index=0,
        )
    )

    assert result.body_error == ""
    assert result.body_prompt is not None
    assert "左右扭头" in captured["prompt"]
    assert "先清楚地向左转头" in captured["system_prompt"]
    assert "不要只写“turns their head to the left”" in captured["system_prompt"]
    assert "经过中间位置" in captured["system_prompt"]


def test_ardy_body_angle_maps_to_full_semantic_axis_range_and_clamps(
    install_fake_astrbot,
) -> None:
    install_fake_astrbot()
    from astrbot_plugin_ag99live_adapter.motion.ardy.semantic_intent import (
        build_ardy_motion_intent,
    )
    from astrbot_plugin_ag99live_adapter.motion.ardy.service_client import (
        ARDY_FRAME_COUNT,
    )

    profile = _profile()
    profile["axes"].append(_body_axis())
    cases = (
        (0.0, 50.0),
        (50.0, 75.0),
        (100.0, 100.0),
        (150.0, 100.0),
        (-100.0, 0.0),
    )
    for angle, expected in cases:
        intent = build_ardy_motion_intent(
            profile=profile,
            body_features=_body_features(
                yaw_values=(angle,) * ARDY_FRAME_COUNT,
            ),
            face_steps=(),
        )
        assert intent["motion_steps"][-1]["axis_values"]["head_yaw"] == pytest.approx(
            expected
        )


def test_ardy_body_track_uses_adaptive_nonuniform_keyframes(
    install_fake_astrbot,
) -> None:
    install_fake_astrbot()
    from astrbot_plugin_ag99live_adapter.motion.ardy.semantic_intent import (
        build_ardy_motion_intent,
    )
    from astrbot_plugin_ag99live_adapter.motion.ardy.service_client import (
        ARDY_FRAME_COUNT,
    )

    profile = _profile()
    profile["axes"].append(_body_axis())
    yaw_values = tuple(
        100.0 * math.sin(6.0 * math.pi * index / (ARDY_FRAME_COUNT - 1))
        for index in range(ARDY_FRAME_COUNT)
    )
    intent = build_ardy_motion_intent(
        profile=profile,
        body_features=_body_features(yaw_values),
        face_steps=[
            {"ms": 300, "gaze_x": 65},
            {"ms": 700},
        ],
    )

    steps = intent["motion_steps"]
    durations = [step["ms"] for step in steps]
    end_times = []
    elapsed = 0
    for duration in durations:
        elapsed += duration
        end_times.append(elapsed)

    assert len(steps) > 8
    assert len(set(durations)) > 1
    assert sum(durations) == 2000
    assert 600 in end_times
    assert max(step["axis_values"].get("head_yaw", 50) for step in steps) > 79
    assert min(step["axis_values"].get("head_yaw", 50) for step in steps) < 21


def test_ardy_face_plan_accepts_more_than_eight_sparse_steps(
    install_fake_astrbot,
    monkeypatch,
) -> None:
    install_fake_astrbot()
    from astrbot_plugin_ag99live_adapter.middleware.interaction_motion import (
        ardy_expression,
    )
    from astrbot_plugin_ag99live_adapter.motion.ardy.semantic_intent import (
        MAX_ARDY_FACE_STEPS,
        build_ardy_motion_intent,
    )

    face_steps = [
        {"ms": 100, "gaze_x": 40 + index * 2}
        for index in range(12)
    ]

    async def read_model_output(*_args, **_kwargs) -> str:
        return json.dumps({
            "body_prompt": None,
            "face_steps": face_steps,
        })

    monkeypatch.setattr(ardy_expression, "read_text_chat_stream", read_model_output)
    result = asyncio.run(
        ardy_expression.plan_ardy_expression(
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

    assert MAX_ARDY_FACE_STEPS == 40
    assert result.face_error == ""
    assert len(result.face_steps) == 12
    assert f"最多 {MAX_ARDY_FACE_STEPS} 步" in ardy_expression.ARDY_EXPRESSION_SYSTEM_PROMPT

    intent = build_ardy_motion_intent(
        profile=_profile(),
        body_features=None,
        face_steps=result.face_steps,
    )
    assert len(intent["motion_steps"]) == 12
