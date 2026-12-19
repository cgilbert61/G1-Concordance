# G1 Concordance — Single-Container Image (Pure-Python PDF, Embedded DuckDB)
# Built from public source so the image is verifiably the code.

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    G1C_DATA_DIR=/data

WORKDIR /app

# Create non-root user
RUN useradd --create-home --shell /bin/bash concordance && \
    mkdir -p /data && chown -R concordance:concordance /data

COPY pyproject.toml README.md LICENSE ./
COPY schemas ./schemas
COPY src ./src

RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir .

USER concordance
VOLUME ["/data"]
EXPOSE 8765

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/healthz', timeout=3)" || exit 1

ENTRYPOINT ["g1-concordance"]
CMD ["console", "--host", "0.0.0.0", "--port", "8765", "--data-dir", "/data"]
