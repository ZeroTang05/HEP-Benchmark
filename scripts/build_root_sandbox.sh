#!/usr/bin/env bash
# 构建预装 CERN ROOT (PyROOT)、root-mcp 与 DeepSeek Harness 的统一沙箱镜像。
set -euo pipefail

PROJECT_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
IMAGE_TAG="${HEP_ROOT_SANDBOX_IMAGE:-hep-root-sandbox:latest}"

HOST_ARCH="$(uname -m)"
case "$HOST_ARCH" in
  arm64|aarch64) DEFAULT_BASE="rootproject/root:6.30.02-conda" ;;
  x86_64|amd64)  DEFAULT_BASE="rootproject/root:6.30.02-ubuntu22.04" ;;
  *) echo "不支持的主机架构: $HOST_ARCH" >&2; exit 1 ;;
esac
BASE_IMAGE="${HEP_ROOT_BASE_IMAGE:-$DEFAULT_BASE}"

# 若宿主机代理指向 127.0.0.1/localhost，在 Docker 构建容器内映射为 host.docker.internal。
BUILD_PROXY="${HTTPS_PROXY:-${HTTP_PROXY:-}}"
if [[ -z "$BUILD_PROXY" ]] && [[ -x "$PROJECT_ROOT/.venv/bin/python" ]]; then
  BUILD_PROXY="$("$PROJECT_ROOT/.venv/bin/python" -c 'from urllib.request import getproxies; p=getproxies(); print(p.get("https") or p.get("http") or "")')"
fi
BUILD_PROXY="${BUILD_PROXY/127.0.0.1/host.docker.internal}"
BUILD_PROXY="${BUILD_PROXY/localhost/host.docker.internal}"

BUILD_ARGS=(--build-arg "BASE_IMAGE=$BASE_IMAGE")
if [[ -n "$BUILD_PROXY" ]]; then
  BUILD_ARGS+=(
    --build-arg "HTTP_PROXY=$BUILD_PROXY"
    --build-arg "HTTPS_PROXY=$BUILD_PROXY"
    --build-arg "NO_PROXY=localhost,127.0.0.1,pypi.tuna.tsinghua.edu.cn"
  )
fi

cd "$PROJECT_ROOT"
docker build \
  "${BUILD_ARGS[@]}" \
  -f runtime/root-sandbox/Dockerfile \
  -t "$IMAGE_TAG" \
  .
echo "镜像构建完成：$IMAGE_TAG"
