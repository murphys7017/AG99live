from __future__ import annotations

import json
from typing import Any


PASSIVE_BEHAVIOR_RECIPE_IDS = (
    "calm_companion",
    "quiet_thinking",
    "gentle_acknowledge",
    "tired_waiting",
    "speech_gap",
)

PASSIVE_BEHAVIOR_RECIPE_LABELS = {
    "calm_companion": "平和陪伴：适合持续待机时的舒展左右陪伴动作。",
    "quiet_thinking": "安静思考：适合等待、思考或短暂犹豫时的自然动作。",
    "gentle_acknowledge": "轻柔回应：适合倾听、理解或赞同时的轻微回应动作。",
    "tired_waiting": "疲倦等待：适合疲倦或困倦状态下的舒缓动作。",
    "speech_gap": "说话停顿：适合刚结束说话后的短暂停顿和轻微转移视线。",
}

PASSIVE_BEHAVIOR_RESPONSE_SCHEMA = {
    "anyOf": [
        {
            "type": "object",
            "properties": {"decision": {"const": "none"}},
            "required": ["decision"],
            "additionalProperties": False,
        },
        {
            "type": "object",
            "properties": {
                "decision": {"const": "emit"},
                "recipe_id": {
                    "type": "string",
                    "enum": list(PASSIVE_BEHAVIOR_RECIPE_IDS),
                },
            },
            "required": ["decision", "recipe_id"],
            "additionalProperties": False,
        },
    ],
}


PASSIVE_BEHAVIOR_SYSTEM_PROMPT = """你是 AG99live 桌宠的后台动作配方选择器。
根据当前状态，在输入给出的待机动作配方中选择一个，或决定暂时不添加动作。

约束：
- 不读取、推断或提及用户对话、Persona 回复、语音内容、聊天历史或用户意图。
- 不生成文本回复，不调用工具，不输出参数、动作步骤、素材 ID、资源路径或说明。
- 只能选择输入中列出的 recipe_id。
- 状态没有明显变化、当前动作仍合适或不需要新动作时，输出 {"decision":"none"}。
- 需要新的待机表现时，输出 {"decision":"emit","recipe_id":"<候选配方 ID>"}。
- 只输出一个完整 JSON 对象，不输出 Markdown 或额外文字。
"""


def build_passive_behavior_prompt(
    *,
    neurobrain_state: dict[str, Any],
    recent_interaction: dict[str, Any] | None = None,
) -> str:
    payload: dict[str, Any] = {
        "neurobrain_state": neurobrain_state,
        "available_recipes": [
            {"recipe_id": recipe_id, "description": PASSIVE_BEHAVIOR_RECIPE_LABELS[recipe_id]}
            for recipe_id in PASSIVE_BEHAVIOR_RECIPE_IDS
        ],
    }
    if recent_interaction is not None:
        payload["recent_interaction"] = recent_interaction
    return (
        "从候选配方中选择适合当前待机状态的动作，或选择 none：\n"
        f"{json.dumps(payload, ensure_ascii=False, separators=(',', ':'))}"
    )
