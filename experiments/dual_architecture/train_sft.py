"""SFT for the AG99live timed-action task with full or QLoRA fine-tuning."""

from __future__ import annotations

import argparse
import inspect
import json
import math
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any

import torch

from prepare_splits import TIMED_TRAINING_PROTOCOL, _read_jsonl, _validate_record


class TokenizedMessages:
    def __init__(self, rows: list[dict[str, list[int]]]) -> None:
        self.rows = rows

    def __len__(self) -> int:
        return len(self.rows)

    def __getitem__(self, index: int) -> dict[str, list[int]]:
        return self.rows[index]


def _resolve_path(value: str, *, base: Path) -> Path:
    path = Path(value).expanduser()
    return path if path.is_absolute() else (base / path).resolve()


def _dtype(name: str) -> torch.dtype:
    normalized = name.strip().lower()
    if normalized in {"bf16", "bfloat16"}:
        return torch.bfloat16
    if normalized in {"fp16", "float16"}:
        return torch.float16
    if normalized in {"fp32", "float32"}:
        return torch.float32
    raise ValueError(f"unsupported dtype: {name}")


def _as_token_ids(value: Any) -> list[int]:
    """Normalize a chat-template result to a plain token id list.

    Some tokenizers return a ``BatchEncoding`` instead of a list even when no
    tensors were requested, so both shapes are accepted here.
    """
    if isinstance(value, dict):
        value = value["input_ids"]
    elif hasattr(value, "input_ids"):
        value = value.input_ids
    if isinstance(value, list) and value and isinstance(value[0], list):
        value = value[0]
    if not isinstance(value, list):
        raise TypeError("tokenizer chat template must return token ID lists")
    return [int(item) for item in value]


def _tokenize_messages(tokenizer, messages: list[dict[str, str]], max_length: int) -> dict[str, list[int]]:
    if len(messages) < 2 or messages[-1].get("role") != "assistant":
        raise ValueError("each record must end with an assistant message")
    prompt_ids = _as_token_ids(
        tokenizer.apply_chat_template(messages[:-1], tokenize=True, add_generation_prompt=True)
    )
    full_ids = _as_token_ids(
        tokenizer.apply_chat_template(messages, tokenize=True, add_generation_prompt=False)
    )
    common = 0
    for prompt_token, full_token in zip(prompt_ids, full_ids):
        if prompt_token != full_token:
            break
        common += 1
    if common == 0:
        raise ValueError("chat template did not produce a shared prompt prefix")

    eos_id = tokenizer.eos_token_id
    if eos_id is not None and (not full_ids or full_ids[-1] != eos_id):
        full_ids.append(int(eos_id))
    if len(full_ids) > max_length:
        raise ValueError(
            f"record token length {len(full_ids)} exceeds max_length={max_length}; "
            "increase max_length so the assistant target is not truncated"
        )
    labels = [-100] * min(common, len(full_ids))
    labels.extend(full_ids[len(labels) :])
    if not any(label != -100 for label in labels):
        raise ValueError("max_length removed the assistant target")
    return {
        "input_ids": [int(value) for value in full_ids],
        "attention_mask": [1] * len(full_ids),
        "labels": [int(value) for value in labels],
    }


def _tokenize_split(tokenizer, path: Path, max_length: int) -> TokenizedMessages:
    rows = _read_jsonl(path)
    encoded: list[dict[str, list[int]]] = []
    for index, row in enumerate(rows, 1):
        messages = row.get("messages")
        if not isinstance(messages, list):
            raise ValueError(f"{path}:{index}: messages is missing")
        encoded.append(_tokenize_messages(tokenizer, messages, max_length))
    if not encoded:
        raise ValueError(f"{path}: dataset split is empty")
    return TokenizedMessages(encoded)


