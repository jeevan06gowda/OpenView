# ES Doctor - generic Elasticsearch diagnostics web app.
#
# The image contains NO environment-specific data. At runtime, mount a
# clusters.yaml file and (optionally) point ESDOCTOR_CONFIG at it. The same
# image then works for any Elasticsearch environment.

FROM python:3.12-slim

# Keep Python lean and predictable inside containers.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    ESDOCTOR_CONFIG=/config/clusters.yaml

WORKDIR /app

# Install dependencies first to maximise Docker layer caching.
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Copy the application source.
COPY . .

# Run as a non-root user for safety.
RUN useradd --create-home --uid 10001 esdoctor \
    && mkdir -p /config \
    && chown -R esdoctor:esdoctor /app /config
USER esdoctor

EXPOSE 8000

# Basic container healthcheck hitting the liveness endpoint.
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz').status==200 else 1)"

CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000"]
