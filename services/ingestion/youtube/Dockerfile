FROM python:3.11-slim
WORKDIR /app
RUN apt-get update && apt-get install -y ffmpeg curl && rm -rf /var/lib/apt/lists/*
RUN pip install uv
COPY shared/ /app/shared/
COPY services/ingestion/youtube/pyproject.toml .
RUN uv pip install --system --extra-index-url https://download.pytorch.org/whl/cpu .
COPY services/ingestion/youtube/ .
HEALTHCHECK --interval=30s --timeout=10s --retries=3 CMD curl -f http://localhost:8000/health || exit 1
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
