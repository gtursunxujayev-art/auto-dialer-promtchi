FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# Built from the repo root (Railway and deploy/docker-compose.yml); only backend/ goes in.
WORKDIR /app
COPY backend/pyproject.toml backend/README.md ./
COPY backend/src ./src
COPY backend/alembic.ini ./
COPY backend/migrations ./migrations
RUN pip install --upgrade pip && pip install .

RUN useradd --create-home --uid 10001 appuser && chown -R appuser:appuser /app
USER appuser

EXPOSE 8000
# Migrations run on every start. The port is $PORT when the host sets one (Railway), else 8000.
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn --factory autodial.web.app:app_factory --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers"]
