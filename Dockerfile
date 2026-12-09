# DataSentinel AI application image. Build: docker build -t datasentinel-app .
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app

# Optional: build with --build-arg INSTALL_LLM=true to include Gemini/OpenAI/sentence-transformers.
ARG INSTALL_LLM=false
COPY requirements.txt requirements-llm.txt ./
RUN pip install -r requirements.txt && \
    if [ "$INSTALL_LLM" = "true" ]; then pip install -r requirements-llm.txt; fi

COPY . .

# Run as a non-root user; all mutable state lives under /app/var (a volume in compose).
RUN useradd --create-home --uid 10001 sentinel && mkdir -p /app/var && chown -R sentinel /app/var
USER sentinel

ENV DATABASE_URL=sqlite:////app/var/datasentinel.db \
    CHECKPOINT_DB=/app/var/checkpoints.db \
    CHROMA_PERSIST_DIR=/app/var/chroma_store \
    WORKSPACE_DIR=/app/var/workspace \
    DATA_DIR=/app/var/data

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4).status==200 else 1)"

CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000"]
