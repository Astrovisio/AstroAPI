FROM python:3.10-slim

RUN apt-get update
RUN apt-get install -y --no-install-recommends build-essential gcc

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

WORKDIR /app

COPY uv.lock pyproject.toml /app/

RUN uv sync --frozen --no-cache

COPY . /app

ENV PYTHONPATH=/app

# Host, port and log level come from API_HOST / API_PORT / API_LOG_LEVEL.
CMD ["uv", "run", "api/main.py"]
