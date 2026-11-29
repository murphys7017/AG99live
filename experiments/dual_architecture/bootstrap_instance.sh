#!/usr/bin/env bash
# Rebuild the AG99live training instance from scratch.
#
# Assumes the training bundle (scripts, wheels, data/) is already present at
# PROJECT_ROOT. Models are fetched from ModelScope because the AutoDL
# HuggingFace proxy measured ~0.27 MB/s while ModelScope delivers ~6 MB/s.
#
# Usage:
#   MODEL_SET=qwen2 bash bootstrap_instance.sh     # Qwen3.5 2B base
#   MODEL_SET=qwen4 bash bootstrap_instance.sh     # Qwen3.5 4B base
#   MODEL_SET=qwen24 bash bootstrap_instance.sh    # Qwen3.5 2B + 4B base
#   MODEL_SET=qwen bash bootstrap_instance.sh      # Qwen3.5 9B base
#   MODEL_SET=both bash bootstrap_instance.sh      # legacy RWKV + Qwen9B
#   MODEL_SET=none bash bootstrap_instance.sh     # environment only
set -Eeuo pipefail

PROJECT_ROOT="${PROJECT_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}"
MODEL_SET="${MODEL_SET:-rwkv}"
MS_PARALLEL="${MS_PARALLEL:-8}"
CHUNK_BYTES="${CHUNK_BYTES:-268435456}"   # 256 MiB per range request
PYTHON="${PYTHON:-/root/miniconda3/bin/python}"
SKIP_GPU_CHECK="${SKIP_GPU_CHECK:-0}"     # 1 on a no-GPU (CPU-only) instance

VENV="${PROJECT_ROOT}/.venv"
WHEELS="${PROJECT_ROOT}/packages/wheels"
MODELS="${PROJECT_ROOT}/models"

log() { printf '[bootstrap] %s\n' "$*"; }

require_gpu() {
  if [[ "${SKIP_GPU_CHECK}" == "1" ]]; then
    log "SKIP_GPU_CHECK=1: skipping nvidia-smi (CPU-only instance)"
    return 0
  fi
  command -v nvidia-smi >/dev/null || { log "nvidia-smi missing"; exit 1; }
  nvidia-smi --query-gpu=name,memory.total --format=csv,noheader
}

install_env() {
  log "installing environment at ${VENV}"
  if [[ ! -x "${VENV}/bin/python" ]]; then
    "${PYTHON}" -m venv --system-site-packages "${VENV}"
  fi
  # numpy / PyYAML / regex ship as cp311 wheels that a 3.12 interpreter rejects.
  # The base image already provides numpy and PyYAML.
  grep -vE '^(numpy|PyYAML|regex)' "${PROJECT_ROOT}/requirements-training.txt" \
    > "${PROJECT_ROOT}/requirements-wheels.txt"
  "${VENV}/bin/python" -m pip install -q --no-index --find-links "${WHEELS}" \
    --no-deps -r "${PROJECT_ROOT}/requirements-wheels.txt"
  if ! "${VENV}/bin/python" -c 'import transformers' >/dev/null 2>&1; then
    log "installing regex from the configured package index"
    "${VENV}/bin/python" -m pip install -q "regex>=2024"
  fi
  "${VENV}/bin/python" - <<'PY'
import torch, transformers
info = {
    "torch": torch.__version__,
    "transformers": transformers.__version__,
    "cuda_runtime": torch.version.cuda,
    "cuda_available": torch.cuda.is_available(),
}
if torch.cuda.is_available():
    info["gpu"] = torch.cuda.get_device_name(0)
    info["bf16"] = torch.cuda.is_bf16_supported()
else:
    info["gpu"] = "none (CPU-only instance; training needs GPU mode)"
print(info)
PY
}

