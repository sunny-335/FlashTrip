# syntax=docker/dockerfile:1.7
# 瞬旅 FlashTrip · 前后端 + 文档站单镜像
#   stage 1  frontend : Node 22 构建 Vue3 SPA → dist
#   stage 2  deps     : uv 安装运行时依赖到 /app/.venv（不落缓存）
#   stage 3  runtime  : 干净的 python:3.12-slim，只带 .venv + 应用代码 + dist
# 镜像源由 scripts/mirror_probe.sh 探测后以 --build-arg 注入，默认 official。
#
# 体积说明：旧版直接在 uv 基础镜像里 uv sync，wheel 缓存（可达数百 MB）、
# uv 二进制、pip/setuptools 全都留在最终镜像里，导致 1GB+。改成多阶段后，
# 最终镜像只包含解释器 + .venv + 应用代码，缓存与构建工具不进最终层。

ARG APT_MIRROR=""
ARG PIP_INDEX_URL=""
ARG NPM_REGISTRY=""
ARG APP_VERSION="0.0.0"

# ---------------------------------------------------------------- frontend
FROM node:22-slim AS frontend
ARG NPM_REGISTRY
WORKDIR /web
RUN corepack enable \
 && corepack prepare pnpm@12.18.0 --activate \
 && npm config set fetch-retries 5 \
 && npm config set fetch-timeout 120000 \
 && if [ -n "$NPM_REGISTRY" ]; then npm config set registry "$NPM_REGISTRY"; fi
# 先复制清单以复用依赖缓存层
COPY frontend/package.json frontend/pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile --allow-build=esbuild --allow-build=vue-demi
COPY frontend/ ./
RUN pnpm build \
 && test -f /web/dist/index.html

# ---------------------------------------------------------------- deps
# 与 runtime 用同一基础镜像，保证 .venv 与解释器 ABI 完全一致。
# uv 通过 pip 安装：不再依赖 uv 官方镜像内部的文件路径
# （python3.12-bookworm-slim 变体的 uv 在 /usr/local/bin，distroless 变体才在 /uv，
#   写死路径会导致 COPY --from 报 "/uv": not found）。
FROM python:3.12-slim-bookworm AS deps
ARG PIP_INDEX_URL

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_CACHE=1 \
    UV_PYTHON_DOWNLOADS=never \
    PIP_DEFAULT_TIMEOUT=60 \
    PIP_RETRIES=5

RUN if [ -n "$PIP_INDEX_URL" ]; then \
      python -m pip install --no-cache-dir --disable-pip-version-check --index-url "$PIP_INDEX_URL" "uv>=0.6,<1"; \
    else \
      python -m pip install --no-cache-dir --disable-pip-version-check "uv>=0.6,<1"; \
    fi

WORKDIR /app
COPY backend/pyproject.toml backend/uv.lock ./
# --no-install-project：此时 /app/app 尚未 COPY，避免 hatchling 构建当前项目失败
# UV_NO_CACHE=1 让 wheel 缓存不落到镜像里（旧版镜像 1GB+ 的主因）
RUN if [ -n "$PIP_INDEX_URL" ]; then export UV_INDEX_URL="$PIP_INDEX_URL"; fi \
 && uv sync --frozen --no-dev --no-install-project

# ---------------------------------------------------------------- runtime
FROM python:3.12-slim-bookworm AS runtime

ARG APT_MIRROR
ARG APP_VERSION

# 仅装健康检查所需的 curl 与时区数据；随后清空 apt 索引，不进最终层
RUN if [ -n "$APT_MIRROR" ]; then \
      sed -i "s|deb.debian.org|${APT_MIRROR}|g" /etc/apt/sources.list.d/debian.sources 2>/dev/null || true; \
    fi \
 && apt-get update \
 && apt-get install -y --no-install-recommends curl ca-certificates tzdata \
 && rm -rf /var/lib/apt/lists/*

# 运行时不需要 pip / setuptools / wheel，移除可再省几十 MB（失败不阻断构建）
RUN python -m pip uninstall -y pip setuptools wheel >/dev/null 2>&1; exit 0

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    TZ=Asia/Shanghai \
    FLASHTRIP_PORT=8000 \
    FLASHTRIP_DATA_DIR=/data \
    FLASHTRIP_STATIC_DIR=/app/app/static \
    PATH="/app/.venv/bin:$PATH"

RUN groupadd --system flash \
 && useradd --system --gid flash --home-dir /app --shell /usr/sbin/nologin flash \
 && mkdir -p /app /data

WORKDIR /app

# 依赖层独立复制：业务代码变更不会触发依赖重装，构建更快、层更省。
# 属主用 --chown 在 COPY 阶段直接落定：事后 chown -R /app 会触发 overlay 的
# copy-up，把整个 .venv 复制成新的一层（实测多出 ~75MB 压缩体积）。
COPY --chown=flash:flash --from=deps /app/.venv /app/.venv
COPY --chown=flash:flash backend/ ./
# 前端构建产物注入：dist 必须在启动时存在，否则 SPA 500
COPY --chown=flash:flash --from=frontend /web/dist ./app/static
COPY --chown=flash:flash scripts/entrypoint.sh /entrypoint.sh

RUN chmod 0755 /entrypoint.sh \
 && mkdir -p /data/uploads /data/logs \
 && chown flash:flash /data

LABEL org.opencontainers.image.title="FlashTrip" \
      org.opencontainers.image.description="瞬旅 FlashTrip · AI 旅行规划" \
      org.opencontainers.image.source="https://github.com/sunny-335/FlashTrip" \
      org.opencontainers.image.version="${APP_VERSION}"

VOLUME ["/data"]
# EXPOSE 仅为元数据，实际监听端口由 FLASHTRIP_PORT 决定（默认 8000）
EXPOSE 8000

# shell form：${FLASHTRIP_PORT} 在容器运行时展开，能读到 docker run -e 的覆盖值
# 用 /health/live（存活探针，不查库）：数据库短暂不可用时容器不应被判死反复重启，
# 就绪状态由 /health/ready 交给编排系统摘流。
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD curl -fsS "http://127.0.0.1:${FLASHTRIP_PORT}/api/v1/health/live" >/dev/null || exit 1

# 保持单进程：SQLite 单写者约束，禁止 --workers > 1
ENTRYPOINT ["/entrypoint.sh"]
