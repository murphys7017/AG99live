"""Architecture-neutral full-parameter SFT for the AG99live timed-action task."""

from __future__ import annotations

import argparse
import inspect
import json
import shutil
from pathlib import Path
from typing import Any

import torch


class TokenizedMessages:
    def __init__(self, rows: list[dict[str, list[int]]]) -> None:
        self.rows = rows

    def __len__(self) -> int:
        return len(self.rows)

    def __getitem__(self, index: int) -> dict[str, list[int]]:
        return self.rows[index]


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as stream:
        for line_no, line in enumerate(stream, 1):
            if not line.strip():
                continue
            value = json.loads(line)
            if not isinstance(value, dict):
                raise ValueError(f"{path}:{line_no}: expected JSON object")
            rows.append(value)
    return rows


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
    full_ids = full_ids[:max_length]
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
    from transformers import AutoModelForCausalLM

    trust_remote_code = bool(config.get("trust_remote_code", True))
    common = {
        "torch_dtype": dtype,
        "trust_remote_code": trust_remote_code,
        "low_cpu_mem_usage": True,
    }
    if config.get("device_map") is not None:
        common["device_map"] = config["device_map"]
    loader = str(config.get("model_loader", "auto")).strip().lower()
    if loader in {"auto", "causal"}:
        try:
            return AutoModelForCausalLM.from_pretrained(model_id, **common)
        except (ValueError, KeyError, ImportError):
            if loader == "causal":
                raise
    if loader in {"auto", "image_text"}:
        from transformers import AutoModelForImageTextToText

        return AutoModelForImageTextToText.from_pretrained(model_id, **common)
    raise ValueError(f"unsupported model_loader: {loader}")


def _training_arguments(config: dict[str, Any], output_dir: Path):
    from transformers import TrainingArguments

    values: dict[str, Any] = {
        "output_dir": str(output_dir),
        "per_device_train_batch_size": int(config["per_device_train_batch_size"]),
        "per_device_eval_batch_size": int(config.get("per_device_eval_batch_size", 1)),
        "gradient_accumulation_steps": int(config["gradient_accumulation_steps"]),
        "learning_rate": float(config["learning_rate"]),
        "num_train_epochs": float(config["num_train_epochs"]),
        "max_steps": int(config.get("max_steps", -1)),
        "lr_scheduler_type": str(config.get("lr_scheduler_type", "cosine")),
        "weight_decay": float(config.get("weight_decay", 0.1)),
        "logging_steps": int(config.get("logging_steps", 5)),
        "save_steps": int(config.get("save_steps", 100)),
        "eval_steps": int(config.get("eval_steps", 100)),
        "save_total_limit": int(config.get("save_total_limit", 3)),
        "save_only_model": bool(config.get("save_only_model", True)),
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
    if "eval_strategy" in parameters:
        values["eval_strategy"] = "steps"
    else:
        values["evaluation_strategy"] = "steps"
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
    }
    for path in checkpoint.iterdir():
        if path.name in model_files or path.name == "model.safetensors" or (
            path.name.startswith("model-") and path.name.endswith(".safetensors")
        ):
            path.replace(output_dir / path.name)
    if (output_dir / "model.safetensors").is_file() or (output_dir / "model.safetensors.index.json").is_file():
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
    args = parser.parse_args()
    from transformers import AutoTokenizer, Trainer

    config_path = args.config.resolve()
    config = json.loads(config_path.read_text(encoding="utf-8"))
    if not isinstance(config, dict):
        raise ValueError("training config must be a JSON object")

    model_id = str(config["model_id"])
    data_dir = _resolve_path(str(config["data_dir"]), base=config_path.parent)
    output_dir = _resolve_path(str(config["output_dir"]), base=config_path.parent)
    dtype = _dtype(str(config.get("dtype", "bf16")))
    if dtype == torch.bfloat16 and not torch.cuda.is_available():
        raise RuntimeError("bf16 training requires CUDA in this experiment")
    if dtype == torch.bfloat16 and not torch.cuda.is_bf16_supported():
        raise RuntimeError("the selected GPU does not report bf16 support")

    tokenizer = AutoTokenizer.from_pretrained(
        model_id,
        trust_remote_code=bool(config.get("trust_remote_code", True)),
        use_fast=True,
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
    if bool(config.get("gradient_checkpointing", True)):
        model.gradient_checkpointing_enable()

    output_dir.mkdir(parents=True, exist_ok=True)
    trainer = Trainer(
        model=model,
        args=_training_arguments(config, output_dir),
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
    trainer.train(resume_from_checkpoint=resume or None)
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
