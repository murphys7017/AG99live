from __future__ import annotations

import asyncio
import json
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from math import isfinite
from typing import Any, Mapping
from uuid import uuid4

from quart import g, jsonify, request

from astrbot.api import logger

from .live2d.semantic_axis_profile import (
    SemanticAxisProfileError,
    SemanticAxisProfileRevisionError,
)
from .protocol.constants import (
    DESKTOP_SETTINGS_ACTION_LIST,
    DESKTOP_SETTINGS_ACTION_SET,
    DESKTOP_SETTINGS_ACTIONS,
)
from .runtime.desktop_context import SCREENSHOT_MODE_OPTIONS
from .runtime.desktop_settings_broker import DesktopSettingsError
from .features.contracts import FeatureCommandError
from .features.values import snapshot_json_value
from .features.weather import (
    WeatherConfigurationError,
    validate_weather_settings,
)
from .features.schedule import (
    ScheduleConfigurationError,
    normalize_schedules,
)
from .runtime.plugin_runtime import (
    ADAPTER_DISPLAY_NAME,
    ADAPTER_PLATFORM_NAME,
    DEFAULT_PRE_ACTION_PROVIDER_ID,
    DEFAULT_SPEECH_MS_PER_HAN_CHAR,
    MAX_SPEECH_MS_PER_HAN_CHAR,
    apply_plugin_config_patch,
    get_effective_platform_feature_settings,
    get_live_control_platform,
    get_plugin_context,
    get_plugin_config_snapshot,
    get_platform_feature_settings,
    persist_platform_feature_settings,
    persist_platform_feature_settings_batch,
    get_persisted_desktop_settings,
    reconcile_control_platforms,
    restore_plugin_config_if_current,
    resolve_speech_recognition_source,
)
from .protocol.schema_versions import (
    MOTION_INTENT_V4_SCHEMA_VERSION,
    PARAMETER_PLAN_V3_SCHEMA_VERSION,
)
from .motion.ardy import (
    ArdyMotionError,
    ArdyPreviewTarget,
    normalize_ardy_prompt,
    normalize_ardy_service_url,
)
from .prompts.expression_intensity import DEFAULT_EXPRESSION_INTENSITY_SETTINGS
from .services.history_service import HistoryNotFoundError
from .services.remote_asr import parse_asr_endpoint

_PLUGIN_NAME = "astrbot_plugin_ag99live_adapter"
_PAGE_API_PREFIX = "/control"
_DESKTOP_CONNECTION_REVISIONS: dict[str, tuple[bool, int]] = {}


@dataclass(frozen=True)
class ConfigField:
    """One editable plugin setting.

    The control page renders its settings form from this spec, so a field is
    declared exactly once and validation, defaults and UI metadata cannot drift.
    """

    key: str
    kind: str
    label: str
    description: str
    default: Any
    minimum: float | None = None
    maximum: float | None = None
    step: float | None = None
    max_length: int | None = None
    required: bool = True
    options_from: str | None = None
    options: tuple[tuple[str, str], ...] = ()
    visible_when: tuple[str, str] | None = None
    multiline: bool = False

    def to_json(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "key": self.key,
            "kind": self.kind,
            "label": self.label,
            "description": self.description,
            "default": self.default,
            "required": self.required,
        }
        optional = {
            "minimum": self.minimum,
            "maximum": self.maximum,
            "step": self.step,
            "maxLength": self.max_length,
            "optionsFrom": self.options_from,
            "multiline": self.multiline if self.multiline else None,
        }
        for name, value in optional.items():
            if value is not None:
                payload[name] = value
        if self.visible_when is not None:
            key, value = self.visible_when
            payload["visibleWhen"] = {"key": key, "value": value}
        if self.options:
            payload["options"] = [
                {"value": value, "label": label}
                for value, label in self.options
            ]
        return payload


@dataclass(frozen=True)
class ConfigSection:
    key: str
    label: str
    description: str
    fields: tuple[ConfigField, ...]

    def to_json(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "description": self.description,
            "fields": [field.to_json() for field in self.fields],
        }


