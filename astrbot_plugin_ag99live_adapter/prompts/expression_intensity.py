"""Derive a prompt-only expression intensity tier from Persona tendency."""

from collections.abc import Mapping
from typing import Any


def build_expression_intensity(tendency: Any) -> dict[str, int]:
    values = tendency.values() if isinstance(tendency, Mapping) else ()
    scores = [value for value in values if type(value) is int and 0 <= value <= 10]
    peak_score = max(scores, default=0)
    if peak_score <= 2:
        level = 0
    elif peak_score <= 5:
        level = 1
    elif peak_score <= 7:
        level = 2
    else:
        level = 3
    return {"level": level, "peak_score": peak_score}


EXPRESSION_INTENSITY_GUIDANCE = (
    "表情幅度按 segment.expression_intensity.level 执行，并结合 tendency 的具体情绪方向。"
    "这里的百分比表示从该轴 neutral 到对应语义端点的行程比例，不是统一的轴值。"
    "level 0 表示没有明显情绪倾向，保持自然中性或只做轻微变化。"
    "level 1 的主要表情轴使用 35% 行程，配合轴使用 25%；"
    "level 2 分别使用 65% 和 45%；level 3 分别使用 90% 和 65%。"
    "level 1 及以上按本级幅度执行，主轴和配合轴均不得低于对应行程。"
    "配合轴与主要轴在同一步进入。"
    "表情以眼、眉、嘴的协同为单位：存在两个及以上互补的可用面部轴时，优先组合至少两个；"
    "例如微笑可协同笑眼、嘴形和眉形；惊讶可协同睁眼、眉形和视线；疑惑、悲伤、愤怒与眨眼按当前可用轴组合。"
    "只有单纯看向某处时才使用 gaze-only。"
    "这是舞台表演，情绪需要在小画面中清楚可见；不要把有情绪的台词压成几乎贴着 neutral 的微小变化。"
    "短时强调可以接近语义端点，但不要让互相冲突的面部方向同时出现。"
    "头部、身体和左右轻摆用于补充重心、节奏和舞台强调，不要用它们替代表情。"
    "左右轻摆可在适合台词和姿态时作为补充，自然省略即可，不作强制要求。"
)


__all__ = ["EXPRESSION_INTENSITY_GUIDANCE", "build_expression_intensity"]
