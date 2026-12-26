# syntax=docker/dockerfile:1
# Node builds the website (served at /app) and stays out of the image. The pages' Tailwind
# stylesheet is committed (app/static/css/app.css).
FROM node:24-slim AS website
WORKDIR /website
COPY frontend/package.json frontend/package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci --ignore-scripts
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim AS builder
COPY --from=ghcr.io/astral-sh/uv:0.9.26 /uv /bin/
ENV UV_PYTHON_DOWNLOADS=0 UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
WORKDIR /app
# Production dependencies only, exactly as locked.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --frozen --no-dev

FROM python:3.12-slim
RUN useradd --create-home --uid 10001 waystack \
    && mkdir /data && chown waystack /data
WORKDIR /app
COPY --from=builder /app/.venv /app/.venv
COPY --chown=waystack --exclude=frontend . /app
COPY --chown=waystack --from=website /website/dist /app/frontend/dist
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1 DATABASE_URL=sqlite:////data/waystack.db
USER waystack
VOLUME /data
EXPOSE 8000
# The app migrates its database to the latest revision at startup (D11).
CMD ["fastapi", "run", "app/main.py", "--host", "0.0.0.0", "--port", "8000"]