CONFIG_SCHEMA: tuple[ConfigSection, ...] = (
    ConfigSection(
        key="fast_asr",
        label="语音识别",
        description="为按键说话和语音活动检测选择识别来源。",
        fields=(
            ConfigField(
                key="source",
                kind="choice",
                label="识别来源",
                description="本地和服务器提供流式识别，任务交接时可由 AstrBot 复核原始音频。",
                default="astrbot",
                options=(("astrbot", "AstrBot 提供"), ("local", "本地"), ("server", "服务器")),
            ),
            ConfigField(
                key="stt_provider_id",
                kind="provider",
                label="AstrBot 语音识别模型",
                description="从 AstrBot 已加载的语音转文字模型中选择。",
                default="",
                max_length=255,
                options_from="sttProviders",
                visible_when=("source", "astrbot"),
            ),
            ConfigField(
                key="endpoint",
                kind="text",
                label="识别服务器地址",
                description="填写主机名或 IP 和端口，例如 asr.lan:6006。",
                default="",
                max_length=255,
                visible_when=("source", "server"),
            ),
            ConfigField(
                key="model_dir",
                kind="text",
                label="本地 Sherpa ONNX 模型目录",
                description="填写 AstrBot 所在机器上包含 model*.onnx 和 tokens.txt 的目录。",
                default="",
                max_length=1024,
                visible_when=("source", "local"),
            ),
            ConfigField(
                key="provider",
                kind="choice",
                label="本机推理后端",
                description="选择本地推理设备。",
                default="cpu",
                options=(("cpu", "CPU"), ("cuda", "CUDA")),
                visible_when=("source", "local"),
            ),
            ConfigField(
                key="num_threads",
                kind="int",
                label="本机 CPU 线程数",
                description="CPU 推理使用的线程数。",
                default=4,
                minimum=1,
                maximum=16,
                step=1,
                visible_when=("source", "local"),
            ),
        ),
    ),
    ConfigSection(
        key="general",
        label="客户端与会话身份",
        description=(
            "区分桌宠连接实例与桌面端消息客户端；两者不是同一个身份。"
            "这里的客户端 ID 用于会话、发送者和历史记录。"
        ),
        fields=(
            ConfigField(
                key="client_uid",
                kind="text",
                label="桌面端客户端 ID（会话身份）",
                description=(
                    "桌面端作为消息发送者和会话使用的 ID。它不是桌宠实例 ID，"
                    "也不是 AstrBot 登录用户账号；多台独立桌面端建议使用不同值。"
                ),
                default="desktop-client",
                max_length=128,
            ),
            ConfigField(
                key="client_nickname",
                kind="text",
                label="桌面端消息显示名",
                description=(
                    "桌面端消息在 AstrBot 中显示的发送者名称。它不是桌宠实例 ID，"
                    "也不是桌宠回复时使用的说话人名称。"
                ),
                default="DesktopUser",
                max_length=128,
            ),
            ConfigField(
                key="chat_buffer_size",
                kind="int",
                label="对话缓冲条数",
                description="桌面端维护的最近用户/助手文本条数。",
                default=10,
                minimum=1,
                maximum=100,
                step=1,
            ),
        ),
    ),
    ConfigSection(
        key="live2d_input",
        label="Live2D 与图片输入",
        description="控制桌面端优先加载的 Live2D 模型，以及图片输入的节流策略。",
        fields=(
            ConfigField(
                key="model_name",
                kind="model",
                label="优先模型",
                description="优先加载的 Live2D 模型目录名。留空时使用扫描到的第一个模型。",
                default="",
                max_length=255,
                required=False,
                options_from="models",
            ),
            ConfigField(
                key="image_cooldown_seconds",
                kind="int",
                label="图片输入冷却（秒）",
                description=(
                    "冷却期内的新图片会被丢弃，但文本仍正常提交；0 表示不限制。"
                ),
                default=0,
                minimum=0,
                maximum=86400,
                step=1,
            ),
        ),
    ),
    ConfigSection(
        key="performance_curve",
        label="可选表演曲线",
        description="为动作生成进入、保持和退出节奏提示；失败或超时不影响原动作播放。",
        fields=(
            ConfigField(
                key="enabled",
                kind="bool",
                label="启用独立表演曲线 Provider",
                description="调用独立 Provider 为动作生成进入、保持和退出节奏提示。",
                default=False,
            ),
            ConfigField(
                key="provider_id",
                kind="provider",
                label="表演曲线 Provider",
                description="启用后必须选择一个聊天 Provider，不复用当前会话聊天模型。",
                default="",
                max_length=255,
                required=False,
                options_from="providers",
            ),
        ),
    ),
    ConfigSection(
        key="independent_motion",
        label="独立 Live2D 动作生成",
        description="为 Persona 的每个 speech 段分别调用独立 Provider 生成动作，并按段身份关联 TTS。",
        fields=(
            ConfigField(
                key="enabled",
                kind="bool",
                label="启用独立动作生成",
                description="启用后完全使用独立 Provider 的动作结果，不再使用主模型的 Persona Effect 动作。",
                default=False,
            ),
            ConfigField(
                key="provider_id",
                kind="provider",
                label="动作生成 Provider",
                description="独立生成 Live2D 动作参数的聊天 Provider。启用后必须选择；需要读取图片时请使用支持视觉输入的模型。",
                default="",
                max_length=255,
                required=False,
                options_from="providers",
            ),
            ConfigField(
                key="shadow_enabled",
                kind="bool",
                label="并行记录影子动作模型",
                description="用同一段台词和对话上下文并行对照。各模型使用自己的动作 Prompt，影子结果仅供记录。",
                default=False,
            ),
            ConfigField(
                key="shadow_provider_id",
                kind="provider",
                label="影子动作 Provider",
                description="用于动作对比和后续训练数据采集的聊天 Provider。请与主动作 Provider 选择不同模型。",
                default="",
                max_length=255,
                required=False,
                options_from="providers",
            ),
            ConfigField(
                key="shadow_timeout_seconds",
                kind="float",
                label="影子请求超时（秒）",
                description="后台影子生成的最长时间；超时会记录失败，不影响 DeepSeek 动作。",
                default=5.0,
                minimum=0.5,
                maximum=60,
                step=0.5,
            ),
            ConfigField(
                key="speech_ms_per_han_char",
                kind="int",
                label="预计每个中文字的朗读时长（毫秒）",
                description="按当前台词的汉字数估算朗读时长，供表情模型安排节奏。声音读得越慢，数值可调得越大。保存后用于后续动作请求。",
                default=DEFAULT_SPEECH_MS_PER_HAN_CHAR,
                minimum=1,
                maximum=MAX_SPEECH_MS_PER_HAN_CHAR,
                step=1,
            ),
            ConfigField(
                key="stream_preview_enabled",
                kind="bool",
                label="允许流式段提前预览",
                description="默认关闭；开启后会先用尚未完整生成的 speech 请求一个动作候选，再用完整 speech 生成最终候选并交给参数混合器平滑接管。",
                default=False,
            ),
            ConfigField(
                key="history_turns",
                kind="int",
                label="历史上下文轮数",
                description="传给独立模型的最近历史对话轮数；当前轮照片单独附加。",
                default=6,
                minimum=0,
                maximum=20,
                step=1,
            ),
            ConfigField(
                key="parallel",
                kind="bool",
                label="并行请求动作模型",
                description="Persona 返回分段后，在最大并发数限制内并行生成各段动作。关闭时按段串行生成；播放仍按原段序进行。",
                default=False,
            ),
            ConfigField(
                key="max_concurrency",
                kind="int",
                label="分段动作最大并发数",
                description="逐 speech 段并行生成时同时请求动作 Provider 的最大段数。",
                default=4,
                minimum=1,
                maximum=8,
                step=1,
            ),
            ConfigField(
                key="segment_timeout_seconds",
                kind="float",
                label="分段动作超时（秒）",
                description="单段动作请求的最长等待时间；超时后保留该段文本和索引，0 表示不限制单段请求，最终汇合仍受 AstrBot 的 30 秒上限约束。",
                default=5.0,
                minimum=0,
                maximum=60,
                step=0.5,
            ),
        ),
    ),
    ConfigSection(
        key="ardy_motion",
        label="ARDY 身体动作",
        description="连接独立 ARDY 服务。对话模式与动作实验室预览分别控制。",
        fields=(
            ConfigField(
                key="dialogue_mode",
                kind="choice",
                label="对话动作来源",
                description="下一轮生效。ARDY 需要启用独立动作生成并选择 Provider。按段备齐语音、表情和身体再播放，不使用增量 PCM、预生成或影子请求。",
                default="legacy",
                options=(("legacy", "原有动作链路"), ("ardy_body", "ARDY 身体 + 大模型表情（实验）")),
            ),
            ConfigField(
                key="enabled",
                kind="bool",
                label="允许 ARDY 动作验证",
                description="只允许动作实验室主动触发预览，不会自动启动或参与普通对话。",
                default=False,
            ),
            ConfigField(
                key="service_url",
                kind="text",
                label="ARDY 服务地址",
                description="填写运行 ARDY 服务的 Windows 主机 WebSocket 地址，例如 ws://192.168.1.20:8765。",
                default="",
                max_length=2048,
                required=False,
            ),
            ConfigField(
                key="timeout_seconds",
                kind="int",
                label="服务请求超时（秒）",
                description="包括连接、模型生成和结果接收的总等待时间。",
                default=120,
                minimum=10,
                maximum=300,
                step=1,
            ),
            ConfigField(
                key="angle_mapping_scale",
                kind="float",
                label="ARDY 角度映射倍率",
                description="调整 ARDY 身体角度映射到当前 Profile 参数范围时的倍率；1.0 保持标准换算，超出 Profile 范围的值会被限制。只影响 ARDY 身体动作，不影响 ModelEngine 动作强度。",
                default=1.0,
                minimum=0.25,
                maximum=3.0,
                step=0.05,
            ),
        ),
    ),
    ConfigSection(
        key="expression_intensity",
        label="情绪表情强度",
        description=(
            "按 tendency 最高分映射中性及三级表情强度，并分别设置主要表情轴与配合轴的行程。"
            "默认仅分值为 0 时保持中性；任何正向情绪至少使用一级行程。"
            "行程按各轴 neutral 到对应语义端点计算，不影响桌面端 ModelEngine 动作强度倍率。"
        ),
        fields=(
            ConfigField(
                key="neutral_max_score",
                kind="int",
                label="中性等级最高分",
                description="最高有效情绪分不超过此值时使用中性等级。",
                default=DEFAULT_EXPRESSION_INTENSITY_SETTINGS["neutral_max_score"],
                minimum=0,
                maximum=9,
                step=1,
            ),
            ConfigField(
                key="level_1_max_score",
                kind="int",
                label="一级最高分",
                description="高于中性上限且不超过此值时使用一级强度。",
                default=DEFAULT_EXPRESSION_INTENSITY_SETTINGS["level_1_max_score"],
                minimum=0,
                maximum=9,
                step=1,
            ),
            ConfigField(
                key="level_2_max_score",
                kind="int",
                label="二级最高分",
                description="高于一级上限且不超过此值时使用二级强度，分数更高时使用三级。",
                default=DEFAULT_EXPRESSION_INTENSITY_SETTINGS["level_2_max_score"],
                minimum=0,
                maximum=9,
                step=1,
            ),
            ConfigField(
                key="level_1_primary_travel_percent",
                kind="int",
                label="一级主要表情轴行程（%）",
                description="主要表情轴从 neutral 向当前情绪语义端点移动的比例。",
                default=DEFAULT_EXPRESSION_INTENSITY_SETTINGS["level_1_primary_travel_percent"],
                minimum=1,
                maximum=100,
                step=1,
            ),
            ConfigField(
                key="level_1_secondary_travel_percent",
                kind="int",
                label="一级配合轴行程（%）",
                description="配合表情轴从 neutral 向当前情绪语义端点移动的比例。",
                default=DEFAULT_EXPRESSION_INTENSITY_SETTINGS["level_1_secondary_travel_percent"],
                minimum=1,
                maximum=100,
                step=1,
            ),
            ConfigField(
                key="level_2_primary_travel_percent",
                kind="int",
                label="二级主要表情轴行程（%）",
                description="主要表情轴从 neutral 向当前情绪语义端点移动的比例。",
                default=DEFAULT_EXPRESSION_INTENSITY_SETTINGS["level_2_primary_travel_percent"],
                minimum=1,
                maximum=100,
                step=1,
            ),
            ConfigField(
                key="level_2_secondary_travel_percent",
                kind="int",
                label="二级配合轴行程（%）",
                description="配合表情轴从 neutral 向当前情绪语义端点移动的比例。",
                default=DEFAULT_EXPRESSION_INTENSITY_SETTINGS["level_2_secondary_travel_percent"],
                minimum=1,
                maximum=100,
                step=1,
            ),
            ConfigField(
                key="level_3_primary_travel_percent",
                kind="int",
                label="三级主要表情轴行程（%）",
                description="主要表情轴从 neutral 向当前情绪语义端点移动的比例。",
                default=DEFAULT_EXPRESSION_INTENSITY_SETTINGS["level_3_primary_travel_percent"],
                minimum=1,
                maximum=100,
                step=1,
            ),
            ConfigField(
                key="level_3_secondary_travel_percent",
                kind="int",
                label="三级配合轴行程（%）",
                description="配合表情轴从 neutral 向当前情绪语义端点移动的比例。",
                default=DEFAULT_EXPRESSION_INTENSITY_SETTINGS["level_3_secondary_travel_percent"],
                minimum=1,
                maximum=100,
                step=1,
            ),
        ),
    ),
    ConfigSection(
        key="pre_action",
        label="输入预动作",
        description="有效转写到达后，独立生成一个轻量动作；不等待主对话生成。",
        fields=(
            ConfigField(
                key="enabled",
                kind="bool",
                label="启用输入预动作",
                description="需要同时启用独立动作生成。",
                default=True,
            ),
            ConfigField(
                key="character_core",
                kind="text",
                label="动作性格摘要",
                description="可选；留空时从当前人设中提取适合指导动作的章节。",
                default="",
                max_length=8000,
                required=False,
            ),
            ConfigField(
                key="provider_id",
                kind="provider",
                label="预输入动作 Provider",
                description="使用低延迟聊天 Provider 生成输入期间的即时动作；当前默认使用 Ollama Qwen3 1.7B。留空时回退到独立动作 Provider。",
                default=DEFAULT_PRE_ACTION_PROVIDER_ID,
                max_length=255,
                required=False,
                options_from="providers",
            ),
            ConfigField(
                key="budget_ms",
                kind="int",
                label="预动作响应预算（毫秒）",
                description="预动作的最大等待时间。超时后使用轻量兜底动作，主对话继续独立运行。",
                default=1500,
                minimum=800,
                maximum=5000,
                step=100,
            ),
        ),
    ),
    ConfigSection(
        key="passive_behavior",
        label="NeuroBrain 后台被动动作（实验）",
        description="OLV 桌宠空闲时读取 NeuroBrain 当前状态，并通过流式 Provider 生成独立动作段；不读取对话或 Persona 内容。",
        fields=(
            ConfigField(
                key="enabled",
                kind="bool",
                label="启用后台被动动作",
                description="开启后，仅在桌面端已连接且没有活动 Turn 时请求动作模型。",
                default=False,
            ),
            ConfigField(
                key="provider_id",
                kind="provider",
                label="流式动作 Provider",
                description="使用 AstrBot 聊天 Provider 的流式接口输出逐行动作 JSON；启用后必须选择。",
                default="",
                max_length=255,
                required=False,
                options_from="providers",
            ),
            ConfigField(
                key="request_interval_ms",
                kind="int",
                label="最小请求间隔（毫秒）",
                description="两次后台流式 Provider 请求的最短间隔。",
                default=500,
                minimum=250,
                maximum=60000,
                step=50,
            ),
            ConfigField(
                key="cooldown_ms",
                kind="int",
                label="动作冷却（毫秒）",
                description="每次后台动作决策（包括 none）后至少等待的时间；活动播放 Turn 仍会额外阻止新请求。",
                default=3000,
                minimum=0,
                maximum=120000,
                step=250,
            ),
            ConfigField(
                key="result_ttl_ms",
                kind="int",
                label="动作有效期（毫秒）",
                description="单次 NeuroBrain 状态快照允许生成并进入播放的最长时间；过期流会停止。",
                default=2500,
                minimum=250,
                maximum=30000,
                step=250,
            ),
            ConfigField(
                key="timeout_seconds",
                kind="float",
                label="单次请求超时（秒）",
                description="一条流式动作生成任务的最长运行时间。",
                default=3.0,
                minimum=0.5,
                maximum=30.0,
                step=0.5,
            ),
        ),
    ),
    ConfigSection(
        key="desktop_observation",
        label="桌面变化观察",
        description="按间隔为桌面感知插件提供最新截图，不在 Adapter 内判断画面语义。",
        fields=(
            ConfigField(
                key="enabled",
                kind="bool",
                label="启用桌面变化观察",
                description="需要配套桌面端支持截图协议。",
                default=False,
            ),
            ConfigField(
                key="interval_seconds",
                kind="int",
                label="截图比较间隔（秒）",
                description="两次桌面画面比较之间的等待时间。",
                default=30,
                minimum=10,
                maximum=3600,
                step=5,
            ),
        ),
    ),
    ConfigSection(
        key="desktop_context",
        label="桌面视觉上下文",
        description="控制文字和语音消息何时附带桌面截图。需开启桌面端的截图开关。",
        fields=(
            ConfigField(
                key="screenshot_mode",
                kind="choice",
                label="截图频率",
                description="间隔模式从首条消息开始截图。命中关键词时立即截图，并从该条重新计数。",
                default="keywords",
                options=SCREENSHOT_MODE_OPTIONS,
            ),
            ConfigField(
                key="trigger_keywords",
                kind="text",
                label="截图触发关键词",
                description=(
                    "用空格、逗号、顿号或分号分隔。留空时只按所选频率处理。"
                ),
                default="",
                max_length=1024,
                required=False,
            ),
        ),
    ),
    ConfigSection(
        key="focus_companion",
        label="工作与休息",
        description="根据桌面端聚合的输入活动累计专注时间；不采集按键内容。",
        fields=(
            ConfigField(
                key="enabled",
                kind="bool",
                label="启用专注与休息计时",
                description="启用后复用桌面 Presence 采样；无需同时启用独立 Presence 采集。",
                default=False,
            ),
            ConfigField(
                key="proactive_enabled",
                kind="bool",
                label="允许主动休息提醒",
                description="到达休息时发送带来源说明的对话消息；功能启用且本开关开启时生效。",
                default=False,
            ),
            ConfigField(
                key="focus_minutes",
                kind="int",
                label="专注时长（分钟）",
                description="累计桌面活跃时长达到该值后提示休息。",
                default=50,
                minimum=15,
                maximum=240,
                step=5,
            ),
            ConfigField(
                key="break_minutes",
                kind="int",
                label="休息时长（分钟）",
                description="自动结束休息时长；也可以在控制台提前结束。",
                default=10,
                minimum=1,
                maximum=60,
                step=1,
            ),
            ConfigField(
                key="activity_idle_seconds",
                kind="int",
                label="输入空闲判定（秒）",
                description="超过该时长没有系统输入时暂停专注累计，不影响锁屏返回判定。",
                default=90,
                minimum=15,
                maximum=600,
                step=15,
            ),
        ),
    ),
    ConfigSection(
        key="media_companion",
        label="媒体陪伴",
        description="使用 Windows 系统媒体状态；主动互动默认关闭，并需连续采样确认变化。",
        fields=(
            ConfigField(
                key="enabled",
                kind="bool",
                label="启用媒体陪伴功能",
                description="关闭后 Adapter 不再更新媒体状态池或触发互动；桌面端仍以低频采样上报。",
                default=True,
            ),
            ConfigField(
                key="proactive_enabled",
                kind="bool",
                label="允许媒体主动互动",
                description="启用后按下方选择，在曲目变化或恢复播放时通过现有对话链路互动。",
                default=False,
            ),
            ConfigField(
                key="notify_on_track_change",
                kind="bool",
                label="曲目变化时互动",
                description="连续两个媒体采样确认曲目变化后，允许提交一次主动消息。",
                default=False,
            ),
            ConfigField(
                key="notify_on_playback_resume",
                kind="bool",
                label="恢复播放时互动",
                description="连续两个媒体采样确认从暂停或停止恢复播放后，允许提交一次主动消息。",
                default=False,
            ),
            ConfigField(
                key="cooldown_seconds",
                kind="int",
                label="相同事件冷却（秒）",
                description="相同曲目或播放恢复事件的最短重复间隔。",
                default=300,
                minimum=60,
                maximum=3600,
                step=60,
            ),
        ),
    ),
    ConfigSection(
        key="weather",
        label="天气环境",
        description="通过和风天气获取配置位置的天气及日出日落；密钥不由控制页接口回显。",
        fields=(
            ConfigField(
                key="enabled",
                kind="bool",
                label="启用天气与环境状态",
                description="启用后按配置间隔更新天气，并维护日出日落状态。",
                default=False,
            ),
            ConfigField(
                key="proactive_enabled",
                kind="bool",
                label="允许天气主动互动",
                description="检测到显著天气变化后发送带来源说明的对话消息；功能启用且本开关开启时生效。",
                default=False,
            ),
            ConfigField(
                key="day_night_enabled",
                kind="bool",
                label="启用昼夜环境",
                description="按配置位置的当日日出和日落时间区分白天与夜晚。",
                default=False,
            ),
            ConfigField(
                key="day_night_proactive_enabled",
                kind="bool",
                label="允许昼夜主动互动",
                description="日出或日落时通过对话链路发送环境变化；需同时启用昼夜环境。",
                default=False,
            ),
            ConfigField(
                key="api_host",
                kind="text",
                label="专属 API Host",
                description="从和风天气控制台的 API Host 设置复制，不要填写协议或路径。",
                default="",
                max_length=253,
                required=False,
            ),
            ConfigField(
                key="auth_method",
                kind="choice",
                label="认证方式",
                description="和风天气推荐 JWT；API Key 将受到每日请求量限制。",
                default="jwt",
                options=(("jwt", "JWT（推荐）"), ("api_key", "API Key")),
            ),
            ConfigField(
                key="api_key",
                kind="secret",
                label="API Key",
                description="仅在认证方式为 API Key 时填写；留空会保留已保存的密钥。",
                default="",
                max_length=512,
                required=False,
                visible_when=("auth_method", "api_key"),
            ),
            ConfigField(
                key="jwt_key_id",
                kind="text",
                label="JWT 凭据 ID（kid）",
                description="和风天气控制台中此 JWT Credential 的 ID。",
                default="",
                max_length=128,
                required=False,
                visible_when=("auth_method", "jwt"),
            ),
            ConfigField(
                key="jwt_issuer",
                kind="text",
                label="开发者 ID（iss）",
                description="和风天气控制台中的 Developer ID。",
                default="",
                max_length=128,
                required=False,
                visible_when=("auth_method", "jwt"),
            ),
            ConfigField(
                key="jwt_project_id",
                kind="text",
                label="项目 ID（sub）",
                description="此 JWT Credential 所属的 Project ID。",
                default="",
                max_length=128,
                required=False,
                visible_when=("auth_method", "jwt"),
            ),
            ConfigField(
                key="jwt_private_key",
                kind="secret",
                label="Ed25519 私钥",
                description="填写完整 PEM 私钥；留空会保留已保存的私钥。",
                default="",
                max_length=8192,
                required=False,
                visible_when=("auth_method", "jwt"),
                multiline=True,
            ),
            ConfigField(
                key="latitude",
                kind="text",
                label="纬度",
                description="十进制度数，最多两位小数，例如 39.92。",
                default="",
                max_length=16,
                required=False,
            ),
            ConfigField(
                key="longitude",
                kind="text",
                label="经度",
                description="十进制度数，最多两位小数，例如 116.41。",
                default="",
                max_length=16,
                required=False,
            ),
            ConfigField(
                key="location_label",
                kind="text",
                label="位置名称",
                description="可选，仅用于控制台状态显示。",
                default="",
                max_length=80,
                required=False,
            ),
            ConfigField(
                key="refresh_minutes",
                kind="int",
                label="刷新间隔（分钟）",
                description="自动更新间隔为 10 到 30 分钟；短时失败会退避，状态缓存最长保留 30 分钟。",
                default=20,
                minimum=10,
                maximum=30,
                step=5,
            ),
        ),
    ),
    ConfigSection(
        key="desktop_presence_capture",
        label="桌面 Presence 采集",
        description="按间隔读取桌面端 Presence 并发布到 Core 状态，不在 Adapter 内提交主动事实。",
        fields=(
            ConfigField(
                key="enabled",
                kind="bool",
                label="启用 Presence 采集",
                description="需要配套桌面端支持 Presence 协议；返回事实由桌面感知插件决定。",
                default=False,
            ),
            ConfigField(
                key="poll_interval_seconds",
                kind="float",
                label="Presence 采样间隔（秒）",
                description="两次 Presence 读取之间的等待时间。",
                default=1.0,
                minimum=1.0,
                maximum=10.0,
                step=0.5,
            ),
            ConfigField(
                key="idle_after_seconds",
                kind="int",
                label="输入空闲阈值（秒）",
                description="传给桌面端状态机，用于形成普通输入空闲候选。",
                default=300,
                minimum=30,
                maximum=3600,
                step=10,
            ),
            ConfigField(
                key="minimum_away_seconds",
                kind="int",
                label="锁屏/休眠最短时长（秒）",
                description="传给桌面端状态机，用于确认锁屏或休眠返回。",
                default=60,
                minimum=10,
                maximum=3600,
                step=10,
            ),
            ConfigField(
                key="confirmation_seconds",
                kind="int",
                label="返回确认窗口（秒）",
                description="传给桌面端状态机，用于确认恢复输入。",
                default=3,
                minimum=3,
                maximum=10,
                step=1,
            ),
        ),
    ),
    ConfigSection(
        key="vad",
        label="语音断句",
        description="Silero VAD 判定当前音频帧为语音的阈值，以及开始/结束所需的连续帧数。",
        fields=(
            ConfigField(
                key="prob_threshold",
                kind="float",
                label="语音概率阈值",
                description="Silero VAD 判定当前音频帧为语音的概率阈值。",
                default=0.4,
                minimum=0.01,
                maximum=1.0,
                step=0.01,
            ),
            ConfigField(
                key="required_hits",
                kind="int",
                label="开始命中帧数",
                description="开始一次语音输入前要求连续命中的帧数。",
                default=3,
                minimum=1,
                maximum=120,
                step=1,
            ),
            ConfigField(
                key="required_misses",
                kind="int",
                label="结束静音帧数",
                description="结束一次语音输入前要求连续静音的帧数；较小值能更快交接，但长停顿时更容易提前切句。",
                default=16,
                minimum=1,
                maximum=1000,
                step=1,
            ),
        ),
    ),
)

