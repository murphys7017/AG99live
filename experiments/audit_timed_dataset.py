"""Audit timed-ms candidate coverage and prepare a human review queue."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import hashlib
import json
import math
from pathlib import Path
from typing import Any


FACE_FAMILIES = {
    "eye": ("eye_",),
    "mouth": ("mouth_",),
    "brow": ("brow_",),
}
STRUCTURAL_FIELDS = {
    "duration_weight",
    "axis_values",
    "axis_levels",
    "motion_steps",
    "duration_hint_ms",
}


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows = []
    with path.open("r", encoding="utf-8") as stream:
        for line_no, line in enumerate(stream, 1):
            if not line.strip():
                continue
            value = json.loads(line)
            if not isinstance(value, dict):
                raise ValueError(f"{path}:{line_no}: expected a JSON object")
            rows.append(value)
    return rows


def stable_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def stable_rank(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def user_context(record: dict[str, Any]) -> tuple[dict[str, Any], str]:
    for message in reversed(record.get("messages", [])):
        if not isinstance(message, dict) or message.get("role") != "user":
            continue
        content = message.get("content")
        if not isinstance(content, str):
            return {}, ""
        try:
            value = json.loads(content)
        except json.JSONDecodeError:
            return {}, content
        return (value if isinstance(value, dict) else {}), content
    return {}, ""


def target_content(record: dict[str, Any]) -> str:
    for message in reversed(record.get("messages", [])):
        if isinstance(message, dict) and message.get("role") == "assistant":
            content = message.get("content")
            return content if isinstance(content, str) else ""
    return ""


def capability_axes(record: dict[str, Any]) -> dict[str, dict[str, float]]:
    system_text = next(
        (
            message.get("content", "")
            for message in record.get("messages", [])
            if isinstance(message, dict) and message.get("role") == "system"
        ),
        "",
    )
    if not isinstance(system_text, str) or "可用轴：" not in system_text:
        return {}
    try:
        value, _ = json.JSONDecoder().raw_decode(system_text.split("可用轴：", 1)[1].lstrip())
    except json.JSONDecodeError:
        return {}
    if not isinstance(value, list):
        return {}
    axes = {}
    for axis in value:
        if not isinstance(axis, dict) or not isinstance(axis.get("id"), str):
            continue
        neutral = axis.get("neutral", 50.0)
        value_range = axis.get("value_range", [0.0, 100.0])
        if (
            isinstance(neutral, (int, float))
            and not isinstance(neutral, bool)
            and math.isfinite(float(neutral))
            and isinstance(value_range, list)
            and len(value_range) == 2
            and all(
                isinstance(item, (int, float))
                and not isinstance(item, bool)
                and math.isfinite(float(item))
                for item in value_range
            )
        ):
            axes[axis["id"]] = {
                "neutral": float(neutral),
                "low": float(value_range[0]),
                "high": float(value_range[1]),
            }
    return axes


def point_families(point: dict[str, Any]) -> set[str]:
    axes = [axis for axis in point if axis != "ms"]
    return {
        family
        for family, prefixes in FACE_FAMILIES.items()
        if any(axis.startswith(prefixes) for axis in axes)
    }


def audit_record(
    record: dict[str, Any],
    manifest: dict[str, Any],
    split_row: dict[str, Any] | None,
    line_no: int,
) -> dict[str, Any]:
    target_text = target_content(record)
    errors: list[str] = []
    try:
        target = json.loads(target_text)
    except json.JSONDecodeError:
        target = None
        errors.append("assistant_not_json")

    if not isinstance(target, list) or not 1 <= len(target) <= 8:
        if "assistant_not_json" not in errors:
            errors.append("target_point_count_not_1_to_8")
        target = []

    total_ms = 0
    target_axes: set[str] = set()
    family_counts: Counter[str] = Counter()
    point_families_seen: list[set[str]] = []
    ms_only_points = 0
    all_axis_values: dict[str, list[float]] = defaultdict(list)
    spec = capability_axes(record)
    allowed_axes = set(spec)

    for point_index, point in enumerate(target):
        if not isinstance(point, dict):
            errors.append(f"point_{point_index}_not_object")
            continue
        if "ms" not in point or type(point.get("ms")) is not int or point["ms"] <= 0:
            errors.append(f"point_{point_index}_invalid_ms")
        else:
            total_ms += point["ms"]
        axes = [axis for axis in point if axis != "ms"]
        if not axes:
            ms_only_points += 1
        for axis in axes:
            value = point[axis]
            if not isinstance(axis, str) or not axis:
                errors.append(f"point_{point_index}_invalid_axis_id")
                continue
            target_axes.add(axis)
            if axis in STRUCTURAL_FIELDS:
                errors.append(f"point_{point_index}_legacy_field")
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(float(value))
                or not 0 <= float(value) <= 100
            ):
                errors.append(f"point_{point_index}_invalid_value:{axis}")
                continue
            if allowed_axes and axis not in allowed_axes:
                errors.append(f"point_{point_index}_unknown_axis:{axis}")
            all_axis_values[axis].append(float(value))
        families = point_families(point)
        point_families_seen.append(families)
        family_counts.update(families)

    if total_ms > 15_000:
        errors.append("total_duration_over_15000_ms")
    if not target_axes:
        errors.append("target_has_no_expression_axis")

    face_axes = {axis for axis in target_axes if axis.startswith(("eye_", "mouth_", "brow_"))}
    eye_axes = {axis for axis in target_axes if axis.startswith("eye_")}
    gaze_axes = {axis for axis in target_axes if axis.startswith("gaze_")}
    head_axes = {axis for axis in target_axes if axis.startswith("head_")}
    body_axes = {axis for axis in target_axes if axis.startswith("body_")}
    active_face_values = 0
    near_neutral_face_values = 0
    for axis in face_axes:
        neutral = spec.get(axis, {}).get("neutral", 50.0)
        for value in all_axis_values[axis]:
            if abs(value - neutral) > 5:
                active_face_values += 1
            else:
                near_neutral_face_values += 1

    seen_families = set().union(*point_families_seen) if point_families_seen else set()
    face_action_points = [families for families in point_families_seen if families]
    single_family_points = sum(len(families) == 1 for families in face_action_points)
    multi_family_points = sum(len(families) >= 2 for families in face_action_points)
    parsed_target = target if target else None
    target_signature = stable_json(parsed_target) if parsed_target is not None else ""
    context, _ = user_context(record)
    segment = context.get("segment") if isinstance(context.get("segment"), dict) else {}
    sample_key = str(manifest.get("sample_id") or f"candidate-line:{line_no}")

    flags: list[str] = []
    if errors:
        flags.append("structure_or_axis_check")
    if not face_axes:
        flags.append("no_eye_mouth_or_brow_axis")
    if not eye_axes:
        flags.append("no_eye_axis")
    if face_axes and len(seen_families) == 1:
        flags.append("single_face_family")
    if len(face_action_points) >= 2 and single_family_points == len(face_action_points):
        flags.append("face_axes_never_combine_families_within_a_point")
    if face_axes and active_face_values == 0:
        flags.append("face_values_all_within_5_of_neutral")
    if len(target) == 1:
        flags.append("single_timed_point")

    return {
        "sample_key": sample_key,
        "candidate_line": line_no,
        "split": (split_row or {}).get("split", "not_in_current_split"),
        "source": manifest.get("source", "unknown"),
        "provider": manifest.get("provider"),
        "quality_tier": manifest.get("quality_tier"),
        "conversion_status": manifest.get("conversion_status"),
        "source_shape": manifest.get("source_shape"),
        "profile_id": manifest.get("profile_id"),
        "delivery_mode": manifest.get("delivery_mode"),
        "source_route": manifest.get("source_route"),
        "speech": segment.get("speech", ""),
        "user": context.get("user", ""),
        "tendency": segment.get("tendency"),
        "target": parsed_target,
        "metrics": {
            "step_count": len(target),
            "total_ms": total_ms,
            "ms_only_points": ms_only_points,
            "target_axis_count": len(target_axes),
            "face_axis_count": len(face_axes),
            "eye_axis_count": len(eye_axes),
            "gaze_axis_count": len(gaze_axes),
            "head_axis_count": len(head_axes),
            "body_axis_count": len(body_axes),
            "face_family_count": len(seen_families),
            "face_action_points": len(face_action_points),
            "single_family_face_points": single_family_points,
            "multi_family_face_points": multi_family_points,
            "active_face_values_abs_delta_over_5": active_face_values,
            "near_neutral_face_values_abs_delta_at_most_5": near_neutral_face_values,
            "face_family_combinations_by_point": [
                "+".join(sorted(families)) for families in point_families_seen if families
            ],
        },
        "flags": flags,
        "structural_errors": sorted(set(errors)),
        "_target_signature": target_signature,
    }


def public_row(row: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in row.items() if not key.startswith("_")}


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as stream:
        for row in rows:
            stream.write(stable_json(row) + "\n")


def counts(rows: list[dict[str, Any]], field: str) -> dict[str, int]:
    return dict(sorted(Counter(str(row.get(field) or "unknown") for row in rows).items()))


def grouped_face_coverage(rows: list[dict[str, Any]], field: str) -> dict[str, Any]:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        grouped[str(row.get(field) or "unknown")].append(row)
    result = {}
    for name, members in sorted(grouped.items()):
        count = len(members)
        result[name] = {
            "records": count,
            "with_eye_axis": sum(row["metrics"]["eye_axis_count"] > 0 for row in members),
            "with_gaze_axis": sum(row["metrics"]["gaze_axis_count"] > 0 for row in members),
            "with_mouth_or_brow_axis": sum(
                any(axis.startswith(("mouth_", "brow_")) for axis in row["target_axis_ids"])
                for row in members
            ),
            "with_non_neutral_face_value": sum(
                row["metrics"]["active_face_values_abs_delta_over_5"] > 0
                for row in members
            ),
            "without_eye_mouth_brow": sum(row["metrics"]["face_axis_count"] == 0 for row in members),
            "multi_family_anywhere": sum(row["metrics"]["face_family_count"] >= 2 for row in members),
            "multi_family_point": sum(row["metrics"]["multi_family_face_points"] > 0 for row in members),
        }
        for key in (
            "with_eye_axis",
            "with_gaze_axis",
            "with_mouth_or_brow_axis",
            "with_non_neutral_face_value",
            "without_eye_mouth_brow",
            "multi_family_anywhere",
            "multi_family_point",
        ):
            result[name][f"{key}_pct"] = round(result[name][key] * 100 / count, 2) if count else 0.0
    return result


def markdown_report(report: dict[str, Any]) -> str:
    overall = report["overall"]
    lines = [
        "# Timed-ms dataset audit",
        "",
        f"- Generated: {report['generated_on']}",
        f"- Protocol: `{report['protocol']}`",
        f"- Candidate records audited: {overall['candidate_records']}",
        f"- Current split records: {overall['current_split_records']}",
        f"- Review status: {report['review_status']}",
        "",
        "## Face coverage",
        "",
        "| Population | Records | Has eye axis | Has gaze axis | Has mouth/brow | Face value >5 from neutral | No eye/mouth/brow | Multi-family in one point |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for population, name in (
        ("all_candidates", "All candidates"),
        ("current_split", "Current split"),
        ("train", "Train"),
        ("validation", "Validation"),
        ("test", "Test"),
    ):
        item = report["face_coverage"][population]
        pct = lambda key: f"{item[key]} ({item[key + '_pct']}%)"
        lines.append(
            f"| {name} | {item['records']} | {pct('with_eye_axis')} | "
            f"{pct('with_gaze_axis')} | {pct('with_mouth_or_brow_axis')} | "
            f"{pct('with_non_neutral_face_value')} | "
            f"{pct('without_eye_mouth_brow')} | {pct('multi_family_point')} |"
        )
    lines.extend(
        [
            "",
            "Axis presence means an axis occurs somewhere in the target. The non-neutral column counts records with at least one eye, mouth, or brow value more than 5 points from that axis's configured neutral.",
            "",
            "### By source",
            "",
            "| Source | Records | Has eye axis | Face value >5 from neutral | Multi-family in one point | No eye/mouth/brow |",
            "|---|---:|---:|---:|---:|---:|",
        ]
    )
    for source, item in report["face_coverage_by_source"].items():
        lines.append(
            f"| {source} | {item['records']} | "
            f"{item['with_eye_axis']} ({item['with_eye_axis_pct']}%) | "
            f"{item['with_non_neutral_face_value']} ({item['with_non_neutral_face_value_pct']}%) | "
            f"{item['multi_family_point']} ({item['multi_family_point_pct']}%) | "
            f"{item['without_eye_mouth_brow']} ({item['without_eye_mouth_brow_pct']}%) |"
        )
    lines.extend(
        [
            "",
            "### By conversion status",
            "",
            "| Conversion status | Records | Has eye axis | Multi-family in one point | No eye/mouth/brow |",
            "|---|---:|---:|---:|---:|",
        ]
    )
    for conversion, item in report["face_coverage_by_conversion_status"].items():
        lines.append(
            f"| `{conversion}` | {item['records']} | "
            f"{item['with_eye_axis']} ({item['with_eye_axis_pct']}%) | "
            f"{item['multi_family_point']} ({item['multi_family_point_pct']}%) | "
            f"{item['without_eye_mouth_brow']} ({item['without_eye_mouth_brow_pct']}%) |"
        )
    lines.extend(
        [
            "",
            "## Rule flags",
            "",
            f"- Records with any review signal: {report['warnings']['records_with_review_flags']}",
            f"- Structural/axis validation errors: {sum(report['warnings']['structural_error_counts'].values())}",
            f"- Warning counts: `{json.dumps(report['warnings']['warning_counts'], ensure_ascii=False, sort_keys=True)}`",
            f"- Exact target signatures repeated at least 3 times: {report['duplicates']['target_groups_repeated_3_or_more_times']}",
            f"- Samples in those repeated groups: {report['duplicates']['records_in_repeated_groups']}",
            f"- Face-family combinations by action point: `{json.dumps(report['face_family_point_combinations'], ensure_ascii=False, sort_keys=True)}`",
            "",
            "## Source and conversion",
            "",
            f"- Sources: `{json.dumps(report['source_counts'], ensure_ascii=False, sort_keys=True)}`",
            f"- Conversion statuses: `{json.dumps(report['conversion_counts'], ensure_ascii=False, sort_keys=True)}`",
            f"- Quality tiers: `{json.dumps(report['quality_tier_counts'], ensure_ascii=False, sort_keys=True)}`",
            "",
            "## Review files",
            "",
            f"- `anomaly-review-queue.jsonl`: {report['review_queue']['records']} samples with rule-based review signals.",
            f"- `first-review-batch.jsonl`: {report['review_batch']['records']} training samples selected for an initial human pass.",
            f"- First-batch source quotas: `{json.dumps(report['review_batch']['source_counts'], ensure_ascii=False, sort_keys=True)}`.",
            "",
            "The flags indicate where a reviewer should look. They do not prove that a motion label is wrong. "
            "Semantic fit, emotional intent, Live2D appearance, and timing still need human review. "
            "The source candidates and existing split files were not modified.",
            "",
        ]
    )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidates", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--split-manifest", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--review-batch-size", type=int, default=50)
    args = parser.parse_args()

    candidates = read_jsonl(args.candidates)
    manifests = read_jsonl(args.manifest)
    split_rows = read_jsonl(args.split_manifest)
    if len(candidates) != len(manifests):
        raise ValueError(f"candidate/manifest count mismatch: {len(candidates)} != {len(manifests)}")
    split_by_key = {
        str(row.get("sample_key")): row
        for row in split_rows
        if row.get("sample_key") is not None
    }
    if len(split_by_key) != len(split_rows):
        raise ValueError("split manifest has missing or duplicate sample_key values")

    audited = []
    for line_no, (record, manifest) in enumerate(zip(candidates, manifests), 1):
        sample_key = str(manifest.get("sample_id") or f"candidate-line:{line_no}")
        row = audit_record(record, manifest, split_by_key.get(sample_key), line_no)
        row["target_axis_ids"] = sorted(
            {
                axis
                for point in (row["target"] or [])
                if isinstance(point, dict)
                for axis in point
                if axis != "ms"
            }
        )
        audited.append(row)

    all_rows = audited
    split_records = [row for row in all_rows if row["split"] in {"train", "validation", "test"}]
    split_counts = Counter(row["split"] for row in split_records)
    if len(split_records) != len(split_rows):
        raise ValueError(f"split membership mismatch: {len(split_records)} candidates matched, {len(split_rows)} split rows")

    target_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in all_rows:
        if row["_target_signature"]:
            target_groups[row["_target_signature"]].append(row)
    repeated = {
        signature: members
        for signature, members in target_groups.items()
        if len(members) >= 3
    }
    duplicate_rows = {row["sample_key"] for members in repeated.values() for row in members}

    for row in all_rows:
        if row["sample_key"] in duplicate_rows:
            row["flags"].append("exact_target_repeated_3_or_more_times")
        row["flags"] = sorted(set(row["flags"]))

    warning_counts = Counter(flag for row in all_rows for flag in row["flags"])
    warning_records = sum(bool(row["flags"]) for row in all_rows)
    queue = [row for row in all_rows if row["flags"]]
    queue.sort(
        key=lambda row: (
            -len(row["structural_errors"]) * 100
            - (30 if "no_eye_mouth_or_brow_axis" in row["flags"] else 0)
            - (15 if "no_eye_axis" in row["flags"] else 0)
            - (5 if "face_axes_never_combine_families_within_a_point" in row["flags"] else 0)
            - (3 if "exact_target_repeated_3_or_more_times" in row["flags"] else 0),
            stable_rank(row["sample_key"]),
        )
    )

    train_rows = [row for row in split_records if row["split"] == "train"]
    train_by_source: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in train_rows:
        train_by_source[str(row.get("source") or "unknown")].append(row)

    source_quotas = {}
    if train_rows and args.review_batch_size > 0:
        requested = min(args.review_batch_size, len(train_rows))
        exact = {
            source: requested * len(members) / len(train_rows)
            for source, members in train_by_source.items()
        }
        source_quotas = {source: math.floor(value) for source, value in exact.items()}
        left = requested - sum(source_quotas.values())
        remainder_order = sorted(
            exact,
            key=lambda source: (-(exact[source] - source_quotas[source]), source),
        )
        for source in remainder_order[:left]:
            source_quotas[source] += 1

    batch: list[dict[str, Any]] = []
    batch_selection: dict[str, str] = {}
    for source, quota in sorted(source_quotas.items()):
        strata: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in train_by_source[source]:
            families = row["metrics"]["face_family_count"]
            face_bucket = (
                "no_face_family"
                if families == 0
                else "one_face_family"
                if families == 1
                else "multi_face_family"
            )
            stratum = "|".join(
                (
                    str(row.get("conversion_status") or "unknown"),
                    face_bucket,
                )
            )
            strata[stratum].append(row)
        for stratum_rows in strata.values():
            stratum_rows.sort(
                key=lambda row: (
                    -len(row["structural_errors"]) * 100
                    - (30 if "no_eye_mouth_or_brow_axis" in row["flags"] else 0)
                    - (15 if "no_eye_axis" in row["flags"] else 0)
                    - (5 if "face_axes_never_combine_families_within_a_point" in row["flags"] else 0),
                    stable_rank(row["sample_key"]),
                )
            )
        selected_for_source = 0
        stratum_keys = sorted(strata)
        while selected_for_source < quota and stratum_keys:
            remaining = []
            for stratum in stratum_keys:
                if selected_for_source >= quota:
                    remaining.append(stratum)
                    continue
                candidates_in_stratum = strata[stratum]
                if candidates_in_stratum:
                    row = candidates_in_stratum.pop(0)
                    batch.append(row)
                    batch_selection[row["sample_key"]] = (
                        "rule_flagged_within_stratum"
                        if row["flags"]
                        else "deterministic_stratified_sample"
                    )
                    selected_for_source += 1
                if candidates_in_stratum:
                    remaining.append(stratum)
            stratum_keys = remaining

    split_sets = {
        split: [row for row in split_records if row["split"] == split]
        for split in ("train", "validation", "test")
    }
    report = {
        "schema": "ag99live_timed_dataset_audit.v1",
        "generated_on": "2026-12-24",
        "protocol": "ag99live.timed_ms.v1",
        "inputs": {
            "candidates": str(args.candidates.resolve()),
            "manifest": str(args.manifest.resolve()),
            "split_manifest": str(args.split_manifest.resolve()),
        },
        "review_status": "Rule-based findings only; all semantic labels remain unreviewed.",
        "overall": {
            "candidate_records": len(all_rows),
            "current_split_records": len(split_records),
            "not_in_current_split": len(all_rows) - len(split_records),
            "split_counts": dict(sorted(split_counts.items())),
        },
        "source_counts": counts(all_rows, "source"),
        "conversion_counts": counts(all_rows, "conversion_status"),
        "quality_tier_counts": counts(all_rows, "quality_tier"),
        "face_coverage": {
            "all_candidates": {},
            "current_split": {},
            "train": {},
            "validation": {},
            "test": {},
        },
        "face_family_point_combinations": {},
        "axis_record_counts": {},
        "step_count_distribution": dict(
            sorted(Counter(str(row["metrics"]["step_count"]) for row in all_rows).items())
        ),
        "warnings": {
            "records_with_review_flags": warning_records,
            "warning_counts": dict(sorted(warning_counts.items())),
            "structural_error_counts": dict(
                sorted(Counter(error for row in all_rows for error in row["structural_errors"]).items())
            ),
        },
        "duplicates": {
            "target_groups_repeated_3_or_more_times": len(repeated),
            "records_in_repeated_groups": len(duplicate_rows),
            "largest_repeated_group": max((len(members) for members in repeated.values()), default=0),
        },
        "review_queue": {"records": len(queue)},
        "review_batch": {
            "records": len(batch),
            "source_counts": counts(batch, "source"),
            "source_quotas": source_quotas,
            "selection_policy": (
                "Proportional source quotas; round-robin across conversion status and "
                "face-family coverage; rule-flagged samples prioritized within each stratum."
            ),
        },
    }

    def coverage(members: list[dict[str, Any]]) -> dict[str, Any]:
        count = len(members)

        def has_prefix(row: dict[str, Any], prefixes: tuple[str, ...]) -> bool:
            return any(
                axis.startswith(prefixes)
                for axis in row["target_axis_ids"]
            )

        values = {
            "records": count,
            "with_eye_axis": sum(has_prefix(row, ("eye_",)) for row in members),
            "with_gaze_axis": sum(has_prefix(row, ("gaze_",)) for row in members),
            "with_mouth_or_brow_axis": sum(
                has_prefix(row, ("mouth_", "brow_")) for row in members
            ),
            "with_non_neutral_face_value": sum(
                row["metrics"]["active_face_values_abs_delta_over_5"] > 0
                for row in members
            ),
            "without_eye_mouth_brow": sum(row["metrics"]["face_axis_count"] == 0 for row in members),
            "multi_family_anywhere": sum(row["metrics"]["face_family_count"] >= 2 for row in members),
            "multi_family_point": sum(row["metrics"]["multi_family_face_points"] > 0 for row in members),
        }
        for key in list(values):
            if key != "records":
                values[f"{key}_pct"] = round(values[key] * 100 / count, 2) if count else 0.0
        return values

    report["face_coverage"]["all_candidates"] = coverage(all_rows)
    report["face_coverage"]["current_split"] = coverage(split_records)
    for split, members in split_sets.items():
        report["face_coverage"][split] = coverage(members)
    report["face_coverage_by_source"] = grouped_face_coverage(all_rows, "source")
    report["face_coverage_by_conversion_status"] = grouped_face_coverage(all_rows, "conversion_status")
    report["face_family_point_combinations"] = dict(
        sorted(
            Counter(
                combination
                for row in all_rows
                for combination in row["metrics"]["face_family_combinations_by_point"]
            ).items()
        )
    )
    report["axis_record_counts"] = dict(
        sorted(
            Counter(
                axis
                for row in all_rows
                for axis in row["target_axis_ids"]
            ).items()
        )
    )

    args.output_dir.mkdir(parents=True, exist_ok=True)
    outputs = (
        args.output_dir / "audit-report.json",
        args.output_dir / "audit-report.md",
        args.output_dir / "anomaly-review-queue.jsonl",
        args.output_dir / "first-review-batch.jsonl",
    )
    if any(path.exists() for path in outputs):
        raise FileExistsError(f"audit output already exists under {args.output_dir}")
    outputs[0].write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    outputs[1].write_text(markdown_report(report), encoding="utf-8")
    write_jsonl(outputs[2], [public_row(row) for row in queue])
    write_jsonl(
        outputs[3],
        [
            {
                **public_row(row),
                "selection": batch_selection[row["sample_key"]],
            }
            for row in batch
        ],
    )
    print(json.dumps(report["overall"] | {"outputs": [str(path) for path in outputs]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
