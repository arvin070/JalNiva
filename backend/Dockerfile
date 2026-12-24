# Backend image (dev and prod share it; compose overrides the command for reload).
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH" \
    NUMBA_CACHE_DIR=/tmp/numba-cache

# The rasterio/pyogrio wheels bundle GDAL but link against the system libexpat.
# M29/M30: Tesseract OCR (English, Tamil), poppler (PDF page rendering for OCR) and the
# Noto fonts (Tamil letter PDFs). All open source and run locally.
RUN apt-get update && apt-get install -y --no-install-recommends libexpat1 \
        tesseract-ocr tesseract-ocr-eng tesseract-ocr-tam poppler-utils fonts-noto-core \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.5 /uv /usr/local/bin/uv
WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project --no-dev

COPY . .
# /data/storage holds uploaded and downloaded datasets (a named volume in compose).
RUN useradd --create-home --uid 1000 app && mkdir -p /data/storage \
    && chown -R app /app /data/storage
USER app

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
