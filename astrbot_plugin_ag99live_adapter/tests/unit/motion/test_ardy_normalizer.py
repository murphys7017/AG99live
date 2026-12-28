from __future__ import annotations

import math

import pytest


def _rotation_x(degrees: float) -> list[float]:
    radians = math.radians(degrees)
    cosine = math.cos(radians)
    sine = math.sin(radians)
    return [1.0, 0.0, 0.0, 0.0, cosine, -sine, 0.0, sine, cosine]


def _chunk_with_final_spine_pitch(pitches: dict[str, float]):
    from astrbot_plugin_ag99live_adapter.motion.ardy.service_client import (
        ARDY_CHUNK_SCHEMA,
        ARDY_FPS,
        ARDY_FRAME_COUNT,
        CORE27_JOINT_NAMES,
        ValidatedArdyChunk,
    )

    identity = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0]
    frame_rotations = [identity.copy() for _ in CORE27_JOINT_NAMES]
    joint_indices = {name: index for index, name in enumerate(CORE27_JOINT_NAMES)}
    for joint_name, degrees in pitches.items():
        frame_rotations[joint_indices[joint_name]] = _rotation_x(degrees)
    local_rotations = [
        value
        for _ in range(ARDY_FRAME_COUNT - 1)
        for _joint_index in CORE27_JOINT_NAMES
        for value in identity
    ]
    local_rotations.extend(value for joint in frame_rotations for value in joint)
    return ValidatedArdyChunk(
        {
            "schema_version": ARDY_CHUNK_SCHEMA,
            "start_frame": 0,
            "fps": ARDY_FPS,
            "frame_count": ARDY_FRAME_COUNT,
            "joint_names": list(CORE27_JOINT_NAMES),
            "local_rotations": local_rotations,
        }
    )


def test_body_pitch_combines_local_pitch_from_all_spine_segments(
    install_fake_astrbot,
) -> None:
    install_fake_astrbot()
    from astrbot_plugin_ag99live_adapter.motion.ardy.normalizer import (
        normalize_ardy_chunk,
    )

    features = normalize_ardy_chunk(
        _chunk_with_final_spine_pitch(
            {"Spine": 5.0, "Spine1": 7.0, "Spine2": 9.0, "Spine3": 11.0}
        )
    )

    assert features.values_degrees["body_pitch"][0] == pytest.approx(0.0)
    assert features.values_degrees["body_pitch"][-1] == pytest.approx(-32.0)
    assert features.values_degrees["head_pitch"][-1] == pytest.approx(0.0)
    assert features.spine_segment_values_degrees["Spine"]["pitch"][-1] == pytest.approx(5.0)
    assert features.spine_segment_values_degrees["Spine3"]["pitch"][-1] == pytest.approx(11.0)


def test_body_pitch_keeps_single_segment_motion(install_fake_astrbot) -> None:
    install_fake_astrbot()
    from astrbot_plugin_ag99live_adapter.motion.ardy.normalizer import (
        normalize_ardy_chunk,
    )

    features = normalize_ardy_chunk(
        _chunk_with_final_spine_pitch({"Spine2": 18.0})
    )

    assert features.values_degrees["body_pitch"][-1] == pytest.approx(-18.0)
