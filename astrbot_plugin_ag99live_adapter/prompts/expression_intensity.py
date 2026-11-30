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
    "level 0 为自然中性；level 1 时，主要表情轴朝对应语义端点移动约 65%，"
    "配合轴约 40%；level 2 分别约 80% 和 55%；level 3 分别约 92% 和 70%。"
    "百分比表示从 neutral 到对应语义端点的行程比例。以面部轴为主，"
    "主要表情轴直接承载当前情绪，配合轴用于强化或补充表情。"
    "让细微情绪在舞台画面中清晰可见；不必把所有轴推到端点。"
    "左右轻摆可在适合台词和姿态时作为辅助表现，自然省略即可。"
)


__all__ = ["EXPRESSION_INTENSITY_GUIDANCE", "build_expression_intensity"]
