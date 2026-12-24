"""Validate and split one timed-action dataset for both model experiments."""

from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import sys
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from timed_protocol import TRAINING_PROTOCOL, normalize_training_record


FORBIDDEN_INPUT_FIELDS = ("motion_guidance", "neurobrain_state")
ALLOWED_ROLES = {"system", "user", "assistant"}
TIMED_TRAINING_PROTOCOL = TRAINING_PROTOCOL
FORBIDDEN_LEGACY_TARGET_FIELDS = {
    "duration_weight",
    "axis_values",
    "axis_levels",
    "motion_steps",
    "duration_hint_ms",
}


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as stream:
        for line_no, line in enumerate(stream, 1):
            if not line.strip():
                continue
            value = json.loads(line)
            if not isinstance(value, dict):
                raise ValueError(f"{path}:{line_no}: expected a JSON object")
            rows.append(value)
    return rows


def _stable_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _finite_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _validate_timed_target(content: str, *, index: int) -> None:
    try:
        target = json.loads(content)
    except json.JSONDecodeError as exc:
        raise ValueError(f"row {index}: assistant content is not JSON") from exc
    if not isinstance(target, list) or not 1 <= len(target) <= 8:
        raise ValueError(f"row {index}: target must contain 1 to 8 timed points")

    total_ms = 0
    for point_index, point in enumerate(target):
        if not isinstance(point, dict) or "ms" not in point:
            raise ValueError(f"row {index}: timed point {point_index} is invalid")
        legacy_fields = FORBIDDEN_LEGACY_TARGET_FIELDS & set(point)
        if legacy_fields:
            fields = ", ".join(sorted(legacy_fields))
            raise ValueError(
                f"row {index}: legacy motion fields are not allowed in the "
                f"timed target: {fields}"
            )
        ms = point["ms"]
        if type(ms) is not int or ms <= 0:
            raise ValueError(f"row {index}: timed point {point_index} has invalid ms")
        total_ms += ms
        for axis_id, value in point.items():
            if axis_id == "ms":
                continue
            if not isinstance(axis_id, str) or not axis_id.strip():
                raise ValueError(f"row {index}: timed point {point_index} has invalid axis id")
            if not _finite_number(value) or not 0.0 <= float(value) <= 100.0:
                raise ValueError(
                    f"row {index}: axis {axis_id!r} is outside the 0..100 value range"
                )
    if total_ms > 15_000:
        raise ValueError(f"row {index}: timed target exceeds 15000 ms")
    if not any(len(point) > 1 for point in target):
        raise ValueError(f"row {index}: timed target has no expression axes")


def _validate_record(record: dict[str, Any], *, index: int) -> None:
    messages = record.get("messages")
    if not isinstance(messages, list) or len(messages) < 3:
        raise ValueError(f"row {index}: messages must contain at least three entries")

    for message in messages:
        if not isinstance(message, dict) or message.get("role") not in ALLOWED_ROLES:
            raise ValueError(f"row {index}: message role is invalid")
        if not isinstance(message.get("content"), str):
            raise ValueError(f"row {index}: message content must be text")

    assistant = messages[-1]
    if assistant.get("role") != "assistant":
        raise ValueError(f"row {index}: last message must be assistant")
    _validate_timed_target(assistant["content"], index=index)

    user_text = "\n".join(
        message["content"] for message in messages if message.get("role") == "user"
    )
    leaked = [field for field in FORBIDDEN_INPUT_FIELDS if field in user_text]
    if leaked:
        raise ValueError(f"row {index}: forbidden input fields leaked: {leaked}")


def _record_key(record: dict[str, Any], manifest: dict[str, Any] | None) -> str:
    sample_id = manifest.get("sample_id") if manifest else None
    if isinstance(sample_id, str) and sample_id.strip():
        return sample_id.strip()
    return hashlib.sha256(_stable_json(record).encode("utf-8")).hexdigest()


