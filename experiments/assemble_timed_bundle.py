"""Merge reviewable snapshots into direct and converted timed-ms datasets."""

from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from timed_protocol import (
    TRAINING_PROTOCOL,
    convert_motion_target,
    rewrite_system_prompt,
)


def _compact(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows = []
    with path.open("r", encoding="utf-8") as stream:
        for line_no, line in enumerate(stream, 1):
            if not line.strip():
                continue
            value = json.loads(line)
            if not isinstance(value, dict):
                raise ValueError(f"{path}:{line_no}: expected an object")
            rows.append(value)
    return rows


def _paired_rows(folder: Path) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    records = _read_jsonl(folder / "candidates.jsonl")
    manifest = _read_jsonl(folder / "manifest.jsonl")
    if len(records) != len(manifest):
        raise ValueError(f"{folder}: candidates and manifest counts differ")
    return list(zip(records, manifest))


def _validate_record(record: dict[str, Any], folder: Path, line: int) -> None:
    messages = record.get("messages")
    if not isinstance(messages, list) or not messages:
        raise ValueError(f"{folder}: candidate {line} has no messages")
    for message in messages:
        if isinstance(message, dict) and message.get("role") == "system":
            system_prompt = message.get("content")
            if not isinstance(system_prompt, str):
                raise ValueError(f"{folder}: candidate {line} has invalid system prompt")
            message["content"] = rewrite_system_prompt(system_prompt)
            break
    assistant = messages[-1]
    if not isinstance(assistant, dict) or assistant.get("role") != "assistant":
        raise ValueError(f"{folder}: candidate {line} has no assistant target")
    try:
        target = json.loads(str(assistant.get("content") or ""))
    except json.JSONDecodeError as exc:
        raise ValueError(f"{folder}: candidate {line} has invalid target JSON") from exc
    system_prompt = next(
        (
            message.get("content", "")
            for message in messages
            if isinstance(message, dict) and message.get("role") == "system"
        ),
        "",
    )
    normalized, _, _ = convert_motion_target(
        target,
        system_prompt=system_prompt if isinstance(system_prompt, str) else "",
    )
    if target != normalized:
        raise ValueError(f"{folder}: candidate {line} is not canonical timed-ms")


def _bundle_group(entry: dict[str, Any], historical: bool) -> str:
    if historical:
        return "historical_standardized"
    if (
        entry.get("source_shape") == "timed_ms_array"
        and entry.get("conversion_status") == "direct"
    ):
        return "direct"
    return "converted"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--historical-dir", type=Path, required=True)
    parser.add_argument("--motionlab-dir", type=Path, required=True)
    parser.add_argument("--vts-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument(
        "--target-profile",
        default="Mk6_1.0.semantic.v1",
        help="Profile id to include in the main training candidates",
    )
    args = parser.parse_args()
    destination = args.output_dir.resolve()
    if destination.exists():
        parser.error(f"bundle already exists: {destination}")

    inputs = [
        (args.historical_dir, True),
        (args.motionlab_dir, False),
        (args.vts_dir, False),
    ]
    for folder, _ in inputs:
        if not (folder / "candidates.jsonl").is_file():
            parser.error(f"candidate snapshot not found: {folder}")
        if not (folder / "manifest.jsonl").is_file():
            parser.error(f"manifest not found: {folder}")

    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as temporary:
        bundle = Path(temporary) / "bundle"
        (bundle / "direct").mkdir(parents=True)
        (bundle / "converted").mkdir()
        (bundle / "historical-standardized").mkdir()
        (bundle / "other-profiles").mkdir()
        merged: list[tuple[dict[str, Any], dict[str, Any]]] = []
        direct: list[tuple[dict[str, Any], dict[str, Any]]] = []
        converted: list[tuple[dict[str, Any], dict[str, Any]]] = []
        historical_rows: list[tuple[dict[str, Any], dict[str, Any]]] = []
        other_profiles: list[tuple[dict[str, Any], dict[str, Any]]] = []
        quarantine: list[dict[str, Any]] = []
        seen: set[str] = set()
        duplicates = Counter()

        for folder, is_historical in inputs:
            for source_line, (record, original_entry) in enumerate(
                _paired_rows(folder), 1
            ):
                _validate_record(record, folder, source_line)
                entry = dict(original_entry)
                sample_id = entry.get("sample_id")
                if not isinstance(sample_id, str) or not sample_id:
                    raise ValueError(f"{folder}: manifest {source_line} has no sample_id")
                if sample_id in seen:
                    duplicates[entry.get("source", "unknown")] += 1
                    continue
                seen.add(sample_id)

                if entry.get("profile_id") != args.target_profile:
                    entry["bundle_group"] = "other_profile"
                    entry["bundle_source"] = folder.name
                    entry["training_protocol"] = TRAINING_PROTOCOL
                    entry["target_shape"] = "timed_ms_array"
                    entry["system_prompt_status"] = "current_timed_prompt"
                    entry["source_line"] = original_entry.get("line", source_line)
                    entry["line"] = len(other_profiles) + 1
                    other_profiles.append((record, entry))
                    continue

                if is_historical:
                    entry.setdefault("source_shape", "historical_timed_ms_candidate")
                    entry.setdefault(
                        "conversion_status", "historical_timed_ms_snapshot"
                    )
                    entry.setdefault("review_status", "needs_review")
                group = _bundle_group(entry, is_historical)
                entry["bundle_group"] = group
                entry["bundle_source"] = folder.name
                entry["training_protocol"] = TRAINING_PROTOCOL
                entry["target_shape"] = "timed_ms_array"
                entry["system_prompt_status"] = "current_timed_prompt"
                entry["source_line"] = original_entry.get("line", source_line)
                entry["line"] = len(merged) + 1
                row = (record, entry)
                merged.append(row)
                if group == "direct":
                    direct.append(row)
                elif group == "converted":
                    converted.append(row)
                else:
                    historical_rows.append(row)

            quarantine_path = folder / "quarantine.jsonl"
            if quarantine_path.is_file():
                for entry in _read_jsonl(quarantine_path):
                    quarantine.append(
                        {**entry, "bundle_source": folder.name}
                    )

        def write_pairs(
            destination: Path,
            pairs: list[tuple[dict[str, Any], dict[str, Any]]],
        ) -> None:
            with (destination / "candidates.jsonl").open(
                "w", encoding="utf-8", newline="\n"
            ) as records, (destination / "manifest.jsonl").open(
                "w", encoding="utf-8", newline="\n"
            ) as manifest:
                for line_no, (record, entry) in enumerate(pairs, 1):
                    serialized = _compact(record)
                    records.write(serialized + "\n")
                    output_entry = dict(entry)
                    output_entry["bundle_line"] = entry["line"]
                    output_entry["line"] = line_no
                    output_entry["record_sha256"] = hashlib.sha256(
                        serialized.encode("utf-8")
                    ).hexdigest()
                    manifest.write(_compact(output_entry) + "\n")

        write_pairs(bundle, merged)
        write_pairs(bundle / "direct", direct)
        write_pairs(bundle / "converted", converted)
        write_pairs(bundle / "historical-standardized", historical_rows)
        write_pairs(bundle / "other-profiles", other_profiles)
        with (bundle / "quarantine.jsonl").open(
            "w", encoding="utf-8", newline="\n"
        ) as stream:
            for entry in quarantine:
                stream.write(_compact(entry) + "\n")

        source_reports = {
            folder.name: (
                json.loads((folder / "report.json").read_text(encoding="utf-8"))
                if (folder / "report.json").is_file()
                else None
            )
            for folder, _ in inputs
        }
        motion_sources = source_reports.get(args.motionlab_dir.name) or {}
        vts_sources = source_reports.get(args.vts_dir.name) or {}
        report = {
            "schema": "ag99live_timed_training_bundle.v1",
            "training_protocol": TRAINING_PROTOCOL,
            "inputs": {
                "historical_aggregate": str(args.historical_dir.resolve()),
                "motion_lab_databases": motion_sources.get("sources", []),
                "vts_databases": vts_sources.get("sources", []),
            },
            "source_reports": source_reports,
            "candidate_count": len(merged),
            "direct_count": len(direct),
            "converted_count": len(converted),
            "historical_standardized_count": len(historical_rows),
            "other_profile_candidate_count": len(other_profiles),
            "target_profile": args.target_profile,
            "quarantine_count": len(quarantine),
            "source_counts": dict(
                Counter(entry.get("source", "unknown") for _, entry in merged)
            ),
            "conversion_statuses": dict(
                Counter(
                    entry.get("conversion_status", "unknown")
                    for _, entry in merged
                )
            ),
            "review_status_counts": dict(
                Counter(
                    entry.get("review_status", "needs_review")
                    for _, entry in merged
                )
            ),
            "duplicate_sample_ids": dict(duplicates),
            "other_profile_counts": dict(
                Counter(
                    entry.get("profile_id", "unknown")
                    for _, entry in other_profiles
                )
            ),
            "quarantine_reasons": dict(
                Counter(entry.get("reason", "unknown") for entry in quarantine)
            ),
            "training_split_created": False,
        }
        (bundle / "report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        (bundle / "README.md").write_text(
            "# AG99live timed-ms training bundle\n\n"
            f"- Protocol: `{TRAINING_PROTOCOL}`\n"
            f"- Candidates: {len(merged)} ({len(direct)} direct, "
            f"{len(converted)} converted, {len(historical_rows)} historical-standardized)\n"
            f"- Other profiles: {len(other_profiles)}\n"
            f"- Quarantined records: {len(quarantine)}\n"
            "- All candidates remain `needs_review`; no training split was created.\n"
            f"- The main dataset is restricted to profile `{args.target_profile}`. "
            "Other profile records stay in `other-profiles/`.\n"
            "- `direct/` contains raw Motion Lab timed-ms targets.\n"
            "- `converted/` contains converted Motion Lab targets and newly "
            "exported VTS recordings.\n"
            "- `historical-standardized/` contains the previous aggregate, which "
            "was already timed-ms but has incomplete conversion provenance.\n"
            "- `quarantine.jsonl` preserves records that could not be converted "
            "with a reliable target and records the reason.\n",
            encoding="utf-8",
        )
        bundle.rename(destination)

    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
