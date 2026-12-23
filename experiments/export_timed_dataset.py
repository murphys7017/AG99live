"""Export reviewable speech-to-expression pairs from local SQLite snapshots."""

from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from vts_recording import (
    DEFAULT_PROFILE,
    MAX_DURATION_MS,
    MAX_MOTION_STEPS,
    profile_axes,
    build_text_segments,
    load_bindings,
    load_transcript,
    iter_segment_frames,
    select_keyframes,
)
from timed_protocol import (
    TRAINING_PROTOCOL,
    TIMED_SYSTEM_PROMPT,
    convert_motion_target,
    training_axes_from_context,
)

PROJECT_ROOT = Path(__file__).resolve().parent
AXES_MARKER = "\n可用轴："
PROMPT = TIMED_SYSTEM_PROMPT


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def validate(points, axes):
    if not isinstance(points, list) or not 1 <= len(points) <= MAX_MOTION_STEPS:
        raise ValueError("timed_array_required")
    ranges = {a["id"]: a["value_range"] for a in axes}
    elapsed = 0
    for point in points:
        if (
            not isinstance(point, dict)
            or type(point.get("ms")) is not int
            or point["ms"] <= 0
        ):
            raise ValueError("invalid_step_ms")
        elapsed += point["ms"]
        for axis, value in point.items():
            if axis == "ms":
                continue
            if (
                axis not in ranges
                or type(value) not in (float, int)
                or not ranges[axis][0] <= value <= ranges[axis][1]
            ):
                raise ValueError("invalid_axis_value")
    if elapsed > MAX_DURATION_MS:
        raise ValueError("duration_exceeds_contract")
    if not any(len(point) > 1 for point in points):
        raise ValueError("no_expression_axes")


class Candidates:
    def __init__(self, records, manifest, quarantine):
        self.database = ""
        self.records = records
        self.manifest = manifest
        self.quarantine = quarantine
        self.sample_ids = set()
        self.counts = Counter()
        self.providers = Counter()
        self.source_shapes = Counter()
        self.conversion_statuses = Counter()
        self.skipped = Counter()
        self.recoveries = Counter()
        self.quarantine_count = 0

    def skip(self, reason, provenance=None, source_record=None):
        self.skipped[reason] += 1
        self.quarantine_count += 1
        row = {
            **(provenance or {}),
            "database": self.database,
            "reason": reason,
        }
        if source_record is not None:
            row["source_record"] = source_record
        self.quarantine.write(compact(row) + "\n")

    def add(self, provenance, user, segment, axes, points):
        validate(points, axes)
        sample_id = provenance["sample_id"]
        if sample_id in self.sample_ids:
            self.skip(
                "duplicate_sample_id",
                provenance,
            )
            return
        messages = [
            {"role": "system", "content": PROMPT + AXES_MARKER + compact(axes)},
            {"role": "user", "content": compact({"user": user, "segment": segment})},
            {"role": "assistant", "content": compact(points)},
        ]
        row = compact({"messages": messages})
        manifest_row = compact({
            **provenance,
            "database": self.database,
            "line": len(self.sample_ids) + 1,
            "record_sha256": digest(row),
            "review_status": "needs_review",
            "training_protocol": TRAINING_PROTOCOL,
            "target_shape": "timed_ms_array",
            "motion_ms": sum(p["ms"] for p in points),
        })
        self.records.write(row + "\n")
        self.manifest.write(manifest_row + "\n")
        self.sample_ids.add(sample_id)
        self.counts[provenance["source"]] += 1
        if provenance.get("provider"):
            self.providers[provenance["provider"]] += 1
        self.source_shapes[provenance.get("source_shape", "unknown")] += 1
        self.conversion_statuses[provenance.get("conversion_status", "unknown")] += 1