def _validate_training_dataset(data_dir: Path) -> None:
    """Verify that preparation produced the canonical timed-ms dataset."""

    info_path = data_dir / "dataset_info.json"
    if not info_path.is_file():
        raise ValueError(f"{data_dir}: dataset_info.json is missing")
    info = json.loads(info_path.read_text(encoding="utf-8"))
    if not isinstance(info, dict):
        raise ValueError(f"{info_path}: dataset_info.json must be an object")
    protocol = info.get("protocol")
    if protocol != TIMED_TRAINING_PROTOCOL:
        raise ValueError(
            f"{data_dir}: expected prepared protocol {TIMED_TRAINING_PROTOCOL!r}, "
            f"got {protocol!r}; run prepare_splits.py to normalize historical data"
        )
    output_contract = str(info.get("output_contract") or "").lower()
    if "timed" not in output_contract or "ms" not in output_contract:
        raise ValueError(f"{data_dir}: dataset output contract is not timed-ms")
    for split in ("train", "validation", "test"):
        path = data_dir / f"{split}.jsonl"
        if not path.is_file():
            if split == "test":
                continue
            raise ValueError(f"{path}: required dataset split is missing")
        for index, row in enumerate(_read_jsonl(path), 1):
            _validate_record(row, index=index)


class MessagesCollator:
    def __init__(self, pad_token_id: int) -> None:
        self.pad_token_id = pad_token_id

    def __call__(self, features: list[dict[str, list[int]]]) -> dict[str, torch.Tensor]:
        width = max(len(item["input_ids"]) for item in features)
        input_ids = []
        attention_mask = []
        labels = []
        for item in features:
            missing = width - len(item["input_ids"])
            input_ids.append(item["input_ids"] + [self.pad_token_id] * missing)
            attention_mask.append(item["attention_mask"] + [0] * missing)
            labels.append(item["labels"] + [-100] * missing)
        return {
            "input_ids": torch.tensor(input_ids, dtype=torch.long),
            "attention_mask": torch.tensor(attention_mask, dtype=torch.long),
            "labels": torch.tensor(labels, dtype=torch.long),
        }


def _load_model(model_id: str, config: dict[str, Any], dtype: torch.dtype):
    quantization_method = str(config.get("quantization_method", "none")).lower()

    trust_remote_code = bool(config.get("trust_remote_code", True))
    common = {
        "torch_dtype": dtype,
        "trust_remote_code": trust_remote_code,
        "low_cpu_mem_usage": True,
    }
    if config.get("device_map") is not None:
        common["device_map"] = config["device_map"]
    if quantization_method != "none":
        if not torch.cuda.is_available():
            raise RuntimeError("quantized QLoRA training requires CUDA")
        from transformers import BitsAndBytesConfig

        if quantization_method == "4bit":
            common["quantization_config"] = BitsAndBytesConfig(
                load_in_4bit=True,
                bnb_4bit_quant_type=str(config.get("bnb_4bit_quant_type", "nf4")),
                bnb_4bit_use_double_quant=bool(
                    config.get("bnb_4bit_use_double_quant", True)
                ),
                bnb_4bit_compute_dtype=dtype,
            )
        elif quantization_method == "8bit":
            common["quantization_config"] = BitsAndBytesConfig(load_in_8bit=True)
        else:
            raise ValueError(f"unsupported quantization_method: {quantization_method}")
        common.setdefault("device_map", {"": torch.cuda.current_device()})

    loader = str(config.get("model_loader", "auto")).strip().lower()
    if loader == "causal":
        from transformers import AutoModelForCausalLM

        return AutoModelForCausalLM.from_pretrained(model_id, **common)
    if loader in {"auto", "image_text"}:
        from transformers import AutoModelForImageTextToText

        return AutoModelForImageTextToText.from_pretrained(model_id, **common)
    if loader == "multimodal":
        from transformers import AutoModelForMultimodalLM

        return AutoModelForMultimodalLM.from_pretrained(model_id, **common)
    raise ValueError(f"unsupported model_loader: {loader}")


