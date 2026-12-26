"""入站协议消息解析与通用信封构造。

本模块只做协议层校验：
    - 顶层信封字段（type / version / message_id / turn_id / source / timestamp）
    - 入站消息类型必须落在 INBOUND_ALLOWED_TYPES 内
    - 按 message_type 校验 payload 形状（_validate_payload）

只关心"消息形状是否合法"，不处理任何业务语义（轮次、播放、动作）。
业务级处理由 runtime/turn_coordinator.py 拿到 ProtocolMessage 之后完成。

出站方向只暴露 build_message_envelope 一个通用底座；
具体业务消息工厂在 protocol/builder.py 里围绕它包装。
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping
from uuid import uuid4

from .constants import (
    INBOUND_ALLOWED_TYPES,
    KNOWN_MESSAGE_TYPES,
    SOURCE_FRONTEND,
    TYPE_CONTROL_AUDIO_CREDIT,
    TYPE_CONTROL_PLAYBACK_FINISHED,
    TYPE_INPUT_AUDIO_STREAM_END,
    TYPE_INPUT_AUDIO_STREAM_SEAL,
    TYPE_INPUT_AUDIO_STREAM_START,
    TYPE_INPUT_TEXT,
    TYPE_SYSTEM_AMBIENT_ACTION_STATE,
    TYPE_SYSTEM_DESKTOP_MEDIA_STATE,
    TYPE_SYSTEM_DESKTOP_RUNTIME_SETTINGS,
    TYPE_SYSTEM_DESKTOP_SETTINGS_RESULT,
    TYPE_SYSTEM_MOTION_PREVIEW_RESULT,
    TYPE_SYSTEM_MOTION_RUNTIME_CONTEXT,
    TYPE_SYSTEM_SPEECH_ONLY_MOTION_REQUEST,
    TYPE_SYSTEM_DESKTOP_SETTINGS_UPDATE,
    TYPE_SYSTEM_BODY_MOTION_PREVIEW_RESULT,
    TYPE_SYSTEM_MOTION_LAB_RAW_EVENT,
    TYPE_SYSTEM_MOTION_TUNING_SAMPLE_DELETE,
    TYPE_SYSTEM_MOTION_TUNING_SAMPLE_SAVE,
)
from .models import (
    InboundMessage,
    ProtocolError,
    ProtocolMessage,
    TextInputPayload,
)
from .schema_versions import (
    MOTION_TUNING_SAMPLE_SCHEMA_VERSION,
    PROTOCOL_VERSION,
    SPEECH_ONLY_MOTION_SCHEMA_VERSION,
)


def parse_inbound_message(
    raw: Mapping[str, Any],
) -> ProtocolMessage:
    """解析一条入站信封并校验 payload。

    成功时返回 ProtocolMessage（封装信封字段 + 规范化后的 payload + 原始 raw）。
    任何字段缺失、类型错误、消息类型不在 INBOUND_ALLOWED_TYPES，统一抛 ProtocolError，
    由调用方（transport 层）捕获。timestamp 缺失时用当前 UTC 时间补齐；
    turn_id 允许为 None（_normalize_optional_string 把空串和非字符串都归一为 None）。
    """
    if not isinstance(raw, Mapping):
        raise ProtocolError("Protocol payload must be an object.")

    message_type = _require_message_type(raw.get("type"))
    if message_type not in KNOWN_MESSAGE_TYPES:
        raise ProtocolError(f"Unsupported message type: {message_type}")
    if message_type not in INBOUND_ALLOWED_TYPES:
        raise ProtocolError(f"Inbound message type is not allowed: {message_type}")

    payload_raw = raw.get("payload", {})
    if payload_raw is None:
        payload_raw = {}
    if not isinstance(payload_raw, Mapping):
        raise ProtocolError("`payload` must be an object.")

    payload = dict(payload_raw)
    turn_id = _normalize_optional_string(raw.get("turn_id"))
    source = _require_source(raw.get("source"), SOURCE_FRONTEND)
    version = _require_protocol_version(raw.get("version"))
    message_id = _require_message_id(raw.get("message_id"))
    timestamp = _normalize_optional_string(raw.get("timestamp")) or _utc_now_iso()

    _validate_payload(message_type, payload)
    if message_type == TYPE_SYSTEM_SPEECH_ONLY_MOTION_REQUEST:
        _validate_speech_only_motion_envelope(
            turn_id=turn_id,
            message_id=message_id,
        )
    if message_type in {
        "system.desktop_observation_result",
        "system.desktop_presence_result",
        TYPE_SYSTEM_BODY_MOTION_PREVIEW_RESULT,
    } and turn_id is not None:
        result_type = message_type.removeprefix("system.")
        raise ProtocolError(f"{result_type}_must_not_have_turn")
    if message_type == TYPE_SYSTEM_AMBIENT_ACTION_STATE and turn_id is not None:
        raise ProtocolError("ambient_action_state_must_not_have_turn")
    if message_type == TYPE_SYSTEM_DESKTOP_MEDIA_STATE and turn_id is not None:
        raise ProtocolError("desktop_media_state_must_not_have_turn")
    if message_type == TYPE_SYSTEM_MOTION_RUNTIME_CONTEXT and turn_id is not None:
        raise ProtocolError("motion_runtime_context_must_not_have_turn")
    if (
        message_type == TYPE_SYSTEM_AMBIENT_ACTION_STATE
        and payload.get("kind") == "lifecycle"
        and payload.get("action_id") != message_id
    ):
        raise ProtocolError("ambient_action_state_message_identity_mismatch")

    normalized_raw = {
        "type": message_type,
        "version": version,
        "message_id": message_id,
        "timestamp": timestamp,
        "turn_id": turn_id,
        "source": source,
        "payload": payload,
    }
    return ProtocolMessage(
        type=message_type,
        version=version,
        message_id=message_id,
        timestamp=timestamp,
        turn_id=turn_id,
        source=source,
        payload=payload,
        raw=normalized_raw,
    )


def normalize_inbound_message(
    raw: Mapping[str, Any],
) -> InboundMessage:
    """把一条入站 input.text 信封规范化为 InboundMessage。

    比 parse_inbound_message 多两步：限定 type 必须是 input.text，
    且把 payload.text / payload.images 提取为 TextInputPayload。
    非 input.text 直接 ProtocolError 拒绝。
    """
    envelope = parse_inbound_message(raw)
    if envelope.type != TYPE_INPUT_TEXT:
        raise ProtocolError(f"Expected `{TYPE_INPUT_TEXT}`, got `{envelope.type}`")

    text = str(envelope.payload.get("text") or "").strip()
    images = envelope.payload.get("images", [])
    if not isinstance(images, list):
        raise ProtocolError("`payload.images` must be a list when provided.")
    return InboundMessage(
        envelope=envelope,
        payload=TextInputPayload(text=text, images=images),
    )


def build_message_envelope(
    message_type: str,
    *,
    source: str,
    payload: Mapping[str, Any] | None = None,
    turn_id: str | None = None,
    message_id: str | None = None,
    timestamp: str | None = None,
) -> dict[str, Any]:
    """组装一份出站信封 dict。

    只做最薄的拼装，不校验 payload 形状（出站方向由调用方保证）。
    message_id 缺省时用 uuid4().hex 生成；timestamp 缺省时用当前 UTC 时间；
    其他字段必须由调用方显式给出。所有业务级 build_* 工厂函数都基于此组装，
    见 protocol/builder.py。
    """
    if message_type not in KNOWN_MESSAGE_TYPES:
        raise ProtocolError(f"Unsupported outbound message type: {message_type}")

    payload_dict = dict(payload or {})
    return {
        "type": message_type,
        "version": PROTOCOL_VERSION,
        "message_id": message_id or uuid4().hex,
        "timestamp": timestamp or _utc_now_iso(),
        "turn_id": turn_id,
        "source": source,
        "payload": payload_dict,
    }


def _validate_payload(message_type: str, payload: dict[str, Any]) -> None:
    if message_type == TYPE_SYSTEM_SPEECH_ONLY_MOTION_REQUEST:
        expected_keys = {
            "schema_version",
            "request_id",
            "core_turn_id",
            "persona_result_id",
            "segment_index",
            "stream_id",
            "model_id",
            "profile_id",
            "profile_revision",
        }
        if set(payload) != expected_keys:
            raise ProtocolError("speech_only_motion_request_fields_invalid")
        if payload.get("schema_version") != SPEECH_ONLY_MOTION_SCHEMA_VERSION:
            raise ProtocolError("speech_only_motion_request_schema_invalid")
        for field_name in (
            "request_id",
            "core_turn_id",
            "persona_result_id",
            "stream_id",
            "model_id",
            "profile_id",
        ):
            value = payload.get(field_name)
            if not isinstance(value, str) or not value.strip() or len(value) > 256:
                raise ProtocolError(
                    f"speech_only_motion_request_{field_name}_invalid"
                )
        segment_index = payload.get("segment_index")
        if (
            type(segment_index) is not int
            or not 0 <= segment_index < 256
        ):
            raise ProtocolError("speech_only_motion_request_segment_index_invalid")
        profile_revision = payload.get("profile_revision")
        if type(profile_revision) is not int or profile_revision <= 0:
            raise ProtocolError("speech_only_motion_request_profile_revision_invalid")
        return

    if message_type == "system.segment_presented":
        if not isinstance(payload.get("segment_id"), str) or not payload["segment_id"].strip():
            raise ProtocolError("segment_presented requires a segment_id")
        if payload.get("kind") not in ("speech", "motion", "text"):
            raise ProtocolError("segment_presented kind invalid")
        return
    if message_type == "system.subtitle_state":
        from .subtitle import validate_subtitle_state

        try:
            validate_subtitle_state(payload)
        except ValueError as exc:
            raise ProtocolError(str(exc)) from exc
        return
    if message_type == "system.desktop_presence_result":
        from .desktop_presence import validate_presence_result
        try:
            validate_presence_result(payload)
        except ValueError as exc:
            raise ProtocolError(str(exc)) from exc
        return
    if message_type == "system.desktop_observation_result":
        from .desktop_observation import validate_frame_result
        try:
            validate_frame_result(payload)
        except ValueError as exc:
            raise ProtocolError(str(exc)) from exc
        return
    if message_type == TYPE_CONTROL_AUDIO_CREDIT:
        if payload.get("schema_version") != "olv.audio_credit.v1":
            raise ProtocolError("control.audio_credit schema invalid")
        for key in ("core_turn_id", "persona_result_id"):
            value = payload.get(key)
            if not isinstance(value, str) or not value.strip() or len(value) > 256:
                raise ProtocolError(f"control.audio_credit {key} invalid")
        for key in ("released_bytes", "released_frames"):
            value = payload.get(key)
            if type(value) is not int or not 0 <= value <= 9007199254740991:
                raise ProtocolError(f"control.audio_credit {key} invalid")
        return
    if message_type == TYPE_SYSTEM_DESKTOP_RUNTIME_SETTINGS:
        if payload.get("audio_credit_schema") != "olv.audio_credit.v1":
            raise ProtocolError("desktop audio credit capability mismatch; reload matching AG99live/Adapter builds")
        if not isinstance(payload.get("persona_segment_stream_enabled"), bool):
            raise ProtocolError(
                f"`{message_type}` requires `payload.persona_segment_stream_enabled` "
                "to be a boolean."
            )
        return
    if message_type == TYPE_SYSTEM_DESKTOP_MEDIA_STATE:
        from .desktop_media import validate_media_state

        try:
            validate_media_state(payload)
        except (TypeError, ValueError) as exc:
            raise ProtocolError(str(exc)) from exc
        return
    if message_type == TYPE_SYSTEM_AMBIENT_ACTION_STATE:
        from .ambient_action import validate_ambient_action_state

        try:
            validate_ambient_action_state(payload)
        except ValueError as exc:
            raise ProtocolError(str(exc)) from exc
        return
    if message_type == TYPE_SYSTEM_MOTION_RUNTIME_CONTEXT:
        from .motion_runtime_context import validate_motion_runtime_context

        try:
            validate_motion_runtime_context(payload)
        except ValueError as exc:
            raise ProtocolError(str(exc)) from exc
        return

    if message_type == TYPE_INPUT_TEXT:
        text = payload.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ProtocolError("`input.text` requires `payload.text` to be a non-empty string.")
        images = payload.get("images", [])
        if images is None:
            payload["images"] = []
        elif not isinstance(images, list):
            raise ProtocolError("`input.text` requires `payload.images` to be a list when provided.")
        return

    if message_type == TYPE_CONTROL_PLAYBACK_FINISHED:
        success = payload.get("success", True)
        if not isinstance(success, bool):
            raise ProtocolError("`control.playback_finished` requires `payload.success` to be a boolean.")
        reason = payload.get("reason")
        if reason is not None and not isinstance(reason, str):
            raise ProtocolError("`control.playback_finished` requires `payload.reason` to be a string when provided.")
        return

    if message_type == TYPE_INPUT_AUDIO_STREAM_START:
        _require_payload_string(message_type, payload, "stream_id")
        _require_payload_string(message_type, payload, "source")
        encoding = _require_payload_string(message_type, payload, "encoding")
        if encoding != "pcm16le":
            raise ProtocolError(
                "`input.audio_stream_start` requires `payload.encoding=pcm16le`."
            )
        _require_payload_positive_int(message_type, payload, "sample_rate")
        channels = _require_payload_positive_int(message_type, payload, "channels")
        if channels != 1:
            raise ProtocolError(
                "`input.audio_stream_start` requires `payload.channels=1`."
            )
        _validate_capture_mode(message_type, payload)
        device_id = payload.get("device_id")
        if device_id is not None and not isinstance(device_id, str):
            raise ProtocolError(
                "`input.audio_stream_start` requires `payload.device_id` to be a string when provided."
            )
        return

    if message_type == TYPE_INPUT_AUDIO_STREAM_SEAL:
        _require_payload_string(message_type, payload, "stream_id")
        _require_payload_non_negative_int(message_type, payload, "last_seq")
        if payload.get("capture_mode") != "ptt":
            raise ProtocolError("`input.audio_stream_seal` requires `payload.capture_mode=ptt`.")
        return

    if message_type == TYPE_INPUT_AUDIO_STREAM_END:
        _require_payload_string(message_type, payload, "stream_id")
        _require_payload_string(message_type, payload, "reason")
        dropped = payload.get("dropped")
        if dropped is not None and not isinstance(dropped, bool):
            raise ProtocolError(
                "`input.audio_stream_end` requires `payload.dropped` to be a boolean when provided."
            )
        if "last_seq" in payload:
            _require_payload_non_negative_int(message_type, payload, "last_seq")
        _validate_capture_mode(message_type, payload)
        images = payload.get("images", [])
        if images is None:
            payload["images"] = []
        elif not isinstance(images, list):
            raise ProtocolError(
                "`input.audio_stream_end` requires `payload.images` to be a list when provided."
            )
        desktop_snapshot_requested = payload.get("desktop_snapshot_requested")
        if desktop_snapshot_requested is not None and not isinstance(
            desktop_snapshot_requested, bool
        ):
            raise ProtocolError(
                "`input.audio_stream_end` requires `payload.desktop_snapshot_requested` "
                "to be a boolean when provided."
            )
        return

    if message_type == TYPE_SYSTEM_MOTION_TUNING_SAMPLE_SAVE:
        sample = payload.get("sample")
        if not isinstance(sample, Mapping):
            raise ProtocolError(
                "`system.motion_tuning_sample_save` requires `payload.sample` to be an object."
            )
        if sample.get("schema_version") != MOTION_TUNING_SAMPLE_SCHEMA_VERSION:
            raise ProtocolError(
                "`system.motion_tuning_sample_save` requires "
                f"`payload.sample.schema_version={MOTION_TUNING_SAMPLE_SCHEMA_VERSION}`."
            )
        sample_id = sample.get("id")
        if not isinstance(sample_id, str) or not sample_id.strip():
            raise ProtocolError(
                "`system.motion_tuning_sample_save` requires `payload.sample.id` to be a non-empty string."
            )
        for field_name in ("turn_id", "message_id"):
            value = sample.get(field_name)
            if not isinstance(value, str) or not value.strip():
                raise ProtocolError(
                    "`system.motion_tuning_sample_save` requires "
                    f"`payload.sample.{field_name}` to be a non-empty string."
                )
        profile_id = sample.get("profile_id")
        if not isinstance(profile_id, str) or not profile_id.strip():
            raise ProtocolError(
                "`system.motion_tuning_sample_save` requires `payload.sample.profile_id` to be a non-empty string."
            )
        profile_revision = sample.get("profile_revision")
        if not isinstance(profile_revision, int) or profile_revision <= 0:
            raise ProtocolError(
                "`system.motion_tuning_sample_save` requires `payload.sample.profile_revision` to be a positive integer."
            )
        compiled_semantic_motion = sample.get("compiled_semantic_motion")
        if not isinstance(compiled_semantic_motion, Mapping):
            raise ProtocolError(
                "`system.motion_tuning_sample_save` requires `payload.sample.compiled_semantic_motion` to be an object."
            )
        motion_kind = compiled_semantic_motion.get("kind")
        adjusted_axes = sample.get("adjusted_axes")
        if motion_kind == "pose" and not isinstance(adjusted_axes, Mapping):
            raise ProtocolError(
                "`system.motion_tuning_sample_save` requires `payload.sample.adjusted_axes` "
                "to be an object for pose samples."
            )
        return

    if message_type == TYPE_SYSTEM_MOTION_TUNING_SAMPLE_DELETE:
        sample_id = payload.get("sample_id")
        if not isinstance(sample_id, str) or not sample_id.strip():
            raise ProtocolError(
                "`system.motion_tuning_sample_delete` requires `payload.sample_id` to be a non-empty string."
            )
        return

    if message_type == TYPE_SYSTEM_MOTION_LAB_RAW_EVENT:
        event_id = payload.get("event_id")
        if not isinstance(event_id, str) or not event_id.strip():
            raise ProtocolError(
                "`system.motion_lab_raw_event` requires `payload.event_id` to be a non-empty string."
            )
        event_type = payload.get("event_type")
        if not isinstance(event_type, str) or not event_type.strip():
            raise ProtocolError(
                "`system.motion_lab_raw_event` requires `payload.event_type` to be a non-empty string."
            )
        raw = payload.get("raw")
        if not isinstance(raw, Mapping):
            raise ProtocolError(
                "`system.motion_lab_raw_event` requires `payload.raw` to be an object."
            )
        segment_message_id = payload.get("message_id")
        if segment_message_id is not None and (
            not isinstance(segment_message_id, str)
            or not segment_message_id.strip()
        ):
            raise ProtocolError(
                "`system.motion_lab_raw_event` payload.message_id must be a non-empty string when present."
            )
        return


    if message_type == TYPE_SYSTEM_MOTION_PREVIEW_RESULT:
        _require_payload_string(message_type, payload, "request_id")
        if not isinstance(payload.get("ok"), bool):
            raise ProtocolError(f"`{message_type}` requires `payload.ok` to be a boolean.")
        if not payload["ok"]:
            _require_payload_string(message_type, payload, "error")
        return

    if message_type == TYPE_SYSTEM_BODY_MOTION_PREVIEW_RESULT:
        _require_payload_string(message_type, payload, "request_id")
        if not isinstance(payload.get("ok"), bool):
            raise ProtocolError(f"`{message_type}` requires `payload.ok` to be a boolean.")
        if not payload["ok"]:
            _require_payload_string(message_type, payload, "error")
        return

    if message_type == TYPE_SYSTEM_DESKTOP_SETTINGS_RESULT:
        _require_payload_string(message_type, payload, "request_id")
        _require_payload_string(message_type, payload, "key")
        ok = payload.get("ok")
        if not isinstance(ok, bool):
            raise ProtocolError(
                f"`{message_type}` requires `payload.ok` to be a boolean."
            )
        if not ok:
            if not _normalize_optional_string(payload.get("error")):
                raise ProtocolError(
                    f"`{message_type}` requires `payload.error` to be a non-empty "
                    "string when ok is false."
                )
            return
        # `value` may legitimately be empty (e.g. no input device selected yet),
        # so only its type is constrained, not its length.
        if not isinstance(payload.get("value"), str):
            raise ProtocolError(
                f"`{message_type}` requires `payload.value` to be a string."
            )
        options = payload.get("options")
        if options is None:
            return
        if not isinstance(options, list):
            raise ProtocolError(
                f"`{message_type}` requires `payload.options` to be a list when provided."
            )
        for index, option in enumerate(options):
            if not isinstance(option, Mapping):
                raise ProtocolError(
                    f"`{message_type}` requires `payload.options[{index}]` to be an object."
                )
            _require_payload_string(message_type, option, "id")
            _require_payload_string(message_type, option, "label")
        return

    if message_type == TYPE_SYSTEM_DESKTOP_SETTINGS_UPDATE:
        _require_payload_string(message_type, payload, "update_id")
        _require_payload_string(message_type, payload, "key")
        if not isinstance(payload.get("value"), str):
            raise ProtocolError(
                f"`{message_type}` requires `payload.value` to be a string."
            )
        return


def _validate_speech_only_motion_envelope(
    *,
    turn_id: str | None,
    message_id: str,
) -> None:
    if not turn_id:
        raise ProtocolError("speech_only_motion_request_turn_id_required")
    if len(message_id) > 256:
        raise ProtocolError("speech_only_motion_request_message_id_invalid")


def _require_message_type(value: Any) -> str:
    normalized = _normalize_optional_string(value)
    if not normalized:
        raise ProtocolError("`type` is required.")
    return normalized


def _require_payload_string(
    message_type: str,
    payload: Mapping[str, Any],
    field_name: str,
) -> str:
    normalized = _normalize_optional_string(payload.get(field_name))
    if not normalized:
        raise ProtocolError(
            f"`{message_type}` requires `payload.{field_name}` to be a non-empty string."
        )
    return normalized


def _require_payload_positive_int(
    message_type: str,
    payload: Mapping[str, Any],
    field_name: str,
) -> int:
    value = payload.get(field_name)
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ProtocolError(
            f"`{message_type}` requires `payload.{field_name}` to be a positive integer."
        )
    return value


def _require_payload_non_negative_int(
    message_type: str,
    payload: Mapping[str, Any],
    field_name: str,
) -> int:
    value = payload.get(field_name)
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ProtocolError(
            f"`{message_type}` requires `payload.{field_name}` to be a non-negative integer."
        )
    return value


def _validate_capture_mode(
    message_type: str,
    payload: Mapping[str, Any],
) -> None:
    capture_mode = payload.get("capture_mode")
    if capture_mode is None:
        return
    if capture_mode not in {"manual", "ptt", "auto"}:
        raise ProtocolError(
            f"`{message_type}` requires `payload.capture_mode` to be manual, ptt, or auto when provided."
        )


def _require_protocol_version(value: Any) -> str:
    normalized = _normalize_optional_string(value)
    if normalized != PROTOCOL_VERSION:
        raise ProtocolError(
            f"`version` must be `{PROTOCOL_VERSION}`, got `{normalized or 'empty'}`."
        )
    return normalized


def _require_message_id(value: Any) -> str:
    normalized = _normalize_optional_string(value)
    if not normalized:
        raise ProtocolError("`message_id` is required.")
    return normalized


def _require_source(value: Any, expected: str) -> str:
    normalized = _normalize_optional_string(value)
    if not normalized:
        raise ProtocolError("`source` is required.")
    if normalized != expected:
        raise ProtocolError(
            f"Invalid protocol source: expected={expected}, actual={normalized}"
        )
    return normalized


def _normalize_optional_string(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip()
    return normalized or None


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()