def teacher_candidates(db, output, provider_ids=None):
    # A retried sample has one authoritative final result, even if it failed.
    rows = db.execute("""
        WITH finals AS (
          SELECT id,
                 row_number() OVER (
                   PARTITION BY json_extract(raw_json,'$.sample_id')
                   ORDER BY created_at DESC, id DESC
                 ) AS rank
          FROM motion_lab_raw_events
          WHERE event_type='motion.persona_sample.v1' AND json_valid(raw_json)
            AND json_extract(raw_json,'$.record_stage')='motion_result'
            AND json_extract(raw_json,'$.motion.provider_final')=1
        )
        SELECT e.raw_json, e.created_at, e.source_route, e.profile_hash, e.transform_version
        FROM finals f JOIN motion_lab_raw_events e ON e.id=f.id
        WHERE f.rank=1 ORDER BY e.created_at, e.id
    """)
    for row in rows:
        event = json.loads(row["raw_json"])
        if not isinstance(event, dict):
            output.skip("event_not_object")
            continue
        motion = event.get("motion")
        if not isinstance(motion, dict):
            output.skip(
                "motion_record_missing",
                {"source": "motion_lab", "sample_id": event.get("sample_id")},
                event,
            )
            continue
        provider = motion.get("provider_id") or ""
        if provider_ids is not None and provider not in provider_ids:
            output.skipped["other_provider"] += 1
            continue
        sample_id = event.get("sample_id")
        provenance = {
            "source": "motion_lab",
            "sample_id": f"motion:{sample_id}" if sample_id else None,
            "provider": provider,
            "created_at": row["created_at"],
            "source_route": row["source_route"],
            "profile_hash": row["profile_hash"],
            "transform_version": row["transform_version"],
        }
        accepted = motion.get("accepted_payload")
        if motion.get("status") != "provider_normalized" or not isinstance(
            accepted, dict
        ):
            output.skip("generation_failed", provenance, event)
            continue
        raw_output = motion.get("raw_output")
        raw_target = None
        raw_error = None
        source_raw_provider_text = None
        if isinstance(raw_output, dict):
            provider_text = raw_output.get("provider_text")
            source_raw_provider_text = provider_text
            if isinstance(provider_text, (dict, list)):
                raw_target = provider_text
            elif isinstance(provider_text, str) and provider_text.strip():
                try:
                    raw_target = json.loads(provider_text)
                except json.JSONDecodeError:
                    raw_error = "provider_output_json_invalid"
            else:
                raw_error = "provider_output_missing"
        else:
            raw_error = "missing_provider_output"
        source_raw_target = raw_target

        input_record = event.get("input")
        request = (
            input_record.get("motion_request")
            if isinstance(input_record, dict)
            else None
        )
        if not isinstance(request, dict):
            output.skip("motion_request_missing", provenance, event)
            continue
        system = request.get("system_prompt")
        if not isinstance(system, str):
            output.skip("system_prompt_missing", provenance, event)
            continue

        raw_points = None
        raw_shape = None
        raw_status = None
        raw_duration_source = "raw_target"
        if isinstance(raw_target, dict):
            raw_duration = raw_target.get("duration_hint_ms")
            accepted_duration = accepted.get("duration_hint_ms")
            if (
                type(raw_duration) is not int
                or not 1 <= raw_duration <= MAX_DURATION_MS
            ) and (
                type(accepted_duration) is int
                and 1 <= accepted_duration <= MAX_DURATION_MS
            ):
                raw_target = {**raw_target, "duration_hint_ms": accepted_duration}
                raw_duration_source = "accepted_payload.duration_hint_ms"
        axes = request.get("training_axes")
        if raw_error is None:
            try:
                raw_points, raw_shape, raw_status = convert_motion_target(
                    raw_target,
                    system_prompt=system,
                    axes=axes,
                )
            except ValueError as exc:
                raw_error = str(exc)

        try:
            accepted_points, accepted_shape, accepted_status = convert_motion_target(
                accepted,
                system_prompt=system,
                axes=axes,
            )
        except ValueError as exc:
            output.skip(
                f"accepted_conversion:{exc}",
                provenance,
                {
                    "input": input_record,
                    "motion": motion,
                    "identity": event.get("identity"),
                    "persona_segment": event.get("persona_segment"),
                },
            )
            continue

        matches_accepted = raw_points == accepted_points
        if matches_accepted:
            points = raw_points
            source_shape = raw_shape
            conversion_status = raw_status
            if raw_error is not None:
                conversion_status = accepted_status
        else:
            points = accepted_points
            source_shape = raw_shape or "provider_raw_unconvertible"
            conversion_status = f"accepted_payload_{accepted_status}"
            output.recoveries["accepted_payload_used"] += 1

        prompt_source = request.get("prompt")
        try:
            prompt = json.loads(prompt_source) if isinstance(prompt_source, str) else None
        except json.JSONDecodeError:
            prompt = None
        if not isinstance(prompt, dict):
            output.skip(
                "prompt_json_invalid",
                provenance,
                {"input": input_record, "motion": motion},
            )
            continue
        prompt_segment = prompt.get("segment")
        if not isinstance(prompt_segment, dict):
            output.skip(
                "prompt_segment_missing",
                provenance,
                {"input": input_record, "motion": motion},
            )
            continue
        segment = {
            key: prompt_segment[key]
            for key in ("speech", "actions", "tendency", "estimated_speech_ms")
            if key in prompt_segment
        }
        if (
            not isinstance(segment.get("speech"), str)
            or not segment["speech"].strip()
        ):
            output.skip(
                "missing_speech",
                provenance,
                {"input": input_record, "motion": motion},
            )
            continue
        if not sample_id:
            output.skip("missing_sample_id", provenance, event)
            continue

        observed_axis_ids = {
            axis_id
            for point in points
            for axis_id in point
            if axis_id != "ms"
        }
        training_axes, axes_source = training_axes_from_context(
            system,
            axes,
            observed_axis_ids=observed_axis_ids,
        )
        if raw_error is not None:
            output.recoveries[f"raw_conversion:{raw_error}"] += 1
        if raw_duration_source != "raw_target":
            output.recoveries["accepted_duration_hint_used"] += 1
        sample_provenance = {
            **provenance,
            "identity": event.get("identity"),
            "prompt_sha256": digest(system),
            "profile_id": accepted.get("profile_id"),
            "profile_revision": accepted.get("profile_revision"),
            "source_shape": source_shape,
            "conversion_status": conversion_status,
            "raw_target": source_raw_target,
            "raw_provider_text": source_raw_provider_text,
            "accepted_source_shape": accepted_shape,
            "accepted_conversion_status": accepted_status,
            "raw_conversion_error": raw_error,
            "raw_accepted_match": matches_accepted,
            "duration_source": raw_duration_source,
            "training_axes_source": axes_source,
        }
        try:
            output.add(
                sample_provenance,
                prompt.get("user", ""),
                segment,
                training_axes,
                points,
            )
        except (TypeError, ValueError) as exc:
            output.skip(
                f"candidate_validation:{exc}",
                sample_provenance,
                {"input": input_record, "motion": motion},
            )


