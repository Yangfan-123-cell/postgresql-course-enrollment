FROM python:3.12-slim

WORKDIR /workspace/backend

COPY pyproject.toml ./
COPY app ./app
COPY alembic.ini ./
COPY alembic ./alembic
COPY tests ./tests
COPY openapi.json ./openapi.json

RUN pip install --no-cache-dir ".[test]"

EXPOSE 8000

CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers ${API_WORKERS:-1}"]
