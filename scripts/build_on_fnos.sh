#!/bin/bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

VERSION="${VERSION:-$(grep -E '^version[[:space:]]*=' manifest | head -1 | sed 's/.*=//;s/[[:space:]]//g')}"
[ -n "$VERSION" ] || { echo "ERROR: 无法从 manifest 读取 version"; exit 1; }

GH_PROXY="${GH_PROXY:-}"
BUILD_PROXY="${BUILD_PROXY:-}"
BUILD_CACHE_DIR="${BUILD_CACHE_DIR:-/tmp/v2rayn-fn-cache}"
LOCAL_BIN_DIR="${LOCAL_BIN_DIR:-}"
REUSE_EXISTING_UPSTREAM="${REUSE_EXISTING_UPSTREAM:-0}"
DOTNET_IMAGE="${DOTNET_IMAGE:-mcr.microsoft.com/dotnet/sdk:10.0}"
NODE_IMAGE="${NODE_IMAGE:-node:22-bookworm}"
V2RAYN_REF="${V2RAYN_REF:-master}"
WEBUI_REF="${WEBUI_REF:-main}"
V2RAYN_WEBAPI_TAG="${V2RAYN_WEBAPI_TAG:-}"
V2RAYN_WEBAPI_FALLBACK_TAG="${V2RAYN_WEBAPI_FALLBACK_TAG:-8.0.6}"

FNPACK_VERSION="1.2.1"
FNPACK_SHA256="72d2a4095da676b64510b023731a227b369d80f8079bc45ff8a2f802ec0480c1"
FNPACK_BIN="/tmp/fnpack"

WORK_DIR="/tmp/v2rayn-fn-build"
trap 'rm -rf "$WORK_DIR"' EXIT

gh_url() {
    local url="$1"
    if [ -n "$GH_PROXY" ]; then
        local prefix="${GH_PROXY%/}/"
        echo "${prefix}${url}"
    else
        echo "$url"
    fi
}

echo "=== [1/7] 环境预检 ==="
for cmd in docker curl python3 tar; do
    command -v "$cmd" >/dev/null 2>&1 || { echo "ERROR: 缺少必要命令: $cmd"; exit 1; }
done
if ! docker info >/dev/null 2>&1; then
    echo "ERROR: 当前用户无权访问 Docker，请将当前用户加入 docker 组或使用 sudo bash scripts/build_on_fnos.sh 运行"
    exit 1
fi

rm -rf "$WORK_DIR"
mkdir -p "$WORK_DIR" "$BUILD_CACHE_DIR/nuget" "$BUILD_CACHE_DIR/npm" "$BUILD_CACHE_DIR/downloads"

DOCKER_NET_ARGS=(--network host)
if [ -n "$BUILD_PROXY" ]; then
    DOCKER_NET_ARGS+=(
        -e "HTTP_PROXY=$BUILD_PROXY"
        -e "HTTPS_PROXY=$BUILD_PROXY"
        -e "ALL_PROXY=$BUILD_PROXY"
        -e "http_proxy=$BUILD_PROXY"
        -e "https_proxy=$BUILD_PROXY"
        -e "all_proxy=$BUILD_PROXY"
    )
fi

echo "=== [2/7] 下载并编译 2dust/v2rayN (${V2RAYN_REF}, v2rayN.WebAPI, Debian 12 / glibc 2.36) ==="
if [ "$REUSE_EXISTING_UPSTREAM" = "1" ] && [ -x "$ROOT/app/server/v2rayN.WebAPI" ]; then
    echo "复用已有产物: $ROOT/app/server/v2rayN.WebAPI"
else
    V2RAYN_TAR="$WORK_DIR/v2rayN.tar.gz"
    curl -fL --retry 3 -o "$V2RAYN_TAR" "$(gh_url "https://github.com/2dust/v2rayN/archive/refs/heads/${V2RAYN_REF}.tar.gz")"
    mkdir -p "$WORK_DIR/v2rayN-src"
    tar -xzf "$V2RAYN_TAR" -C "$WORK_DIR/v2rayN-src" --strip-components=1

    rm -rf "$ROOT/app/server"
    mkdir -p "$ROOT/app/server"
    docker run --rm \
        "${DOCKER_NET_ARGS[@]}" \
        -u "$(id -u):$(id -g)" \
        -e HOME=/tmp \
        -e DOTNET_CLI_HOME=/tmp \
        -e NUGET_PACKAGES=/cache/nuget \
        -v "$BUILD_CACHE_DIR/nuget:/cache/nuget" \
        -v "$WORK_DIR/v2rayN-src:/src" \
        -v "$ROOT/app/server:/out" \
        "$DOTNET_IMAGE" \
        dotnet publish /src/v2rayN/v2rayN.WebAPI/v2rayN.WebAPI.csproj \
            -c Release \
            -r linux-x64 \
            --self-contained true \
            -p:RestoreDisableParallel=true \
            -p:WebVersion="$VERSION" \
            -o /out

    chmod +x "$ROOT/app/server/v2rayN.WebAPI"
    if command -v objdump >/dev/null 2>&1; then
        if objdump -T "$ROOT/app/server/v2rayN.WebAPI" | grep -E 'GLIBC_2\.(3[789]|4[0-9])'; then
            echo "ERROR: v2rayN.WebAPI 依赖了高于 glibc 2.36 的符号，与飞牛 OS 不兼容"
            exit 1
        fi
    elif command -v ldd >/dev/null 2>&1; then
        ldd "$ROOT/app/server/v2rayN.WebAPI" || true
    fi