def _prepare_finetuning_model(model, config: dict[str, Any]):
    method = str(config.get("finetuning_method", "full")).lower()
    use_gradient_checkpointing = bool(config.get("gradient_checkpointing", True))
    if method == "full":
        if use_gradient_checkpointing:
            model.gradient_checkpointing_enable()
        return model
    if method != "qlora":
        raise ValueError(f"unsupported finetuning_method: {method}")

    from peft import LoraConfig, get_peft_model, prepare_model_for_kbit_training

    prepare_parameters = inspect.signature(
        prepare_model_for_kbit_training
    ).parameters
    prepare_kwargs: dict[str, Any] = {}
    if "use_gradient_checkpointing" in prepare_parameters:
        prepare_kwargs["use_gradient_checkpointing"] = use_gradient_checkpointing
    if "gradient_checkpointing_kwargs" in prepare_parameters:
        prepare_kwargs["gradient_checkpointing_kwargs"] = {"use_reentrant": False}
    model = prepare_model_for_kbit_training(model, **prepare_kwargs)
    lora = config.get("lora")
    if not isinstance(lora, dict):
        raise ValueError("QLoRA config must include a lora object")
    model = get_peft_model(
        model,
        LoraConfig(
            r=int(lora.get("r", 16)),
            lora_alpha=int(lora.get("alpha", 32)),
            lora_dropout=float(lora.get("dropout", 0.05)),
            bias="none",
            target_modules=str(lora["target_modules"]),
        ),
    )
    model.print_trainable_parameters()
    return model


def _training_arguments(
    config: dict[str, Any],
    output_dir: Path,
    *,
    benchmark_steps: int | None = None,
):
    from transformers import TrainingArguments

    benchmark = benchmark_steps is not None
    values: dict[str, Any] = {
        "output_dir": str(output_dir),
        "per_device_train_batch_size": int(config["per_device_train_batch_size"]),
        "per_device_eval_batch_size": int(config.get("per_device_eval_batch_size", 1)),
        "gradient_accumulation_steps": int(config["gradient_accumulation_steps"]),
        "learning_rate": float(config["learning_rate"]),
        "num_train_epochs": float(config["num_train_epochs"]),
        "max_steps": benchmark_steps or int(config.get("max_steps", -1)),
        "lr_scheduler_type": str(config.get("lr_scheduler_type", "cosine")),
        "weight_decay": float(config.get("weight_decay", 0.1)),
        "logging_steps": int(config.get("logging_steps", 5)),
        "save_steps": int(config.get("save_steps", 100)),
        "eval_steps": int(config.get("eval_steps", 100)),
        "save_total_limit": int(config.get("save_total_limit", 3)),
        "save_only_model": bool(config.get("save_only_model", True)),
        "save_strategy": "no" if benchmark else str(config.get("save_strategy", "epoch")),
        "bf16": str(config.get("dtype", "bf16")).lower() in {"bf16", "bfloat16"},
        "fp16": str(config.get("dtype", "bf16")).lower() in {"fp16", "float16"},
        "gradient_checkpointing": bool(config.get("gradient_checkpointing", True)),
        "optim": str(config.get("optim", "adamw_bnb_8bit")),
        "report_to": [],
        "remove_unused_columns": False,
        "seed": int(config.get("seed", 20261125)),
        "dataloader_num_workers": int(config.get("dataloader_num_workers", 2)),
    }
    parameters = inspect.signature(TrainingArguments.__init__).parameters
    if "warmup_ratio" in parameters:
        values["warmup_ratio"] = float(config.get("warmup_ratio", 0.05))
    if "gradient_checkpointing_kwargs" in parameters:
        values["gradient_checkpointing_kwargs"] = {"use_reentrant": False}
    if "eval_strategy" in parameters:
        values["eval_strategy"] = (
            "no"
            if benchmark
            else str(config.get("eval_strategy", "epoch"))
        )
    else:
        values["evaluation_strategy"] = (
            "no"
            if benchmark
            else str(config.get("eval_strategy", "epoch"))
        )
    return TrainingArguments(**values)


