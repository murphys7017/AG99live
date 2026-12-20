from __future__ import annotations

import numpy as np
import pytest

from astrbot_plugin_ag99live_adapter.services.audio_analysis import (
    AudioDspProcessor,
    AudioStreamIdentity,
    PcmAudioChunk,
)


def _pcm16le(samples: np.ndarray) -> bytes:
    quantized = np.clip(np.rint(samples * 32767.0), -32768, 32767).astype("<i2")
    return quantized.tobytes()


def _tone(sample_count: int, sample_rate: int = 32_000) -> np.ndarray:
    time = np.arange(sample_count, dtype=np.float32) / sample_rate
    envelope = np.minimum(1.0, time * 18.0)
    return 0.25 * envelope * np.sin(2.0 * np.pi * 220.0 * time)


def test_silence_produces_bounded_quiet_features() -> None:
    processor = AudioDspProcessor(32_000)
    frames = processor.append_pcm16le(
        bytes(32_000 * 2),
        sample_offset=0,
        final=True,
    )

    assert len(frames) == 30
    assert [frame.frame_index for frame in frames] == list(range(30))
    assert [frame.t_ms for frame in frames] == pytest.approx(
        [index * 1000.0 / 30 for index in range(30)]
    )
    assert all(not frame.voiced for frame in frames)
    assert all(frame.speech_energy == 0.0 for frame in frames)
    assert all(frame.lip_sync_intensity == 0.0 for frame in frames)
    assert all(0.0 <= frame.speech_head_gain <= 1.0 for frame in frames)
    assert all(0.0 <= frame.speech_body_gain <= 1.0 for frame in frames)


def test_pcm_chunking_preserves_the_same_frame_track() -> None:
    samples = _tone(32_000)
    pcm = _pcm16le(samples)
    whole = AudioDspProcessor(32_000).append_pcm16le(
        pcm,
        sample_offset=0,
        final=True,
    )

    split = AudioDspProcessor(32_000)
    chunked = []
    sample_offset = 0
    for size in (317, 2048, 8191, 4096, 7777, 9571):
        chunk = pcm[sample_offset * 2 : (sample_offset + size) * 2]
        chunked.extend(
            split.append_pcm16le(
                chunk,
                sample_offset=sample_offset,
            )
        )
        sample_offset += size
    assert sample_offset == samples.size
    chunked.extend(
        split.append_pcm16le(b"", sample_offset=sample_offset, final=True)
    )

    assert len(chunked) == len(whole) == 30
    for expected, actual in zip(whole, chunked, strict=True):
        assert actual == expected
    assert any(frame.voiced for frame in whole)
    assert max(frame.speech_energy for frame in whole) > 0.1
    assert max(frame.lip_sync_intensity for frame in whole) > 0.1
    assert max(frame.posture_strength for frame in whole) > 0.1
    assert max(frame.speech_head_gain for frame in whole) <= 1.0
    assert max(frame.speech_body_gain for frame in whole) <= 1.0


def test_contract_rejects_invalid_identity_and_pcm_alignment() -> None:
    with pytest.raises(ValueError, match="audio_feature_turn_id_invalid"):
        AudioStreamIdentity("", "message", 0, "stream")

    identity = AudioStreamIdentity("turn", "message", 0, "stream")
    with pytest.raises(ValueError, match="audio_feature_pcm_alignment_invalid"):
        PcmAudioChunk(identity, 32_000, 0, b"\x00")