def timed_curve(segment, frames, bindings, hz):
    duration = round((segment.end_ns - segment.start_ns) / 1_000_000)
    if not 1 <= duration <= MAX_DURATION_MS or len(frames) < 2:
        raise ValueError("missing_frames_or_invalid_window")
    # Do not interpolate a tracker dropout into the label.
    times = [segment.start_ns, *(t for t, _ in frames), segment.end_ns]
    gaps = [b - a for a, b in zip(times, times[1:])]
    if min(gaps) < 0 or max(gaps) > 3 * 1_000_000_000 / hz:
        raise ValueError("incomplete_frame_coverage")
    ranges = {b.axis_id: b.value_range[1] - b.value_range[0] for b in bindings}
    previous = {b.axis_id: b.neutral for b in bindings}
    # Merge timestamps that quantize to one millisecond. Zero is represented by
    # the earliest executable target (1 ms). Preserve any measured tail as a hold.
    poses = {}
    for timestamp, pose in frames:
        at = max(1, round((timestamp - segment.start_ns) / 1_000_000))
        poses[at] = pose
    timeline = list(poses.items())
    tail = duration - timeline[-1][0]
    chosen = select_keyframes(timeline, ranges, MAX_MOTION_STEPS - int(tail > 0))
    points = []
    last = 0
    for i in chosen:
        at, pose = timeline[i]
        changes = {
            axis: value
            for axis, value in pose.items()
            if abs(value - previous[axis]) >= 0.01 * ranges[axis]
        }
        if not changes and points and len(points[-1]) == 1:
            points[-1]["ms"] += at - last
        else:
            points.append({"ms": at - last, **changes})
        last = at
        previous.update(changes)
    if tail:
        if len(points[-1]) == 1:
            points[-1]["ms"] += tail
        else:
            points.append({"ms": tail})
    return points


