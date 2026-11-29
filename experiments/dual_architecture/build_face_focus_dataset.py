"""Build a face-focused experimental snapshot without changing the data contract."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path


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

COORDINATED_GROUPS = (
    ("eye_smile_left", "eye_smile_right", "mouth_smile"),
    ("eye_open_left", "eye_open_right"),
)

PROMPT_PREFIX = (
    "为桌宠设计跟随当前台词的连续面部表情。只输出1至8步的JSON数组。"
    "每步ms表示到达目标姿态的正整数毫秒，总计至多15000毫秒。"
    "轴名和ms并列，仅写变化的轴，省略的轴保持，只有ms表示停留。"
    "每个有表情变化的点要同时考虑相互配合的面部轴，笑意通常同时使用眼睛、嘴角和眉形，"
    "惊讶通常同时使用睁眼、眉形和视线，疑惑、悲伤、愤怒和眨眼也要使用对应的多轴组合。"
    "保留停留点和回到自然状态的收束点。达到最后一步后立即结束并闭合数组，不要重复已有步骤。"
)


def compact(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def coordinate_face_points(points: list[dict]) -> list[dict]:
    """Coordinate related face axes using values already present in the row."""
    result = [dict(point) for point in points]
    for group in COORDINATED_GROUPS:
        present = {axis for point in result for axis in group if axis in point}
        if len(present) < 2:
            continue
        for index, point in enumerate(result):
            if not any(axis in point for axis in present):
                continue
            for axis in present:
                if axis in point:
                    continue
                candidates = [
                    (abs(candidate_index - index), candidate[axis])
                    for candidate_index, candidate in enumerate(result)
                    if axis in candidate
                ]
                if candidates:
                    point[axis] = min(candidates, key=lambda item: item[0])[1]
    return result


def transform_row(row: dict) -> tuple[dict | None, int]:
    messages = row.get("messages")
    if not isinstance(messages, list):
        return None, 0
    assistant = next((item for item in messages if item.get("role") == "assistant"), None)
    if not isinstance(assistant, dict):
        return None, 0
    try:
        points = json.loads(str(assistant.get("content") or ""))
    except json.JSONDecodeError:
        return None, 0
    if not isinstance(points, list):
        return None, 0
    face_points: list[dict] = []
    face_changes = 0
    for point in points:
        if not isinstance(point, dict) or type(point.get("ms")) is not int:
            return None, 0
        filtered = {"ms": point["ms"]}
        for axis, value in point.items():
            if axis in FACE_AXES:
                filtered[axis] = value
        if len(filtered) > 1:
            face_changes += 1
        face_points.append(filtered)
    if face_changes == 0:
        return None, 0
    face_points = coordinate_face_points(face_points)
    system = next((item for item in messages if item.get("role") == "system"), None)
    if not isinstance(system, dict):
        return None, 0
    old_prompt = str(system.get("content") or "")
    marker = "\n可用轴："
    axes = old_prompt.split(marker, 1)[1] if marker in old_prompt else "[]"
    try:
        axis_specs = json.loads(axes)
    except json.JSONDecodeError:
        axis_specs = []
    if not isinstance(axis_specs, list):
        axis_specs = []
    face_axis_specs = []
    for axis in axis_specs:
        if not isinstance(axis, dict) or axis.get("id") not in FACE_AXES:
            continue
        negative = axis.get("negative_semantics") or []
        positive = axis.get("positive_semantics") or []
        face_axis_specs.append(
            {
                "id": axis["id"],
                "value_range": axis.get("value_range"),
                "neutral": axis.get("neutral"),
                "negative": negative[0] if negative else "",
                "positive": positive[0] if positive else "",
            }
        )
    new_messages = [
        {"role": "system", "content": PROMPT_PREFIX + marker + compact(face_axis_specs)},
        *[item for item in messages if item.get("role") == "user"],
        {"role": "assistant", "content": compact(face_points)},
    ]
    return {"messages": new_messages}, face_changes


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    source_manifest = read_jsonl(args.source / "split_manifest.jsonl")
    manifest_by_hash = {item["record_sha256"]: item for item in source_manifest}
    counts = Counter()
    kept_total = 0
    manifest_lines: list[str] = []
    for split in ("train", "validation", "test"):
        rows = read_jsonl(args.source / f"{split}.jsonl")
        output_rows: list[str] = []
        output_manifest: list[str] = []
        for row in rows:
            old_text = compact(row)
            source_item = manifest_by_hash.get(sha256_text(old_text))
            transformed, face_changes = transform_row(row)
            if transformed is None or source_item is None:
                continue
            text = compact(transformed)
            output_rows.append(text)
            item = dict(source_item)
            item["record_sha256"] = sha256_text(text)
            output_manifest.append(compact(item))
            kept_total += 1
            counts[f"{split}:{source_item.get('source', 'unknown')}"] += 1
        (args.output / f"{split}.jsonl").write_text("\n".join(output_rows) + "\n", encoding="utf-8")
        manifest_lines.extend(output_manifest)
    (args.output / "split_manifest.jsonl").write_text(
        "\n".join(manifest_lines) + ("\n" if manifest_lines else ""),
        encoding="utf-8",
    )
    info = {
        "schema": "ag99live_architecture_comparison_dataset.v1",
        "variant": "face-focus-coordinated-compact-v4",
        "source": str(args.source.resolve()),
        "records": kept_total,
        "source_counts": dict(counts),
        "output_contract": "JSON array of 1..8 timed points with ms and face axis values",
        "coordination": "copy same-row smile and eye-opening axis values into related face events",
    }
    (args.output / "dataset_info.json").write_text(json.dumps(info, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(info, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