model_files() {
  # $1 = ModelScope repo id; prints "<path> <bytes>" for the files we need.
  local repo="$1"
  curl -s "https://modelscope.cn/api/v1/models/${repo}/repo/files?Revision=master" \
    | "${PYTHON}" -c '
import json, sys
wanted_suffix = (".safetensors", ".json", ".jinja", ".txt")
skip = {"README.md", "NOTICE", "LICENSE", ".gitattributes"}
data = json.load(sys.stdin)["Data"]["Files"]
for item in data:
    name = item["Name"]
    if item["Type"] != "blob":
        continue
    if name in skip:
        continue
    if name.endswith(wanted_suffix):
        print(name, item["Size"])
'
}

download_file() {
  # $1 = repo, $2 = remote path, $3 = expected size, $4 = destination dir
  local repo="$1" name="$2" size="$3" dest="$4"
  local url="https://modelscope.cn/models/${repo}/resolve/master/${name}"
  local target="${dest}/${name}"
  if [[ -f "${target}" ]] && [[ "$(stat -c %s "${target}")" == "${size}" ]]; then
    log "already present: ${name}"
    return 0
  fi
  mkdir -p "${dest}"
  local parts=$(( (size + CHUNK_BYTES - 1) / CHUNK_BYTES ))
  (( parts > MS_PARALLEL )) && parts="${MS_PARALLEL}"
  local part_size=$(( (size + parts - 1) / parts ))
  local tmpdir="${dest}/.parts-${name}"
  rm -rf "${tmpdir}"; mkdir -p "${tmpdir}"
  local i
  for (( i=0; i<parts; i++ )); do
    local start=$(( i * part_size ))
    local end=$(( start + part_size - 1 ))
    (( end >= size )) && end=$(( size - 1 ))
    (
      curl -sL --retry 5 --retry-delay 2 -r "${start}-${end}" -o "${tmpdir}/part$(printf '%03d' "${i}")" "${url}"
    ) &
  done
  wait
  cat "${tmpdir}"/part* > "${target}"
  rm -rf "${tmpdir}"
  local got
  got="$(stat -c %s "${target}")"
  if [[ "${got}" != "${size}" ]]; then
    log "size mismatch for ${name}: ${got} != ${size}"
    rm -f "${target}"
    return 1
  fi
  log "fetched ${name} (${got} bytes)"
}

fetch_model() {
  local repo="$1" dir="$2"
  log "fetching ${repo} -> ${dir}"
  mkdir -p "${dir}"
  local name size rc=0
  while read -r name size; do
    [[ -z "${name}" ]] && continue
    download_file "${repo}" "${name}" "${size}" "${dir}" || rc=1
  done < <(model_files "${repo}")
  return "${rc}"
}

fetch_qwen_small_models() {
  case "${MODEL_SET}" in
    qwen2) fetch_model "Qwen/Qwen3.5-2B-Base" "${MODELS}/qwen3.5-2b-base" ;;
    qwen4) fetch_model "Qwen/Qwen3.5-4B-Base" "${MODELS}/qwen3.5-4b-base" ;;
    qwen24)
      fetch_model "Qwen/Qwen3.5-2B-Base" "${MODELS}/qwen3.5-2b-base"
      fetch_model "Qwen/Qwen3.5-4B-Base" "${MODELS}/qwen3.5-4b-base"
      ;;
    *) return 0 ;;
  esac
}

main() {
  require_gpu
  install_env
  case "${MODEL_SET}" in
    qwen2|qwen4|qwen24) fetch_qwen_small_models ;;
    rwkv) fetch_model "RWKV/RWKV7-2.9B-20260805" "${MODELS}/rwkv7-2.9b-20260805" ;;
    qwen) fetch_model "Qwen/Qwen3.5-9B-Base" "${MODELS}/qwen3.5-9b-base" ;;
    both)
      fetch_model "RWKV/RWKV7-2.9B-20260805" "${MODELS}/rwkv7-2.9b-20260805"
      fetch_model "Qwen/Qwen3.5-9B-Base" "${MODELS}/qwen3.5-9b-base"
      ;;
    none) log "skipping models" ;;
    *) log "unknown MODEL_SET=${MODEL_SET}"; exit 2 ;;
  esac
  log "done"
}

main "$@"
