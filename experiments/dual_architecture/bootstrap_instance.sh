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
SKIP_GPU_CHECK="${SKIP_GPU_CHECK:-0}"     # 1 to skip GPU inventory

VENV="${AG99LIVE_VENV_DIR:-/root/ag99live-envs/qwen3.5-2b}"
MODELS="${PROJECT_ROOT}/models"

log() { printf '[bootstrap] %s\n' "$*"; }

require_gpu() {
  if [[ "${SKIP_GPU_CHECK}" == "1" ]]; then
    log "SKIP_GPU_CHECK=1: skipping GPU inventory"
    return 0
  fi
  if command -v nvidia-smi >/dev/null && nvidia-smi --query-gpu=name,memory.total --format=csv,noheader; then
    return 0
  fi
  log "GPU is not attached or inventory is unavailable; continuing without GPU"
}

install_env() {
  log "installing environment at ${VENV}"
  PYTHON="${PYTHON}" AG99LIVE_VENV_DIR="${VENV}" bash "${PROJECT_ROOT}/setup_autodl.sh"
}

model_files() {
  # $1 = ModelScope repo id; prints "<path> <bytes> <sha256>" for each file.
  local repo="$1"
  curl -fsSL --retry 5 --retry-all-errors --retry-delay 2 --connect-timeout 30 \
    --max-time 120 \
    "https://modelscope.cn/api/v1/models/${repo}/repo/files?Revision=master" \
    | "${PYTHON}" -c '
import json, sys
wanted_suffix = (".safetensors", ".json", ".jinja", ".txt")
skip = {"README.md", "NOTICE", "LICENSE", ".gitattributes"}
data = json.load(sys.stdin)["Data"]["Files"]
count = 0
for item in data:
    name = item["Name"]
    if item["Type"] != "blob":
        continue
    if name in skip:
        continue
    if name.endswith(wanted_suffix):
        digest = item.get("Sha256")
        if not digest:
            raise SystemExit(f"missing ModelScope SHA256 for {name}")
        print(name, item["Size"], digest)
        count += 1
if count == 0:
    raise SystemExit("ModelScope returned no downloadable model files")
'
}

download_file() {
  # $1 = repo, $2 = remote path, $3 = size, $4 = sha256, $5 = destination dir
  local repo="$1" name="$2" size="$3" sha="$4" dest="$5"
  local url="https://modelscope.cn/models/${repo}/resolve/master/${name}"
  local target="${dest}/${name}"
  local partial="${target}.incomplete"
  local tail_file="${partial}.resume"
  local got offset status expected_tail

  if [[ -f "${target}" ]]; then
    got="$(stat -c %s "${target}")"
    if [[ "${got}" == "${size}" ]] && [[ "$(sha256sum "${target}" | cut -d' ' -f1)" == "${sha}" ]]; then
      log "already present and verified: ${name}"
      return 0
    fi
    log "existing file failed size or SHA256 check: ${target}"
    return 1
  fi

  mkdir -p "${dest}"

  if [[ -f "${partial}" ]]; then
    offset="$(stat -c %s "${partial}")"
    if (( offset > size )); then
      log "partial file is larger than expected: ${partial}"
      return 1
    fi
    if (( offset == size )); then
      got="$(sha256sum "${partial}" | cut -d' ' -f1)"
      if [[ "${got}" != "${sha}" ]]; then
        log "completed partial has the wrong SHA256: ${partial}"
        return 1
      fi
      mv "${partial}" "${target}"
      log "verified resumed file: ${name}"
      return 0
    fi
    if (( offset > 0 )); then
      log "resuming ${name} at byte ${offset}"
      rm -f "${tail_file}"
      status="$(curl -fsSL --retry 5 --retry-all-errors --retry-delay 2 \
        --connect-timeout 30 --max-time 3600 --speed-limit 2048 --speed-time 120 \
        -r "${offset}-$((size - 1))" -o "${tail_file}" -w '%{http_code}' "${url}")"
      expected_tail=$((size - offset))
      got="$(stat -c %s "${tail_file}")"
      if [[ "${status}" != "206" ]] || [[ "${got}" != "${expected_tail}" ]]; then
        log "resume range mismatch for ${name}: HTTP ${status}, bytes ${got}, expected ${expected_tail}"
        return 1
      fi
      cat "${tail_file}" >> "${partial}"
      rm -f "${tail_file}"
      got="$(stat -c %s "${partial}")"
      if [[ "${got}" != "${size}" ]] || [[ "$(sha256sum "${partial}" | cut -d' ' -f1)" != "${sha}" ]]; then
        log "resumed file failed size or SHA256 check: ${name}"
        return 1
      fi
      mv "${partial}" "${target}"
      log "resumed and verified ${name} (${got} bytes)"
      return 0
    fi
  fi

  local parts=$(( (size + CHUNK_BYTES - 1) / CHUNK_BYTES ))
  (( parts > MS_PARALLEL )) && parts="${MS_PARALLEL}"
  local part_size=$(( (size + parts - 1) / parts ))
  local tmpdir="${dest}/.parts-${name}"
  rm -rf "${tmpdir}"
  mkdir -p "${tmpdir}"
  local i start end part pid failed=0
  local -a pids=()
  for (( i=0; i<parts; i++ )); do
    start=$(( i * part_size ))
    end=$(( start + part_size - 1 ))
    (( end >= size )) && end=$(( size - 1 ))
    part="${tmpdir}/part$(printf '%03d' "${i}")"
    (
      curl -fsSL --retry 5 --retry-all-errors --retry-delay 2 \
        --connect-timeout 30 --max-time 1800 --speed-limit 2048 --speed-time 120 \
        -r "${start}-${end}" -o "${part}" "${url}"
      [[ "$(stat -c %s "${part}")" == "$((end - start + 1))" ]]
    ) &
    pids+=("$!")
  done
  for pid in "${pids[@]}"; do
    wait "${pid}" || failed=1
  done
  if (( failed )); then
    log "one or more range requests failed for ${name}"
    return 1
  fi
  cat "${tmpdir}"/part* > "${partial}"
  rm -rf "${tmpdir}"
  got="$(stat -c %s "${partial}")"
  if [[ "${got}" != "${size}" ]] || [[ "$(sha256sum "${partial}" | cut -d' ' -f1)" != "${sha}" ]]; then
    log "download failed size or SHA256 check for ${name}: ${got} bytes"
    return 1
  fi
  mv "${partial}" "${target}"
  log "fetched ${name} (${got} bytes)"
}

fetch_model() {
  local repo="$1" dir="$2"
  log "fetching ${repo} -> ${dir}"
  mkdir -p "${dir}"
  local name size sha rc=0
  while read -r name size sha; do
    [[ -z "${name}" ]] && continue
    download_file "${repo}" "${name}" "${size}" "${sha}" "${dir}" || rc=1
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