fi

echo "=== [3/7] 提取上游代理内核与 geo 资源 (${V2RAYN_WEBAPI_TAG:-auto-latest}) ==="
if [ "$REUSE_EXISTING_UPSTREAM" = "1" ] && [ -x "$ROOT/app/server/bin/sing_box/sing-box" ]; then
    echo "复用已有核心目录: $ROOT/app/server/bin"
elif [ -n "$LOCAL_BIN_DIR" ] && [ -d "$LOCAL_BIN_DIR" ]; then
    echo "从本地目录复制核心与 geo 资源: $LOCAL_BIN_DIR"
    mkdir -p "$ROOT/app/server/bin"
    cp -rL "${LOCAL_BIN_DIR}/." "$ROOT/app/server/bin/"
    find "$ROOT/app/server/bin" -type f -exec chmod +x {} + 2>/dev/null || true
else
    if [ -n "$V2RAYN_WEBAPI_TAG" ]; then
        RAW_ASSET_URL="https://github.com/2dust/v2rayN/releases/download/${V2RAYN_WEBAPI_TAG}/v2rayN-linux-64-WebAPI.zip"
    else
        RAW_ASSET_URL="$(V2RAYN_WEBAPI_FALLBACK_TAG="$V2RAYN_WEBAPI_FALLBACK_TAG" python3 - <<'PY'
import json, os, urllib.request
fallback = f"https://github.com/2dust/v2rayN/releases/download/{os.environ['V2RAYN_WEBAPI_FALLBACK_TAG']}/v2rayN-linux-64-WebAPI.zip"
headers = {"User-Agent": "v2rayn-fn-build"}
gh_token = os.environ.get("GH_TOKEN", "").strip()
if gh_token:
    headers["Authorization"] = f"Bearer {gh_token}"
try:
    req = urllib.request.Request(
        "https://api.github.com/repos/2dust/v2rayN/releases?per_page=10",
        headers=headers,
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        releases = json.loads(resp.read().decode("utf-8"))
    for rel in releases:
        for asset in rel.get("assets", []):
            if asset.get("name") == "v2rayN-linux-64-WebAPI.zip":
                print(asset["browser_download_url"])
                raise SystemExit(0)
except Exception:
    pass
print(fallback)
PY
        )"
    fi
    echo "Upstream WebAPI asset URL: ${RAW_ASSET_URL}"
    CACHE_KEY="$(echo "$RAW_ASSET_URL" | sed 's|.*/download/||; s|/|_|g')"
    CACHED_ZIP="$BUILD_CACHE_DIR/downloads/${CACHE_KEY}"
    NEED_DOWNLOAD=1
    if [ -s "$CACHED_ZIP" ]; then
        if python3 - "$CACHED_ZIP" <<'PY' >/dev/null 2>&1
import sys, zipfile
with zipfile.ZipFile(sys.argv[1]) as zf:
    assert zf.namelist()
PY
        then
            echo "复用缓存压缩包: $CACHED_ZIP"
            NEED_DOWNLOAD=0
        else
            rm -f "$CACHED_ZIP"
        fi
    fi
    if [ "$NEED_DOWNLOAD" -eq 1 ]; then
        TMP_ZIP="$WORK_DIR/webapi.zip.tmp"
        curl -fL --retry 3 -o "$TMP_ZIP" "$(gh_url "${RAW_ASSET_URL}")"
        mv "$TMP_ZIP" "$CACHED_ZIP"
    fi
    python3 - "$CACHED_ZIP" "$ROOT/app/server/bin" <<'PY'
import pathlib, shutil, sys, zipfile

zip_path = pathlib.Path(sys.argv[1])
out_dir = pathlib.Path(sys.argv[2])
out_dir.mkdir(parents=True, exist_ok=True)

with zipfile.ZipFile(zip_path) as zf:
    matched = 0
    for info in zf.infolist():
        if info.is_dir():
            continue
        parts = pathlib.PurePosixPath(info.filename).parts
        if "bin" not in parts:
            continue
        idx = parts.index("bin")
        rel = pathlib.Path(*parts[idx + 1 :])
        if not rel.parts:
            continue
        target = out_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        with zf.open(info) as src, open(target, "wb") as dst:
            shutil.copyfileobj(src, dst)
        matched += 1

