# syntax=docker/dockerfile:1
# 豆包工作模式逆向网关 —— 多架构镜像（amd64 / arm64）
#
# 设计取舍（对齐 workbuddy2api 的部署体验）：
#   1. **零原生依赖** —— 只有 requests + websocket-client，都是纯 Python。
#      因此 amd64 / arm64 用同一份代码，不需要交叉编译、不需要 build-essential。
#   2. **多阶段** —— 构建阶段只装依赖，运行阶段只带 venv + 源码，镜像更小。
#   3. **非 root 运行** —— 固定 UID/GID 10001，与 workbuddy2api 的容器习惯一致。
#   4. **健康检查内置** —— /health 无需认证，可直接给 compose / k8s 探活。
#   5. **数据卷** —— /app/data 存凭据与模型缓存，/app/config 存可选配置。

# ---------- 构建阶段 ----------
FROM --platform=$BUILDPLATFORM python:3.12-slim AS build

ARG TARGETPLATFORM
ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build
COPY requirements.txt .
# 纯 Python 依赖：直接装进 venv，无需 gcc
RUN python -m venv /opt/venv \
 && /opt/venv/bin/pip install --upgrade pip \
 && /opt/venv/bin/pip install -r requirements.txt

# ---------- 运行阶段 ----------
FROM python:3.12-slim AS runtime

LABEL org.opencontainers.image.title="doubao-gw" \
      org.opencontainers.image.description="豆包工作模式 → OpenAI / Anthropic 三协议兼容网关" \
      org.opencontainers.image.licenses="MIT"

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/opt/venv/bin:$PATH" \
    TZ=Asia/Shanghai \
    DOUBAO_HOST=0.0.0.0 \
    DOUBAO_PORT=9090 \
    DOUBAO_EPHEMERAL=1 \
    DOUBAO_PROMPT_MODE=passthrough \
    DOUBAO_CHECKIN=1

# curl 供 HEALTHCHECK 用；tini 负责信号转发（PID 1 正确收 SIGTERM）
RUN apt-get update \
 && apt-get install -y --no-install-recommends curl tini ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && groupadd -g 10001 doubao \
 && useradd -u 10001 -g doubao -s /sbin/nologin -M doubao

COPY --from=build /opt/venv /opt/venv

WORKDIR /app
COPY --chown=doubao:doubao doubao_gw/ ./doubao_gw/
COPY --chown=doubao:doubao run.py pyproject.toml requirements.txt ./
COPY --chown=doubao:doubao docs/ ./docs/

# data（凭据/缓存）与 config（可选提示词）用卷挂载
RUN mkdir -p /app/data /app/config \
 && chown -R doubao:doubao /app

USER doubao
EXPOSE 9090
VOLUME ["/app/data", "/app/config"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD curl -fsS "http://127.0.0.1:${DOUBAO_PORT}/health" || exit 1

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["python", "-m", "doubao_gw", "--host", "0.0.0.0", "--port", "9090"]
