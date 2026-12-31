from __future__ import annotations

from typing import Any

from .prompt_context import (
    _build_motion_runtime_reference_examples,
    _build_motion_variation_payload,
    _summarize_semantic_profile,
)
from .prompt_references import (
    _build_prompt_pose_reference_candidates,
    _select_prompt_resource_candidates,
)
from ...motion.pose_reference import build_pose_reference_candidates
from ...motion.resource_catalog import build_motion_resource_candidates
from ...motion.motion_intent import MAX_MOTION_STEPS
from ...prompts.expression_intensity import build_expression_intensity_guidance

def _build_motion_static_capability_payload(
    runtime_state: Any, *, include_materials: bool = True,
) -> dict[str, Any]:
    capability_payload: dict[str, Any] = {}
    profile_payload = _summarize_semantic_profile(runtime_state)
    raw_profile = profile_payload.pop("raw_profile", None)
    if not isinstance(raw_profile, dict):
        raise RuntimeError("semantic_motion_prompt_profile_payload_invalid")
    capability_payload["semantic_profile"] = profile_payload
    if not include_materials:
        return capability_payload
    pose_reference_candidates = build_pose_reference_candidates(
        runtime_state=runtime_state,
        semantic_profile=raw_profile,
        limit=None,
    )
    prompt_pose_references = _build_prompt_pose_reference_candidates(
        pose_reference_candidates,
        semantic_profile=raw_profile,
        limit=4,
    )
    if prompt_pose_references:
        capability_payload["pose_reference_candidates"] = prompt_pose_references
    resource_candidates = build_motion_resource_candidates(
        runtime_state=runtime_state,
    )
    if resource_candidates:
        capability_payload["resource_candidates"] = resource_candidates

    return capability_payload

