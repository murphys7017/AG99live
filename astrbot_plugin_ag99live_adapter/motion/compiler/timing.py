from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

MIN_DURATION_MS = 320
MAX_DURATION_MS = 15_000
DEFAULT_DURATION_MS = 1000


def resolve_motion_timing(
    *,
    mode: str,
    source: str,
    duration_hint_ms: Any,
    target_duration_ms: Any,
    speech_active: bool,
    performance_curve_hint: Mapping[str, Any] | None,
) -> tuple[dict[str, Any], str]:
    hinted_duration = _coerce_duration(duration_hint_ms)
    synced_duration = _coerce_duration(target_duration_ms, minimum=MIN_DURATION_MS)
    duration = DEFAULT_DURATION_MS
    timing_source = "default"
    if hinted_duration is not None:
        duration = hinted_duration
        timing_source = "hint"
    elif synced_duration is not None:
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
        curve_timing = _resolve_curve_timing(idle_duration, performance_curve_hint)
        if curve_timing is not None:
            return curve_timing, timing_source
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

    curve_timing = _resolve_curve_timing(duration, performance_curve_hint)
    if curve_timing is not None:
        return curve_timing, timing_source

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


def _resolve_curve_timing(
    duration_ms: int,
    hint: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    if not isinstance(hint, Mapping):
        return None
    family = hint.get("curve_family")
    entry = hint.get("entry")
    hold = hint.get("hold")
    exit_kind = hint.get("exit")
    energy = hint.get("energy")
    if not all(isinstance(value, str) for value in (family, entry, hold, exit_kind, energy)):
        return None

    entry_ratio = {
        "instant": 0.04,
        "quick": 0.10,
        "slow": 0.24,
        "soft": 0.16,
    }.get(entry, 0.16)
    exit_ratio = {
        "quick": 0.12,
        "slow": 0.30,
        "soft": 0.22,
    }.get(exit_kind, 0.22)
    if family == "quick_in_hold_soft_out":
        entry_ratio = min(entry_ratio, 0.10)
        exit_ratio = max(exit_ratio, 0.22)
        preset = "snap_hold_soft_release"
    elif family == "slow_in_hold_quick_out":
        entry_ratio = max(entry_ratio, 0.22)
        exit_ratio = min(exit_ratio, 0.14)
        preset = "slow_build_quick_release"
    elif family == "pulse_then_settle":
        entry_ratio = min(entry_ratio, 0.09)
        exit_ratio = max(exit_ratio, 0.20)
        preset = "pulse_settle"
    elif family == "soft_breathe":
        entry_ratio = max(entry_ratio, 0.18)
        exit_ratio = max(exit_ratio, 0.26)
        preset = "breathing_swell"
    else:
        preset = "smooth_hold"

    if hold == "short":
        entry_ratio += 0.02
        exit_ratio += 0.02
    elif hold == "long":
        entry_ratio -= 0.02
        exit_ratio -= 0.02
    elif hold == "breathing":
        entry_ratio += 0.01
        exit_ratio += 0.04
    if energy in {"high", "teasing"}:
        entry_ratio = max(0.04, entry_ratio - 0.03)
    elif energy in {"low", "calm"}:
        entry_ratio += 0.03
        exit_ratio += 0.03

    blend_in = max(60, min(round(duration_ms * entry_ratio), 480))
    blend_out = max(100, min(round(duration_ms * exit_ratio), 720))
    hold_ms = duration_ms - blend_in - blend_out
    if hold_ms < 120:
        shortage = 120 - hold_ms
        reduce_out = min(shortage, max(blend_out - 100, 0))
        blend_out -= reduce_out
        shortage -= reduce_out
        blend_in = max(60, blend_in - shortage)
        hold_ms = max(120, duration_ms - blend_in - blend_out)
    return {
        "duration_ms": duration_ms,
        "blend_in_ms": blend_in,
        "hold_ms": hold_ms,
        "blend_out_ms": blend_out,
        "curve_preset": preset,
    }
