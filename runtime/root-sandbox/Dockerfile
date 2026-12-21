# HEP 统一 ROOT 工具与 Harbor 解题沙箱镜像（支持 linux/arm64 与 linux/amd64）
ARG BASE_IMAGE=rootproject/root:6.30.02-conda
FROM ${BASE_IMAGE}

USER root
ARG NODE_VERSION=v24.24.0
ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# 1. 使用内置 Python 标准库下载并安装 Node.js 24（免去 apt 慢源更新，DeepSeek Harness 要求 Node >= 24.9.0）
RUN set -eux; \
    arch="$(uname -m)"; \
    case "$arch" in \
        aarch64|arm64) node_arch="arm64" ;; \
        x86_64|amd64)  node_arch="x64" ;; \
        *) echo "Unsupported architecture: $arch" >&2; exit 1 ;; \
    esac; \
    NODE_URL="https://mirrors.tuna.tsinghua.edu.cn/nodejs-release/${NODE_VERSION}/node-${NODE_VERSION}-linux-${node_arch}.tar.xz" \
    NO_PROXY="*" python3 -c 'import os, urllib.request; opener = urllib.request.build_opener(urllib.request.ProxyHandler({})); urllib.request.install_opener(opener); urllib.request.urlretrieve(os.environ["NODE_URL"], "/tmp/node.tar.xz")'; \
    tar -xJf /tmp/node.tar.xz -C /usr/local --strip-components=1; \
    rm -f /tmp/node.tar.xz; \
    node --version; \
    npm --version

# 2. 在与 PyROOT 相同的 Python 环境中安装现成 root-mcp 与科学计算依赖
RUN set -eux; \
    NO_PROXY="*" HTTP_PROXY="" HTTPS_PROXY="" python3 -m pip install -i "${PIP_INDEX_URL}" \
        "root-mcp==0.3.2" \
        "uproot==5.7.7" \
        "awkward>=2.6,<3.0" \
        "numpy>=1.26,<3.0" \
        "scipy>=1.11" \
        "pandas>=2.1" \
        "matplotlib>=3.8" \
        "pillow>=10.0" \
        "pymupdf>=1.24"; \
    python3 -c "import ROOT, uproot, awkward, scipy, pandas, matplotlib, root_mcp, pymupdf; print('PyROOT version:', ROOT.gROOT.GetVersion())"; \
    root-mcp --help >/dev/null

# 3. 预装锁定的 DeepSeek Harness 运行时（供 Harbor 容器内 Solver 直接执行）
WORKDIR /opt/hep-runtime/deepseek-harness
COPY runtime/deepseek-harness/package.json runtime/deepseek-harness/package-lock.json ./
RUN CI=true NO_PROXY="*" HTTP_PROXY="" HTTPS_PROXY="" npm ci --omit=dev --no-audit --no-fund --ignore-scripts --registry=https://registry.npmmirror.com && node ./node_modules/@deepseek-ai/dsh-subprocess-local/scripts/ensure-spawn-helper.mjs && ./node_modules/.bin/dsh --version
COPY runtime/deepseek-harness/run_task.mjs runtime/deepseek-harness/research_services.mjs runtime/deepseek-harness/build_task_series.mjs ./
RUN node --check /opt/hep-runtime/deepseek-harness/run_task.mjs

WORKDIR /workspace