def _promote_final_checkpoint(output_dir: Path) -> bool:
    """Move the final Trainer checkpoint into the requested output directory.

    Trainer writes a final ``checkpoint-N`` even when ``save_steps`` is larger
    than the run. Copying the full model a second time can exhaust a small data
    disk, so promote the already-written files in place.
    """
    checkpoints = [
        path
        for path in output_dir.glob("checkpoint-*")
        if path.is_dir() and path.name.removeprefix("checkpoint-").isdigit()
    ]
    if not checkpoints:
        return False
    checkpoint = max(checkpoints, key=lambda path: int(path.name.removeprefix("checkpoint-")))
    model_files = {
        "config.json",
        "generation_config.json",
        "tokenizer.json",
        "tokenizer_config.json",
        "chat_template.jinja",
        "preprocessor_config.json",
        "vocab.json",
        "merges.txt",
        "model.safetensors.index.json",
        "adapter_config.json",
    }
    for path in checkpoint.iterdir():
        if path.name in model_files or path.name == "model.safetensors" or (
            path.name.startswith("model-") and path.name.endswith(".safetensors")
        ) or path.name == "adapter_model.safetensors":
            path.replace(output_dir / path.name)
    if (
        (output_dir / "model.safetensors").is_file()
        or (output_dir / "model.safetensors.index.json").is_file()
        or (output_dir / "adapter_model.safetensors").is_file()
    ):
        for path in checkpoint.iterdir():
            path.unlink()
        checkpoint.rmdir()
        return True
    return False