_SECTIONS_BY_KEY = {section.key: section for section in CONFIG_SCHEMA}
_FIELDS_BY_PATH = {
    f"{section.key}.{field.key}": field
    for section in CONFIG_SCHEMA
    for field in section.fields
}
_PLATFORM_FEATURE_FIELDS: dict[str, frozenset[str] | None] = {
    "focus_companion": None,
    "media_companion": None,
    "weather": frozenset(
        {
            "enabled",
            "proactive_enabled",
            "day_night_enabled",
            "day_night_proactive_enabled",
        }
    ),
}


@dataclass(frozen=True)
class DesktopSetting:
    """A setting in the Adapter-owned desktop runtime configuration.

    The connected desktop applies the value locally, while the Adapter keeps
    the canonical persisted snapshot shared by TS and Native clients.
    """

    key: str
    group: str
    label: str
    description: str
    kind: str = "select"
    minimum: float | None = None
    maximum: float | None = None
    step: float | None = None

    def to_json(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "key": self.key,
            "group": self.group,
            "label": self.label,
            "description": self.description,
            "kind": self.kind,
        }
        if self.minimum is not None:
            payload["minimum"] = self.minimum
        if self.maximum is not None:
            payload["maximum"] = self.maximum
        if self.step is not None:
            payload["step"] = self.step
        return payload


