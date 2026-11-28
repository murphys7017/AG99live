import pytest


def test_expression_record_preserves_timing_and_sparse_axes(install_fake_astrbot):
    install_fake_astrbot()
    from astrbot_plugin_ag99live_adapter.motion.provider_contract import expression_record

    points = [{"ms": 140, "gaze_x": 68}, {"ms": 300}, {"ms": 260, "head_yaw": 62}]
    result = expression_record(points)
    assert [{"ms": step["ms"], **step["axis_values"]} for step in result["motion_steps"]] == points
    with pytest.raises(ValueError):
        expression_record([{"ms": -20, "gaze_x": 68}])


def test_timed_expression_record_recovers_truncation_and_caps_steps(install_fake_astrbot):
    install_fake_astrbot()
    from astrbot_plugin_ag99live_adapter.motion.provider_contract import timed_expression_record

    text = "[{\"ms\":140,\"gaze_x\":68},{\"ms\":300},{\"ms\":260,\"mouth_smile\":72}"
    result = timed_expression_record(text)
    assert len(result["motion_steps"]) == 3

    repeated = "[" + ",".join('{"ms":140,"gaze_x":68}' for _ in range(10)) + "]"
    capped = timed_expression_record(repeated)
    assert len(capped["motion_steps"]) == 8


def test_timed_expression_prefix_marks_closed_eight_step_array_as_closed(install_fake_astrbot):
    install_fake_astrbot()
    from astrbot_plugin_ag99live_adapter.motion.provider_contract import (
        decode_timed_expression_prefix,
    )

    text = "[" + ",".join('{"ms":140,"gaze_x":68}' for _ in range(8)) + "]"
    points, status = decode_timed_expression_prefix(text)
    assert len(points) == 8
    assert status == "closed"
