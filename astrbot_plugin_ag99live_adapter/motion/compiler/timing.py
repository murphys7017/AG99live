from __future__ import annotations

import math
from typing import Any

MIN_DURATION_MS = 320
MAX_DURATION_MS = 15_000
DEFAULT_DURATION_MS = 1000


def resolve_motion_timing(
    *,
    mode: str,
    source: str,
    target_duration_ms: Any,
    speech_active: bool,
) -> tuple[dict[str, Any], str]:
    synced_duration = _coerce_duration(target_duration_ms, minimum=MIN_DURATION_MS)
    duration = DEFAULT_DURATION_MS
    timing_source = "default"
    if synced_duration is not None:
        duration = synced_duration
        timing_source = "audio_sync"

    if source == "idle_motion":
        idle_duration = max(3000, min(duration, 10_000))
        transition = round(idle_duration * 0.28)
        return {
            "duration_ms": idle_duration,
            "blend_in_ms": transition,
            "hold_ms": idle_duration - transition * 2,
            "blend_out_ms": transition,
        }, timing_source

    if mode == "idle":
        idle_duration = (
            duration
            if speech_active
            else max(480, min(duration, 2200))
        )
        minimum_hold = 120
        transition_budget = max(0, idle_duration - minimum_hold)
        blend_in = min(420, max(180, round(idle_duration * 0.24)))
        blend_out = min(360, max(160, round(idle_duration * 0.18)))
        if blend_in + blend_out > transition_budget:
            scale = transition_budget / max(1, blend_in + blend_out)
            blend_in = max(80, round(blend_in * scale))
            blend_out = max(80, transition_budget - blend_in)
        return {
            "duration_ms": idle_duration,
            "blend_in_ms": blend_in,
            "hold_ms": max(minimum_hold, idle_duration - blend_in - blend_out),
            "blend_out_ms": blend_out,
        }, timing_source

    blend_in = max(80, min(round(duration * 0.18), 360))
    blend_out = max(120, min(round(duration * 0.25), 520))
    hold = duration - blend_in - blend_out
    if hold < 120:
        shortage = 120 - hold
        reduce_out = min(shortage, max(blend_out - 120, 0))
        blend_out -= reduce_out
        shortage -= reduce_out
        blend_in = max(80, blend_in - shortage)
        hold = max(120, duration - blend_in - blend_out)
    return {
        "duration_ms": duration,
        "blend_in_ms": blend_in,
        "hold_ms": hold,
        "blend_out_ms": blend_out,
    }, timing_source


def _coerce_duration(value: Any, *, minimum: int = MIN_DURATION_MS) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if not math.isfinite(value) or value <= 0:
        return None
    return max(minimum, min(MAX_DURATION_MS, round(value)))
