"""Derive expression intensity metadata from Persona tendency."""

from collections.abc import Mapping
from typing import Any

DEFAULT_EXPRESSION_INTENSITY_SETTINGS = {
    "neutral_max_score": 0,
    "level_1_max_score": 5,
    "level_2_max_score": 7,
    "level_1_primary_travel_percent": 35,
    "level_1_secondary_travel_percent": 25,
    "level_2_primary_travel_percent": 65,
    "level_2_secondary_travel_percent": 45,
    "level_3_primary_travel_percent": 90,
    "level_3_secondary_travel_percent": 65,
}


def normalize_expression_intensity_settings(value: Any = None) -> dict[str, int]:
    source = value if isinstance(value, Mapping) else {}
    settings: dict[str, int] = {}
    for key, default in DEFAULT_EXPRESSION_INTENSITY_SETTINGS.items():
        raw = source.get(key, default)
        minimum, maximum = (0, 9) if key.endswith("max_score") else (1, 100)
        settings[key] = (
            raw
            if type(raw) is int and minimum <= raw <= maximum
            else default
        )

    if not (
        settings["neutral_max_score"]
        < settings["level_1_max_score"]
        < settings["level_2_max_score"]
        < 10
    ):
        for key in ("neutral_max_score", "level_1_max_score", "level_2_max_score"):
            settings[key] = DEFAULT_EXPRESSION_INTENSITY_SETTINGS[key]
    return settings


def build_expression_intensity(
    tendency: Any,
    settings: Any = None,
) -> dict[str, int]:
    normalized = normalize_expression_intensity_settings(settings)
    values = tendency.values() if isinstance(tendency, Mapping) else ()
    scores = [value for value in values if type(value) is int and 0 <= value <= 10]
    peak_score = max(scores, default=0)
    if peak_score <= normalized["neutral_max_score"]:
        level = 0
    elif peak_score <= normalized["level_1_max_score"]:
        level = 1
    elif peak_score <= normalized["level_2_max_score"]:
        level = 2
    else:
        level = 3
    if level == 0:
        primary_travel_percent = 0
        secondary_travel_percent = 0
    else:
        primary_travel_percent = normalized[
            f"level_{level}_primary_travel_percent"
        ]
        secondary_travel_percent = normalized[
            f"level_{level}_secondary_travel_percent"
        ]
    return {
        "level": level,
        "peak_score": peak_score,
        "primary_travel_percent": primary_travel_percent,
        "secondary_travel_percent": secondary_travel_percent,
    }


def attach_expression_intensity_metadata(
    payload: Any,
    tendency: Any,
    settings: Any = None,
) -> dict[str, Any] | None:
    if not isinstance(payload, Mapping):
        return None
    return {
        **payload,
        "expression_intensity": build_expression_intensity(tendency, settings),
    }


def build_expression_intensity_guidance(settings: Any = None) -> str:
    normalized = normalize_expression_intensity_settings(settings)
    neutral_max = normalized["neutral_max_score"]
    level_1_max = normalized["level_1_max_score"]
    level_2_max = normalized["level_2_max_score"]
    level_1_primary = normalized["level_1_primary_travel_percent"]
    level_1_secondary = normalized["level_1_secondary_travel_percent"]
    level_2_primary = normalized["level_2_primary_travel_percent"]
    level_2_secondary = normalized["level_2_secondary_travel_percent"]
    level_3_primary = normalized["level_3_primary_travel_percent"]
    level_3_secondary = normalized["level_3_secondary_travel_percent"]
    return (
        "segment.expression_intensity.level 和 tendency 只控制眼、眉、嘴等情绪表情轴的方向与幅度；"
        "它们不控制、取消或缩小 segment.actions 指定的动作。即使 tendency 缺失或为中性，"
        "也必须执行 segment.actions。下列行程规则仅适用于情绪表情轴。\n"
        "表情幅度按 segment.expression_intensity.level 执行，并结合 tendency 的具体情绪方向。"
        f"最高有效 tendency 分值按区间映射等级：0–{neutral_max} 为 level 0，"
        f"{neutral_max + 1}–{level_1_max} 为 level 1，"
        f"{level_1_max + 1}–{level_2_max} 为 level 2，"
        f"{level_2_max + 1}–10 为 level 3。"
        "这里的百分比表示从该轴 neutral 到对应语义端点的行程比例，不是统一的轴值。"
        f"level 0 对应最高有效 tendency 分值不超过 {neutral_max}；"
        "level 0 仅表示情绪表情轴使用 neutral，不代表取消动作或身体姿态。"
        "等级只按 tendency 分值区间确定，不因台词措辞另行升降级。"
        f"level 1 的主要表情轴使用 {level_1_primary}% 行程，配合轴使用 {level_1_secondary}%；"
        f"level 2 分别使用 {level_2_primary}% 和 {level_2_secondary}%；"
        f"level 3 分别使用 {level_3_primary}% 和 {level_3_secondary}%。"
        "level 1 及以上按本级幅度执行，主轴和配合轴均不得低于对应行程。"
        "情绪可以细微，但画面表现必须可辨；不要把轻微情绪、轻声说话或温和措辞解释成缩小参数行程。"
        "level 0 使用 neutral；level 1 及以上按对应行程落实已选择的面部轴。"
        "配合轴与主要轴在同一步进入。"
        "表情以眼、眉、嘴的协同为单位：存在两个及以上互补的可用面部轴时，优先组合至少两个；"
        "例如微笑可协同笑眼、嘴形和眉形；惊讶可协同睁眼、眉形和视线；疑惑、悲伤、愤怒与眨眼按当前可用轴组合。"
        "日常说话时，眼睑开合保持在自然 neutral；睁大眼用于惊讶、警觉等明确表现。"
        "笑意、亲近或玩味优先通过可用的笑眼轴呈现；疲惫、怀疑等情绪可使用眼睑收窄或左右不对称。"
        "有明确情绪且 Profile 提供眼部轴时，让眼部表情与嘴或眉共同表达，并随不同情绪阶段变化。"
        "只有单纯看向某处时才使用 gaze-only。"
        "这是舞台表演，情绪需要在小画面中清楚可见；不要把有情绪的台词压成几乎贴着 neutral 的微小变化。"
        "短时强调可以接近语义端点，但不要让互相冲突的面部方向同时出现。"
        "头部、身体和左右轻摆用于补充重心、节奏和舞台强调，不要用它们替代表情。"
        "左右轻摆可在适合台词和姿态时作为补充，自然省略即可，不作强制要求。"
    )


EXPRESSION_INTENSITY_GUIDANCE = build_expression_intensity_guidance()


__all__ = [
    "DEFAULT_EXPRESSION_INTENSITY_SETTINGS",
    "EXPRESSION_INTENSITY_GUIDANCE",
    "attach_expression_intensity_metadata",
    "build_expression_intensity",
    "build_expression_intensity_guidance",
    "normalize_expression_intensity_settings",
]
