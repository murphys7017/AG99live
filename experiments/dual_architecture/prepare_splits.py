"""Validate and split one timed-action dataset for both model experiments."""

from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
from typing import Any


FORBIDDEN_INPUT_FIELDS = ("motion_guidance", "neurobrain_state")
ALLOWED_ROLES = {"system", "user", "assistant"}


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


def _assign_split(index: int, total: int) -> str:
    validation_count = max(1, round(total * 0.10))
    test_count = max(1, round(total * 0.10))
    if total < 3:
        return "train"
    if index < validation_count:
        return "validation"
    if index < validation_count + test_count:
        return "test"
    return "train"


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Create one deterministic train/validation/test split for both architectures."
    )
    parser.add_argument("--input", type=Path, required=True, help="Timed candidates JSONL")
    parser.add_argument("--manifest", type=Path, help="Optional line-aligned manifest JSONL")
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=20261125)
    args = parser.parse_args()

    records = _read_jsonl(args.input)
    manifests = _read_jsonl(args.manifest) if args.manifest else []
    if manifests and len(manifests) != len(records):
        raise ValueError(
            f"manifest and candidate counts differ: {len(manifests)} != {len(records)}"
        )

    checked: list[tuple[str, dict[str, Any], dict[str, Any] | None, int]] = []
    duplicate_keys: set[str] = set()
    for index, record in enumerate(records):
        _validate_record(record, index=index + 1)
        manifest = manifests[index] if manifests else None
        key = _record_key(record, manifest)
        if key in duplicate_keys:
            raise ValueError(f"duplicate sample key: {key}")
        duplicate_keys.add(key)
        checked.append((key, record, manifest, index + 1))

    checked.sort(
        key=lambda item: hashlib.sha256(
            f"{args.seed}:{item[0]}".encode("utf-8")
        ).hexdigest()
    )
    assignments = {
        key: _assign_split(position, len(checked))
        for position, (key, _record, _manifest, _line) in enumerate(checked)
    }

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
            for key, record, source_manifest, source_line in checked:
                split = assignments[key]
                split_streams[split].write(_stable_json(record) + "\n")
                split_counts[split] += 1
                source = str((source_manifest or {}).get("source") or "unknown")
                source_counts[f"{split}:{source}"] += 1
                manifest_stream.write(
                    _stable_json(
                        {
                            "sample_key": key,
                            "split": split,
                            "source": source,
                            "source_line": source_line,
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
        "schema": "ag99live_architecture_comparison_dataset.v1",
        "input": str(args.input.resolve()),
        "manifest": str(args.manifest.resolve()) if args.manifest else None,
        "seed": args.seed,
        "records": len(checked),
        "splits": dict(split_counts),
        "source_counts": dict(source_counts),
        "input_contract": "OpenAI messages with motion_guidance and neurobrain_state removed",
        "output_contract": "JSON array of 1..8 timed points with ms and concrete axis values",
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
