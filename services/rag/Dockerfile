# Case Room RAG service image: the API (default command) and, with another command, the job worker
# and the maintenance scripts. Deployment: deploy/docker-compose.yml, docs/DEPLOY_DIGITALOCEAN.md.
#
#   docker build -t case-room-rag services/rag
#   docker run ... case-room-rag                                    # API on :8000
#   docker run ... case-room-rag python -m scripts.worker           # job worker
#   docker run ... case-room-rag python -m scripts.ingest_knowledge # load the knowledge library
#
# No model is in the image: embedding and rerank are NVIDIA API calls (NVIDIA_API_KEY at run time).
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1

WORKDIR /srv/rag
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev
COPY app ./app
COPY scripts ./scripts
# Entity vocabulary (resolution) and the knowledge library (guidelines, CC BY literature): synthetic or public.
COPY data/vocab ./data/vocab
COPY data/knowledge ./data/knowledge
# Validated extractions of the synthetic demo documents: the graph of a fresh deployment is built
# from them without any LLM call (scripts/load_extraction_cache.py).
COPY evals/fixtures/extraction_cache.jsonl ./evals/fixtures/extraction_cache.jsonl

RUN useradd --system --uid 10001 rag
USER rag

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4).status == 200 else 1)"]
# --proxy-headers off: the service is only reached by the web app on the private network.
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--workers", "2"]
