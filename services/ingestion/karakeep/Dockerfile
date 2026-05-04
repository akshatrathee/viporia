FROM python:3.11-slim
WORKDIR /app
RUN pip install uv
COPY shared/ /app/shared/
COPY services/ingestion/karakeep/pyproject.toml .
RUN uv pip install --system .
COPY services/ingestion/karakeep/ .
HEALTHCHECK --interval=30s --timeout=10s --retries=3 CMD curl -f http://localhost:8000/health || exit 1
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