if matched == 0:
    raise SystemExit("ERROR: 未在 v2rayN-linux-64-WebAPI.zip 中找到 bin/ 目录")
print(f"Extracted {matched} files into {out_dir}")
PY
    find "$ROOT/app/server/bin" -type f -exec chmod +x {} + 2>/dev/null || true
fi

echo "=== [4/7] 下载并构建 2dust/v2rayN-WebUI (${WEBUI_REF}) ==="
if [ "$REUSE_EXISTING_UPSTREAM" = "1" ] && [ -f "$ROOT/app/webui/index.html" ]; then
    echo "复用已有前端产物: $ROOT/app/webui"
else
    WEBUI_TAR="$WORK_DIR/webui.tar.gz"
    curl -fL --retry 3 -o "$WEBUI_TAR" "$(gh_url "https://github.com/2dust/v2rayN-WebUI/archive/refs/heads/${WEBUI_REF}.tar.gz")"
    mkdir -p "$WORK_DIR/webui-src"
    tar -xzf "$WEBUI_TAR" -C "$WORK_DIR/webui-src" --strip-components=1

    docker run --rm \
        "${DOCKER_NET_ARGS[@]}" \
        -u "$(id -u):$(id -g)" \
        -e HOME=/tmp \
        -e npm_config_cache=/cache/npm \
        -v "$BUILD_CACHE_DIR/npm:/cache/npm" \
        -v "$WORK_DIR/webui-src:/ui" \
        -w /ui \
        "$NODE_IMAGE" \
        sh -c "npm ci && npm run build"

    rm -rf "$ROOT/app/webui"
    mkdir -p "$ROOT/app/webui"
    cp -r "$WORK_DIR/webui-src/dist/." "$ROOT/app/webui/"
    [ -f "$ROOT/app/webui/index.html" ] || { echo "ERROR: app/webui/index.html 缺失"; exit 1; }
fi

echo "=== [5/7] 准备 fnpack (${FNPACK_VERSION}) ==="
NEED_FNPACK=1
if [ -x "$FNPACK_BIN" ]; then
    if echo "${FNPACK_SHA256}  ${FNPACK_BIN}" | sha256sum -c - >/dev/null 2>&1; then
        NEED_FNPACK=0
    fi
fi
if [ "$NEED_FNPACK" -eq 1 ]; then
    curl -fsSL -o "$FNPACK_BIN" "https://static2.fnnas.com/fnpack/fnpack-${FNPACK_VERSION}-linux-amd64"
    echo "${FNPACK_SHA256}  ${FNPACK_BIN}" | sha256sum -c -
    chmod +x "$FNPACK_BIN"
fi

echo "=== [6/7] 校验项目文件与图标 ==="
chmod +x "$ROOT"/cmd/* "$ROOT/app/web_proxy.py" "$ROOT/app/tun_manager.py" "$ROOT"/scripts/*.py "$ROOT"/scripts/*.sh
python3 "$ROOT/scripts/gen_icon.py"
python3 "$ROOT/scripts/verify_package.py"

echo "=== [7/7] 打包 .fpk ==="
set_ui_type() {
    python3 - "$ROOT/app/ui/config" "$1" <<'PY'
import json, pathlib, sys
p = pathlib.Path(sys.argv[1])
data = json.loads(p.read_text(encoding="utf-8"))
data[".url"]["v2rayn-fn.Application"]["type"] = sys.argv[2]
p.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
PY
}

find "$ROOT" -type l -not -path "$ROOT/.git/*" -delete 2>/dev/null || true

set_ui_type "url"
rm -f "$ROOT/v2rayn-fn.fpk"
"$FNPACK_BIN" build -d "$ROOT"
URL_FPK="$ROOT/v2rayn-fn-${VERSION}-x86_64.fpk"
mv "$ROOT/v2rayn-fn.fpk" "$URL_FPK"

set_ui_type "iframe"
rm -f "$ROOT/v2rayn-fn.fpk"
"$FNPACK_BIN" build -d "$ROOT"
IFRAME_FPK="$ROOT/v2rayn-fn-${VERSION}-iframe-x86_64.fpk"
mv "$ROOT/v2rayn-fn.fpk" "$IFRAME_FPK"

set_ui_type "url"

echo ""
echo "✅ 构建完成："
echo "  - 浏览器新标签页版（推荐）: $URL_FPK"
echo "  - 桌面内嵌窗口版:           $IFRAME_FPK"
echo ""
echo "可通过飞牛【应用中心 -> 手动安装】上传，或直接执行以下命令安装："
echo "  sudo appcenter-cli install-fpk \"$URL_FPK\""
