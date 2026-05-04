FROM python:3.11-slim
WORKDIR /app
RUN apt-get update && apt-get install -y curl && rm -rf /var/lib/apt/lists/*
RUN pip install uv
COPY shared/ /app/shared/
COPY services/ingestion/url/pyproject.toml .
RUN uv pip install --system .
# Install playwright chromium
RUN playwright install chromium --with-deps
COPY services/ingestion/url/ .
HEALTHCHECK --interval=30s --timeout=10s --retries=3 CMD curl -f http://localhost:8000/health || exit 1
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