DESKTOP_SETTINGS_SPEC: tuple[DesktopSetting, ...] = (
    DesktopSetting(
        key="astrbot_webui_url",
        group="connection",
        label="AstrBot WebUI 地址",
        description="托盘打开控制面板时使用的 HTTP/HTTPS 基址，可包含反向代理子路径；不含登录信息、查询参数或 #。",
        kind="text",
    ),
    DesktopSetting(
        key="adapter_address",
        group="connection",
        label="Adapter 地址",
        description="保存到桌面端；不会自动中断当前连接或切换地址，需由桌面端手动重连后生效。",
        kind="text",
    ),
    DesktopSetting(
        key="microphone_device",
        group="connection",
        label="麦克风设备",
        description="桌宠从这台电脑上的哪个麦克风收音。设备由桌面端枚举，选项以桌面端实际可用为准。",
    ),
    DesktopSetting(
        key="desktop_screenshot_on_send",
        group="connection",
        label="发送消息时附带桌面截图",
        description="允许按「桌面视觉上下文」里的频率为文字和语音消息附带截图。",
        kind="toggle",
    ),
    DesktopSetting(
        key="persona_segment_stream_enabled",
        group="connection",
        label="OLV Persona 分段流式",
        description="实验性：允许兼容的 AstrBot Core 在 OLV 对话中逐段校验并交付 Persona。还需开启 AstrBot 的 Persona 分段流式总开关及逐 speech 段独立动作。",
        kind="toggle",
    ),
    DesktopSetting(
        key="ptt_mode_enabled",
        group="connection",
        label="按键说话模式",
        description="启用后由已绑定的按键控制麦克风采集。",
        kind="toggle",
    ),
    DesktopSetting(
        key="ptt_key_binding",
        group="connection",
        label="按键说话快捷键",
        description="设置按键说话模式使用的单个键；桌面端会按物理按键代码捕获，不受键盘布局影响。",
        kind="key",
    ),
    DesktopSetting(
        key="speech_volume",
        group="appearance",
        label="语音播放音量",
        description="调整桌面端播放模型语音时的音量；修改会同步到当前及后续播放。",
        kind="range",
        minimum=0,
        maximum=1,
        step=0.01,
    ),
    DesktopSetting(
        key="model_view_scale",
        group="appearance",
        label="模型显示缩放",
        description="调整 Live2D 模型在桌面画布中的显示比例。",
        kind="range",
        minimum=0.8,
        maximum=2,
        step=0.05,
    ),
    DesktopSetting(
        key="model_view_offset_x",
        group="appearance",
        label="模型水平位置",
        description="调整 Live2D 模型在桌面画布中的左右位置。",
        kind="range",
        minimum=-1.5,
        maximum=1.5,
        step=0.05,
    ),
    DesktopSetting(
        key="model_view_offset_y",
        group="appearance",
        label="模型垂直位置",
        description="调整 Live2D 模型在桌面画布中的上下位置。",
        kind="range",
        minimum=-1.5,
        maximum=1.5,
        step=0.05,
    ),
    DesktopSetting(
        key="live2d_ambient_motion_enabled",
        group="appearance",
        label="Live2D 默认待机动作",
        description="控制模型没有播放对话动作时是否持续播放默认待机动作。",
        kind="toggle",
    ),
    DesktopSetting(
        key="cursor_gaze_enabled",
        group="appearance",
        label="鼠标停留凝视",
        description="鼠标停留时让桌宠转向光标；关闭后停止光标轮询。",
        kind="toggle",
    ),
    DesktopSetting(
        key="cursor_gaze_poll_interval_ms",
        group="appearance",
        label="光标检测间隔（毫秒）",
        description="两次光标检测之间的等待时间；增大可降低检测频率。",
        kind="number",
        minimum=50,
        maximum=1000,
        step=10,
    ),
    DesktopSetting(
        key="cursor_gaze_dwell_ms",
        group="appearance",
        label="凝视等待时间（毫秒）",
        description="光标保持在附近多久后开始凝视。",
        kind="number",
        minimum=100,
        maximum=2000,
        step=50,
    ),
    DesktopSetting(
        key="cursor_gaze_stationary_distance_px",
        group="appearance",
        label="光标移动阈值（像素）",
        description="两次检测间的移动距离超过此值时，重新计算停留时间。",
        kind="number",
        minimum=1,
        maximum=100,
        step=1,
    ),
    DesktopSetting(
        key="live2d_physics_response_scale",
        group="performance",
        label="Live2D Physics 响应强度",
        description="调整非语义姿态参数的 Cubism Physics 响应倍率。",
        kind="range",
        minimum=0.5,
        maximum=2,
        step=0.05,
    ),
    DesktopSetting(
        key="live2d_render_dpr_cap",
        group="performance",
        label="Live2D 渲染 DPR 上限",
        description="限制模型画布的设备像素比上限；较低值可减少渲染负载。",
        kind="range",
        minimum=1,
        maximum=2.5,
        step=0.25,
    ),
    DesktopSetting(
        key="motion_engine_intensity_scale",
        group="performance",
        label="ModelEngine 动作强度",
        description="调整语义动作强度倍率，不影响模型 Profile 中的轴范围。",
        kind="range",
        minimum=0.5,
        maximum=2.5,
        step=0.05,
    ),
    DesktopSetting(
        key="spout_enabled",
        group="outputs",
        label="Spout 输出",
        description="将 Live2D 画面发布给本机支持 Spout2 的应用。",
        kind="toggle",
    ),
    DesktopSetting(
        key="bilibili_live_enabled",
        group="bilibili",
        label="B 站直播弹幕",
        description="启用后连接指定直播间并接收弹幕；这是桌面端本机功能，不会改变 Adapter 连接。",
        kind="toggle",
    ),
    DesktopSetting(
        key="bilibili_live_room_id",
        group="bilibili",
        label="B 站直播间号",
        description="要监听的 B 站直播间号，只接受数字房间号。",
        kind="text",
    ),
    DesktopSetting(
        key="bilibili_live_cookie",
        group="bilibili",
        label="B 站 Cookie",
        description="用于直播间鉴权的 Cookie。页面只显示是否已配置，不会回显 Cookie 原文。留空可清除。",
        kind="password",
    ),
    DesktopSetting(
        key="bilibili_live_response_interval",
        group="bilibili",
        label="B 站弹幕响应间隔",
        description="桌宠自动响应 B 站弹幕的最短间隔；Cookie 等敏感认证信息不在此页面回显。",
        kind="number",
        minimum=5,
        maximum=600,
        step=1,
    ),
    DesktopSetting(
        key="esp32_display_enabled",
        group="outputs",
        label="ESP32 小屏输出",
        description="手动连接并向 ESP32 小屏推送画面；桌面应用重启后默认关闭。",
        kind="toggle",
    ),
    DesktopSetting(
        key="esp32_display_host",
        group="outputs",
        label="ESP32 目标地址",
        description="小屏设备的 IP 地址或主机名；修改后会重新连接。",
        kind="text",
    ),
    DesktopSetting(
        key="esp32_display_port",
        group="outputs",
        label="ESP32 端口",
        description="小屏设备的 TCP 端口；修改后会重新连接。",
        kind="number",
        minimum=1,
        maximum=65535,
        step=1,
    ),
    DesktopSetting(
        key="esp32_display_fps",
        group="outputs",
        label="ESP32 帧率",
        description="小屏画面的目标推送帧率。",
        kind="select",
    ),
    DesktopSetting(
        key="esp32_display_jpeg_quality",
        group="outputs",
        label="ESP32 JPEG 质量",
        description="推送画面的 JPEG 编码质量。",
        kind="range",
        minimum=0.01,
        maximum=1,
        step=0.01,
    ),
    DesktopSetting(
        key="esp32_display_output_size",
        group="outputs",
        label="ESP32 输出尺寸",
        description="发送到小屏的正方形图像尺寸。",
        kind="select",
    ),
    DesktopSetting(
        key="esp32_display_scale_mode",
        group="outputs",
        label="ESP32 缩放方式",
        description="裁剪区域适配输出画布的方式。",
        kind="select",
    ),
    DesktopSetting(
        key="esp32_display_crop_x",
        group="outputs",
        label="ESP32 裁剪 X",
        description="裁剪区域左侧位置，占 Live2D 画布宽度的比例。",
        kind="range",
        minimum=0,
        maximum=1,
        step=0.01,
    ),
    DesktopSetting(
        key="esp32_display_crop_y",
        group="outputs",
        label="ESP32 裁剪 Y",
        description="裁剪区域顶部位置，占 Live2D 画布高度的比例。",
        kind="range",
        minimum=0,
        maximum=1,
        step=0.01,
    ),
    DesktopSetting(
        key="esp32_display_crop_w",
        group="outputs",
        label="ESP32 裁剪宽度",
        description="裁剪区域宽度，占 Live2D 画布宽度的比例。",
        kind="range",
        minimum=0.05,
        maximum=1,
        step=0.01,
    ),
    DesktopSetting(
        key="esp32_display_crop_h",
        group="outputs",
        label="ESP32 裁剪高度",
        description="裁剪区域高度，占 Live2D 画布高度的比例。",
        kind="range",
        minimum=0.05,
        maximum=1,
        step=0.01,
    ),
)

_WEB_DESKTOP_SETTINGS_SPEC = tuple(
    setting for setting in DESKTOP_SETTINGS_SPEC
    if setting.group != "bilibili"
)
_DESKTOP_SETTINGS_BY_KEY = {setting.key: setting for setting in DESKTOP_SETTINGS_SPEC}
_DESKTOP_SECRET_SETTING_KEYS = frozenset(
    setting.key for setting in DESKTOP_SETTINGS_SPEC if setting.kind == "password"
)


