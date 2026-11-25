"""Full-parameter SFT for RWKV7 checkpoints that ship their own HF runtime.

Released transformers builds do not register ``rwkv7`` yet, so this trainer uses
the runtime bundled with the checkpoint (``inference.runtime``) instead of
``AutoModelForCausalLM``. Tokenization, label masking and the timed-action
contract stay identical to ``train_sft.py`` so both experiments remain
comparable.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from pathlib import Path

import torch
from safetensors.torch import save_file

from train_sft import (
    MessagesCollator,
    _dtype,
    _resolve_path,
    _tokenize_split,
)


def _import_runtime(model_dir: Path):
    sys.path.insert(0, str(model_dir))
    from inference.model_loader import load_model_and_tokenizer  # noqa: PLC0415

    return load_model_and_tokenizer


def _collate_rows(rows, pad_token_id: int) -> dict[str, torch.Tensor]:
    collator = MessagesCollator(pad_token_id)
    return collator(rows)


def _build_optimizer(model: torch.nn.Module, config: dict) -> tuple[torch.optim.Optimizer, str]:
    lr = float(config["learning_rate"])
    weight_decay = float(config.get("weight_decay", 0.1))
    kind = str(config.get("optim", "adamw_bnb_8bit"))
    named_params = [(name, param) for name, param in model.named_parameters() if param.requires_grad]
    if bool(config.get("weight_decay_matrices_only", True)):
        decay = [param for _, param in named_params if param.ndim >= 2]
        no_decay = [param for _, param in named_params if param.ndim < 2]
        param_groups = [
            {"params": decay, "weight_decay": weight_decay},
            {"params": no_decay, "weight_decay": 0.0},
        ]
    else:
        param_groups = [{"params": [param for _, param in named_params], "weight_decay": weight_decay}]
    if "bnb" in kind:
        try:
            import bitsandbytes as bnb  # noqa: PLC0415

            return (
                bnb.optim.AdamW8bit(param_groups, lr=lr, betas=(0.9, 0.95)),
                "adamw_bnb_8bit",
            )
        except Exception as exc:  # pragma: no cover - depends on the image
            print(f"bitsandbytes unavailable ({exc}); falling back to torch AdamW", file=sys.stderr)
    return (
        torch.optim.AdamW(param_groups, lr=lr, betas=(0.9, 0.95)),
        "adamw_torch",
    )


def _evaluate(model, rows, pad_token_id: int, device: str) -> float:
    model.eval()
    losses: list[float] = []
    with torch.inference_mode():
        for row in rows:
            batch = _collate_rows([row], pad_token_id)
            batch = {key: value.to(device) for key, value in batch.items()}
            out = model(
                input_ids=batch["input_ids"],
                attention_mask=batch["attention_mask"],
                labels=batch["labels"],
            )
            losses.append(float(out.loss.detach()))
    model.train()
    return sum(losses) / len(losses) if losses else float("nan")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--max-steps", type=int, default=0, help="Override total optimizer steps.")
    parser.add_argument("--random-init", action="store_true", help="Smoke-test with untrained weights.")
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()

    config_path = args.config.resolve()
    config = json.loads(config_path.read_text(encoding="utf-8"))
    model_dir = _resolve_path(str(config["model_id"]), base=config_path.parent)
    data_dir = _resolve_path(str(config["data_dir"]), base=config_path.parent)
    output_dir = args.output_dir or _resolve_path(str(config["output_dir"]), base=config_path.parent)
    output_dir.mkdir(parents=True, exist_ok=True)

    device = "cuda"
    dtype = _dtype(str(config.get("dtype", "bf16")))
    if not torch.cuda.is_available():
        raise RuntimeError("CUDA is required")
    if dtype is torch.bfloat16 and not torch.cuda.is_bf16_supported():
        raise RuntimeError("the GPU does not report bf16 support")

    load_model_and_tokenizer = _import_runtime(model_dir)
    if args.random_init:
        sys.path.insert(0, str(model_dir))
        from inference.runtime import RWKV7Config, RWKV7ForCausalLM  # noqa: PLC0415

        native = json.loads((model_dir / "config.json").read_text(encoding="utf-8"))
        cfg = RWKV7Config(
            vocab_size=native["vocab_size"],
            hidden_size=native["hidden_size"],
            num_hidden_layers=native["num_hidden_layers"],
            head_size=native["head_dim"],
            intermediate_size=native["intermediate_size"],
            decay_lora_rank=native["decay_low_rank_dim"],
            a_lora_rank=native["a_low_rank_dim"],
            gate_lora_rank=native["gate_low_rank_dim"],
            value_lora_rank=native["v_low_rank_dim"],
            use_cache=False,
            kernel_backend="torch",
            eos_token_id=native.get("eos_token_id", 0),
            pad_token_id=native.get("pad_token_id", 0),
        )
        model = RWKV7ForCausalLM(cfg).to(device=device, dtype=dtype)
        from transformers import AutoTokenizer  # noqa: PLC0415

        tokenizer = AutoTokenizer.from_pretrained(str(model_dir), trust_remote_code=False, use_fast=True)
    else:
        model, tokenizer = load_model_and_tokenizer(
            str(model_dir), device=device, dtype=dtype, backend="torch", state_dtype="float32"
        )
    model.config.use_cache = False
    if bool(config.get("gradient_checkpointing", True)):
        enable_checkpointing = getattr(model, "gradient_checkpointing_enable", None)
        if enable_checkpointing is None:
            print("gradient checkpointing is not supported by the RWKV runtime", file=sys.stderr)
        else:
            try:
                enable_checkpointing()
            except Exception as exc:  # pragma: no cover - runtime-dependent
                print(f"gradient checkpointing unavailable ({exc}); continuing without it", file=sys.stderr)
    model.train()

    if tokenizer.pad_token_id is None:
        tokenizer.pad_token = tokenizer.eos_token
    tokenizer.padding_side = "right"
    pad_token_id = int(tokenizer.pad_token_id)

    max_length = int(config.get("max_length", 4096))
    train_rows = _tokenize_split(tokenizer, data_dir / "train.jsonl", max_length).rows
    val_rows = _tokenize_split(tokenizer, data_dir / "validation.jsonl", max_length).rows
    print(f"rows: train={len(train_rows)} validation={len(val_rows)}", flush=True)

    batch_size = int(config["per_device_train_batch_size"])
    grad_accum = int(config["gradient_accumulation_steps"])
    epochs = float(config["num_train_epochs"])
    steps_per_epoch = max(1, math.ceil(len(train_rows) / (batch_size * grad_accum)))
    total_steps = args.max_steps or int(round(steps_per_epoch * epochs))
    warmup_steps = int(total_steps * float(config.get("warmup_ratio", 0.05)))
    eval_steps = int(config.get("eval_steps", 50))
    logging_steps = int(config.get("logging_steps", 5))
    seed = int(config.get("seed", 20261125))
    torch.manual_seed(seed)

    optimizer, optim_name = _build_optimizer(model, config)

    from transformers.optimization import get_cosine_schedule_with_warmup  # noqa: PLC0415

    scheduler = get_cosine_schedule_with_warmup(optimizer, warmup_steps, max(1, total_steps))

    history: list[dict[str, float]] = []
    step = 0
    started = time.time()
    order = torch.randperm(len(train_rows), generator=torch.Generator().manual_seed(seed)).tolist()
    cursor = 0
    optimizer.zero_grad(set_to_none=True)
    while step < total_steps:
        micro_losses: list[float] = []
        for _ in range(grad_accum):
            if cursor >= len(order):
                cursor = 0
            batch_rows = [train_rows[order[(cursor + i) % len(order)]] for i in range(batch_size)]
            cursor += batch_size
            batch = _collate_rows(batch_rows, pad_token_id)
            batch = {key: value.to(device) for key, value in batch.items()}
            with torch.autocast(device_type="cuda", dtype=dtype):
                out = model(
                    input_ids=batch["input_ids"],
                    attention_mask=batch["attention_mask"],
                    labels=batch["labels"],
                )
                loss = out.loss / grad_accum
            loss.backward()
            micro_losses.append(float(loss.detach()) * grad_accum)
        torch.nn.utils.clip_grad_norm_(
            [p for p in model.parameters() if p.grad is not None], 1.0
        )
        optimizer.step()
        scheduler.step()
        optimizer.zero_grad(set_to_none=True)
        step += 1
        train_loss = sum(micro_losses) / len(micro_losses)
        if step % logging_steps == 0 or step == 1:
            elapsed = time.time() - started
            print(
                json.dumps(
                    {
                        "step": step,
                        "total_steps": total_steps,
                        "loss": round(train_loss, 4),
                        "lr": f"{scheduler.get_last_lr()[0]:.3e}",
                        "elapsed_s": round(elapsed, 1),
                    }
                ),
                flush=True,
            )
            history.append({"step": step, "loss": train_loss})
        if eval_steps and step % eval_steps == 0:
            val_loss = _evaluate(model, val_rows, pad_token_id, device)
            print(json.dumps({"step": step, "eval_loss": round(val_loss, 4)}), flush=True)
            history.append({"step": step, "eval_loss": val_loss})

    final_val = _evaluate(model, val_rows, pad_token_id, device)
    print(json.dumps({"final_eval_loss": round(final_val, 4)}), flush=True)

    state = {key: value.detach().to("cpu", dtype=torch.bfloat16).contiguous() for key, value in model.state_dict().items()}
    save_file(state, str(output_dir / "model.safetensors"))
    (output_dir / "config.json").write_text(
        (model_dir / "config.json").read_text(encoding="utf-8"), encoding="utf-8"
    )
    tokenizer.save_pretrained(str(output_dir))
    summary = {
        "model_id": str(model_dir),
        "data_dir": str(data_dir),
        "optimizer": optim_name,
        "steps": step,
        "train_rows": len(train_rows),
        "validation_rows": len(val_rows),
        "final_validation_loss": final_val,
        "history": history,
        "config": config,
        "elapsed_seconds": round(time.time() - started, 1),
    }
    (output_dir / "training_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"saved to {output_dir}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
