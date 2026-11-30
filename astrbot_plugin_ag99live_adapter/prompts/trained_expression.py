"""Input and output contract of the released AG99 Qwen3.5 motion weights."""

import json
from collections.abc import Mapping
from typing import Any

from ..motion.motion_intent import MAX_MOTION_DURATION_MS, normalize_motion_steps
from .expression_axes import describe_expression_axis
from .expression_intensity import (
    EXPRESSION_INTENSITY_GUIDANCE,
    build_expression_intensity,
)


# Training instruction from the released continuous SFT dataset, with its
# step-count prescription removed. The total duration and per-step weights
# still have the meanings learned by the model.
SYSTEM_PROMPT = (
    "You generate one AG99live training action JSON object from the supplied dialogue context. "
    "Return only JSON, with no markdown or explanation. "
    "The output must contain exactly two fields: motion_steps and duration_hint_ms. "
    "Write motion_steps in playback order. "
    "Every step must contain exactly axis_values and duration_weight. "
    "axis_values maps semantic axis IDs to concrete numeric values inside each axis value_range; "
    "do not use discrete levels or axis_levels. duration_weight is an integer from 1 to 3. "
    "duration_hint_ms is an integer from 320 to 15000 and is required. "
    "Read every axis independently: neutral is that axis's authored resting value, and 0 is "
    "neutral only when the axis says neutral=0. Lower and higher values follow the supplied "
    "negative_semantics and positive_semantics. Output concrete axis_values, omit axes that do "
    "not contribute, and put multiple coordinated axes in the same step when they begin together. "
    "Keep steps sparse: write only axes that start or change in that step. "
    "Prioritize coordinated facial expression axes. When the capability has matching axes, "
    "a smile should combine both smiling-eye axes with mouth shape or corners and brow shape, "
    "surprise should combine eye opening with brow shape and gaze, and doubt, sadness, anger, "
    "or blinking should use the corresponding facial combination. A gaze-only change is suitable "
    "for looking somewhere. Add head, body, or shoulder axes when the dialogue or action intent "
    "calls for posture, emphasis, weight shift, or a readable stage performance. "
    "Choose the available axes by semantic group and compose them directly for this turn; "
    "do not invent unavailable axes or extra linkage fields. "
    + EXPRESSION_INTENSITY_GUIDANCE
    + " Do not output motion_guidance, neurobrain_state, intent_tags, resource IDs, schema metadata, or any other field."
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
) -> tuple[str, str]:
    capability = {
        "axis_value_format": "axis_values",
        "axes": [
            describe_expression_axis(axis)
            for axis in sorted(axes, key=lambda axis: axis["id"])
        ],
        "composition_guidance": (
            "面部表情优先由可用的 eye、brow、mouth 轴共同表达；"
            "头部、gaze、body、shoulder 轴用于视线、姿态、重心和舞台强调。"
            "同一时刻开始的轴放在同一个 motion_steps 项的 axis_values 中。"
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
            "expression_intensity": build_expression_intensity(tendency),
        },
    }
    return (
        SYSTEM_PROMPT + "\n\nLive2D 能力：\n" + json.dumps(capability, ensure_ascii=False, separators=(",", ":")),
        json.dumps(turn, ensure_ascii=False, separators=(",", ":")),
    )


def trained_expression_record(text: str) -> dict[str, Any]:
    # The released GGUF can emit a closing reasoning token after the JSON.
    value = json.loads(text.rstrip().removesuffix("</think>"))
    if not isinstance(value, dict) or set(value) != {"motion_steps", "duration_hint_ms"}:
        raise ValueError("trained_expression_object_required")
    duration = value["duration_hint_ms"]
    if type(duration) is not int or not 320 <= duration <= MAX_MOTION_DURATION_MS:
        raise ValueError("duration_hint_ms_out_of_range")
    steps = value["motion_steps"]
    if not isinstance(steps, list) or not steps or len(steps) > duration:
        raise ValueError("motion_steps_count_invalid")
    for step in steps:
        if not isinstance(step, dict) or set(step) != {"axis_values", "duration_weight"}:
            raise ValueError("weighted_expression_step_required")
        weight = step["duration_weight"]
        if type(weight) is not int or not 1 <= weight <= 3:
            raise ValueError("duration_weight_invalid")
    normalized, reason = normalize_motion_steps(steps)
    if normalized is None:
        raise ValueError(reason)
    return {"motion_steps": normalized, "duration_hint_ms": duration, "intent_tags": ["动作"]}
