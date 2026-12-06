#!/usr/bin/env bash

set -e

MODE=${1:-dev}  # dev 或 export
TOKEN=${REPO_READ_TOKEN:-}

# 安装目标：有 VIRTUAL_ENV 走 venv，否则装系统 Python（兼容旧调用）。
# 同一组 flags 同时给 uv pip show / uv pip install 用，确保版本检查和安装一致。
UV_TARGET_FLAGS=()
[ -n "${VIRTUAL_ENV:-}" ] || UV_TARGET_FLAGS=(--system)

# 临时文件存储URL映射
MAPPING_FILE=$(mktemp)
trap 'rm -f "$MAPPING_FILE"' EXIT

# 读取git config中的URL替换配置并存储到临时文件
git config --get-regexp 'url.*.insteadOf' 2>/dev/null | while IFS= read -r config_line; do
    if [[ -n "$config_line" ]]; then
        # 解析配置行，格式：url.replacement_url.insteadof original_url
        if echo "$config_line" | grep -q '^url\..*\.insteadof '; then
            # 提取replacement_url和original_url
            replacement_url=$(echo "$config_line" | sed 's/^url\.\(.*\)\.insteadof .*/\1/')
            original_url=$(echo "$config_line" | sed 's/^url\..*\.insteadof \(.*\)/\1/')
            echo "${original_url}|${replacement_url}" >> "$MAPPING_FILE"
        fi
    fi
done

# 函数：根据映射替换SSH URL
replace_ssh_url() {
    local repo_path="$1"
    local ssh_url="git@github.com:${repo_path}"

    if [ -f "$MAPPING_FILE" ]; then
        while IFS='|' read -r original_pattern replacement; do
            if [ -n "$original_pattern" ] && [ -n "$replacement" ]; then
                if [[ "$ssh_url" == "$original_pattern"* ]]; then
                    local suffix="${ssh_url#"$original_pattern"}"
                    local new_url="${replacement}${suffix}"
                    new_url=$(echo "$new_url" | sed 's|:|/|')
                    echo "$new_url"
                    return
                fi
            fi
        done < "$MAPPING_FILE"
    fi

    local default_url
    default_url=$(echo "$ssh_url" | sed 's|:|/|')
    echo "$default_url"
}

PY_CHECK_CACHE_KEYS=()
PY_CHECK_CACHE_VALUES=()

cache_get() {
    local lookup="$1"
    local i
    for i in "${!PY_CHECK_CACHE_KEYS[@]}"; do
        if [ "${PY_CHECK_CACHE_KEYS[$i]}" = "$lookup" ]; then
            echo "${PY_CHECK_CACHE_VALUES[$i]}"
            return 0
        fi
    done
    return 1
}

cache_set() {
    PY_CHECK_CACHE_KEYS+=("$1")
    PY_CHECK_CACHE_VALUES+=("$2")
}

# 处理私有包列表
while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in
        ''|'#'*) continue ;;
    esac

    REPO_WITH_TAG=$line
    EGG_NAME=$(echo "$REPO_WITH_TAG" | sed -n 's/.*#egg=\([^&]*\).*/\1/p')
    if [ -z "$EGG_NAME" ]; then
        REPO_NO_FRAGMENT=$(echo "$REPO_WITH_TAG" | sed 's/#.*$//')
        REPO_PATH_FALLBACK=$(echo "$REPO_NO_FRAGMENT" | sed 's/@.*$//')
        EGG_NAME=$(basename "$REPO_PATH_FALLBACK" .git)
    fi
    TAG_NAME=$(echo "$REPO_WITH_TAG" | sed 's/^[^@]*@//' | sed 's/#.*$//')
    EXPECTED_VERSION=$(echo "$TAG_NAME" | sed 's/^v//')

    if [ "$MODE" = "export" ]; then
        URL="git+https://\${REPO_READ_TOKEN}@github.com/${REPO_WITH_TAG}"
        echo "$URL"
    else
        if [ -n "$EXPECTED_VERSION" ]; then
            # Expected `uv pip show` format: a human-readable line `Version: <version>`.
            INSTALLED_VERSION=$(uv pip show "${UV_TARGET_FLAGS[@]}" "$EGG_NAME" 2>/dev/null | sed -n 's/^Version: //p')
            if [ -n "$INSTALLED_VERSION" ] && [ "$INSTALLED_VERSION" = "$EXPECTED_VERSION" ]; then
                echo "Skipping ${EGG_NAME}; version ${INSTALLED_VERSION} already installed." >&2
                continue
            fi
        fi
        if [ -n "$TAG_NAME" ]; then
            REPO_PATH_FOR_MATCH=$(echo "$REPO_WITH_TAG" | sed 's/@.*$//' | sed 's/#.*$//')
            CHECK_KEY="${EGG_NAME}|${TAG_NAME}|${REPO_PATH_FOR_MATCH}"
            if CHECK_OK=$(cache_get "$CHECK_KEY"); then
                :
            elif uv run python - "$EGG_NAME" "$TAG_NAME" "$REPO_PATH_FOR_MATCH" <<'PY'
import json
import sys

name = sys.argv[1]
tag = sys.argv[2]
repo_path = sys.argv[3]

try:
    import importlib.metadata as md
except ImportError:
    import importlib_metadata as md

try:
    dist = md.distribution(name)
except md.PackageNotFoundError:
    sys.exit(1)

direct_url = dist.read_text("direct_url.json")
if not direct_url:
    sys.exit(1)

data = json.loads(direct_url)
vcs_info = data.get("vcs_info", {})
requested = vcs_info.get("requested_revision")
url = data.get("url", "")

if requested == tag and repo_path and repo_path in url:
    sys.exit(0)
sys.exit(1)
PY
            then
                CHECK_OK=1
                cache_set "$CHECK_KEY" "$CHECK_OK"
            else
                CHECK_OK=0
                cache_set "$CHECK_KEY" "$CHECK_OK"
            fi
            if [ "$CHECK_OK" = "1" ]; then
                echo "Skipping ${EGG_NAME}; VCS tag ${TAG_NAME} already installed." >&2
                continue
            fi
        fi

        if [ -n "$TOKEN" ]; then
            URL="git+https://${TOKEN}@github.com/${REPO_WITH_TAG}"
            echo "Installing git+https://***@github.com/${REPO_WITH_TAG} using token..." >&2
            uv pip install "${UV_TARGET_FLAGS[@]}" "$URL"
        else
            REPO_PATH=$(echo "$REPO_WITH_TAG" | sed 's/@.*$//' | sed 's/#.*$//')
            MAPPED_SSH_URL=$(replace_ssh_url "$REPO_PATH")

            case "$REPO_WITH_TAG" in
                *@*)
                    TAG_AND_PARAMS=$(echo "$REPO_WITH_TAG" | sed 's/^[^@]*@//')
                    MAPPED_REPO_WITH_TAG="${MAPPED_SSH_URL}@${TAG_AND_PARAMS}"
                    ;;
                *)
                    MAPPED_REPO_WITH_TAG="$MAPPED_SSH_URL"
                    ;;
            esac

            URL="git+ssh://${MAPPED_REPO_WITH_TAG}"
            echo "Installing $URL using SSH (mapped)..." >&2
            uv pip install "${UV_TARGET_FLAGS[@]}" "$URL"
        fi
    fi
done < private-packages.txt
