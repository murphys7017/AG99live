"""Check local model and dataset assets before an SSH upload."""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def _require_file(path: Path) -> None:
    if not path.is_file() or path.stat().st_size == 0:
        raise ValueError(f"missing or empty file: {path}")


def _check_model(path: Path, *, expected_shards: int) -> dict[str, object]:
    _require_file(path / "config.json")
    _require_file(path / "tokenizer.json")
    config = json.loads((path / "config.json").read_text(encoding="utf-8"))
    shards = sorted(path.glob("*.safetensors"))
    if len(shards) != expected_shards:
        raise ValueError(f"{path}: expected {expected_shards} safetensors, found {len(shards)}")
    for shard in shards:
        _require_file(shard)
    return {
        "path": str(path.resolve()),
        "model_type": config.get("model_type"),
        "architectures": config.get("architectures"),
        "shards": len(shards),
        "bytes": sum(shard.stat().st_size for shard in shards),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--dataset-dir", type=Path)
    args = parser.parse_args()

    result = {
        "qwen": _check_model(args.root / "models" / "qwen3.5-9b-base", expected_shards=4),
        "rwkv": _check_model(args.root / "models" / "rwkv7-2.9b-20260805", expected_shards=2),
    }
    wheels = sorted((args.root / "packages" / "wheels").glob("*.whl"))
    result["wheels"] = {"count": len(wheels), "bytes": sum(item.stat().st_size for item in wheels)}
    if args.dataset_dir:
        for name in ("train.jsonl", "validation.jsonl", "test.jsonl", "split_manifest.jsonl", "dataset_info.json"):
            _require_file(args.dataset_dir / name)
        result["dataset_dir"] = str(args.dataset_dir.resolve())
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