def _build_motion_decision_contract_text(
    capability_payload: dict[str, Any],
    *,
    expression_intensity_settings: Any = None,
) -> str:
    resource_candidates = capability_payload.get("resource_candidates")
    has_expression_resources = any(
        isinstance(item, dict) and item.get("resource_type") == "expression"
        for item in resource_candidates or []
    )
    has_motion_resources = any(
        isinstance(item, dict) and item.get("resource_type") == "motion"
        for item in resource_candidates or []
    )
    resource_field_text = (
        "expression_resource_id 表示可与不冲突姿态叠加的表情资源；"
        "motion_resource_id 表示替代普通参数姿态播放的完整动作资源；"
        "两者不能同时填写；选择 expression 时必须省略该候选 conflicting_prompt_axis_ids 和 "
        "conflicting_axis_ids 中的轴；"
        "不确定时两个资源字段都省略。"
        if has_expression_resources or has_motion_resources
        else ""
    )
    sequence_guidance = (
        (
            "用户明确要求且候选完整动作能表达整个连续表演时，优先选择对应 motion_resource_id；"
            "带有 body_motion 标签的候选是模型原生全身动作，适合明确的摇晃、前倾、后缩、点头、身体重心变化或幅度较大的整体表演；"
            "它们可能同时带动腰部、手臂、手部和腿部的既有物理表现，不能把它们当成单一面部表情使用；"
        )
        if has_motion_resources
        else ""
    ) + (
        f"所有动作都必须使用 motion_steps；单一稳定姿态使用 1 步，连续、重复、往返或有先后顺序的可见动作通常使用 2 到 4 步；"
        f"只有持续时间较长且存在明确动作阶段时才使用 5 到 {MAX_MOTION_STEPS} 步。"
        "例如连续点头、左右摇摆、先转向再回正，按播放顺序表达关键姿态变化，不要压成一个平均姿态。"
        "不要按词语、停顿或语音节奏拆分 motion_steps。"
    )
    output_contract_text = (
        "你正在为本轮回复生成可见动作。"
        "每个回复片段必须且只能调用一次动作效果；"
        "不要用多个动作调用表达动作序列。"
        f"{sequence_guidance}"
    )

    axis_instruction = (
        "轴值语义是：每个轴在自己的 value_range 区间内取具体数值，neutral 是该轴的自然中性值，"
        "只有当该轴的 neutral 等于 0 时 0 才表示中性。数值较 neutral 偏向哪一侧，"
        "由该轴的 negative_semantics 和 positive_semantics 决定；偏离 neutral 越远，表达幅度通常越大。"
        "直接用轴自己的数值量纲输出，不要换算成 -4 到 4 的分级；省略表示本轮不控制此轴；"
        "没有明确方向或表演贡献的轴直接省略。"
    )
    axis_shape_text = (
        "参数动作只能使用 motion_steps，完整动作资源只使用 motion_resource_id。"
        "expression_resource_id 是可选的表情叠加层，可以和 motion_steps 同时出现，"
        "但不能和 motion_resource_id 同时出现。"
        "motion_steps 的每一步只写新开始控制或需要改变的 axis_values；轴在首次声明前不受本序列控制，首次声明后省略表示保持该轴的上一目标，"
        "只有显式 0 才表示该轴回到语义中性。最后一步可以保持有意义的非中性姿态。"
        "每一步的 axis_values 只能使用下方列出的轴 id。"
    )
    return (
        f"{output_contract_text}"
        "intent_tags 是可选的训练/检索元数据；有余力时用开放关键词概括本轮语气、姿态和场景，"
        "省略它不会影响动作执行。"
        f"{resource_field_text}"
        f"{axis_shape_text}"
        f"{axis_instruction}"
        "只输出本轮直接需要控制的轴；关系图可派生的跟随轴不要为了凑完整而重复输出。"
        "先判断本轮台词的情绪和语气，再决定姿态。对有明确情绪的台词，面部是第一表现层："
        "当存在两个及以上互补的可用面部轴时，优先组合至少两个，让它们在同一步形成可见表情；"
        "只有单纯看向某处时才使用 gaze-only。不要因为某个面部轴是 hint 就忽略它，control_role 只说明控制层级，"
        "不代表该轴比面部轴更值得优先使用。"
        "肩部或身体表达可以把 shoulder、body、head 轴组合，让主轴表达方向，辅助轴提供姿态、重心或舞台强化。"
        "头部、身体和视线用于补充表演，不要用转头或摆身体替代表情。"
        "数值必须落在每个轴自己的 value_range 内。"
        f"{build_expression_intensity_guidance(expression_intensity_settings)}"
        "语速、音量或措辞平静不代表表情应贴近 neutral；只要存在可表达情绪，就按当前等级的最低行程执行。"
        "左右轻摆可以按台词和姿态作为补充，自然省略即可。"
        "示例只展示结构和数值，不要照抄示例内容或把示例的动作形状当作本轮必须复用的模板。"
    )

