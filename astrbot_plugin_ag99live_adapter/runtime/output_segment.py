from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any


PASSIVE_BEHAVIOR_MOTION_SOURCE = "neurobrain_passive_stream"


class OutputSegmentConflictError(ValueError):
    pass


@dataclass
class PendingOutputSegment:
    turn_id: str
    message_id: str
    sequence: int | None = None
    text: str = ""
    semantic_text: str = ""
    audio_path: str = ""
    cached_audio_path: str = ""
    cached_audio_duration_ms: int | None = None
    audio_failure_reason: str = ""
    tts_request_id: str = ""
    tts_status: str = ""
    images: list[str] = field(default_factory=list)
    motion_payload: dict[str, Any] | None = None
    motion_expected: bool = False
    motion_failure_reason: str = ""
    motion_mode: str = "preview"
    motion_source: str = ""
    ardy_dialogue_mode: bool = False
    ardy_body: dict[str, Any] | None = None
    ardy_body_expected: bool = False
    ardy_face: dict[str, Any] | None = None
    persona_segment_index: int | None = None
    persona_segment_count: int | None = None
    performance_curve_request_id: str = ""
    finalized: bool = False

    def merge_sequence(self, value: int) -> None:
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"output_segment_sequence_invalid:{self.message_id}")
        if self.sequence is not None and self.sequence != value:
            raise OutputSegmentConflictError(
                f"output_segment_sequence_conflict:{self.message_id}"
            )
        self.sequence = value

    def merge_text(self, value: str, *, preserve_whitespace: bool = False) -> None:
        self.text = _merge_unique_text(
            self.text,
            value,
            "text",
            strip=not preserve_whitespace,
        )

    def merge_semantic_text(
        self,
        value: str,
        *,
        preserve_whitespace: bool = False,
    ) -> None:
        self.semantic_text = _merge_unique_text(
            self.semantic_text,
            value,
            "semantic_text",
            strip=not preserve_whitespace,
        )

    def merge_persona_segment(self, *, index: int, count: int | None) -> None:
        if isinstance(index, bool) or not isinstance(index, int) or index < 0:
            raise ValueError(f"output_segment_persona_index_invalid:{self.message_id}")
        if count is not None:
            if isinstance(count, bool) or not isinstance(count, int) or count <= 0:
                raise ValueError(f"output_segment_persona_count_invalid:{self.message_id}")
            if index >= count:
                raise ValueError(f"output_segment_persona_index_out_of_range:{self.message_id}")
        if (
            self.persona_segment_index is not None
            and self.persona_segment_index != index
        ):
            raise OutputSegmentConflictError(
                f"output_segment_persona_index_conflict:{self.message_id}"
            )
        if (
            count is not None
            and self.persona_segment_count is not None
            and self.persona_segment_count != count
        ):
            raise OutputSegmentConflictError(
                f"output_segment_persona_count_conflict:{self.message_id}"
            )
        self.persona_segment_index = index
        if count is not None:
            self.persona_segment_count = count

    def merge_audio(self, *, path: str) -> None:
        if self.audio_failure_reason:
            raise OutputSegmentConflictError(
                f"output_segment_audio_state_conflict:{self.message_id}"
            )
        self.audio_path = _merge_unique_text(self.audio_path, path, "audio_path")

    def merge_tts_terminal_state(
        self,
        *,
        request_id: str,
        status: str,
        failure_code: str,
    ) -> None:
        normalized_request_id = str(request_id or "").strip()
        normalized_status = str(status or "").strip().lower()
        normalized_failure_code = str(failure_code or "").strip()
        if not normalized_request_id:
            raise ValueError("output_segment_tts_request_id_missing")
        if normalized_status not in {"succeeded", "failed"}:
            raise ValueError(f"output_segment_tts_terminal_status_invalid:{normalized_status}")
        if normalized_status == "failed" and not normalized_failure_code:
            raise ValueError("output_segment_tts_failure_code_missing")
        if normalized_status == "succeeded" and normalized_failure_code:
            raise ValueError("output_segment_tts_failure_code_without_failure")
        self.tts_request_id = _merge_unique_text(
            self.tts_request_id,
            normalized_request_id,
            "tts_request_id",
        )
        self.tts_status = _merge_unique_text(
            self.tts_status,
            normalized_status,
            "tts_status",
        )
        if normalized_failure_code:
            self.audio_failure_reason = _merge_unique_text(
                self.audio_failure_reason,
                normalized_failure_code,
                "audio_failure_reason",
            )

    def merge_images(self, values: list[str]) -> None:
        for value in values:
            normalized = str(value or "").strip()
            if normalized and normalized not in self.images:
                self.images.append(normalized)

    def merge_motion(
        self,
        *,
        payload: dict[str, Any],
        mode: str,
        source: str,
    ) -> None:
        if self.motion_failure_reason:
            raise OutputSegmentConflictError(
                f"output_segment_motion_state_conflict:{self.message_id}"
            )
        candidate = deepcopy(payload)
        if self.motion_payload is not None and self.motion_payload != candidate:
            raise OutputSegmentConflictError(
                f"output_segment_motion_conflict:{self.message_id}"
            )
        self.motion_payload = candidate
        self.motion_mode = str(mode or "preview").strip() or "preview"
        self.motion_source = str(source or "").strip()

    def require_motion(self) -> None:
        self.motion_expected = True

    def merge_motion_failure(self, reason: str) -> None:
        if self.motion_payload is not None:
            raise OutputSegmentConflictError(
                f"output_segment_motion_state_conflict:{self.message_id}"
            )
        self.motion_failure_reason = _merge_unique_text(
            self.motion_failure_reason,
            reason,
            "motion_failure_reason",
        )

    def bind_performance_curve_request(self, request_id: str) -> None:
        self.performance_curve_request_id = _merge_unique_text(
            self.performance_curve_request_id,
            request_id,
            "performance_curve_request_id",
        )

    def require_ardy_body(self) -> None:
        self.ardy_body_expected = True

    def merge_ardy_body(self, value: dict[str, Any]) -> None:
        if not isinstance(value, dict) or value.get("state") not in {
            "present", "absent", "failed",
        }:
            raise ValueError("output_segment_ardy_body_state_invalid")
        if value["state"] == "present" and not isinstance(value.get("track"), dict):
            raise ValueError("output_segment_ardy_body_track_missing")
        if value["state"] == "failed" and not str(value.get("reason") or "").strip():
            raise ValueError("output_segment_ardy_body_failure_reason_missing")
        candidate = deepcopy(value)
        if self.ardy_body is not None and self.ardy_body != candidate:
            raise OutputSegmentConflictError(
                f"output_segment_ardy_body_conflict:{self.message_id}"
            )
        self.ardy_body = candidate

    def merge_ardy_dialogue(self, value: dict[str, Any]) -> None:
        if not isinstance(value, dict):
            raise ValueError("output_segment_ardy_dialogue_invalid")
        body = value.get("body")
        face = value.get("face")
        profile = value.get("profile")
        settings_snapshot = value.get("settings_snapshot")
        if not isinstance(body, dict) or not isinstance(face, dict):
            raise ValueError("output_segment_ardy_dialogue_material_invalid")
        if face.get("state") not in {"present", "absent", "failed"}:
            raise ValueError("output_segment_ardy_face_state_invalid")
        if face["state"] == "present":
            if (
                not isinstance(face.get("steps"), list)
                or not isinstance(profile, dict)
                or not isinstance(settings_snapshot, dict)
            ):
                raise ValueError("output_segment_ardy_face_material_invalid")
        elif face["state"] == "failed" and not str(face.get("reason") or "").strip():
            raise ValueError("output_segment_ardy_face_failure_reason_missing")
        elif face["state"] == "absent" and set(face) != {"state"}:
            raise ValueError("output_segment_ardy_face_absent_shape_invalid")

        self.require_ardy_body()
        self.merge_ardy_body(body)
        self.ardy_dialogue_mode = True
        candidate = {
            "face": deepcopy(face),
            "profile": deepcopy(profile) if isinstance(profile, dict) else None,
            "settings_snapshot": (
                deepcopy(settings_snapshot)
                if isinstance(settings_snapshot, dict)
                else {}
            ),
        }
        if self.ardy_face is not None and self.ardy_face != candidate:
            raise OutputSegmentConflictError(
                f"output_segment_ardy_face_conflict:{self.message_id}"
            )
        self.ardy_face = candidate
        self.motion_source = "ardy_face"

    def finalize(self) -> None:
        """Seal this logical message after Core finishes its physical delivery."""
        if self.finalized:
            return
        if self.tts_status == "succeeded" and not self.audio_path:
            raise ValueError(
                f"output_segment_tts_succeeded_without_audio:{self.message_id}"
            )
        if self.tts_status == "failed" and self.audio_path:
            raise ValueError(
                f"output_segment_tts_failed_with_audio:{self.message_id}"
            )
        if self.audio_path and not self.text:
            raise ValueError(f"output_segment_audio_text_missing:{self.message_id}")
        if (
            self.motion_expected
            and self.motion_payload is None
            and not self.motion_failure_reason
        ):
            self.merge_motion_failure("motion_schedule_payload_missing")
        if self.ardy_body_expected and self.ardy_body is None:
            self.merge_ardy_body({
                "state": "failed",
                "reason": "ardy_body_material_missing",
            })
        if self.ardy_dialogue_mode and self.ardy_face is None:
            self.ardy_face = {
                "face": {
                    "state": "failed",
                    "reason": "ardy_face_material_missing",
                },
                "profile": None,
                "settings_snapshot": {},
            }
        if self.sequence is None:
            raise ValueError(f"output_segment_sequence_missing:{self.message_id}")
        self.finalized = True


def _merge_unique_text(
    current: str,
    incoming: str,
    field_name: str,
    *,
    strip: bool = True,
) -> str:
    normalized = str(incoming or "")
    if strip:
        normalized = normalized.strip()
    if not normalized:
        return current
    if current and current != normalized:
        raise OutputSegmentConflictError(
            f"output_segment_{field_name}_conflict"
        )
    return normalized
