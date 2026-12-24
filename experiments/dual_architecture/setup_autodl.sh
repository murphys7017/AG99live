#!/usr/bin/env bash
set -Eeuo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON="${PYTHON:-/root/miniconda3/bin/python}"
VENV_DIR="${AG99LIVE_VENV_DIR:-/root/ag99live-envs/qwen3.5-2b}"
PIP_CACHE_DIR="${PIP_CACHE_DIR:-${PROJECT_ROOT}/../../.cache/pip}"

[[ -x "${PYTHON}" ]] || {
  echo "Python interpreter was not found: ${PYTHON}" >&2
  exit 1
}

mkdir -p "$(dirname "${VENV_DIR}")"
mkdir -p "${PIP_CACHE_DIR}"
export PIP_CACHE_DIR
if [[ ! -x "${VENV_DIR}/bin/python" ]]; then
  "${PYTHON}" -m venv --system-site-packages "${VENV_DIR}"
fi

"${VENV_DIR}/bin/python" -m pip install \
  --disable-pip-version-check \
  -r "${PROJECT_ROOT}/requirements-training.txt"

PYTHONNOUSERSITE=1 "${VENV_DIR}/bin/python" - <<'PY' | tee "${VENV_DIR}/environment.json"
import json
import platform
from importlib.metadata import version

import torch
import transformers
import accelerate
import peft
import fla

assert tuple(int(part) for part in transformers.__version__.split(".")[:2]) >= (
    5,
    15,
), transformers.__version__

gpu_available = torch.cuda.is_available()
if gpu_available and not torch.cuda.is_bf16_supported():
    raise RuntimeError("The selected GPU does not report bf16 support")

print(
    json.dumps(
        {
            "python": platform.python_version(),
            "torch": torch.__version__,
            "transformers": transformers.__version__,
            "accelerate": version("accelerate"),
            "peft": version("peft"),
            "bitsandbytes": version("bitsandbytes"),
            "flash-linear-attention": version("flash-linear-attention"),
            "cuda_runtime": torch.version.cuda,
            "gpu": torch.cuda.get_device_name(0) if gpu_available else None,
            "bf16": torch.cuda.is_bf16_supported() if gpu_available else None,
        },
        indent=2,
    )
)
PY

"${VENV_DIR}/bin/python" -m pip freeze --local > "${VENV_DIR}/requirements.freeze.txt"
echo "Training environment is ready at ${VENV_DIR}"
