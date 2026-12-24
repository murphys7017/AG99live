#!/usr/bin/env bash
set -Eeuo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="${AG99LIVE_VENV_DIR:-/root/ag99live-envs/qwen3.5-2b}"
if [[ ! -x "${VENV_DIR}/bin/python" && -x "${PROJECT_ROOT}/.venv/bin/python" ]]; then
  VENV_DIR="${PROJECT_ROOT}/.venv"
fi
CONFIG="${CONFIG:-${PROJECT_ROOT}/qwen3_5_2b_timed_bf16_full.json}"
[[ "${CONFIG}" = /* ]] || CONFIG="${PROJECT_ROOT}/${CONFIG}"

[[ -x "${VENV_DIR}/bin/python" ]] || { echo "Run setup_autodl.sh first." >&2; exit 1; }
[[ -f "${CONFIG}" ]] || { echo "Training config is missing: ${CONFIG}" >&2; exit 1; }

DATA_DIR="$("${VENV_DIR}/bin/python" - "${CONFIG}" <<'PY'
import json
import sys
from pathlib import Path

config_path = Path(sys.argv[1]).resolve()
config = json.loads(config_path.read_text(encoding="utf-8"))
data_dir = Path(config["data_dir"])
if not data_dir.is_absolute():
    data_dir = config_path.parent / data_dir
print(data_dir.resolve())
PY
)"
[[ -f "${DATA_DIR}/dataset_info.json" && -f "${DATA_DIR}/train.jsonl" ]] || {
  echo "Prepared timed-ms dataset is missing: ${DATA_DIR}" >&2
  exit 1
}

cd "${PROJECT_ROOT}"
export TOKENIZERS_PARALLELISM=false
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
exec "${VENV_DIR}/bin/python" train_sft.py --config "${CONFIG}" "$@"
