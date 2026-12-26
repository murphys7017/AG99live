"""Select motion examples using the assistant segment's intent."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from .motion_selector_examples import MotionReferenceExamplesResolution

# Signed fractions of the travel from neutral to the corresponding endpoint.
_SCENES = (
    (
        "explain",
        ("解释", "讲述", "展示", "指向"),
        "你看右边那盏灯。刚才还暗着呢，现在亮起来了。嗯，这下我也看清了。",
        (
            (220, {"gaze_x": .76}),
            (680, {"head_yaw": .72}),
            (1050, {"head_roll": -.36}),
            (510, {"head_roll": 0, "mouth_smile": .46}),
            (980, {"gaze_x": 0, "head_yaw": .20}),
            (760, {"head_yaw": 0, "mouth_smile": .74}),
        ),
    ),
    (
        "neutral",
        ("确认", "点头", "简短回应"),
        "嗯，我在听。",
        (
            (180, {"head_pitch": .30}),
            (220, {"head_pitch": 0, "mouth_smile": .35}),
        ),
    ),
    (
        "listening",
        ("倾听", "注视", "亲近"),
        "旁边这位，我看见你了。嗯，我听着。",
        (
            (180, {"gaze_x": -.56}),
            (420, {"head_yaw": -.50, "gaze_x": -.24}),
            (260, {"mouth_smile": .52, "eye_smile_left": .32, "eye_smile_right": .32}),
            (300, {}),
        ),
    ),
    (
        "happy",
        ("开心", "高兴", "喜悦", "微笑"),
        "太好了，我也替你高兴！",
        (
            (160, {"eye_smile_left": .58, "eye_smile_right": .58, "mouth_smile": .62}),
            (420, {"head_roll": -.30, "body_roll": .20}),
            (520, {"head_roll": 0, "body_roll": 0}),
        ),
    ),
    (
        "soothe",
        ("安慰", "陪伴", "温柔"),
        "别着急，我会陪着你。",
        (
            (240, {"gaze_y": -.24, "head_roll": .28}),
            (500, {"eye_smile_left": .26, "eye_smile_right": .26, "mouth_smile": .34}),
            (620, {"gaze_y": 0, "head_roll": 0}),
        ),
    ),
    (
        "surprised",
        ("惊讶", "意外", "震惊"),
        "真的？……太好了。",
        (
            (140, {"eye_open_left": .90, "eye_open_right": .90}),
            (210, {}),
            (330, {"eye_open_left": 0, "eye_open_right": 0, "mouth_smile": .80}),
        ),
    ),
    (
        "confused",
        ("疑惑", "追问", "不理解"),
        "咦，你说的是右边那个？",
        (
            (140, {"gaze_x": .76}),
            (280, {"head_yaw": .48, "head_roll": .72}),
            (320, {}),
            (190, {"gaze_x": 0}),
        ),
    ),
)

_SEQUENCE_PATTERN = re.compile(
    r"(?:先.{0,24}(?:再|然后|随后)|(?:再|然后|随后).{0,24}(?:追问|确认)|"
    r"转折|但是|不过|然而|突然|连续动作)"
)
_TENDENCY_HINTS = {
    "Joy": "joy happy 开心 高兴 喜悦 愉快 微笑",
    "Trust": "trust 信任 亲近 安心",
    "Fear": "fear 害怕 担忧 紧张",
    "Surprise": "surprise surprised 惊讶 意外",
    "Sadness": "sad sadness 悲伤 难过 失落",
    "Disgust": "disgust 厌恶 嫌弃",
    "Anger": "anger angry 愤怒 生气",
    "Anticipation": "anticipation 期待 盼望",
}


def _example(
    category: str,
    tags: tuple[str, ...],
    speech: str,
    beats: tuple[tuple[int, dict[str, float]], ...],
    axes: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    output = []
    for ms, targets in beats:
        point = {"ms": ms}
        for key, amount in targets.items():
            axis = axes.get(key, {})
            bounds, neutral = axis.get("value_range"), axis.get("neutral")
            if not isinstance(bounds, (list, tuple)) or len(bounds) != 2:
                return None
            if not all(type(value) in (float, int) for value in (*bounds, neutral)):
                return None
            if not bounds[0] <= neutral <= bounds[1]:
                return None
            endpoint = bounds[0] if amount < 0 else bounds[1]
            if amount and endpoint == neutral:
                return None
            point[key] = round(neutral + abs(amount) * (endpoint - neutral), 3)
        output.append(point)
    return {
        "category": category,
        "tags": list(tags),
        "input": speech,
        "assistant_text": speech,
        "output": output,
    }


def resolve_expression_examples(
    state: Any,
    axes: dict[str, dict[str, Any]],
    request_text: str,
    *,
    assistant_text: str = "",
    actions: Any = (),
    tendency: Any = None,
) -> MotionReferenceExamplesResolution:
    count = max(0, int(getattr(state, "motion_tuning_fewshot_count", 3)))
    if not count or not getattr(state, "motion_tuning_fewshot_enabled", True):
        return {"examples": [], "diagnostics": []}

    action_text = _action_text(actions)
    tendency_text = _tendency_text(tendency)
    defaults = [
        example
        for category, tags, speech, beats in _SCENES
        if (
            example := _example(category, tags, speech, beats, axes)
        ) is not None
    ]
    if (
        not assistant_text.strip()
        and not action_text
        and not tendency_text
        and not request_text.strip()
    ):
        return {
            "examples": defaults[:count],
            "diagnostics": ["timed_expression_examples"],
        }

    user_candidates = getattr(state, "list_motion_tuning_reference_examples", None)
    user_candidates = user_candidates() if callable(user_candidates) else []
    user_limit = min(
        count,
        max(0, int(getattr(state, "motion_tuning_user_fewshot_count", 0))),
    )
    reviewed = _select_relevant_examples(
        candidates=[
            item
            for item in user_candidates
            if isinstance(item, dict)
            and isinstance(item.get("output"), list)
            and item.get("assistant_text")
        ],
        assistant_text=assistant_text,
        actions=action_text,
        tendency_text=tendency_text,
        user_context=request_text,
        count=user_limit,
    )

    remaining = max(0, count - len(reviewed))
    default_examples = _select_relevant_examples(
        candidates=defaults,
        assistant_text=assistant_text,
        actions=action_text,
        tendency_text=tendency_text,
        user_context=request_text,
        count=remaining,
        excluded_categories={
            str(item.get("category") or "").strip().casefold()
            for item in reviewed
        },
    )
    return {
        "examples": (reviewed + default_examples)[:count],
        "diagnostics": ["timed_expression_examples"],
    }


def _action_text(actions: Any) -> str:
    if not isinstance(actions, (list, tuple)):
        return ""
    return " ".join(
        action.strip()
        for action in actions
        if isinstance(action, str) and action.strip()
    )


def _tendency_text(tendency: Any) -> str:
    if not isinstance(tendency, Mapping):
        return ""
    return " ".join(
        _TENDENCY_HINTS.get(str(dimension), str(dimension))
        for dimension, score in tendency.items()
        if type(score) is int and score > 0
    )


def _select_relevant_examples(
    *,
    candidates: list[dict[str, Any]],
    assistant_text: str,
    actions: str,
    tendency_text: str,
    user_context: str,
    count: int,
    excluded_categories: set[str] | None = None,
) -> list[dict[str, Any]]:
    if count <= 0:
        return []

    assistant_terms = _terms(assistant_text)
    action_terms = _terms(actions)
    tendency_terms = _terms(tendency_text)
    context_terms = _terms(user_context)
    sequence_allowed = bool(_SEQUENCE_PATTERN.search(f"{assistant_text} {actions}"))
    excluded = excluded_categories or set()
    ranked: list[tuple[int, str, str, dict[str, Any]]] = []
    for candidate in candidates:
        category = str(candidate.get("category") or "").strip().casefold()
        if category in excluded:
            continue
        output = candidate.get("output")
        has_multiple_steps = (
            isinstance(output, list) and len(output) > 1
        ) or (
            isinstance(output, dict)
            and isinstance(output.get("motion_steps"), list)
            and len(output["motion_steps"]) > 1
        )
        is_reviewed_sequence = (
            bool(candidate.get("sample_id") or candidate.get("source"))
            and has_multiple_steps
        )
        if is_reviewed_sequence and not sequence_allowed and not action_terms:
            continue

        metadata_parts = [category]
        tags = candidate.get("tags")
        if isinstance(tags, list):
            metadata_parts.extend(tag for tag in tags if isinstance(tag, str))
        if isinstance(output, dict) and isinstance(output.get("intent_tags"), list):
            metadata_parts.extend(
                tag for tag in output["intent_tags"] if isinstance(tag, str)
            )
        metadata_terms = _terms(" ".join(metadata_parts))
        sample_speech_terms = _terms(
            candidate.get("assistant_text") or candidate.get("input") or ""
        )
        candidate_user_terms = _terms(candidate.get("user_text"))

        intent_score = (
            12 * len(action_terms & metadata_terms)
            + 8 * len(action_terms & sample_speech_terms)
            + 5 * len(assistant_terms & sample_speech_terms)
            + 4 * len(tendency_terms & metadata_terms)
            + 2 * len(tendency_terms & sample_speech_terms)
            + 3 * len(assistant_terms & metadata_terms)
        )
        if intent_score < 6:
            continue
        score = intent_score + len(context_terms & candidate_user_terms)
        ranked.append(
            (
                score,
                str(candidate.get("created_at") or ""),
                str(candidate.get("sample_id") or ""),
                candidate,
            )
        )
    ranked.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
    return [candidate for _score, _created_at, _sample_id, candidate in ranked[:count]]


def _terms(value: Any) -> set[str]:
    normalized = " ".join(str(value or "").casefold().split())
    terms: set[str] = set()
    for token in re.findall(r"[a-z0-9_]+|[\u4e00-\u9fff]+", normalized):
        if token.isascii():
            if len(token) >= 2:
                terms.add(token)
            continue
        if len(token) == 1:
            terms.add(token)
            continue
        terms.add(token)
        terms.update(token[index:index + 2] for index in range(len(token) - 1))
    return terms
