#!/usr/bin/env bash
set -Eeuo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="${PROJECT_ROOT}/.venv"
CONFIG="${PROJECT_ROOT}/rwkv7_2_9b_full.json"

[[ -x "${VENV_DIR}/bin/python" ]] || { echo "Run setup_autodl.sh first." >&2; exit 1; }
[[ -f "${PROJECT_ROOT}/data/architecture-comparison-v3/train.jsonl" ]] || {
  echo "Prepared dataset is missing." >&2
  exit 1
}

cd "${PROJECT_ROOT}"
export TOKENIZERS_PARALLELISM=false
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
exec "${VENV_DIR}/bin/python" train_sft.py --config "${CONFIG}" "$@"
