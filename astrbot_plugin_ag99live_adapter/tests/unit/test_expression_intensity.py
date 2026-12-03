from astrbot_plugin_ag99live_adapter.prompts.expression_intensity import (
    build_expression_intensity,
)


def test_tendency_scores_map_to_neutral_and_three_intensity_tiers() -> None:
    assert build_expression_intensity({"Joy": 0, "Trust": 0}) == {
        "level": 0,
        "peak_score": 0,
        "primary_travel_percent": 0,
        "secondary_travel_percent": 0,
    }
    assert build_expression_intensity({"Joy": 2, "Trust": 1}) == {
        "level": 1,
        "peak_score": 2,
        "primary_travel_percent": 35,
        "secondary_travel_percent": 25,
    }
    assert build_expression_intensity({"Joy": 3, "Sadness": 5}) == {
        "level": 1,
        "peak_score": 5,
        "primary_travel_percent": 35,
        "secondary_travel_percent": 25,
    }
    assert build_expression_intensity({"Surprise": 6}) == {
        "level": 2,
        "peak_score": 6,
        "primary_travel_percent": 65,
        "secondary_travel_percent": 45,
    }
    assert build_expression_intensity({"Anger": 10}) == {
        "level": 3,
        "peak_score": 10,
        "primary_travel_percent": 90,
        "secondary_travel_percent": 65,
    }


def test_invalid_tendency_values_do_not_raise_the_expression_tier() -> None:
    assert build_expression_intensity(
        {"Joy": True, "Trust": 11, "Fear": -1, "Surprise": "8"}
    ) == {
        "level": 0,
        "peak_score": 0,
        "primary_travel_percent": 0,
        "secondary_travel_percent": 0,
    }


def test_motion_prompts_include_intensity_and_optional_sway_guidance(
    install_fake_astrbot,
    monkeypatch,
) -> None:
    import importlib
    import json
    import sys
    from types import SimpleNamespace

    install_fake_astrbot()
    monkeypatch.setitem(
        sys.modules,
        "astrbot.core.utils.astrbot_path",
        SimpleNamespace(get_astrbot_config_path=lambda: ""),
    )
    from astrbot_plugin_ag99live_adapter.prompts.trained_expression import (
        build_trained_expression_prompts,
    )

    independent = importlib.import_module(
        "astrbot_plugin_ag99live_adapter.middleware.interaction_motion.independent"
    )
    tendency = {"Joy": 4}
    trained_system_prompt, trained_prompt = build_trained_expression_prompts(
        axes=[],
        user="你好",
        speech="我今天很开心。",
        intent={"actions": [], "tendency": tendency},
    )
    generic_prompt = independent._build_current_turn_prompt(
        current_user_text="你好",
        assistant_text="我今天很开心。",
        speech_ms_per_han_char=213,
        segment_intent={"actions": [], "tendency": tendency},
    )
    system_prompt = independent._build_independent_system_prompt(capability={"axes": []})

    assert json.loads(trained_prompt)["segment"]["expression_intensity"] == {
        "level": 1,
        "peak_score": 4,
        "primary_travel_percent": 35,
        "secondary_travel_percent": 25,
    }
    assert json.loads(generic_prompt)["segment"]["expression_intensity"] == {
        "level": 1,
        "peak_score": 4,
        "primary_travel_percent": 35,
        "secondary_travel_percent": 25,
    }
    assert "左右轻摆可在适合台词和姿态时" in system_prompt
    assert "自然省略即可" in system_prompt
    assert "主要表情轴使用 35% 行程" in trained_system_prompt
    assert "level 2 分别使用 65% 和 45%" in trained_system_prompt
    assert "level 3 分别使用 90% 和 65%" in trained_system_prompt
    assert "左右轻摆可在适合台词和姿态时" in trained_system_prompt
