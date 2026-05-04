FROM python:3.11-slim
WORKDIR /app
RUN apt-get update && apt-get install -y curl && rm -rf /var/lib/apt/lists/*
RUN pip install uv
COPY shared/ /app/shared/
COPY services/telegram/pyproject.toml .
RUN uv pip install --system .
COPY services/telegram/ .
EXPOSE 8443
HEALTHCHECK --interval=30s --timeout=10s --retries=3 CMD curl -f http://localhost:8443/health || exit 1
CMD ["python", "main.py"]