def _record_group_key(
    record: dict[str, Any],
    manifest: dict[str, Any] | None,
    sample_key: str,
    source: str,
) -> str:
    details = manifest or {}
    if source == "vts":
        take_id = details.get("take_id") or details.get("recording")
        if isinstance(take_id, str) and take_id.strip():
            return f"vts-take:{take_id.strip()}"

    identity = details.get("identity") or record.get("identity")
    if isinstance(identity, dict):
        for field in ("turn_id", "core_turn_id", "delivery_turn_id"):
            value = identity.get(field)
            if isinstance(value, str) and value.strip():
                return f"turn:{value.strip()}"
        persona_result_id = identity.get("persona_result_id")
        if isinstance(persona_result_id, str) and persona_result_id.strip():
            return f"persona:{persona_result_id.strip()}"
    return f"sample:{sample_key}"


def _split_groups(
    group_sizes: dict[str, int],
    group_sources: dict[str, str],
    *,
    seed: int,
    train_only_sources: set[str],
) -> dict[str, str]:
    split_for_group = {
        group_key: "train"
        for group_key, source in group_sources.items()
        if source in train_only_sources
    }
    eligible = [
        group_key for group_key in group_sizes if group_key not in split_for_group
    ]
    eligible_records = sum(group_sizes[group_key] for group_key in eligible)
    if eligible_records == 0:
        return split_for_group

    targets = {
        "train": eligible_records * 0.80,
        "validation": eligible_records * 0.10,
        "test": eligible_records * 0.10,
    }
    current = Counter()
    ordered_groups = sorted(
        eligible,
        key=lambda group_key: (
            -group_sizes[group_key],
            hashlib.sha256(f"{seed}:{group_key}".encode("utf-8")).hexdigest(),
        ),
    )
    for group_key in ordered_groups:
        split = min(
            ("train", "validation", "test"),
            key=lambda name: (
                current[name] / targets[name],
                {"train": 0, "validation": 1, "test": 2}[name],
            ),
        )
        split_for_group[group_key] = split
        current[split] += group_sizes[group_key]
    return split_for_group


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Create one deterministic train/validation/test split for both architectures."
    )
    parser.add_argument(
        "--input",
        type=Path,
        required=True,
        help="Candidate JSONL; historical motion targets are normalized to timed-ms",
    )
    parser.add_argument("--manifest", type=Path, help="Optional line-aligned manifest JSONL")
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=20261125)
    parser.add_argument(
        "--exclude-quality-tier",
        action="append",
        default=[],
        help="Exclude a manifest quality_tier from every training split",
    )
    parser.add_argument(
        "--train-only-source",
        action="append",
        default=[],
        help="Keep an entire source in train because it has too few independent groups",
    )
    args = parser.parse_args()

    records = _read_jsonl(args.input)
    manifests = _read_jsonl(args.manifest) if args.manifest else []
    if manifests and len(manifests) != len(records):
        raise ValueError(
            f"manifest and candidate counts differ: {len(manifests)} != {len(records)}"
        )

    checked: list[
        tuple[str, dict[str, Any], dict[str, Any] | None, int, str, str, str, str]
    ] = []
    duplicate_keys: set[str] = set()
    source_conversion_counts: Counter[str] = Counter()
    normalized_conversion_counts: Counter[str] = Counter()
    review_status_counts: Counter[str] = Counter()
    excluded_quality_tiers: Counter[str] = Counter()
    for index, record in enumerate(records):
        manifest = manifests[index] if manifests else None
        source = str((manifest or {}).get("source") or "unknown")
        quality_tier = str((manifest or {}).get("quality_tier") or "")
        if quality_tier in set(args.exclude_quality_tier):
            excluded_quality_tiers[quality_tier] += 1
            continue

        normalized, source_shape, conversion_status = normalize_training_record(record)
        _validate_record(normalized, index=index + 1)
        key = _record_key(normalized, manifest)
        if key in duplicate_keys:
            raise ValueError(f"duplicate sample key: {key}")
        duplicate_keys.add(key)
        source_conversion_counts[
            str((manifest or {}).get("conversion_status") or conversion_status)
        ] += 1
        normalized_conversion_counts[conversion_status] += 1
        review_status_counts[
            str((manifest or {}).get("review_status") or "unknown")
        ] += 1
        group_key = _record_group_key(normalized, manifest, key, source)
        checked.append(
            (
                key,
                normalized,
                manifest,
                index + 1,
                source_shape,
                conversion_status,
                group_key,
                source,
            )
        )

    if not checked:
        raise ValueError("no records remain after quality-tier exclusions")

    group_sizes: Counter[str] = Counter(item[6] for item in checked)
    group_sources = {item[6]: item[7] for item in checked}
    group_assignments = _split_groups(
        dict(group_sizes),
        group_sources,
        seed=args.seed,
        train_only_sources=set(args.train_only_source),
    )
    if len(group_assignments) != len(group_sizes):
        missing = sorted(set(group_sizes) - set(group_assignments))
        raise ValueError(f"some sample groups were not assigned: {missing[:5]}")

    args.output_dir.mkdir(parents=True, exist_ok=True)
    split_counts: Counter[str] = Counter()
    source_counts: Counter[str] = Counter()
    with (args.output_dir / "split_manifest.jsonl").open(
        "w", encoding="utf-8", newline="\n"
    ) as manifest_stream:
        split_streams = {
            split: (args.output_dir / f"{split}.jsonl").open(
                "w", encoding="utf-8", newline="\n"
            )
            for split in ("train", "validation", "test")
        }
        try:
            for (
                key,
                record,
                source_manifest,
                source_line,
                source_shape,
                conversion_status,
                group_key,
                source,
            ) in checked:
                split = group_assignments[group_key]
                split_streams[split].write(_stable_json(record) + "\n")
                split_counts[split] += 1
                source_counts[f"{split}:{source}"] += 1
                manifest_stream.write(
                    _stable_json(
                        {
                            "sample_key": key,
                            "group_key": group_key,
                            "split": split,
                            "source": source,
                            "source_line": source_line,
                            "source_shape": (
                                (source_manifest or {}).get("source_shape")
                                or source_shape
                            ),
                            "conversion_status": (
                                (source_manifest or {}).get("conversion_status")
                                or conversion_status
                            ),
                            "normalized_source_shape": source_shape,
                            "normalized_conversion_status": conversion_status,
                            "record_sha256": hashlib.sha256(
                                _stable_json(record).encode("utf-8")
                            ).hexdigest(),
                        }
                    )
                    + "\n"
                )
        finally:
            for stream in split_streams.values():
                stream.close()

    info = {
        "schema": "ag99live_architecture_comparison_dataset.v2",
        "protocol": TIMED_TRAINING_PROTOCOL,
        "input": str(args.input.resolve()),
        "manifest": str(args.manifest.resolve()) if args.manifest else None,
        "seed": args.seed,
        "records": len(checked),
        "input_records": len(records),
        "splits": dict(split_counts),
        "source_counts": dict(source_counts),
        "group_counts": {
            split: sum(
                1
                for group_key, assigned_split in group_assignments.items()
                if assigned_split == split
            )
            for split in ("train", "validation", "test")
        },
        "train_only_sources": sorted(set(args.train_only_source)),
        "excluded_quality_tiers": dict(excluded_quality_tiers),
        "conversion_status_counts": dict(source_conversion_counts),
        "normalized_conversion_status_counts": dict(normalized_conversion_counts),
        "review_status_counts": dict(review_status_counts),
        "input_contract": "OpenAI messages with motion_guidance and neurobrain_state removed",
        "output_contract": (
            "JSON array of 1..8 timed points; each point has positive integer ms "
            "and concrete semantic axis values"
        ),
        "models_must_share": [
            "source records",
            "split_manifest.jsonl",
            "train.jsonl",
            "validation.jsonl",
            "test.jsonl",
        ],
    }
    (args.output_dir / "dataset_info.json").write_text(
        json.dumps(info, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(info, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
