from __future__ import annotations

import copy

import pytest

from astrbot_plugin_ag99live_adapter.protocol.audio_features import (
    AUDIO_FEATURES_SCHEMA_VERSION,
    FRAME_HOP_MS,
    build_output_audio_features,
    validate_audio_features_payload,
)


def _frame(frame_index: int = 0) -> dict[str, int | float | bool]:
    return {
        "frame_index": frame_index,
        "t_ms": frame_index * FRAME_HOP_MS,
        "voiced": True,
        "speech_energy": 0.25,
        "speech_emphasis": 0.1,
        "lip_sync_intensity": 0.3,
        "mouth_round": 0.2,
        "mouth_wide": 0.1,
        "speech_head_gain": 0.5,
        "speech_body_gain": 0.4,
        "posture_phase": 1.0,
        "posture_strength": 0.25,
    }


def _payload() -> dict[str, object]:
    return {
        "schema_version": AUDIO_FEATURES_SCHEMA_VERSION,
        "sequence": 2,
        "stream_id": "stream-1",
        "feature_seq": 0,
        "frame_hop_ms": FRAME_HOP_MS,
        "status": "ready",
        "final": False,
        "frames": [_frame()],
        "reason": "",
    }


def test_feature_envelope_preserves_segment_identity_and_payload() -> None:
    envelope = build_output_audio_features(
        turn_id="turn-1",
        message_id="message-1",
        sequence=2,
        stream_id="stream-1",
        feature_seq=0,
        frames=[_frame()],
        final=False,
    )

    assert envelope["type"] == "output.audio_features"
    assert envelope["turn_id"] == "turn-1"
    assert envelope["message_id"] == "message-1"
    assert envelope["payload"]["schema_version"] == AUDIO_FEATURES_SCHEMA_VERSION


@pytest.mark.parametrize(
    ("mutate", "reason"),
    [
        (
            lambda payload: payload["frames"][0].update(t_ms=FRAME_HOP_MS),
            "audio_features_timestamp_invalid",
        ),
        (
            lambda payload: payload["frames"][0].update(speech_energy=True),
            "audio_features_speech_energy_invalid",
        ),
        (
            lambda payload: payload.update(unrecognized=True),
            "audio_features_payload_keys_invalid",
        ),
    ],
)
def test_invalid_feature_batch_is_rejected(mutate, reason: str) -> None:
    payload = copy.deepcopy(_payload())
    mutate(payload)

    with pytest.raises(ValueError, match=reason):
        validate_audio_features_payload(
            payload,
            expected_turn_id="turn-1",
            expected_message_id="message-1",
            envelope_turn_id="turn-1",
            envelope_message_id="message-1",
        )


def test_feature_identity_mismatch_is_rejected() -> None:
    with pytest.raises(ValueError, match="audio_features_message_id_mismatch"):
        validate_audio_features_payload(
            _payload(),
            expected_turn_id="turn-1",
            expected_message_id="message-1",
            envelope_turn_id="turn-1",
            envelope_message_id="message-2",
        )
