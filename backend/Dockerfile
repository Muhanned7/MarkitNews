# FinnWinn FastAPI backend for Google Cloud Run
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=8080

WORKDIR /app

# CPU-only torch first: the default PyPI wheel bundles CUDA (~2.5GB) which Cloud Run can't use.
RUN pip install --index-url https://download.pytorch.org/whl/cpu torch

COPY requirements.txt .
RUN pip install -r requirements.txt

# Bake the embedding model into the image so cold starts never download from Hugging Face.
ENV HF_HOME=/opt/hf-cache \
    EMBED_MODEL_NAME=sentence-transformers/all-MiniLM-L6-v2 \
    TOKENIZERS_PARALLELISM=false
RUN python -c "import os; from sentence_transformers import SentenceTransformer; SentenceTransformer(os.environ['EMBED_MODEL_NAME'], device='cpu')"
# Runtime: load only from the baked cache, never hit the network.
ENV HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1

COPY . .

# Create/upgrade tables (idempotent), then start the API on Cloud Run's $PORT.
# init_db failing (e.g. the free database is waking up) must not stop the API from starting.
CMD python scripts/init_db.py || echo "init_db failed - continuing"; \
    exec uvicorn main:app --host 0.0.0.0 --port ${PORT}