def _build_motion_capability_prompt_payload(
    capability_payload: dict[str, Any],
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "axis_value_format": "axis_values",
        "axis_value_guidance": (
            "每个轴输出该轴 value_range 区间内的具体数值（可以是小数），"
            "读取该轴自己的 neutral 作为中性值；只有 neutral=0 时 0 才表示中性。"
            "不需要控制的轴直接省略。不要输出 -4 到 4 的分级整数。"
        ),
        "motion_plan_limits": {
            "max_motion_steps": MAX_MOTION_STEPS,
            "axis_count_scope": "sparse controlled-axis union; no fixed total axis-count cap",
        },
    }

    semantic_profile = capability_payload.get("semantic_profile")
    if isinstance(semantic_profile, dict):
        prompt_axes = semantic_profile.get("prompt_axes")
        if isinstance(prompt_axes, list):
            axis_fields = [
                "id",
                "label",
                "description",
                "semantic_group",
                "control_role",
                "value_range",
                "neutral",
                "negative_semantics",
                "positive_semantics",
                "usage_notes",
            ]
            result["axes"] = [
                {
                    key: axis.get(key)
                    for key in axis_fields
                    if axis.get(key) not in (None, "", [])
                }
                for axis in prompt_axes
                if isinstance(axis, dict) and str(axis.get("id") or "").strip()
            ]
            groups = sorted(
                {
                    str(axis.get("semantic_group") or "").strip()
                    for axis in prompt_axes
                    if isinstance(axis, dict)
                    and str(axis.get("semantic_group") or "").strip()
                }
            )
            result["composition_guidance"] = (
                "先按台词情绪选择面部表现，再按需要补充姿态。"
                "有明确情绪且存在两个及以上互补的可用面部轴时，优先组合至少两个；"
                "只有单纯看向某处时才使用 gaze-only。姿态和舞台强调再组合 head、gaze、body、shoulder 中实际存在的轴。"
                "control_role 只表示控制层级，不表示面部 hint 轴可以省略。"
                "主要轴表达方向，辅助轴增强可见度，同一阶段开始的参数放在同一个 axis_values 对象中。"
                f"当前可用分组：{', '.join(groups) if groups else '未标注'}。"
            )

    motion_instruction = str(capability_payload.get("motion_instruction") or "").strip()
    if motion_instruction:
        result["motion_generation_guidance"] = motion_instruction

    references = capability_payload.get("pose_reference_candidates")
    if isinstance(references, list):
        result["pose_references"] = [
            {
                key: item.get(key)
                for key in (
                    "label",
                    "description",
                    "emotion_bias",
                    "intensity",
                    "recommended_scenarios",
                    "pose_descriptors",
                    "key_axis_values",
                )
                if item.get(key) not in (None, "", [])
            }
            for item in references
            if isinstance(item, dict)
        ]

    resources = capability_payload.get("resource_candidates")
    if isinstance(resources, list):
        allowed_axis_ids = {
            str(item.get("id") or "").strip()
            for item in result.get("axes") or []
            if isinstance(item, dict) and str(item.get("id") or "").strip()
        }
        if not allowed_axis_ids and isinstance(semantic_profile, dict):
            allowed_axis_ids = {
                str(axis.get("id") or "").strip()
                for axis in semantic_profile.get("prompt_axes") or []
                if isinstance(axis, dict) and str(axis.get("id") or "").strip()
            }
        result["resources"] = [
            {
                key: (
                    [
                        axis_id
                        for axis_id in item.get("conflicting_axis_ids") or []
                        if axis_id in allowed_axis_ids
                    ]
                    if key == "conflicting_axis_ids"
                    else item.get(key)
                )
                for key in (
                    "resource_id",
                    "resource_type",
                    "label",
                    "description",
                    "tags",
                    "emotion_bias",
                    "recommended_scenarios",
                    "intensity",
                    "conflicting_axis_ids",
                    "conflicting_prompt_axis_ids",
                )
                if (
                    key != "conflicting_axis_ids"
                    and item.get(key) not in (None, "", [])
                ) or (
                    key == "conflicting_axis_ids"
                    and any(
                        axis_id in allowed_axis_ids
                        for axis_id in item.get("conflicting_axis_ids") or []
                    )
                ) or (
                    key == "conflicting_prompt_axis_ids"
                    and any(
                        axis_id in allowed_axis_ids
                        for axis_id in item.get("conflicting_prompt_axis_ids") or []
                    )
                )
            }
            for item in _select_prompt_resource_candidates(resources)
            if isinstance(item, dict)
        ]
    return result

def _build_motion_runtime_payload(
    event: Any,
    turn_coordinator: Any,
    runtime_state: Any,
    *,
    capability_payload: dict[str, Any],
) -> tuple[dict[str, Any], list[str]]:
    payload: dict[str, Any] = {}
    reference_resolution = _build_motion_runtime_reference_examples(
        event=event,
        runtime_state=runtime_state,
        capability_payload=capability_payload,
    )
    reference_examples = reference_resolution["examples"]
    if reference_examples:
        payload["reference_examples"] = reference_examples
    reference_diagnostics = reference_resolution["diagnostics"]
    previous_motion_payload = _build_motion_variation_payload(
        turn_coordinator,
        runtime_state=runtime_state,
        semantic_profile=capability_payload.get("semantic_profile"),
    )
    if previous_motion_payload:
        payload.update(previous_motion_payload)
    return payload, reference_diagnostics
