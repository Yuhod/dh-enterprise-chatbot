FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY web ./web
COPY .streamlit ./.streamlit
COPY knowledge ./knowledge
COPY rag ./rag
COPY semantic ./semantic
COPY tests ./tests

# Seed a writable runtime metadata tree. When Docker mounts the named volume
# at this path for the first time, it copies this image content into the volume.
RUN mkdir -p /app/runtime_metadata/rag \
    && cp -a /app/knowledge /app/runtime_metadata/knowledge \
    && cp -a /app/semantic /app/runtime_metadata/semantic \
    && cp -a /app/rag/index /app/runtime_metadata/rag/index

RUN useradd --create-home --uid 10001 appuser \
    && chown -R appuser:appuser /app
USER appuser

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
