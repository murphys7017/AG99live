from __future__ import annotations

from typing import Any

from astrbot_plugin_ag99live_adapter.prompts.expression_examples import (
    resolve_expression_examples,
)


class _RuntimeState:
    motion_tuning_fewshot_enabled = True
    motion_tuning_fewshot_count = 4
    motion_tuning_user_fewshot_count = 3

    def __init__(self, samples: list[dict[str, Any]] | None = None) -> None:
        self.samples = samples or []

    def list_motion_tuning_reference_examples(self) -> list[dict[str, Any]]:
        return self.samples


def _axes() -> dict[str, dict[str, Any]]:
    axis_ids = {
        "gaze_x",
        "gaze_y",
        "head_yaw",
        "head_roll",
        "head_pitch",
        "body_roll",
        "eye_smile_left",
        "eye_smile_right",
        "eye_open_left",
        "eye_open_right",
        "mouth_smile",
    }
    return {
        axis_id: {"value_range": [0, 100], "neutral": 50}
        for axis_id in axis_ids
    }


def test_explicit_action_selects_matching_reference_with_neutral_tendency() -> None:
    resolution = resolve_expression_examples(
        _RuntimeState(),
        _axes(),
        "谢谢你",
        assistant_text="好，我知道了。",
        actions=["点头"],
        tendency={},
    )

    assert resolution["examples"]
    assert resolution["examples"][0]["category"] == "neutral"
    assert resolution["examples"][0]["output"][0]["head_pitch"] > 50


def test_assistant_segment_and_tendency_select_matching_emotion_example() -> None:
    resolution = resolve_expression_examples(
        _RuntimeState(),
        _axes(),
        "用户说了一个好消息",
        assistant_text="我今天特别高兴，真的很开心。",
        actions=[],
        tendency={"Joy": 8},
    )

    assert resolution["examples"]
    assert resolution["examples"][0]["category"] == "happy"


def test_unrelated_user_context_does_not_force_an_example() -> None:
    resolution = resolve_expression_examples(
        _RuntimeState(),
        _axes(),
        "用户刚才提到咖啡",
        assistant_text="ordinary words without matching motion meaning",
        actions=[],
        tendency={},
    )

    assert resolution["examples"] == []


def test_context_free_preview_keeps_default_example_coverage() -> None:
    resolution = resolve_expression_examples(
        _RuntimeState(),
        _axes(),
        "",
    )

    assert [item["category"] for item in resolution["examples"]] == [
        "explain",
        "neutral",
        "listening",
        "happy",
    ]


def test_reviewed_sample_ranking_uses_assistant_intent_before_user_context() -> None:
    sample = {
        "sample_id": "sample-nod",
        "category": "custom",
        "created_at": "2026-12-27T00:00:00+00:00",
        "tags": ["点头"],
        "user_text": "另一件完全不同的事情",
        "assistant_text": "嗯，我知道了。",
        "output": [{"ms": 200, "head_pitch": 75}],
    }
    resolution = resolve_expression_examples(
        _RuntimeState([sample]),
        _axes(),
        "咖啡现在怎么样",
        assistant_text="嗯，好，我知道了。",
        actions=["点头"],
        tendency={},
    )

    assert resolution["examples"][0]["sample_id"] == "sample-nod"
