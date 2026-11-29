"""Run a structural comparison on the shared held-out timed-action split."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import torch

from prepare_splits import _read_jsonl, _validate_timed_target
from train_sft import _dtype, _load_model, _resolve_path


def _extract_target(text: str, *, max_steps: int = 8) -> tuple[Any, str]:
    start = text.find("[")
    if start < 0:
        return None, "missing_array"
    decoder = json.JSONDecoder()
    cursor = start + 1
    points: list[dict[str, Any]] = []
    status = "prefix_recovered"
    while cursor < len(text):
        while cursor < len(text) and text[cursor].isspace():
            cursor += 1
        if cursor >= len(text):
            break
        if text[cursor] == "]":
            status = "closed"
            break
        if points:
            if text[cursor] != ",":
                break
            cursor += 1
            while cursor < len(text) and text[cursor].isspace():
                cursor += 1
        try:
            point, end = decoder.raw_decode(text, cursor)
        except json.JSONDecodeError:
            break
        if not isinstance(point, dict):
            break
        points.append(point)
        cursor = end
        if len(points) >= max_steps:
            probe = cursor
            while probe < len(text) and text[probe].isspace():
                probe += 1
            status = (
                "closed"
                if probe < len(text) and text[probe] == "]"
                else "step_cap"
            )
            break
    if not points:
        return None, "invalid_array"
    return points, status


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--max-samples", type=int, default=100)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()

    config_path = args.config.resolve()
    config = json.loads(config_path.read_text(encoding="utf-8"))
    data_dir = _resolve_path(str(config["data_dir"]), base=config_path.parent)
    model_id = str(config["model_id"])
    dtype = _dtype(str(config.get("dtype", "bf16")))
    if not torch.cuda.is_available():
        raise RuntimeError("CUDA is required for model comparison")

    from transformers import AutoTokenizer

    tokenizer = AutoTokenizer.from_pretrained(
        model_id,
        trust_remote_code=bool(config.get("trust_remote_code", True)),
        use_fast=True,
    )
    if tokenizer.pad_token_id is None:
        tokenizer.pad_token = tokenizer.eos_token
    model = _load_model(
        model_id,
        {
            **config,
            "model_loader": config.get("model_loader", "auto"),
            "device_map": "auto",
        },
        dtype,
    )
    model.eval()
    device = next(model.parameters()).device
    rows = _read_jsonl(data_dir / "test.jsonl")[: max(0, args.max_samples)]
    results: list[dict[str, Any]] = []
    valid_json = 0
    valid_protocol = 0
    closed_json = 0
    recovered_prefixes = 0
    step_capped = 0

    for index, row in enumerate(rows, 1):
        messages = row["messages"]
        prompt = tokenizer.apply_chat_template(
            messages[:-1], tokenize=True, add_generation_prompt=True, return_tensors="pt"
        )
        if isinstance(prompt, dict) or hasattr(prompt, "input_ids"):
            input_ids = prompt["input_ids"]
            attention_mask = prompt.get("attention_mask")
        else:
            input_ids = prompt
            attention_mask = None
        input_ids = input_ids.to(device)
        if attention_mask is not None:
            attention_mask = attention_mask.to(device)
        with torch.inference_mode():
            generated = model.generate(
                input_ids=input_ids,
                attention_mask=attention_mask,
                max_new_tokens=int(config.get("eval_max_new_tokens", 512)),
                do_sample=False,
                repetition_penalty=float(config.get("repetition_penalty", 1.0)),
                pad_token_id=tokenizer.pad_token_id,
                eos_token_id=tokenizer.eos_token_id,
            )
        text = tokenizer.decode(generated[0, input_ids.shape[1] :], skip_special_tokens=True).strip()
        target, extraction_status = _extract_target(
            text, max_steps=int(config.get("max_motion_steps", 8))
        )
        protocol_error = None
        if target is not None:
            valid_json += 1
            if extraction_status == "closed":
                closed_json += 1
            elif extraction_status == "prefix_recovered":
                recovered_prefixes += 1
            elif extraction_status == "step_cap":
                step_capped += 1
            try:
                _validate_timed_target(json.dumps(target, ensure_ascii=False), index=index)
                valid_protocol += 1
            except ValueError as exc:
                protocol_error = str(exc)
        results.append(
            {
                "index": index,
                "generated": text,
                "parsed_target": target,
                "extraction_status": extraction_status,
                "protocol_error": protocol_error,
                "reference": messages[-1]["content"],
            }
        )

    report = {
        "model_id": model_id,
        "samples": len(rows),
        "json_parse_rate": valid_json / len(rows) if rows else 0.0,
        "closed_json_rate": closed_json / len(rows) if rows else 0.0,
        "protocol_valid_rate": valid_protocol / len(rows) if rows else 0.0,
        "recovered_prefix_rate": recovered_prefixes / len(rows) if rows else 0.0,
        "step_capped_rate": step_capped / len(rows) if rows else 0.0,
        "protocol": "timed array with ms and concrete axis values",
        "results": results,
    }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: report[key] for key in report if key != "results"}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
