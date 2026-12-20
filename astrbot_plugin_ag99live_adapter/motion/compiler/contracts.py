"""Immutable inputs and results for Adapter-side motion compilation."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class MotionCompileContext:
    model_id: str
    profile_id: str
    profile_revision: int
    catalog_source_hash: str
    source: str
    motion_source: str | None
    profile_snapshot: Mapping[str, Any]
    catalog_snapshot: Mapping[str, Any]
    settings_snapshot: Mapping[str, Any]
    assistant_text: str = ""
    speech_cues: tuple[Mapping[str, Any], ...] = ()
    target_duration_ms: int | None = None
    speech_active: bool = False
    expression_intensity: Mapping[str, Any] | None = None
    continuity_hint: Mapping[str, Any] | None = None
    sampling_identity: Mapping[str, str] | None = None


@dataclass(frozen=True, slots=True)
class MotionCompileResult:
    plan: Mapping[str, Any] | None
    reason: str
    stage: str
    diagnostics: Mapping[str, Any]
    feedback: Mapping[str, Any] | None = None
    semantic_motion: Mapping[str, Any] | None = None

    @property
    def ok(self) -> bool:
        return self.plan is not None and not self.reason
