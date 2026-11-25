"""Merge an additional timed-candidate snapshot into an existing aggregate.

The base aggregate keeps its records and quality tiers unchanged. Additional
records are labelled with one explicit tier and deduplicated by sample id, so a
re-run is stable and the merge stays reviewable.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from typing import Any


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


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-dir", type=Path, required=True)
    parser.add_argument("--add-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--add-tier", required=True)
    parser.add_argument(
        "--drop-profile",
        action="append",
        default=[],
        help="Additional profile id to reject (repeatable)",
    )
    args = parser.parse_args()

    base_records = _read_jsonl(args.base_dir / "candidates.jsonl")
    base_manifest = _read_jsonl(args.base_dir / "manifest.jsonl")
    if len(base_records) != len(base_manifest):
        raise ValueError("base candidates and manifest differ in length")

    add_records = _read_jsonl(args.add_dir / "candidates.jsonl")
    add_manifest = _read_jsonl(args.add_dir / "manifest.jsonl")
    if len(add_records) != len(add_manifest):
        raise ValueError("additional candidates and manifest differ in length")

    dropped = Counter()
    kept: list[tuple[dict[str, Any], dict[str, Any]]] = [
        (record, entry) for record, entry in zip(base_records, base_manifest)
    ]
    seen = {entry["sample_id"] for entry in base_manifest}

    for record, entry in zip(add_records, add_manifest):
        profile = entry.get("profile_id")
        if profile in set(args.drop_profile):
            dropped[f"profile:{profile}"] += 1
            continue
        sample_id = entry["sample_id"]
        if sample_id in seen:
            dropped["duplicate_sample_id"] += 1
            continue
        seen.add(sample_id)
        kept.append(
            (
                record,
                {
                    **entry,
                    "quality_tier": args.add_tier,
                    "dedupe_status": "added",
                    "aggregate_source": args.add_dir.name,
                },
            )
        )

    args.output_dir.mkdir(parents=True, exist_ok=True)
    with (args.output_dir / "candidates.jsonl").open(
        "w", encoding="utf-8", newline="\n"
    ) as records, (args.output_dir / "manifest.jsonl").open(
        "w", encoding="utf-8", newline="\n"
    ) as manifest:
        for record, entry in kept:
            records.write(_dump(record) + "\n")
            manifest.write(_dump(entry) + "\n")

    report = {
        "schema": "ag99live_timed_training_aggregate.v2",
        "base": str(args.base_dir.resolve()),
        "added": str(args.add_dir.resolve()),
        "add_tier": args.add_tier,
        "records": len(kept),
        "added_records": len(kept) - len(base_records),
        "dropped": dict(dropped),
        "source_counts": dict(Counter(entry.get("source") for _, entry in kept)),
        "quality_tiers": dict(Counter(entry.get("quality_tier") for _, entry in kept)),
        "review_status_counts": dict(
            Counter(entry.get("review_status") for _, entry in kept)
        ),
    }
    (args.output_dir / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