class ConfigValidationError(ValueError):
    """A rejected settings patch, anchored to the offending field when known."""

    def __init__(self, code: str, field: str = "", detail: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.field = field
        self.detail = detail

    def to_json(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"code": self.code}
        if self.field:
            payload["field"] = self.field
        if self.detail:
            payload["detail"] = self.detail
        return payload


def default_settings() -> dict[str, dict[str, Any]]:
    return {
        section.key: {field.key: field.default for field in section.fields}
        for section in CONFIG_SCHEMA
    }


def normalize_settings_patch(value: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(value, dict) or not value:
        raise ConfigValidationError("settings_patch_must_be_non_empty_object")

    normalized: dict[str, dict[str, Any]] = {}
    for section_key, fields in value.items():
        section = _SECTIONS_BY_KEY.get(section_key)
        if section is None or not isinstance(fields, dict) or not fields:
            raise ConfigValidationError("settings_fields_invalid", str(section_key))
        normalized_fields: dict[str, Any] = {}
        for field_key, raw_value in fields.items():
            field = _field(section_key, field_key)
            if (
                field.kind == "secret"
                and isinstance(raw_value, str)
                and not raw_value.strip()
            ):
                continue
            normalized_fields[field_key] = _normalize_setting_value(
                f"{section_key}.{field_key}",
                field,
                raw_value,
            )
        if normalized_fields:
            normalized[section_key] = normalized_fields

    if not normalized:
        raise ConfigValidationError("settings_patch_must_be_non_empty_object")

    _verify_providers(normalized)
    return normalized


def _field(section_key: str, field_key: str) -> ConfigField:
    field = _FIELDS_BY_PATH.get(f"{section_key}.{field_key}")
    if field is None:
        raise ConfigValidationError(
            "settings_field_unsupported", f"{section_key}.{field_key}"
        )
    return field


def _normalize_setting_value(path: str, field: ConfigField, value: Any) -> Any:
    if field.kind == "choice":
        if not isinstance(value, str):
            raise ConfigValidationError("settings_value_invalid", path)
        allowed_values = {option for option, _label in field.options}
        if value not in allowed_values:
            raise ConfigValidationError("settings_value_invalid", path)
        return value
    if field.kind in {"text", "model", "provider"}:
        if not isinstance(value, str):
            raise ConfigValidationError("settings_value_invalid", path)
        normalized = value.strip()
        if field.max_length is not None and len(normalized) > field.max_length:
            raise ConfigValidationError("settings_value_too_long", path)
        if field.required and field.visible_when is None and not normalized:
            raise ConfigValidationError("settings_value_required", path)
        if path == "fast_asr.endpoint" and normalized:
            try:
                parse_asr_endpoint(normalized)
            except ValueError as exc:
                raise ConfigValidationError("settings_value_invalid", path) from exc
        return normalized
    if field.kind == "secret":
        if not isinstance(value, str):
            raise ConfigValidationError("settings_value_invalid", path)
        normalized = value.strip()
        if field.max_length is not None and len(normalized) > field.max_length:
            raise ConfigValidationError("settings_value_too_long", path)
        return normalized
    if field.kind == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            raise ConfigValidationError("settings_value_invalid", path)
        return _bounded_value(field, value, path)
    if field.kind == "float":
        if isinstance(value, bool) or not isinstance(value, (float, int)):
            raise ConfigValidationError("settings_value_invalid", path)
        numeric = float(value)
        if not isfinite(numeric):
            raise ConfigValidationError("settings_value_invalid", path)
        return _bounded_value(field, numeric, path)
    if field.kind == "bool":
        if not isinstance(value, bool):
            raise ConfigValidationError("settings_value_invalid", path)
        return value
    raise ConfigValidationError("settings_field_unsupported", path)


def _bounded_value(field: ConfigField, value: Any, path: str) -> Any:
    if field.minimum is not None and value < field.minimum:
        raise ConfigValidationError("settings_value_out_of_range", path)
    if field.maximum is not None and value > field.maximum:
        raise ConfigValidationError("settings_value_out_of_range", path)
    return value


def _normalize_cross_field(
    normalized: dict[str, dict[str, Any]],
    *,
    validate_asr: bool = False,
    validate_ardy: bool = False,
    raw_config: Mapping[str, Any] | None = None,
) -> None:
    if validate_asr:
        asr = normalized["fast_asr"]
        for field in _SECTIONS_BY_KEY["fast_asr"].fields:
            if field.visible_when is None or not field.required:
                continue
            key, value = field.visible_when
            if asr[key] == value and not asr[field.key]:
                raise ConfigValidationError("settings_value_required", f"fast_asr.{field.key}")
        if asr["source"] == "astrbot":
            provider_id = asr["stt_provider_id"]
            if not any(option["id"] == provider_id for option in _list_providers(stt=True)):
                raise ConfigValidationError(
                    "settings_provider_unknown", "fast_asr.stt_provider_id", provider_id
                )

    curve = normalized.get("performance_curve")
    if curve and curve.get("enabled") and not str(curve.get("provider_id") or "").strip():
        raise ConfigValidationError(
            "performance_curve_provider_required", "performance_curve.provider_id"
        )
    independent_motion = normalized.get("independent_motion")
    if (
        independent_motion
        and independent_motion.get("enabled")
        and not str(independent_motion.get("provider_id") or "").strip()
    ):
        raise ConfigValidationError(
            "independent_motion_provider_required",
            "independent_motion.provider_id",
        )
    if (
        independent_motion
        and independent_motion.get("shadow_enabled")
        and not str(independent_motion.get("shadow_provider_id") or "").strip()
    ):
        raise ConfigValidationError(
            "independent_motion_shadow_provider_required",
            "independent_motion.shadow_provider_id",
        )
    if (
        independent_motion
        and independent_motion.get("shadow_enabled")
        and independent_motion.get("provider_id")
        and independent_motion.get("provider_id")
        == independent_motion.get("shadow_provider_id")
    ):
        raise ConfigValidationError(
            "independent_motion_shadow_provider_must_differ",
            "independent_motion.shadow_provider_id",
        )
    passive_behavior = normalized.get("passive_behavior")
    if (
        passive_behavior
        and passive_behavior.get("enabled")
        and not str(passive_behavior.get("provider_id") or "").strip()
    ):
        raise ConfigValidationError(
            "passive_behavior_provider_required",
            "passive_behavior.provider_id",
        )
    ardy_motion = normalized.get("ardy_motion")
    if validate_ardy and ardy_motion and (
        ardy_motion.get("enabled") or ardy_motion.get("dialogue_mode") == "ardy_body"
    ):
        if ardy_motion.get("dialogue_mode") == "ardy_body":
            if not independent_motion or not independent_motion.get("enabled"):
                raise ConfigValidationError("ardy_independent_required", "ardy_motion.dialogue_mode")
            if not any(item["id"] == independent_motion["provider_id"] for item in _list_providers()):
                raise ConfigValidationError("settings_provider_unknown", "independent_motion.provider_id")
        service_url = str(ardy_motion.get("service_url") or "").strip()
        if not service_url:
            raise ConfigValidationError(
                "ardy_service_url_required",
                "ardy_motion.service_url",
            )
        try:
            normalize_ardy_service_url(service_url)
        except ArdyMotionError as exc:
            raise ConfigValidationError(
                str(exc),
                "ardy_motion.service_url",
            ) from exc
    expression_intensity = normalized.get("expression_intensity")
    if expression_intensity and not (
        expression_intensity["neutral_max_score"]
        < expression_intensity["level_1_max_score"]
        < expression_intensity["level_2_max_score"]
        < 10
    ):
        raise ConfigValidationError(
            "expression_intensity_thresholds_invalid",
            "expression_intensity.level_2_max_score",
        )
    weather = normalized.get("weather")
    if (
        weather
        and weather.get("day_night_enabled")
        and not weather.get("enabled")
    ):
        raise ConfigValidationError(
            "weather_day_night_requires_weather",
            "weather.enabled",
        )
    if weather and weather.get("enabled"):
        source = raw_config.get("weather", {}) if isinstance(raw_config, Mapping) else {}
        secrets = source if isinstance(source, Mapping) else {}
        try:
            validate_weather_settings(weather, secrets=secrets)
        except WeatherConfigurationError as exc:
            raise ConfigValidationError(
                exc.code,
                f"weather.{exc.field}",
            ) from exc


def _verify_providers(normalized: dict[str, dict[str, Any]]) -> None:
    """Reject a saved provider id that no longer exists in AstrBot.

    Only an explicit save is rejected: reading settings must still work when a
    configured provider has been removed, so the page can show and fix it.
    """
    known: list[str] | None = None
    for section in CONFIG_SCHEMA:
        values = normalized.get(section.key)
        if not isinstance(values, dict):
            continue
        for field in section.fields:
            if field.kind != "provider" or field.options_from == "sttProviders":
                continue
            provider_id = str(values.get(field.key) or "").strip()
            if not provider_id:
                continue
            if known is None:
                known = [option["id"] for option in _list_providers()]
            if known and provider_id not in known:
                raise ConfigValidationError(
                    "settings_provider_unknown",
                    f"{section.key}.{field.key}",
                    provider_id,
                )


def _list_providers(*, stt: bool = False) -> list[dict[str, str]]:
    context = get_plugin_context()
    if context is None:
        return []
    try:
        providers = context.get_all_stt_providers() if stt else context.get_all_providers()
    except Exception:  # pragma: no cover - provider manager is optional at runtime
        logger.debug("AG99live web control could not list %s providers", "STT" if stt else "chat")
        return []
    options: list[dict[str, str]] = []
    for provider in providers:
        try:
            meta = provider.meta()
        except Exception:
            continue
        provider_id = str(getattr(meta, "id", "") or "").strip()
        if not provider_id:
            continue
        options.append(
            {
                "id": provider_id,
                "model": str(getattr(meta, "model", "") or ""),
                "type": str(getattr(meta, "type", "") or ""),
            }
        )
    return sorted(options, key=lambda option: option["id"])


def register_web_control_page(context: Any, plugin: Any) -> bool:
    register = getattr(context, "register_web_api", None)
    if not callable(register):
        logger.warning(
            "AG99live Control Page requires AstrBot Plugin Pages Web API support."
        )
        return False

    api = WebControlPageApi(plugin)
    routes = (
        ("/overview", api.get_overview, ["GET"], "AG99live control page overview"),
        ("/features", api.get_features, ["GET"], "Read Adapter feature status"),
        ("/features/results", api.get_feature_results, ["GET"], "Read recent Feature results"),
        ("/features/settings", api.get_feature_settings, ["GET"], "Read platform feature settings"),
        ("/features/settings", api.save_feature_settings, ["POST"], "Save platform feature settings"),
        ("/features/schedules", api.get_schedules, ["GET"], "Read Adapter schedules"),
        ("/features/schedules", api.save_schedules, ["POST"], "Save Adapter schedules"),
        ("/features/schedules/test", api.test_schedule, ["POST"], "Test an Adapter schedule"),
        ("/features/test-message", api.test_feature_message, ["POST"], "Queue a proactive conversation test"),
        ("/features/command", api.execute_feature_command, ["POST"], "Run an Adapter feature command"),
        ("/config/schema", api.get_config_schema, ["GET"], "Read AG99live config form schema"),
        ("/desktop/settings", api.get_desktop_settings, ["GET"], "Read desktop-owned settings"),
        ("/desktop/settings/list", api.list_desktop_settings, ["POST"], "Read all desktop-owned settings"),
        ("/desktop/settings", api.apply_desktop_setting, ["POST"], "Query or apply a desktop-owned setting"),
        ("/settings", api.get_settings, ["GET"], "Read AG99live adapter settings"),
        ("/settings", api.save_settings, ["POST"], "Save AG99live adapter settings"),
        ("/history", api.get_history, ["GET"], "Read AG99live conversation history"),
        ("/reading/state", api.get_reading_state, ["GET"], "Read companion reading progress"),
        ("/reading/events", api.get_reading_events, ["GET"], "Subscribe to reading progress"),
        ("/reading/preview", api.preview_reading, ["POST"], "Preview reading passages"),
        ("/reading/material", api.save_reading, ["POST"], "Save reading material"),
        ("/reading/command", api.command_reading, ["POST"], "Control a reading session"),
        ("/motion-lab/events", api.get_motion_lab_events, ["GET"], "Subscribe to Motion Lab events"),
        ("/motion-lab/preview", api.preview_motion, ["POST"], "Preview Motion Lab motion"),
        ("/motion-lab/ardy-preview", api.preview_ardy_motion, ["POST"], "Preview ARDY body motion"),
        ("/profile", api.get_profile, ["GET"], "Read a Live2D semantic profile"),
        ("/profile", api.save_profile, ["POST"], "Save a Live2D semantic profile"),
        ("/samples", api.get_samples, ["GET"], "Read motion tuning samples"),
        ("/samples", api.save_sample, ["POST"], "Save a motion tuning sample"),
        ("/samples/delete", api.delete_sample, ["POST"], "Delete a motion tuning sample"),
    )
    for path, handler, methods, description in routes:
        register(
            route=f"/{_PLUGIN_NAME}{_PAGE_API_PREFIX}{path}",
            view_handler=handler,
            methods=methods,
            desc=description,
        )
    return True


def _live_control_platforms() -> list[Any]:
    """Registered platforms, rebound to the ones AstrBot actually runs."""
    return reconcile_control_platforms(get_plugin_context())


def _live_control_platform(platform_id: str) -> Any | None:
    return get_live_control_platform(get_plugin_context(), platform_id)


def _overview_metadata(platform: Any) -> tuple[str, str]:
    """Return stable display metadata without letting one stale platform break overview."""
    try:
        metadata = platform.meta()
    except Exception as exc:
        logger.warning(
            "Failed to read metadata for AG99live platform %s: %s; using fallback.",
            getattr(platform, "platform_id", "<unknown>"),
            exc,
        )
        return ADAPTER_PLATFORM_NAME, ADAPTER_DISPLAY_NAME

    platform_type = str(
        getattr(metadata, "name", "") or ADAPTER_PLATFORM_NAME
    )
    adapter_display_name = str(
        getattr(metadata, "adapter_display_name", "") or platform_type
    )
    return platform_type, adapter_display_name


class WebControlPageApi:
    def __init__(self, plugin: Any) -> None:
        self._plugin = plugin
        self._settings_lock = asyncio.Lock()

    async def get_overview(self):
        if response := _require_dashboard_user():
            return response
        platforms = []
        for platform in _live_control_platforms():
            platform_type, adapter_display_name = _overview_metadata(platform)
            model_info = platform.runtime_state.model_info
            platforms.append({
                "platform_id": platform.platform_id,
                "platform_type": platform_type,
                "adapter_display_name": adapter_display_name,
                "client_uid": str(getattr(platform, "client_uid", "") or ""),
                "client_nickname": str(
                    getattr(platform, "client_nickname", "") or ""
                ),
                "host": platform.host,
                "websocket_port": platform.port,
                "http_port": platform.http_port,
                "speaker_name": platform.speaker_name,
                "auto_start_mic": platform.auto_start_mic,
                "connected": platform.transport._ws_client is not None,
                "selected_model": str(model_info.get("selected_model") or ""),
                "available_models": list(model_info.get("available_models") or []),
            })
        return jsonify({"platforms": platforms})

    async def get_features(self):
        if response := _require_dashboard_user():
            return response
        platform, error = _resolve_platform_from_query()
        if error:
            return error
        return jsonify({
            "platform_id": platform.platform_id,
            "features": platform.feature_runtime.snapshot(),
        })

    async def get_feature_results(self):
        if response := _require_dashboard_user():
            return response
        platform, error = _resolve_platform_from_query()
        if error:
            return error
        raw_limit = request.args.get("limit", "20")
        try:
            limit = int(raw_limit)
        except (TypeError, ValueError):
            return _error("feature_results_limit_invalid", 400)
        if limit < 1 or limit > 50:
            return _error("feature_results_limit_invalid", 400)
        return jsonify({
            "platform_id": platform.platform_id,
            "items": platform.feature_runtime.result_history(limit=limit),
        })

    async def get_feature_settings(self):
        if response := _require_dashboard_user():
            return response
        platform, error = _resolve_platform_from_query()
        if error:
            return error
        return jsonify({
            "platform_id": platform.platform_id,
            "sections": _platform_feature_sections(),
            "settings": _project_platform_feature_settings(platform.platform_id),
        })

    async def save_feature_settings(self):
        if response := _require_dashboard_user():
            return response
        body = await _read_json_body()
        if isinstance(body, tuple):
            return body[1]
        platform, error = _resolve_platform_from_body(body)
        if error:
            return error
        try:
            patch = normalize_settings_patch(body.get("settings"))
            for section_key, fields in patch.items():
                allowed_fields = _PLATFORM_FEATURE_FIELDS.get(section_key)
                if allowed_fields is None and section_key not in _PLATFORM_FEATURE_FIELDS:
                    raise ConfigValidationError(
                        "settings_fields_invalid",
                        section_key,
                    )
                if allowed_fields is not None:
                    unsupported = set(fields) - allowed_fields
                    if unsupported:
                        raise ConfigValidationError(
                            "settings_field_unsupported",
                            f"{section_key}.{min(unsupported)}",
                        )

            current_overrides = {
                section_key: get_platform_feature_settings(
                    platform.platform_id,
                    section_key,
                )
                for section_key in patch
            }
            merged_overrides = {
                section_key: {
                    **current_overrides.get(section_key, {}),
                    **fields,
                }
                for section_key, fields in patch.items()
            }
            effective_config = deepcopy(get_plugin_config_snapshot().config)
            for section_key, overrides in merged_overrides.items():
                base = effective_config.get(section_key)
                base = dict(base) if isinstance(base, Mapping) else {}
                effective_config[section_key] = {
                    **base,
                    **overrides,
                }
            _normalize_cross_field(
                _project_settings(effective_config),
                raw_config=effective_config,
            )
            async with self._settings_lock:
                persist_platform_feature_settings_batch(
                    platform.platform_id,
                    merged_overrides,
                )
                await platform._refresh_runtime_settings_async(
                    reload_providers=False,
                )
        except ConfigValidationError as exc:
            return jsonify({"ok": False, "error": exc.to_json()})
        except Exception as exc:
            logger.exception(
                "AG99live platform feature settings save failed: platform=%s",
                platform.platform_id,
            )
            return _error("feature_settings_save_failed", 500, detail=str(exc))
        return jsonify({
            "ok": True,
            "platform_id": platform.platform_id,
            "sections": _platform_feature_sections(),
            "settings": _project_platform_feature_settings(platform.platform_id),
        })

    async def get_schedules(self):
        if response := _require_dashboard_user():
            return response
        platform, error = _resolve_platform_from_query()
        if error:
            return error
        return jsonify({
            "platform_id": platform.platform_id,
            "schedules": platform.schedule_runtime.list_schedules(),
        })

    async def save_schedules(self):
        if response := _require_dashboard_user():
            return response
        body = await _read_json_body()
        if isinstance(body, tuple):
            return body[1]
        platform, error = _resolve_platform_from_body(body)
        if error:
            return error
        try:
            schedules = normalize_schedules(body.get("schedules"))
            async with self._settings_lock:
                persist_platform_feature_settings(
                    platform.platform_id,
                    "schedule",
                    {"schedules": schedules},
                )
                platform.schedule_runtime.replace_schedules(schedules)
        except ScheduleConfigurationError as exc:
            return _error(exc.code, 400)
        except Exception as exc:
            logger.exception(
                "AG99live schedule configuration save failed: platform=%s",
                platform.platform_id,
            )
            return _error("schedule_save_failed", 500, detail=str(exc))
        return jsonify({
            "ok": True,
            "platform_id": platform.platform_id,
            "schedules": platform.schedule_runtime.list_schedules(),
        })

    async def test_schedule(self):
        if response := _require_dashboard_user():
            return response
        body = await _read_json_body()
        if isinstance(body, tuple):
            return body[1]
        platform, error = _resolve_platform_from_body(body)
        if error:
            return error
        schedule_id = body.get("schedule_id")
        if not isinstance(schedule_id, str) or not schedule_id.strip():
            return _error("schedule_id_required", 400)
        try:
            result = await platform.schedule_runtime.test_schedule(
                schedule_id.strip(),
            )
        except ScheduleConfigurationError as exc:
            status_code = {
                "schedule_not_found": 404,
                "feature_unavailable": 503,
                "feature_message_not_accepted": 409,
            }.get(exc.code, 400)
            return _error(exc.code, status_code)
        except Exception as exc:
            logger.exception(
                "AG99live schedule test failed: platform=%s schedule=%s",
                platform.platform_id,
                schedule_id,
            )
            return _error("schedule_test_failed", 500, detail=str(exc))
        return jsonify({
            "ok": True,
            "platform_id": platform.platform_id,
            "schedule_id": schedule_id,
            "result": result,
        })

    async def execute_feature_command(self):
        if response := _require_dashboard_user():
            return response
        body = await _read_json_body()
        if isinstance(body, tuple):
            return body[1]
        platform, error = _resolve_platform_from_body(body)
        if error:
            return error
        feature_id = str(body.get("feature_id") or "").strip()
        command_id = str(body.get("command_id") or "").strip()
        arguments = body.get("arguments", {})
        if not feature_id or not command_id:
            return _error("feature_command_identity_required", 400)
        if not isinstance(arguments, dict):
            return _error("feature_command_arguments_invalid", 400)
        try:
            arguments = snapshot_json_value(arguments)
        except (TypeError, ValueError, UnicodeError):
            return _error("feature_command_arguments_invalid", 400)
        try:
            result = await platform.feature_runtime.execute(
                feature_id,
                command_id,
                arguments,
            )
        except FeatureCommandError as exc:
            return _error(exc.code, exc.status_code)
        except ValueError as exc:
            return _error(str(exc), 409)
        except Exception as exc:
            logger.exception(
                "AG99live feature command failed: platform=%s feature=%s command=%s",
                platform.platform_id,
                feature_id,
                command_id,
            )
            return _error("feature_command_failed", 500, detail=str(exc))
        return jsonify({
            "ok": True,
            "platform_id": platform.platform_id,
            "feature_id": feature_id,
            "command_id": command_id,
            "result": result,
        })

    async def test_feature_message(self):
        if response := _require_dashboard_user():
            return response
        body = await _read_json_body()
        if isinstance(body, tuple):
            return body[1]
        platform, error = _resolve_platform_from_body(body)
        if error:
            return error
        try:
            await platform.feature_runtime.send_test_message()
        except FeatureCommandError as exc:
            return _error(exc.code, exc.status_code)
        except Exception as exc:
            logger.exception(
                "AG99live proactive test message failed: platform=%s",
                platform.platform_id,
            )
            return _error("feature_test_message_failed", 500, detail=str(exc))
        return jsonify({
            "ok": True,
            "platform_id": platform.platform_id,
            "result": {"accepted": True, "phase": "queued"},
        })

    async def get_config_schema(self):
        """Serve the form spec the control page renders the settings form from.

        The page must not carry its own copy of the config shape: validation,
        defaults and the rendered form all read this single spec.
        """
        if response := _require_dashboard_user():
            return response
        return jsonify({
            "sections": [section.to_json() for section in CONFIG_SCHEMA],
            "defaults": default_settings(),
            "providers": _list_providers(),
            "sttProviders": _list_providers(stt=True),
        })

    async def get_settings(self):
        if response := _require_dashboard_user():
            return response
        return jsonify({"settings": _project_settings(self._plugin.config)})

    async def get_history(self):
        if response := _require_dashboard_user():
            return response
        platform, error = _resolve_platform_from_query()
        if error:
            return error
        history_uid = None
        if "history_uid" in request.args:
            history_uid, error = _read_history_uid(request.args.get("history_uid"))
            if error:
                return error
        return await self._history_response(platform, history_uid=history_uid)

    @staticmethod
    def _reading_state(platform) -> dict:
        try:
            return platform.reading_runtime.view(platform.platform_id)
        except (ValueError, RuntimeError) as exc:
            return {"phase": "unavailable", "error": str(exc)}

    async def get_reading_state(self):
        if response := _require_dashboard_user():
            return response
        platform, error = _resolve_platform_from_query()
        return error if error else jsonify(self._reading_state(platform))

    async def get_reading_events(self):
        if response := _require_dashboard_user():
            return response
        platform, error = _resolve_platform_from_query()
        if error:
            return error
        from starlette.responses import StreamingResponse

        platform_id = platform.platform_id

        async def events():
            previous = None
            while True:
                if _live_control_platform(platform_id) is not platform:
                    return
                state = self._reading_state(platform)
                if state != previous:
                    yield "data: " + json.dumps(state, ensure_ascii=False) + "\n\n"
                    previous = state
                else:
                    yield ": keep-alive\n\n"
                if state["phase"] == "unavailable":
                    return
                await platform.reading_runtime.wait_for_change(state.get("revision"))

        return StreamingResponse(
            events(), media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    async def preview_reading(self):
        return await self._reading_write("preview")

    async def save_reading(self):
        return await self._reading_write("save")

    async def command_reading(self):
        return await self._reading_write("command")

    async def _reading_write(self, action: str):
        if response := _require_dashboard_user():
            return response
        if request.content_length is not None and request.content_length > 512 * 1024:
            return _error("共读材料太长。", 413)
        body = await _read_json_body()
        if isinstance(body, tuple):
            return body[1]
        platform, error = _resolve_platform_from_body(body)
        if error:
            return error
        try:
            runtime = platform.reading_runtime
            if action == "preview":
                runtime.view(platform.platform_id)
                return jsonify({"passages": runtime.preview(body.get("text"))})
            if action == "save":
                return jsonify(await runtime.save(platform.platform_id, body))
            return jsonify(await platform.feature_runtime.execute(
                runtime.descriptor.id, body.get("action"), body,
            ))
        except ValueError as exc:
            return _error(str(exc), 409)
        except RuntimeError as exc:
            return _error("共读服务暂不可用。", 503, detail=str(exc))

    async def get_motion_lab_events(self):
        """Stream recent and newly recorded motion events to the control page."""
        if response := _require_dashboard_user():
            return response
        platform, error = _resolve_platform_from_query()
        if error:
            return error
        from starlette.responses import StreamingResponse

        platform_id = platform.platform_id
        recorder = getattr(platform.runtime_state, "motion_lab_recorder", None)
        if recorder is None:
            return _error("动作事件记录器不可用。", 503)

        def connected() -> bool:
            return bool(platform.transport._ws_client is not None)

        async def events():
            subscriber, snapshot = recorder.subscribe(limit=160)
            try:
                yield "data: " + json.dumps({
                    "type": "snapshot",
                    "platform_id": platform_id,
                    "connected": connected(),
                    "events": snapshot,
                }, ensure_ascii=False) + "\n\n"
                while True:
                    try:
                        event = await asyncio.wait_for(subscriber.get(), timeout=15)
                    except TimeoutError:
                        yield "data: " + json.dumps({
                            "type": "status",
                            "connected": connected(),
                        }) + "\n\n"
                        continue
                    if event is None:
                        yield "data: " + json.dumps({
                            "type": "snapshot",
                            "platform_id": platform_id,
                            "connected": connected(),
                            "events": recorder.list_events(limit=160),
                        }, ensure_ascii=False) + "\n\n"
                        continue
                    yield "data: " + json.dumps({
                        "type": "motion",
                        "event": event,
                    }, ensure_ascii=False) + "\n\n"
            finally:
                recorder.unsubscribe(subscriber)

        return StreamingResponse(
            events(), media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    async def preview_motion(self):
        if response := _require_dashboard_user():
            return response
        if request.content_length is not None and request.content_length > 512 * 1024:
            return jsonify({"ok": False, "reason": "motion_preview_payload_too_large"})
        body = await _read_json_body()
        if isinstance(body, tuple):
            return body[1]
        platform, error = _resolve_platform_from_body(body)
        if error:
            return error
        motion = body.get("motion")
        motion_payload_valid = (
            isinstance(motion, dict)
            and motion.get("schema_version") in (
                MOTION_INTENT_V4_SCHEMA_VERSION, PARAMETER_PLAN_V3_SCHEMA_VERSION
            )
        )
        if not motion_payload_valid:
            return jsonify({"ok": False, "reason": "motion_preview_payload_invalid"})
        reason = await platform.request_motion_preview(
            motion,
        )
        return jsonify({"ok": not reason, "reason": reason})

    async def preview_ardy_motion(self):
        if response := _require_dashboard_user():
            return response
        if request.content_length is not None and request.content_length > 512 * 1024:
            return jsonify({"ok": False, "reason": "ardy_motion_preview_payload_too_large"})
        body = await _read_json_body()
        if isinstance(body, tuple):
            return body[1]
        platform, error = _resolve_platform_from_body(body)
        if error:
            return error
        try:
            prompt = normalize_ardy_prompt(body.get("prompt"))
            target = ArdyPreviewTarget.from_mapping(body.get("target"))
        except ArdyMotionError as exc:
            return jsonify({"ok": False, "reason": str(exc)})
        reason = await platform.request_ardy_body_motion_preview(prompt, target)
        return jsonify({"ok": not reason, "reason": reason})

    async def _history_response(
        self,
        platform: Any,
        *,
        history_uid: str | None = None,
    ):
        try:
            state = await platform.history_bridge.read_history_state(history_uid)
        except HistoryNotFoundError:
            return _error("history_not_found", 404)
        except Exception:
            logger.exception("AG99live web history read failed")
            return _error("history_operation_failed", 500)
        return jsonify(state)

    async def get_desktop_settings(self):
        """Report what the desktop last said, which stays valid while it is offline."""
        if response := _require_dashboard_user():
            return response
        platform_id = str(request.args.get("platform_id") or "").strip()
        return jsonify(_desktop_settings_payload(_live_control_platform(platform_id)))

    async def list_desktop_settings(self):
        """Read the complete desktop snapshot with one authenticated request."""
        if response := _require_dashboard_user():
            return response
        body = await _read_json_body()
        if isinstance(body, tuple):
            return body[1]
        platform, error = _resolve_platform_from_body(body)
        if error:
            return error
        if not platform.desktop_settings_broker.connected:
            return jsonify(_desktop_settings_payload(platform))

        for setting in _WEB_DESKTOP_SETTINGS_SPEC:
            try:
                await platform.desktop_settings_broker.query(
                    key=setting.key,
                    action=DESKTOP_SETTINGS_ACTION_LIST,
                )
            except DesktopSettingsError:
                # Keep the last-known value for an individual setting if a device
                # query fails; the page can still render the rest of the snapshot.
                continue
        return jsonify(_desktop_settings_payload(platform))

    async def apply_desktop_setting(self):
        """Broker one list/set exchange between this page and the connected desktop."""
        if response := _require_dashboard_user():
            return response
        body = await _read_json_body()
        if isinstance(body, tuple):
            return body[1]
        platform, error = _resolve_platform_from_body(body)
        if error:
            return error

        key = str(body.get("key") or "").strip()
        action = str(body.get("action") or DESKTOP_SETTINGS_ACTION_LIST).strip()
        if key not in _DESKTOP_SETTINGS_BY_KEY:
            return _error("desktop_setting_unsupported", 400)
        if action not in DESKTOP_SETTINGS_ACTIONS:
            return _error("desktop_setting_action_invalid", 400)

        value: str | None = None
        if action == DESKTOP_SETTINGS_ACTION_SET:
            raw = body.get("value")
            allow_empty = key in {
                "adapter_address",
                "bilibili_live_room_id",
                "bilibili_live_cookie",
            }
            if not isinstance(raw, str) or (not allow_empty and not raw.strip()):
                return _error("desktop_setting_value_required", 400)
            value = raw.strip() if isinstance(raw, str) else raw

        try:
            entry = await platform.desktop_settings_broker.query(
                key=key,
                action=action,
                value=value,
            )
        except DesktopSettingsError as exc:
            # Reuse the same builder the read path uses: a raw broker snapshot
            # has no labels, and the page renders from these entries directly.
            return jsonify({
                "ok": False,
                "error": {"code": str(exc), "key": key},
                **_desktop_settings_payload(platform),
            })
        return jsonify({
            "ok": True,
            "key": key,
            "entry": _public_desktop_setting_entry(key, entry),
            **_desktop_settings_payload(platform),
        })

    async def save_settings(self):
        if response := _require_dashboard_user():
            return response
        body = await _read_json_body()
        if isinstance(body, tuple):
            return body[1]
        try:
            patch = normalize_settings_patch(body.get("settings"))
        except ConfigValidationError as exc:
            # The bridge collapses an error response to a bare message string and
            # drops the field pointer, so a rejected patch is reported as a normal
            # result the page can anchor to the offending control and localize.
            return jsonify({"ok": False, "error": exc.to_json()})
        except ValueError as exc:
            return _error("settings_patch_invalid", 400, detail=str(exc))

        save_config = getattr(self._plugin.config, "save_config", None)
        if not callable(save_config):
            return _error("plugin_config_persistence_unavailable", 503)

        previous: dict[str, Any] = {}
        current: dict[str, Any] = {}
        try:
            async with self._settings_lock:
                try:
                    previous, current = apply_plugin_config_patch(
                        patch,
                        validate=lambda merged: _normalize_cross_field(
                            _project_settings(merged),
                            validate_asr="fast_asr" in patch,
                            validate_ardy="ardy_motion" in patch or "independent_motion" in patch,
                            raw_config=merged,
                        ),
                    )
                except ConfigValidationError as exc:
                    return jsonify({"ok": False, "error": exc.to_json()})
            for platform in _live_control_platforms():
                await platform._refresh_runtime_settings_async(reload_providers=True)
                await platform._send_current_model_and_conf(force=True)
        except Exception as exc:
            logger.exception("AG99live web settings update failed")
            try:
                restored = restore_plugin_config_if_current(
                    expected=current,
                    replacement=previous,
                )
                if restored:
                    for platform in _live_control_platforms():
                        await platform._refresh_runtime_settings_async(
                            reload_providers=True,
                        )
                else:
                    logger.warning(
                        "AG99live web settings rollback skipped because a newer "
                        "desktop or web configuration update is already present."
                    )
            except Exception:
                logger.exception("AG99live web settings rollback failed")
            return _error("settings_save_failed", 500, detail=str(exc))
        return jsonify({"ok": True, "settings": _project_settings(self._plugin.config)})

    async def get_profile(self):
        if response := _require_dashboard_user():
            return response
        platform, error = _resolve_platform_from_query()
        if error:
            return error
        model_name = str(request.args.get("model_name") or "").strip()
        model = _resolve_model(platform.runtime_state.model_info, model_name)
        if model is None:
            return _error("model_not_found", 404)
        profile = model.get("semantic_axis_profile")
        if not isinstance(profile, dict):
            return _error("semantic_axis_profile_not_found", 404)
        return jsonify({
            "model_name": model.get("name", ""),
            "profile": deepcopy(profile),
            "models": _model_choices(platform.runtime_state.model_info),
        })

    async def save_profile(self):
        if response := _require_dashboard_user():
            return response
        body = await _read_json_body()
        if isinstance(body, tuple):
            return body[1]
        platform_id = str(body.get("platform_id") or "").strip()
        platform = _live_control_platform(platform_id)
        if platform is None:
            return _error("platform_not_found", 404)
        model_name = str(body.get("model_name") or "").strip()
        profile_id = str(body.get("profile_id") or "").strip()
        expected_revision = body.get("expected_revision")
        request_id = str(body.get("request_id") or uuid4().hex).strip()
        if (
            not model_name
            or not profile_id
            or not isinstance(expected_revision, int)
            or isinstance(expected_revision, bool)
            or expected_revision < 1
            or not isinstance(body.get("profile"), dict)
        ):
            return _error("profile_save_payload_invalid", 400)
        try:
            saved = platform.runtime_state.save_semantic_axis_profile_update(
                model_name=model_name,
                profile_payload=body["profile"],
                expected_revision=expected_revision,
            )
        except SemanticAxisProfileRevisionError as exc:
            return _error("profile_revision_conflict", 409, detail=str(exc))
        except (FileNotFoundError, SemanticAxisProfileError) as exc:
            return _error("profile_validation_failed", 400, detail=str(exc))

        await platform._send_current_model_and_conf(force=True)
        return jsonify({
            "requestId": request_id,
            "ok": True,
            "modelName": model_name,
            "profileId": str(saved.get("profile_id") or profile_id),
            "expectedRevision": expected_revision,
            "revision": int(saved.get("revision") or 0),
            "sourceHash": str(saved.get("source_hash") or ""),
            "savedAt": str(saved.get("updated_at") or ""),
            "receivedAt": datetime.now(timezone.utc).isoformat(),
        })

    async def get_samples(self):
        if response := _require_dashboard_user():
            return response
        platform, error = _resolve_platform_from_query()
        if error:
            return error
        return _samples_response(platform)

    async def save_sample(self):
        if response := _require_dashboard_user():
            return response
        body = await _read_json_body()
        if isinstance(body, tuple):
            return body[1]
        platform = _live_control_platform(str(body.get("platform_id") or "").strip())
        if platform is None:
            return _error("platform_not_found", 404)
        try:
            platform.runtime_state.save_motion_tuning_sample(body.get("sample"))
        except ValueError as exc:
            return _error("motion_tuning_sample_invalid", 400, detail=str(exc))
        await platform._send_motion_tuning_samples_state()
        return _samples_response(platform)

    async def delete_sample(self):
        if response := _require_dashboard_user():
            return response
        body = await _read_json_body()
        if isinstance(body, tuple):
            return body[1]
        platform = _live_control_platform(str(body.get("platform_id") or "").strip())
        if platform is None:
            return _error("platform_not_found", 404)
        sample_id = body.get("sample_id")
        if not isinstance(sample_id, str) or not sample_id.strip():
            return _error("sample_id_required", 400)
        try:
            platform.runtime_state.delete_motion_tuning_sample(sample_id)
        except ValueError as exc:
            return _error("motion_tuning_sample_delete_failed", 400, detail=str(exc))
        await platform._send_motion_tuning_samples_state()
        return _samples_response(platform)

def _require_dashboard_user():
    if not str(getattr(g, "username", "") or "").strip():
        return _error("astrbot_dashboard_login_required", 401)
    return None


async def _read_json_body():
    try:
        value = await request.get_json()
    except Exception:
        return None, _error("json_body_invalid", 400)
    if not isinstance(value, dict):
        return None, _error("json_body_must_be_object", 400)
    return value


def _resolve_platform_from_query():
    platform_id = str(request.args.get("platform_id") or "").strip()
    platform = _live_control_platform(platform_id)
    if not platform:
        return None, _error("platform_not_found", 404)
    return platform, None


def _resolve_platform_from_body(body: dict[str, Any]):
    platform = _live_control_platform(str(body.get("platform_id") or "").strip())
    if not platform:
        return None, _error("platform_not_found", 404)
    return platform, None


def _read_history_uid(value: Any):
    if not isinstance(value, str) or not value.strip():
        return None, _error("history_uid_required", 400)
    history_uid = value.strip()
    if len(history_uid) > 255:
        return None, _error("history_uid_invalid", 400)
    return history_uid, None


def _public_desktop_setting_entry(
    key: str,
    entry: Mapping[str, Any],
) -> dict[str, Any]:
    public = dict(entry)
    if key in _DESKTOP_SECRET_SETTING_KEYS and public.get("value"):
        public["value"] = "configured"
    return public


def _desktop_settings_payload(platform: Any) -> dict[str, Any]:
    """Assemble the offline-safe view of every declared desktop setting.

    A setting the desktop has never reported is present with an empty value
    rather than missing, so the page renders a stable list and can say
    "not reported yet" instead of silently dropping the control.
    """
    connected = bool(platform and platform.desktop_settings_broker.connected)
    platform_id = str(getattr(platform, "platform_id", "") or "")
    previous_connected, revision = _DESKTOP_CONNECTION_REVISIONS.get(
        platform_id,
        (connected, 0),
    )
    if connected != previous_connected:
        revision += 1
    _DESKTOP_CONNECTION_REVISIONS[platform_id] = (connected, revision)
    canonical = get_persisted_desktop_settings(platform_id) if platform else {}
    observed = platform.desktop_settings_broker.snapshot() if connected else {}

    def public_entry(key: str) -> dict[str, Any]:
        saved = canonical.get(key)
        entry = observed.get(key) or saved or {
            "value": "",
            "options": [],
            "reportedAt": "",
        }
        public = _public_desktop_setting_entry(key, entry)
        public["savedValue"] = (
            _public_desktop_setting_entry(key, saved).get("value") if saved else None
        )
        public["persisted"] = (
            saved is not None and "value" in saved and saved["value"] == entry["value"]
        )
        return public

    return {
        "connected": connected,
        "connectionRevision": revision,
        "platformId": platform_id,
        "settings": {
            setting.key: {
                "order": order,
                **setting.to_json(),
                **(
                    public_entry(setting.key)
                ),
            }
            for order, setting in enumerate(_WEB_DESKTOP_SETTINGS_SPEC)
        },
    }


def _resolve_model(model_info: dict[str, Any], model_name: str) -> dict[str, Any] | None:
    models = model_info.get("models")
    if not isinstance(models, list):
        return None
    if not model_name:
        model_name = str(model_info.get("selected_model") or "").strip()
    return next(
        (
            item for item in models
            if isinstance(item, dict) and item.get("name") == model_name
        ),
        None,
    )


def _model_choices(model_info: dict[str, Any]) -> list[dict[str, str]]:
    models = model_info.get("models")
    if not isinstance(models, list):
        return []
    return [
        {
            "name": str(model.get("name") or ""),
            "icon_url": str(model.get("icon_url") or ""),
        }
        for model in models
        if isinstance(model, dict) and str(model.get("name") or "").strip()
    ]


def _samples_response(platform: Any):
    state = platform.runtime_state
    return jsonify({
        "samples": state.list_motion_tuning_samples(),
        "status": {
            "root_error": state.get_motion_tuning_store_root_error(),
            "load_error": state.get_motion_tuning_samples_load_error(),
            "diagnostics": state.list_motion_tuning_fewshot_diagnostics(),
            "effective_examples": state.list_effective_motion_tuning_examples(),
        },
    })


def _project_settings(config: Any) -> dict[str, dict[str, Any]]:
    """Return a complete, valid settings shape for the page.

    Stored config is editable outside this plugin (AstrBot's own config UI and
    hand edits), so a value that no longer satisfies the spec degrades to the
    declared default instead of failing the whole page load. The page can then
    show the offending field and let the user correct it.
    """
    source = config if isinstance(config, dict) else {}
    projected: dict[str, dict[str, Any]] = {}
    for section in CONFIG_SCHEMA:
        stored = source.get(section.key)
        stored = stored if isinstance(stored, dict) else {}
        values: dict[str, Any] = {}
        for field in section.fields:
            if field.kind == "secret":
                values[field.key] = ""
                continue
            raw = stored.get(field.key, field.default)
            try:
                values[field.key] = _normalize_setting_value(
                    f"{section.key}.{field.key}", field, raw
                )
            except ConfigValidationError:
                values[field.key] = field.default
        if section.key == "fast_asr":
            values["source"] = resolve_speech_recognition_source(stored)
        projected[section.key] = values
    return projected


def _platform_feature_sections() -> list[dict[str, Any]]:
    sections: list[dict[str, Any]] = []
    for section_key, allowed_fields in _PLATFORM_FEATURE_FIELDS.items():
        section = _SECTIONS_BY_KEY[section_key]
        fields = [
            field.to_json()
            for field in section.fields
            if allowed_fields is None or field.key in allowed_fields
        ]
        sections.append({
            **section.to_json(),
            "fields": fields,
        })
    return sections


def _project_platform_feature_settings(platform_id: str) -> dict[str, dict[str, Any]]:
    global_settings = _project_settings(get_plugin_config_snapshot().config)
    projected: dict[str, dict[str, Any]] = {}
    for section_key, allowed_fields in _PLATFORM_FEATURE_FIELDS.items():
        section = _SECTIONS_BY_KEY[section_key]
        effective = get_effective_platform_feature_settings(
            platform_id,
            section_key,
            fallback_section=section_key,
        )
        values: dict[str, Any] = {}
        for field in section.fields:
            if allowed_fields is not None and field.key not in allowed_fields:
                continue
            if field.kind == "secret":
                continue
            raw = effective.get(
                field.key,
                global_settings.get(section_key, {}).get(field.key, field.default),
            )
            try:
                values[field.key] = _normalize_setting_value(
                    f"{section_key}.{field.key}",
                    field,
                    raw,
                )
            except ConfigValidationError:
                values[field.key] = field.default
        projected[section_key] = values
    return projected


def _error(code: str, status: int, *, detail: str = ""):
    payload = {"status": "error", "message": code, "data": None}
    if detail:
        logger.debug("AG99live web control rejected request code=%s detail=%s", code, detail)
    return jsonify(payload), status
