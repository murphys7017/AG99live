#!/usr/bin/env bash
set -Eeuo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="${PROJECT_ROOT}/.venv"
WHEEL_DIR="${PROJECT_ROOT}/packages/wheels"

command -v nvidia-smi >/dev/null || {
  echo "nvidia-smi is required" >&2
  exit 1
}
nvidia-smi --query-gpu=name,driver_version,memory.total --format=csv,noheader

if [[ ! -x "${VENV_DIR}/bin/python" ]]; then
  python3 -m venv --system-site-packages "${VENV_DIR}"
fi
source "${VENV_DIR}/bin/activate"

if [[ -d "${WHEEL_DIR}" ]] && compgen -G "${WHEEL_DIR}/*.whl" >/dev/null; then
  # numpy, PyYAML and regex ship as cp311 wheels that the image interpreter
  # cannot use; the base image already provides numpy and PyYAML, and regex is
  # installed only if transformers actually needs it.
  grep -vE '^(numpy|PyYAML|regex)' "${PROJECT_ROOT}/requirements-training.txt" \
    > "${PROJECT_ROOT}/requirements-wheels.txt"
  python -m pip install --no-index --find-links "${WHEEL_DIR}" \
    --no-deps -r "${PROJECT_ROOT}/requirements-wheels.txt"
  python -c "import transformers" 2>/dev/null || python -m pip install "regex>=2024"
else
  echo "Pre-downloaded wheels were not found. Falling back to the configured package index." >&2
  python -m pip install -r "${PROJECT_ROOT}/requirements-training.txt"
fi

python - <<'PY'
import torch
import transformers

assert tuple(int(part) for part in transformers.__version__.split(".")[:2]) >= (5, 15), transformers.__version__
assert torch.cuda.is_available(), "CUDA is unavailable"
assert torch.cuda.is_bf16_supported(), "The selected GPU does not report bf16 support"
print({
    "torch": torch.__version__,
    "transformers": transformers.__version__,
    "cuda_runtime": torch.version.cuda,
    "gpu": torch.cuda.get_device_name(0),
    "bf16": torch.cuda.is_bf16_supported(),
})
PY

echo "Training environment is ready at ${VENV_DIR}"
