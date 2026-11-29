"""Build a face-focused synthetic dataset from historical timed samples.

The generator keeps the current JSONL contract and records provenance in a
separate manifest. It performs bounded amplitude and coordination transforms
instead of inventing arbitrary axis values. The resulting rows are synthetic
augmentation candidates and require review before production training.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
from collections import Counter
from pathlib import Path
from typing import Any


FACE_AXES = {
    "eye_open_left",
    "eye_open_right",
    "eye_smile_left",
    "eye_smile_right",
    "gaze_x",
    "gaze_y",
    "mouth_smile",
    "mouth_x",
    "brow_bias",
    "brow_left_detail",
    "brow_right_detail",
}

FACE_PROMPT_PREFIX = (
    "为桌宠设计跟随当前台词的连续面部表情。只输出1至8步的JSON数组。"
    "每步ms表示到达目标姿态的正整数毫秒，总计至多15000毫秒。"
    "轴名和ms并列，仅写变化的轴，省略的轴保持，只有ms表示停留。"
    "每个有表情变化的点要同时考虑相互配合的面部轴，笑意通常同时使用眼睛、嘴角和眉形，"
    "惊讶通常同时使用睁眼、眉形和视线，疑惑、悲伤、愤怒和眨眼也要使用对应的多轴组合。"
    "保留停留点和回到自然状态的收束点。"
)

FAMILY_QUOTAS = (
    ("smile", 900),
    ("surprise", 450),
    ("doubt", 400),
    ("sadness", 400),
    ("anger", 300),
    ("blink", 300),
    ("glance", 250),
)


def compact(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def axis_specs(row: dict[str, Any]) -> list[dict[str, Any]]:
    system = next(
        message["content"]
        for message in row["messages"]
        if message.get("role") == "system"
    )
    marker = "\n可用轴："
    raw = system.split(marker, 1)[1] if marker in system else "[]"
    specs = json.loads(raw)
    result = []
    for spec in specs:
        if spec.get("id") not in FACE_AXES:
            continue
        negative = spec.get("negative_semantics") or spec.get("negative") or []
        positive = spec.get("positive_semantics") or spec.get("positive") or []
        if isinstance(negative, str):
            negative = [negative]
        if isinstance(positive, str):
            positive = [positive]
        result.append(
            {
                "id": spec["id"],
                "value_range": spec.get("value_range", [0.0, 100.0]),
                "neutral": spec.get("neutral", 50.0),
                "negative": negative[0] if negative else "",
                "positive": positive[0] if positive else "",
            }
        )
    return result


def face_system(specs: list[dict[str, Any]]) -> str:
    return FACE_PROMPT_PREFIX + "\n可用轴：" + compact(specs)


def bounded(value: float, spec: dict[str, Any], fraction: float = 0.85) -> float:
    """Keep synthetic values inside a strong but reviewable semantic range."""
    low, high = (float(x) for x in spec["value_range"])
    neutral = float(spec["neutral"])
    low = neutral - (neutral - low) * fraction
    high = neutral + (high - neutral) * fraction
    return round(max(low, min(high, value)), 3)


def signed_target(spec: dict[str, Any], strength: float, sign: int) -> float:
    low, high = (float(x) for x in spec["value_range"])
    neutral = float(spec["neutral"])
    span = (high - neutral) if sign > 0 else (neutral - low)
    return bounded(neutral + sign * span * strength, spec)


def specs_by_id(specs: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {spec["id"]: spec for spec in specs}


def infer_family(tendency: dict[str, Any], points: list[dict[str, Any]]) -> str:
    values = {str(key).lower(): float(value or 0) for key, value in tendency.items()}
    scores = {
        "smile": max(values.get("joy", 0), values.get("trust", 0), values.get("anticipation", 0)),
        "surprise": values.get("surprise", 0),
        "sadness": values.get("sadness", 0),
        "anger": max(values.get("anger", 0), values.get("disgust", 0)),
        "doubt": values.get("fear", 0),
    }
    if any(score > 0 for score in scores.values()):
        return max(scores, key=scores.get)

    axes = {axis for point in points for axis in point if axis != "ms"}
    if {"mouth_smile", "eye_smile_left", "eye_smile_right"} & axes:
        return "smile"
    if {"eye_open_left", "eye_open_right"} & axes:
        return "surprise"
    if {"mouth_x", "brow_bias"} & axes:
        return "doubt"
    return "glance"


def scheduled_family(index: int) -> str:
    position = index % sum(quota for _, quota in FAMILY_QUOTAS)
    for family, quota in FAMILY_QUOTAS:
        if position < quota:
            return family
        position -= quota
    return FAMILY_QUOTAS[-1][0]


def synthetic_tendency(family: str, original: dict[str, Any]) -> dict[str, int]:
    """Give each generated family an input state that matches its target."""
    values = {str(key): int(value or 0) for key, value in original.items()}
    for key in (
        "Joy",
        "Trust",
        "Fear",
        "Surprise",
        "Sadness",
        "Disgust",
        "Anger",
        "Anticipation",
    ):
        values.setdefault(key, 0)
    presets = {
        "smile": {"Joy": 7, "Trust": 6, "Anticipation": 4},
        "surprise": {"Surprise": 8, "Anticipation": 4, "Joy": 2},
        "doubt": {"Fear": 5, "Surprise": 4, "Trust": 2},
        "sadness": {"Sadness": 7, "Trust": 2},
        "anger": {"Anger": 7, "Disgust": 4},
        "blink": {"Trust": 3, "Joy": 2},
        "glance": {"Anticipation": 4, "Trust": 3},
    }
    values.update(presets[family])
    for key in values:
        if key not in presets[family]:
            values[key] = min(values[key], 2)
    return values


def face_points(row: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    messages = row["messages"]
    user = json.loads(next(m["content"] for m in messages if m.get("role") == "user"))
    points = json.loads(next(m["content"] for m in messages if m.get("role") == "assistant"))
    filtered = []
    for point in points:
        current = {"ms": int(point["ms"])}
        current.update(
            {
                axis: float(value)
                for axis, value in point.items()
                if axis in FACE_AXES
            }
        )
        filtered.append(current)
    return filtered, user


def build_template_points(
    family: str,
    specs: dict[str, dict[str, Any]],
    total_ms: int,
    strength: float,
    sign: int,
    rng: random.Random,
) -> list[dict[str, Any]]:
    """Create a clean four-stage face trajectory from historical context."""
    active: dict[str, tuple[float, int]] = {}

    def add(axis: str, amount: float, direction: int = sign) -> None:
        if axis in specs:
            active[axis] = (amount, direction)

    if family == "smile":
        add("mouth_smile", strength, 1)
        add("eye_smile_left", strength * 0.86, 1)
        add("eye_smile_right", strength * 0.86, 1)
        add("brow_bias", strength * 0.32, 1)
    elif family == "surprise":
        add("eye_open_left", strength, 1)
        add("eye_open_right", strength, 1)
        add("brow_bias", strength * 0.72, 1)
        add("gaze_y", strength * 0.42, 1)
    elif family == "sadness":
        add("mouth_smile", strength, -1)
        add("eye_smile_left", strength * 0.56, -1)
        add("eye_smile_right", strength * 0.56, -1)
        add("brow_bias", strength * 0.38, -1)
    elif family == "anger":
        add("brow_bias", strength, -1)
        add("eye_open_left", strength * 0.44, -1)
        add("eye_open_right", strength * 0.44, -1)
        add("mouth_smile", strength * 0.52, -1)
    elif family == "doubt":
        add("brow_bias", strength * 0.68, -1)
        add("mouth_x", strength * 0.55, sign)
        add("gaze_x", strength * 0.62, -sign)
    elif family == "glance":
        add("gaze_x", strength, sign)
        add("gaze_y", strength * 0.24, -sign)
    elif family == "blink":
        add("eye_open_left", strength, -1)
        add("eye_open_right", strength, -1)

    def values(scale: float) -> dict[str, float]:
        return {
            axis: signed_target(specs[axis], amount * scale, direction)
            for axis, (amount, direction) in active.items()
        }

    if family == "blink":
        first = max(90, min(180, int(total_ms * 0.08)))
        second = max(100, min(220, int(total_ms * 0.1)))
        third = max(160, min(600, int(total_ms * 0.18)))
        fourth = max(180, total_ms - first - second - third)
        return [
            {"ms": first, **values(1.0)},
            {"ms": second, **values(0.92)},
            {
                "ms": third,
                **{
                    axis: float(specs[axis]["neutral"])
                    for axis in active
                },
            },
            {
                "ms": fourth,
                **{
                    axis: float(specs[axis]["neutral"])
                    for axis in active
                },
            },
        ]

    first = max(120, min(420, int(total_ms * 0.12) + rng.randint(-20, 20)))
    third = max(180, min(1600, int(total_ms * 0.24) + rng.randint(-50, 50)))
    fourth = max(220, min(900, int(total_ms * 0.16) + rng.randint(-40, 40)))
    second = max(180, total_ms - first - third - fourth)
    hold = values(0.96)
    accent = values(0.82)
    if family == "glance" and "gaze_x" in specs:
        accent["gaze_x"] = signed_target(specs["gaze_x"], strength * 0.62, -sign)
    return [
        {"ms": first, **values(1.0)},
        {"ms": second, **hold},
        {"ms": third, **accent},
        {
            "ms": fourth,
            **{
                axis: float(specs[axis]["neutral"])
                for axis in active
            },
        },
    ][:8]


def transform(
    row: dict[str, Any],
    variant: int,
    source_seed: int,
    forced_family: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    points, user = face_points(row)
    specs_list = axis_specs(row)
    specs = specs_by_id(specs_list)
    tendency = user.get("segment", {}).get("tendency") or {}
    base_family = infer_family(tendency, points)
    rng = random.Random(source_seed * 101 + variant * 1009)
    factors = (0.82, 1.0, 1.16, 1.28, 1.36)
    factor = factors[variant % len(factors)]
    family = forced_family or base_family
    mode = "scaled_coordinated"
    sign = -1 if rng.random() < 0.5 else 1

    source_total = sum(int(point["ms"]) for point in points)
    speech_ms = user.get("segment", {}).get("estimated_speech_ms")
    if type(speech_ms) is not int or speech_ms <= 0:
        speech_ms = source_total
    total = max(800, min(15000, int(speech_ms)))
    strength = (0.42, 0.58, 0.72, 0.82, 0.64)[variant % 5]
    transformed = build_template_points(
        family,
        specs,
        total,
        strength,
        -1 if family == "blink" else sign,
        rng,
    )
    mode = "historical_context_template"

    user_payload = dict(user)
    user_payload["segment"] = dict(user_payload.get("segment") or {})
    if forced_family is not None:
        user_payload["segment"]["tendency"] = synthetic_tendency(
            family, user_payload["segment"].get("tendency") or {}
        )
    user_payload["segment"]["synthetic_variant"] = mode
    # This field is removed from the model input below. It is retained only in
    # the provenance manifest so the training prompt remains compatible.
    user_payload["segment"].pop("synthetic_variant", None)
    output = {
        "messages": [
            {"role": "system", "content": face_system(specs_list)},
            {"role": "user", "content": compact(user_payload)},
            {"role": "assistant", "content": compact(transformed)},
        ]
    }
    provenance = {
        "augmentation": mode,
        "base_family": base_family,
        "target_family": family,
        "amplitude_factor": factor,
        "source_step_count": len(points),
        "seed": source_seed,
        "variant": variant,
    }
    return output, provenance


def validate(row: dict[str, Any]) -> str | None:
    messages = row.get("messages")
    if not isinstance(messages, list):
        return "messages"
    try:
        system = next(m["content"] for m in messages if m.get("role") == "system")
        specs = specs_by_id(json.loads(system.split("\n可用轴：", 1)[1]))
        points = json.loads(next(m["content"] for m in messages if m.get("role") == "assistant"))
    except (KeyError, StopIteration, ValueError, json.JSONDecodeError):
        return "json"
    if not 1 <= len(points) <= 8:
        return "step_count"
    total = 0
    for point in points:
        if not isinstance(point, dict) or type(point.get("ms")) is not int or point["ms"] <= 0:
            return "ms"
        total += point["ms"]
        for axis, value in point.items():
            if axis == "ms":
                continue
            if axis not in specs or not isinstance(value, (int, float)):
                return "axis"
            low, high = specs[axis]["value_range"]
            if not low <= value <= high:
                return "range"
    if total > 15000:
        return "duration"
    if not any(len(point) > 1 for point in points):
        return "empty_expression"
    return None


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--target-count", type=int, default=3000)
    parser.add_argument("--seed", type=int, default=99)
    args = parser.parse_args()
    if args.target_count <= 0:
        raise SystemExit("--target-count must be positive")
    args.output.mkdir(parents=True, exist_ok=False)

    source_manifest = {
        item["record_sha256"]: item
        for item in read_jsonl(args.source / "split_manifest.jsonl")
    }
    source_rows: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
    for split in ("train", "validation", "test"):
        for row in read_jsonl(args.source / f"{split}.jsonl"):
            source_hash = digest(compact(row))
            manifest = source_manifest.get(source_hash)
            if manifest is not None:
                source_rows.append((split, row, manifest))
    if not source_rows:
        raise SystemExit("no source rows found")

    split_targets = {
        "train": round(args.target_count * 0.8),
        "validation": round(args.target_count * 0.1),
    }
    split_targets["test"] = args.target_count - sum(split_targets.values())
    counters = Counter()
    source_counts = Counter()
    family_counts = Counter()
    errors = Counter()
    seen = set()
    output_rows: dict[str, list[str]] = {split: [] for split in split_targets}
    output_manifest: list[str] = []
    variant = 0
    index = 0
    while sum(len(rows) for rows in output_rows.values()) < args.target_count:
        split, row, source_item = source_rows[index % len(source_rows)]
        index += 1
        if len(output_rows[split]) >= split_targets[split]:
            continue
        target_family = scheduled_family(len(seen))
        generated, provenance = transform(
            row,
            variant,
            args.seed + index,
            forced_family=target_family,
        )
        variant += 1
        error = validate(generated)
        if error:
            errors[error] += 1
            continue
        text = compact(generated)
        record_hash = digest(text)
        if record_hash in seen:
            errors["duplicate"] += 1
            continue
        seen.add(record_hash)
        output_rows[split].append(text)
        source_counts[source_item.get("source", "unknown")] += 1
        family_counts[target_family] += 1
        output_manifest.append(
            compact(
                {
                    "record_sha256": record_hash,
                    "sample_key": f"synthetic-face:{source_item['sample_key']}:v{provenance['variant']}",
                    "source": "synthetic_face",
                    "base_source": source_item.get("source"),
                    "base_sample_key": source_item["sample_key"],
                    "split": split,
                    "review_status": "needs_review",
                    **provenance,
                }
            )
        )
        counters[f"{split}:{provenance['augmentation']}"] += 1

    for split, rows in output_rows.items():
        (args.output / f"{split}.jsonl").write_text(
            "\n".join(rows) + "\n", encoding="utf-8"
        )
    (args.output / "split_manifest.jsonl").write_text(
        "\n".join(output_manifest) + "\n", encoding="utf-8"
    )
    info = {
        "schema": "ag99live_architecture_comparison_dataset.v1",
        "variant": "face-synthetic-historical-template-v2",
        "source": str(args.source.resolve()),
        "records": args.target_count,
        "split_counts": {split: len(rows) for split, rows in output_rows.items()},
        "counts": dict(counters),
        "source_counts": dict(source_counts),
        "family_counts": dict(family_counts),
        "validation_errors": dict(errors),
        "method": "historical dialogue and tendency contexts with clean four-stage face templates, bounded amplitude, and balanced family coverage",
        "family_schedule": dict(FAMILY_QUOTAS),
        "review_status": "synthetic candidates require review before production training",
        "output_contract": "JSON array of 1..8 timed points with ms and face axis values",
    }
    (args.output / "dataset_info.json").write_text(
        json.dumps(info, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(info, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