def vts_candidates(
    db, output, profile, bindings, axes, profile_hash, model_name, include_open
):
    takes = db.execute("""
        SELECT t.id, t.status, t.started_at_utc, s.initial_model_name, s.initial_model_id, s.requested_hz
        FROM recording_takes t JOIN recording_sessions s ON s.id=t.session_id ORDER BY t.id
    """)
    for take in takes:
        if take["status"] == "recording" and not include_open:
            output.skipped["open_take"] += 1
            continue
        if take["initial_model_name"] != model_name:
            output.skipped["different_vts_model"] += 1
            continue
        take_id = take["id"]
        models = {
            r[0]
            for r in db.execute(
                "SELECT DISTINCT model_id FROM parameter_frames WHERE take_id=? AND source='live2d_parameter'",
                (take_id,),
            )
        }
        if (
            models != {take["initial_model_id"]}
            or not models
            or not take["initial_model_id"]
        ):
            output.skipped["missing_or_mixed_model_frames"] += 1
            continue
        hz = take["requested_hz"]
        if type(hz) not in (int, float) or not math.isfinite(hz) or hz <= 0:
            output.skipped["invalid_recorded_sampling_rate"] += 1
            continue
        segments = build_text_segments(
            load_transcript(db, take_id),
            pause_ms=1500,
            max_segment_ms=12000,
            min_text_chars=2,
        )
        if not segments:
            output.skipped["take_without_speech_segments"] += 1
        for segment, frames in iter_segment_frames(
            db, take_id, "live2d_parameter", segments, bindings, "received_offset_ns"
        ):
            recording = f"{take['started_at_utc']}:{take_id}"
            provenance = {
                "source": "vts",
                "sample_id": (
                    f"vts:{recording}:{segment.start_ns}:{segment.end_ns}"
                ),
                "recording": recording,
                "take_status": take["status"],
                "vts_model_id": take["initial_model_id"],
                "profile_id": profile["profile_id"],
                "profile_revision": profile["revision"],
                "profile_hash": profile_hash,
                "segment_no": segment.segment_no,
                "frame_count": len(frames),
                "audio_start_ns": segment.start_ns,
                "audio_end_ns": segment.end_ns,
                "asr_sequences": segment.source_sequences,
                "asr_rewritten": segment.rewrite_detected,
                "mapping_warnings": segment.mapping_warnings,
                "source_shape": "vts_parameter_frames",
                "conversion_status": (
                    "vts_to_timed_ms_with_mapping_warnings"
                    if segment.mapping_warnings
                    else "vts_to_timed_ms"
                ),
                "quality_tier": (
                    "mapping_warning" if segment.mapping_warnings else "vts_frames"
                ),
            }
            try:
                points = timed_curve(segment, frames, bindings, hz)
                output.add(
                    provenance,
                    "",
                    {"speech": segment.clean_text, "actions": [], "tendency": {}},
                    axes,
                    points,
                )
            except (TypeError, ValueError) as exc:
                output.skip(
                    str(exc),
                    provenance,
                    {
                        "speech": segment.clean_text,
                        "raw_text": segment.raw_text,
                        "mapping_warnings": segment.mapping_warnings,
                    },
                )


def snapshot(path):
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    db.execute("BEGIN")
    return db


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--motion-db", type=Path)
    parser.add_argument(
        "--provider-id",
        action="append",
        help="Exact Provider ID to include; repeatable. Defaults to all Providers.",
    )
    parser.add_argument("--vts-db", action="append", type=Path, default=[])
    parser.add_argument("--profile", type=Path, default=DEFAULT_PROFILE)
    parser.add_argument(
        "--vts-model-name",
        default="Mk6",
        help="Recorded VTS name corresponding to --profile",
    )
    parser.add_argument(
        "--include-open-takes",
        action="store_true",
        help="Salvage complete windows from open takes",
    )
    parser.add_argument("--output-dir", type=Path, help="New snapshot directory")
    args = parser.parse_args()
    if not (args.motion_db or args.vts_db):
        parser.error("supply --motion-db or --vts-db")
    destination = args.output_dir or PROJECT_ROOT / "data" / "timed" / datetime.now(
        timezone.utc
    ).strftime("%Y%m%dT%H%M%S%fZ")
    if destination.exists():
        parser.error(f"snapshot already exists: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    providers = args.provider_id
    with TemporaryDirectory(dir=destination.parent) as temporary:
        folder = Path(temporary) / "snapshot"
        folder.mkdir()
        sources = []
        with (
            (folder / "candidates.jsonl").open(
                "w", encoding="utf-8", newline="\n"
            ) as records,
            (folder / "manifest.jsonl").open(
                "w", encoding="utf-8", newline="\n"
            ) as manifest,
            (folder / "quarantine.jsonl").open(
                "w", encoding="utf-8", newline="\n"
            ) as quarantine,
        ):
            output = Candidates(records, manifest, quarantine)
            if args.motion_db:
                output.database = str(args.motion_db.resolve())
                with closing(snapshot(args.motion_db)) as db:
                    teacher_candidates(db, output, providers)
                sources.append(str(args.motion_db.resolve()))
            if args.vts_db:
                profile, bindings, warnings = load_bindings(args.profile)
                if warnings:
                    raise ValueError(f"incomplete axis bindings: {warnings}")
                axes = profile_axes(profile, bindings)
                profile_hash = hashlib.sha256(args.profile.read_bytes()).hexdigest()
                for path in args.vts_db:
                    output.database = str(path.resolve())
                    with closing(snapshot(path)) as db:
                        vts_candidates(
                            db,
                            output,
                            profile,
                            bindings,
                            axes,
                            profile_hash,
                            args.vts_model_name,
                            args.include_open_takes,
                        )
                    sources.append(str(path.resolve()))
        report = {
            "schema": "timed_expression_candidates.v3",
            "training_protocol": TRAINING_PROTOCOL,
            "sources": sources,
            "candidates": output.counts,
            "providers": output.providers,
            "source_shapes": output.source_shapes,
            "conversion_statuses": output.conversion_statuses,
            "skipped": output.skipped,
            "recoveries": output.recoveries,
            "quarantine_records": output.quarantine_count,
        }
        (folder / "report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        folder.rename(destination)
    print(destination.resolve())
    print(compact(report))


if __name__ == "__main__":
    main()
