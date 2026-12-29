#!/usr/bin/env bash
set -euo pipefail

archive=${1:?archive path is required}
manifest=${2:?current manifest path is required}
previous_manifest=${3:?previous manifest path is required}
commit=${4:?commit is required}
target=/home/aki/apps/astrbot/data/plugins/astrbot_plugin_ag99live_adapter
apps=/home/aki/apps
lock_file=$apps/.astrbot-deploy.lock

case "$archive" in
    "$apps"/.ag99live-deploy-*.tar) ;;
    *) echo "Unexpected AG99live archive path." >&2; exit 2 ;;
esac
case "$manifest" in
    "$apps"/.ag99live-deploy-*.manifest) ;;
    *) echo "Unexpected AG99live manifest path." >&2; exit 2 ;;
esac
case "$previous_manifest" in
    "$apps"/.ag99live-deploy-*.previous.manifest) ;;
    *) echo "Unexpected previous AG99live manifest path." >&2; exit 2 ;;
esac
case "$0" in
    "$apps"/.ag99live-deploy-*.sh) ;;
    *) echo "Unexpected AG99live deployment script path." >&2; exit 2 ;;
esac
if [[ ! "$commit" =~ ^[0-9a-f]{40}$ ]]; then
    echo "Invalid deployment commit." >&2
    exit 2
fi
if [[ ! -d "$target" ]]; then
    echo "AG99live adapter target directory is missing." >&2
    exit 2
fi

exec 9>"$lock_file"
flock 9

stage=$(mktemp -d "$apps/.ag99live-stage.XXXXXX")
cleanup() {
    rm -rf -- "$stage"
    rm -f -- "$archive" "$manifest" "$previous_manifest" "$0"
}
trap cleanup EXIT

validate_manifest() {
    local path
    while IFS= read -r path || [[ -n "$path" ]]; do
        [[ -z "$path" ]] && continue
        case "$path" in
            /*|*\\*|.|..|../*|*/../*|*/..|debug_exports|debug_exports/*|pmx_models|pmx_models/*|live2ds/*/ag99|live2ds/*/ag99/*)
                echo "Unsafe or preserved path in AG99live manifest." >&2
                return 1
                ;;
        esac
    done < "$1"
}

validate_manifest "$manifest"
validate_manifest "$previous_manifest"

tar -xf "$archive" -C "$stage" --strip-components=1
rsync -a \
    --exclude='/debug_exports/' \
    --exclude='/pmx_models/' \
    --exclude='/live2ds/*/ag99/' \
    --exclude='__pycache__/' \
    --exclude='.git/' \
    --exclude='.venv/' \
    --exclude='.pytest_cache/' \
    --exclude='.ruff_cache/' \
    --exclude='tests/' \
    --exclude='*.pyc' \
    --exclude='pytest.ini' \
    "$stage/" "$target/"

while IFS= read -r relative || [[ -n "$relative" ]]; do
    [[ -z "$relative" ]] && continue
    if ! grep -Fxq -- "$relative" "$manifest"; then
        destination=$(realpath -m -- "$target/$relative")
        case "$destination" in
            "$target"/*) ;;
            *) echo "Previous manifest path escaped the AG99live target." >&2; exit 2 ;;
        esac
        if [[ -f "$destination" || -L "$destination" ]]; then
            rm -f -- "$destination"
        fi
    fi
done < "$previous_manifest"

systemctl --user restart astrbot.service
ready=false
for attempt in $(seq 1 60); do
    if systemctl --user is-active --quiet astrbot.service; then
        http_status=$(curl -sS --max-time 2 -o /dev/null -w '%{http_code}' http://127.0.0.1:12396/ 2>/dev/null) || http_status=""
        if [[ "$http_status" == "426" || "$http_status" =~ ^[23][0-9]{2}$ ]]; then
            ready=true
            break
        fi
    fi
    sleep 2
done

if [[ "$ready" != true ]]; then
    journalctl --user -u astrbot.service -n 40 --no-pager >&2 || true
    echo "AstrBot did not become healthy after the AG99live update." >&2
    exit 1
fi

marker_tmp="$apps/.ag99live-deployed-commit.$$"
printf '%s\n' "$commit" > "$marker_tmp"
mv -f -- "$marker_tmp" "$apps/.ag99live-deployed-commit"
printf 'AG99live adapter %s is active and HTTP health check passed.\n' "$commit"
