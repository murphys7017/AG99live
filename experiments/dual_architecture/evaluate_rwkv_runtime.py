"""Structural comparison for a fine-tuned RWKV7 runtime checkpoint.

Mirrors ``evaluate_sft.py`` so both architectures report the same fields. The
checkpoint is re-instantiated from the runtime bundled with the base model,
because released transformers builds do not register ``rwkv7``.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import torch
from safetensors.torch import load_file

from prepare_splits import _read_jsonl, _validate_timed_target


def _extract_target(text: str) -> Any:
    """Pull the first JSON array out of a free-form generation."""
    start = text.find("[")
    if start < 0:
        return None
    try:
        value, _ = json.JSONDecoder().raw_decode(text[start:])
    except json.JSONDecodeError:
        return None
    return value


def _config_from_native(native: dict[str, Any]):
    from inference.runtime import RWKV7Config  # noqa: PLC0415

    return RWKV7Config(
        vocab_size=native["vocab_size"],
        hidden_size=native["hidden_size"],
        num_hidden_layers=native["num_hidden_layers"],
        head_size=native["head_dim"],
        intermediate_size=native["intermediate_size"],
        decay_lora_rank=native["decay_low_rank_dim"],
        a_lora_rank=native["a_low_rank_dim"],
        gate_lora_rank=native["gate_low_rank_dim"],
        value_lora_rank=native["v_low_rank_dim"],
        layer_norm_epsilon=native.get("norm_eps", 1e-5),
        kernel_backend="torch",
        tie_word_embeddings=native.get("tie_word_embeddings", False),
        bos_token_id=native.get("bos_token_id"),
        eos_token_id=native.get("eos_token_id", 0),
        pad_token_id=native.get("pad_token_id", 0),
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True, help="Training config JSON.")
    parser.add_argument("--model-dir", type=Path, required=True, help="Fine-tuned output directory.")
    parser.add_argument("--base-model", type=Path, help="Base checkpoint providing the runtime package.")
    parser.add_argument("--max-samples", type=int, default=100)
    parser.add_argument("--max-new-tokens", type=int, default=512)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()

    config = json.loads(args.config.resolve().read_text(encoding="utf-8"))
    data_dir = (args.config.resolve().parent / config["data_dir"]).resolve()
    model_dir = args.model_dir.resolve()
    base_dir = (args.base_model or (args.config.resolve().parent / config["model_id"])).resolve()

    sys.path.insert(0, str(base_dir))
    from inference.runtime import RWKV7ForCausalLM  # noqa: PLC0415
    from transformers import AutoTokenizer  # noqa: PLC0415

    if not torch.cuda.is_available():
        raise RuntimeError("CUDA is required for model comparison")

    native = json.loads((model_dir / "config.json").read_text(encoding="utf-8"))
    model = RWKV7ForCausalLM(_config_from_native(native))
    state = load_file(str(model_dir / "model.safetensors"), device="cpu")
    model.load_state_dict(state, strict=True, assign=True)
    model = model.to(device="cuda", dtype=torch.bfloat16).eval()

    tokenizer = AutoTokenizer.from_pretrained(str(model_dir), trust_remote_code=False, use_fast=True)
    if tokenizer.pad_token_id is None:
        tokenizer.pad_token = tokenizer.eos_token

    rows = _read_jsonl(data_dir / "test.jsonl")[: max(0, args.max_samples)]
    results: list[dict[str, Any]] = []
    valid_json = 0
    valid_protocol = 0

    for index, row in enumerate(rows, 1):
        messages = row["messages"]
        prompt = tokenizer.apply_chat_template(
            messages[:-1], tokenize=True, add_generation_prompt=True, return_tensors="pt"
        )
        if isinstance(prompt, dict):
            prompt = prompt["input_ids"]
        prompt = prompt.to("cuda")
        with torch.inference_mode():
            generated = model.generate(
                input_ids=prompt,
                max_new_tokens=args.max_new_tokens,
                do_sample=False,
                pad_token_id=int(tokenizer.pad_token_id),
                eos_token_id=int(tokenizer.eos_token_id),
            )
        text = tokenizer.decode(generated[0, prompt.shape[1] :], skip_special_tokens=True).strip()
        target = _extract_target(text)
        protocol_error = None
        if target is not None:
            valid_json += 1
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
                "protocol_error": protocol_error,
                "reference": messages[-1]["content"],
            }
        )

    report = {
        "model_dir": str(model_dir),
        "samples": len(rows),
        "json_parse_rate": valid_json / len(rows) if rows else 0.0,
        "protocol_valid_rate": valid_protocol / len(rows) if rows else 0.0,
        "protocol": "timed array with ms and concrete axis values",
        "results": results,
    }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: report[key] for key in report if key != "results"}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
