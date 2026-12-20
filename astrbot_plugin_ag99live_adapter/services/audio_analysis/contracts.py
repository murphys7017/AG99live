"""Bounded input and output contracts for Adapter-side audio analysis."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal

AudioAnalysisStatus = Literal["ready", "unavailable", "failed"]


@dataclass(frozen=True, slots=True)
class AudioStreamIdentity:
    turn_id: str
    message_id: str
    sequence: int
    stream_id: str

    def __post_init__(self) -> None:
        for name, value in (
            ("turn_id", self.turn_id),
            ("message_id", self.message_id),
            ("stream_id", self.stream_id),
        ):
            if not isinstance(value, str) or not value.strip() or len(value) > 256:
                raise ValueError(f"audio_feature_{name}_invalid")
        if type(self.sequence) is not int or not 0 <= self.sequence <= 2**53 - 1:
            raise ValueError("audio_feature_sequence_invalid")


@dataclass(frozen=True, slots=True)
class PcmAudioChunk:
    identity: AudioStreamIdentity
    sample_rate: int
    sample_offset: int
    pcm16le: bytes

    def __post_init__(self) -> None:
        if not isinstance(self.identity, AudioStreamIdentity):
            raise ValueError("audio_feature_identity_invalid")
        if type(self.sample_rate) is not int or not 8_000 <= self.sample_rate <= 192_000:
            raise ValueError("audio_feature_sample_rate_invalid")
        if type(self.sample_offset) is not int or self.sample_offset < 0:
            raise ValueError("audio_feature_sample_offset_invalid")
        if not isinstance(self.pcm16le, bytes) or len(self.pcm16le) > 1024 * 1024:
            raise ValueError("audio_feature_pcm_chunk_invalid")
        if len(self.pcm16le) % 2:
            raise ValueError("audio_feature_pcm_alignment_invalid")


@dataclass(frozen=True, slots=True)
class AudioFeatureFrame:
    frame_index: int
    t_ms: float
    voiced: bool
    speech_energy: float
    speech_emphasis: float
    lip_sync_intensity: float
    mouth_round: float
    mouth_wide: float
    speech_head_gain: float
    speech_body_gain: float
    posture_phase: float
    posture_strength: float

    def __post_init__(self) -> None:
        if type(self.frame_index) is not int or not 0 <= self.frame_index <= 2**53 - 1:
            raise ValueError("audio_feature_frame_index_invalid")
        if not _is_finite_number(self.t_ms) or self.t_ms < 0:
            raise ValueError("audio_feature_timestamp_invalid")
        if type(self.voiced) is not bool:
            raise ValueError("audio_feature_voiced_invalid")
        for name in (
            "speech_energy",
            "speech_emphasis",
            "lip_sync_intensity",
            "mouth_round",
            "mouth_wide",
            "speech_head_gain",
            "speech_body_gain",
            "posture_strength",
        ):
            value = getattr(self, name)
            if not _is_finite_number(value) or not 0.0 <= value <= 1.0:
                raise ValueError(f"audio_feature_{name}_invalid")
        if (
            not _is_finite_number(self.posture_phase)
            or not 0.0 <= self.posture_phase < 2 * math.pi
        ):
            raise ValueError("audio_feature_posture_phase_invalid")

    def to_payload(self) -> dict[str, int | float | bool]:
        return {
            "frame_index": self.frame_index,
            "t_ms": self.t_ms,
            "voiced": self.voiced,
            "speech_energy": self.speech_energy,
            "speech_emphasis": self.speech_emphasis,
            "lip_sync_intensity": self.lip_sync_intensity,
            "mouth_round": self.mouth_round,
            "mouth_wide": self.mouth_wide,
            "speech_head_gain": self.speech_head_gain,
            "speech_body_gain": self.speech_body_gain,
            "posture_phase": self.posture_phase,
            "posture_strength": self.posture_strength,
        }


def _is_finite_number(value: object) -> bool:
    return (
        type(value) in (int, float)
        and math.isfinite(value)
    )
