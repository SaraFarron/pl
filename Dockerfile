# syntax=docker/dockerfile:1

ARG PYTHON_VERSION=3.13
ARG UV_VERSION=0.11.30
ARG TAILWIND_VERSION=v4.3.5

# Build app/static/app.css. The standalone Tailwind CLI here is x64 Linux only.
FROM python:${PYTHON_VERSION}-slim AS css
ARG TAILWIND_VERSION
ADD --chmod=0755 https://github.com/tailwindlabs/tailwindcss/releases/download/${TAILWIND_VERSION}/tailwindcss-linux-x64 /usr/local/bin/tailwindcss
WORKDIR /src
COPY app/styles app/styles
COPY app/templates app/templates
# Tailwind scans module templates too, so the css stage needs them.
COPY app/modules app/modules
RUN mkdir -p app/static && tailwindcss -i app/styles/input.css -o app/static/app.css --minify

FROM ghcr.io/astral-sh/uv:${UV_VERSION} AS uv

# Install locked dependencies into /app/.venv
FROM python:${PYTHON_VERSION}-slim AS deps
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1 UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev

FROM python:${PYTHON_VERSION}-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PATH="/app/.venv/bin:$PATH"
RUN useradd --system --uid 10001 --no-create-home app
WORKDIR /app
COPY --from=deps /app/.venv /app/.venv
COPY app app
COPY --from=css /src/app/static/app.css app/static/app.css
COPY alembic.ini ./
COPY migrations migrations
COPY scripts/entrypoint.sh scripts/entrypoint.sh
USER app
EXPOSE 8000
ENTRYPOINT ["scripts/entrypoint.sh"]
