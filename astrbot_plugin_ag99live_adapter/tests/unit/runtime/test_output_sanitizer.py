from __future__ import annotations

from astrbot_plugin_ag99live_adapter.motion.output_sanitizer import (
    contains_hidden_output_markup,
    sanitize_assistant_output_text,
)


def test_sanitizer_removes_system_reminder() -> None:
    text = "正常回复内容<system_reminder>internal prompt</system_reminder>"

    sanitized = sanitize_assistant_output_text(text)

    assert sanitized == "正常回复内容"
    assert "<system_reminder>" not in sanitized


def test_contains_hidden_output_markup_detects_system_reminder() -> None:
    assert contains_hidden_output_markup(
        "<system_reminder>internal</system_reminder>"
    ) is True
    assert contains_hidden_output_markup("just a normal reply") is False


def test_sanitizer_preserves_visible_text() -> None:
    text = "保留用户可见文本"

    assert contains_hidden_output_markup(text) is False
    assert sanitize_assistant_output_text(text) == text

