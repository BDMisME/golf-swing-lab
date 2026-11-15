FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_SYSTEM_PYTHON=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    libgl1 \
    libegl1 \
    libgles2 \
    libglib2.0-0 \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

WORKDIR /app

COPY pyproject.toml ./
ARG UV_TORCH_BACKEND=cpu
RUN uv pip install --no-cache --torch-backend "$UV_TORCH_BACKEND" -r pyproject.toml

COPY apps ./apps
COPY packages ./packages
COPY tests/golden ./tests/golden

EXPOSE 8000

CMD ["sh", "-c", "alembic -c apps/api/alembic.ini upgrade head && uvicorn apps.api.main:app --no-access-log --host 0.0.0.0 --port ${PORT:-8000}"]
