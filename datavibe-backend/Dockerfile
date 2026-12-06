# syntax=docker/dockerfile:1.4
FROM python:3.12-slim-bookworm

# OCI image metadata — passed from CI (.github/workflows/docker-release.yml).
# Read with: podman inspect <img> --format '{{index .Labels "org.opencontainers.image.version"}}'
ARG VERSION=dev
ARG REVISION=unknown
ARG CREATED=
LABEL org.opencontainers.image.title="datavibe-backend" \
      org.opencontainers.image.source="https://github.com/YS-Insight/datavibe-backend" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}" \
      org.opencontainers.image.created="${CREATED}"

WORKDIR /app

COPY private-packages.txt .
COPY scripts/ ./scripts/

RUN apt-get update && apt-get install -y git

# 使用 --mount=type=secret 挂载 secret
RUN --mount=type=secret,id=repo_token \
    pip install --no-cache-dir uv \
    && REPO_READ_TOKEN=$(cat /run/secrets/repo_token) bash scripts/install_private.sh \
    && apt-get remove -y git \
    && apt-get autoremove -y \
    && rm -rf /var/lib/apt/lists/* \
    && rm -rf scripts/

COPY pyproject.toml uv.lock ./
RUN pip install --no-cache-dir uv \
    && uv sync --frozen --no-dev

COPY src/ ./src/

ENV PYTHONPATH=/app/src
ENV TZ=Asia/Shanghai
ENV PYTHONUNBUFFERED=1

EXPOSE 8001

CMD ["uvicorn", "src.main:app", "--host", "0.0.0.0", "--port", "8001"]