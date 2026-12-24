"""Input and output contract of the current Qwen3.5 timed-motion weights."""

import json
from collections.abc import Mapping
from typing import Any

from ..motion.provider_contract import timed_expression_record
from .expression_axes import describe_expression_axis
from .expression_intensity import (
    EXPRESSION_INTENSITY_GUIDANCE,
    build_expression_intensity,
    build_expression_intensity_guidance,
)


# The model-specific route now uses the same timed-ms output as the generic
# provider route. Keeping the prompt builder separate lets the model retain
# its tuned capability guidance without keeping a second motion protocol.
SYSTEM_PROMPT = (
    "You generate one AG99live timed motion array from the supplied dialogue context. "
    "Return only JSON, with no markdown or explanation. "
    "Output a JSON array of 1 to 8 points in playback order. "
    "Each point must contain a positive integer ms and concrete semantic axis values. "
    "Only write axes that start or change at that point; omitted axes keep their previous target. "
    "A point containing only ms is a hold. The total duration must not exceed 15000 ms. "
    "Read every axis independently: neutral is that axis's authored resting value, and 0 is "
    "neutral only when the axis says neutral=0. Lower and higher values follow the supplied "
    "negative_semantics and positive_semantics. Output concrete axis values, omit axes that do "
    "not contribute, and put multiple coordinated axes in the same step when they begin together. "
    "Keep steps sparse: write only axes that start or change in that step. "
    "Choose only the supplied axes and compose them for this turn; do not invent unavailable axes "
    "or extra linkage fields. "
    + EXPRESSION_INTENSITY_GUIDANCE
    + " Do not output duration_weight, axis_values, axis_levels, motion_steps, duration_hint_ms, "
    "motion_guidance, neurobrain_state, intent_tags, resource IDs, schema metadata, or any other field."
)


def uses_trained_expression_prompt(provider: Any, provider_id: str) -> bool:
    get_model = getattr(provider, "get_model", None)
    model = (get_model() if callable(get_model) else "") or provider_id
    name = model.rsplit("/", 1)[-1].partition(":")[0].lower()
    return name in {
        "ag99-qwen35-f16", "ag99-qwen35-q8", "ag99-qwen35-q4",
        "ag99live-motion-f16", "ag99live-motion-q8", "ag99live-motion-q4",
    }


def build_trained_expression_prompts(
    axes: list[dict[str, Any]],
    user: str,
    speech: str,
    intent: Mapping[str, Any] | None,
    *,
    expression_intensity_settings: Mapping[str, Any] | None = None,
) -> tuple[str, str]:
    semantic_groups = sorted(
        {
            str(axis.get("semantic_group") or "").strip()
            for axis in axes
            if str(axis.get("semantic_group") or "").strip()
        }
    )
    capability = {
        "axis_value_format": "flat_timed_axes",
        "axes": [
            describe_expression_axis(axis)
            for axis in sorted(axes, key=lambda axis: axis["id"])
        ],
        "composition_guidance": (
            "只从当前列出的能力轴中选择。"
            "同一时刻开始的轴放在同一个 timed-ms 项中。"
            f"当前可用分组：{', '.join(semantic_groups) if semantic_groups else '未标注'}。"
        ),
    }
    intent = intent or {}
    tendency = intent.get("tendency", {})
    turn = {
        "user": user,
        "segment": {
            "speech": speech,
            "actions": intent.get("actions", []),
            "tendency": tendency,
            "expression_intensity": build_expression_intensity(
                tendency,
                expression_intensity_settings,
            ),
        },
    }
    system_prompt = SYSTEM_PROMPT.replace(
        EXPRESSION_INTENSITY_GUIDANCE,
        build_expression_intensity_guidance(expression_intensity_settings),
        1,
    )
    return (
        system_prompt + "\n\nLive2D 能力：\n" + json.dumps(capability, ensure_ascii=False, separators=(",", ":")),
        json.dumps(turn, ensure_ascii=False, separators=(",", ":")),
    )


def trained_expression_record(text: str) -> dict[str, Any]:
    # Keep the trailing reasoning-token tolerance used by the old model route.
    return timed_expression_record(text.rstrip().removesuffix("</think>"))
