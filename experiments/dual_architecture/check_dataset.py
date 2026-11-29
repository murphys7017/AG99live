"""Audit a prepared split before spending GPU time.

Checks record structure against the timed-action contract, cross-checks quality
tiers from the aggregate manifest, verifies the split is leak-free, and reports
token-length statistics measured with the real tokenizer.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from statistics import quantiles

from prepare_splits import _read_jsonl, _validate_record


def _pct(values: list[int], q: float) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    index = min(len(ordered) - 1, int(round(q * (len(ordered) - 1))))
    return ordered[index]


def _token_length(value) -> int:
    """Return the sequence length from list, tensor, or BatchEncoding output."""
    if isinstance(value, dict) or hasattr(value, "input_ids"):
        value = value["input_ids"]
    shape = getattr(value, "shape", None)
    if shape is not None:
        return int(shape[-1])
    if isinstance(value, list) and value and isinstance(value[0], list):
        return len(value[0])
    return len(value)


def token_stats(tokenizer, path: Path, max_length: int, limit: int = 0) -> dict:
    rows = _read_jsonl(path)
    if limit:
        rows = rows[:limit]
    prompt_lengths: list[int] = []
    full_lengths: list[int] = []
    truncated = 0
    for row in rows:
        messages = row["messages"]
        prompt = tokenizer.apply_chat_template(
            messages[:-1], tokenize=True, add_generation_prompt=True
        )
        full = tokenizer.apply_chat_template(
            messages, tokenize=True, add_generation_prompt=False
        )
        prompt_length = _token_length(prompt)
        full_length = _token_length(full)
        prompt_lengths.append(prompt_length)
        full_lengths.append(full_length)
        if full_length > max_length:
            truncated += 1
    return {
        "rows": len(rows),
        "prompt_tokens": {
            "p50": _pct(prompt_lengths, 0.50),
            "p95": _pct(prompt_lengths, 0.95),
            "max": max(prompt_lengths) if prompt_lengths else 0,
        },
        "full_tokens": {
            "p50": _pct(full_lengths, 0.50),
            "p95": _pct(full_lengths, 0.95),
            "max": max(full_lengths) if full_lengths else 0,
        },
        "exceeds_max_length": truncated,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--aggregate-manifest", type=Path, help="Manifest carrying quality tiers.")
    parser.add_argument("--tokenizer", type=Path, help="Model directory providing the tokenizer.")
    parser.add_argument("--max-length", type=int, default=4096)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()

    data_dir = args.data_dir.resolve()
    info = json.loads((data_dir / "dataset_info.json").read_text(encoding="utf-8"))
    splits = {name: _read_jsonl(data_dir / f"{name}.jsonl") for name in ("train", "validation", "test")}
    manifest = _read_jsonl(data_dir / "split_manifest.jsonl")

    errors: list[str] = []
    for name, rows in splits.items():
        for index, row in enumerate(rows, 1):
            try:
                _validate_record(row, index=index)
            except ValueError as exc:
                errors.append(f"{name}:{index}: {exc}")

    keys_by_split: dict[str, set[str]] = {}
    for entry in manifest:
        keys_by_split.setdefault(entry["split"], set()).add(entry["sample_key"])
    overlap = {}
    names = sorted(keys_by_split)
    for i, left in enumerate(names):
        for right in names[i + 1 :]:
            shared = keys_by_split[left] & keys_by_split[right]
            if shared:
                overlap[f"{left}/{right}"] = len(shared)

    tiers: dict[str, int] = {}
    tier_by_split: dict[str, Counter] = {}
    if args.aggregate_manifest and args.aggregate_manifest.is_file():
        tier_of = {
            row["sample_id"]: row.get("quality_tier")
            for row in _read_jsonl(args.aggregate_manifest)
        }
        missing = [entry["sample_key"] for entry in manifest if entry["sample_key"] not in tier_of]
        if missing:
            errors.append(f"{len(missing)} split keys missing from the aggregate manifest")
        for entry in manifest:
            tier = tier_of.get(entry["sample_key"], "unknown")
            tiers[tier] = tiers.get(tier, 0) + 1
            tier_by_split.setdefault(entry["split"], Counter())[tier] += 1

    tokens = {}
    if args.tokenizer:
        from transformers import AutoTokenizer  # noqa: PLC0415

        tokenizer = AutoTokenizer.from_pretrained(
            str(args.tokenizer),
            trust_remote_code=False,
            use_fast=True,
            local_files_only=True,
        )
        for name in ("train", "validation", "test"):
            tokens[name] = token_stats(tokenizer, data_dir / f"{name}.jsonl", args.max_length)

    report = {
        "data_dir": str(data_dir),
        "declared_records": info.get("records"),
        "split_counts": {name: len(rows) for name, rows in splits.items()},
        "contract_errors": errors[:20],
        "contract_error_count": len(errors),
        "split_leakage": overlap,
        "quality_tiers": tiers,
        "tiers_by_split": {k: dict(v) for k, v in tier_by_split.items()},
        "token_stats": tokens,
    }
    payload = json.dumps(report, ensure_ascii=False, indent=2)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(payload + "\n", encoding="utf-8")
    print(payload)
    return 0 if not errors and not overlap else 1


if __name__ == "__main__":
    raise SystemExit(main())
