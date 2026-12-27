# The whole site in one image. Vercel builds it as the "api" service, and it also runs on any Docker host.
FROM node:24-slim AS web
WORKDIR /web
COPY frontend/package*.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM debian:trixie-slim AS llama
ARG TARGETARCH=amd64
ADD https://github.com/ggml-org/llama.cpp/releases/download/b13729/llama-b13729-bin-ubuntu-x64.tar.gz /amd64.tar.gz
ADD https://github.com/ggml-org/llama.cpp/releases/download/b13729/llama-b13729-bin-ubuntu-arm64.tar.gz /arm64.tar.gz
RUN mkdir /all /llama && tar xzf /${TARGETARCH}.tar.gz -C /all --strip-components=1 && cp -P /all/llama-server /all/*.so* /llama/

FROM python:3.12-slim-trixie
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 libssl3t64 && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:latest /uv /bin/uv
COPY --from=llama /llama /opt/llama
# Fails here, not in front of a visitor, if a library is missing
RUN /opt/llama/llama-server --version
WORKDIR /srv/backend
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --frozen --no-dev --no-cache
ENV LLAMA_SERVER=/opt/llama/llama-server MODELS_DIR=/srv/models PYTHONUNBUFFERED=1
# Loading the scanner once downloads its models into the image
RUN .venv/bin/python -c "from rapidocr import RapidOCR; RapidOCR()"
COPY backend/app ./app
RUN .venv/bin/python -m app.models && .venv/bin/python -m compileall -q app
COPY --from=web /web/dist /srv/web
RUN useradd -r app && mkdir /data && chown app /data
USER app
ENV HOST=0.0.0.0 PORT=8000 DATA_DIR=/data WEB_DIR=/srv/web
EXPOSE 8000
CMD [".venv/bin/python", "-m", "app"]
