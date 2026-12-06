from __future__ import annotations

from collections.abc import Mapping
from typing import Any

_RECIPE_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "tired_waiting",
        ("tired", "sleepy", "yawn", "疲倦", "困了", "好累", "哈欠"),
    ),
    (
        "quiet_thinking",
        ("think", "thinking", "consider", "ponder", "思考", "想想", "考虑", "琢磨"),
    ),
    (
        "speech_gap",
        ("hesitat", "pause", "wait", "稍等", "等等", "犹豫", "停顿"),
    ),
    (
        "gentle_acknowledge",
        (
            "acknowledge",
            "agree",
            "confirm",
            "understand",
            "listen",
            "attentive",
            "点头",
            "同意",
            "理解",
            "收到",
            "倾听",
            "回应",
        ),
    ),
)


def select_material_recipe(
    *,
    motion_payload: Mapping[str, Any] | None,
    assistant_text: str,
) -> str:
    parts = [assistant_text]
    if isinstance(motion_payload, Mapping):
        tags = motion_payload.get("intent_tags")
        if isinstance(tags, (list, tuple)):
            parts.extend(str(tag) for tag in tags if isinstance(tag, str))
        emotion = motion_payload.get("emotion_label")
        if isinstance(emotion, str):
            parts.append(emotion)
    content = " ".join(parts).lower()
    for recipe_id, keywords in _RECIPE_KEYWORDS:
        if any(keyword in content for keyword in keywords):
            return recipe_id
    return "calm_companion"