def _preserve_local_remote_code(model_id: str, output_dir: Path, config: dict[str, Any]) -> None:
    """Keep local custom model modules beside a saved checkpoint."""
    if not bool(config.get("trust_remote_code", True)):
        return
    model_path = Path(model_id).expanduser()
    if not model_path.is_dir():
        return
    for module_path in model_path.glob("*.py"):
        shutil.copy2(module_path, output_dir / module_path.name)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--model-dir", type=Path)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument(
        "--benchmark-steps",
        type=int,
        help="Run a short, non-saving throughput benchmark instead of the configured training",
    )
    args = parser.parse_args()
    from transformers import AutoTokenizer, Trainer

    config_path = args.config.resolve()
    config = json.loads(config_path.read_text(encoding="utf-8"))
    if not isinstance(config, dict):
        raise ValueError("training config must be a JSON object")
    if args.benchmark_steps is not None and args.benchmark_steps < 1:
        raise ValueError("--benchmark-steps must be positive")
    config_protocol = config.get("protocol")
    if config_protocol not in (None, TIMED_TRAINING_PROTOCOL):
        raise ValueError(
            f"unsupported training protocol: {config_protocol!r}; "
            f"expected {TIMED_TRAINING_PROTOCOL!r}"
        )

    model_id = str(args.model_dir or config["model_id"])
    data_dir = _resolve_path(str(config["data_dir"]), base=config_path.parent)
    output_dir = _resolve_path(
        str(args.output_dir or config["output_dir"]),
        base=config_path.parent,
    )
    _validate_training_dataset(data_dir)
    dtype = _dtype(str(config.get("dtype", "bf16")))
    if dtype == torch.bfloat16 and not torch.cuda.is_available():
        raise RuntimeError("bf16 training requires CUDA in this experiment")
    if dtype == torch.bfloat16 and not torch.cuda.is_bf16_supported():
        raise RuntimeError("the selected GPU does not report bf16 support")

    setup_started = time.perf_counter()
    tokenizer = AutoTokenizer.from_pretrained(
        model_id,
        trust_remote_code=bool(config.get("trust_remote_code", True)),
        use_fast=True,
        local_files_only=True,
    )
    if tokenizer.pad_token_id is None:
        if tokenizer.eos_token_id is None:
            raise ValueError("tokenizer has neither pad_token_id nor eos_token_id")
        tokenizer.pad_token = tokenizer.eos_token
    tokenizer.padding_side = "right"

    max_length = int(config.get("max_length", 4096))
    train_dataset = _tokenize_split(tokenizer, data_dir / "train.jsonl", max_length)
    eval_dataset = _tokenize_split(tokenizer, data_dir / "validation.jsonl", max_length)
    test_path = data_dir / "test.jsonl"
    test_dataset = _tokenize_split(tokenizer, test_path, max_length) if test_path.is_file() else None

    model = _load_model(model_id, config, dtype)
    if getattr(model.config, "use_cache", False):
        model.config.use_cache = False
    model = _prepare_finetuning_model(model, config)

    if args.benchmark_steps is None:
        output_dir.mkdir(parents=True, exist_ok=True)
    benchmark_temp = (
        tempfile.TemporaryDirectory(prefix="ag99live-qwen35-benchmark-")
        if args.benchmark_steps is not None
        else None
    )
    training_output_dir = (
        Path(benchmark_temp.name) if benchmark_temp is not None else output_dir
    )
    setup_seconds = time.perf_counter() - setup_started
    trainer = Trainer(
        model=model,
        args=_training_arguments(
            config,
            training_output_dir,
            benchmark_steps=args.benchmark_steps,
        ),
        train_dataset=train_dataset,
        eval_dataset=eval_dataset,
        data_collator=MessagesCollator(int(tokenizer.pad_token_id)),
        **(
            {"processing_class": tokenizer}
            if "processing_class" in inspect.signature(Trainer.__init__).parameters
            else {"tokenizer": tokenizer}
        ),
    )
    resume = config.get("resume_from_checkpoint")
    train_result = trainer.train(resume_from_checkpoint=resume or None)
    if args.benchmark_steps is not None:
        batch_size = int(config["per_device_train_batch_size"])
        accumulation = int(config["gradient_accumulation_steps"])
        epochs = float(config["num_train_epochs"])
        full_steps = math.ceil(
            len(train_dataset) / (batch_size * accumulation) * epochs
        )
        seconds_per_step = 1.0 / max(
            float(train_result.metrics.get("train_steps_per_second", 0.0)),
            1e-9,
        )
        validation_steps = math.ceil(
            len(eval_dataset)
            / int(config.get("per_device_eval_batch_size", 1))
        )
        test_steps = (
            math.ceil(
                len(test_dataset)
                / int(config.get("per_device_eval_batch_size", 1))
            )
            if test_dataset is not None
            else 0
        )
        raw_train_seconds = full_steps * seconds_per_step
        raw_eval_seconds = (validation_steps + test_steps) * seconds_per_step * 0.35
        raw_total_seconds = setup_seconds + raw_train_seconds + raw_eval_seconds + 45
        conservative_total_seconds = raw_total_seconds * 1.25
        train_tokens = sum(len(row["input_ids"]) for row in train_dataset.rows)
        report = {
            "benchmark_steps": args.benchmark_steps,
            "benchmark_runtime_seconds": train_result.metrics.get("train_runtime"),
            "benchmark_steps_per_second": train_result.metrics.get(
                "train_steps_per_second"
            ),
            "setup_seconds": round(setup_seconds, 1),
            "train_records": len(train_dataset),
            "train_tokens": train_tokens,
            "mean_train_tokens": round(train_tokens / len(train_dataset), 1),
            "max_length": max(len(row["input_ids"]) for row in train_dataset.rows),
            "estimated_train_steps": full_steps,
            "estimated_train_seconds": round(raw_train_seconds),
            "estimated_validation_and_test_seconds": round(raw_eval_seconds),
            "estimated_total_seconds": round(raw_total_seconds),
            "conservative_total_seconds": round(conservative_total_seconds),
        }
        print("BENCHMARK_JSON=" + json.dumps(report, ensure_ascii=False))
        if benchmark_temp is not None:
            benchmark_temp.cleanup()
        return 0

    if not _promote_final_checkpoint(output_dir):
        trainer.save_model(output_dir)
    tokenizer.save_pretrained(output_dir)
    _preserve_local_remote_code(model_id, output_dir, config)
    if test_dataset is not None:
        metrics = trainer.evaluate(eval_dataset=test_dataset, metric_key_prefix="test")
        (output_dir / "test_metrics.json").write_text(
            json.dumps(metrics, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    (output_dir / "training_config.json").write_text(
        json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
