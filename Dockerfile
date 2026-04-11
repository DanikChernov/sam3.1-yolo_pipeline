FROM us-docker.pkg.dev/deeplearning-platform-release/gcr.io/pytorch-cu124.2-4.py310

# Set working directory
WORKDIR /app

# Set environment variables
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app

# Copy requirements first for better layer caching
COPY requirements.txt .

# Install dependencies
RUN pip uninstall -y google-cloud-datastore google-cloud-aiplatform kfp kfp-pipeline-spec opentelemetry-proto opentelemetry-exporter-otlp-proto-http opentelemetry-exporter-otlp-proto-grpc
RUN pip install --no-cache-dir -r requirements.txt
RUN mkdir src
# Copy application code
COPY ./src/. ./src/

# Create non-root user for security
RUN useradd --create-home --shell /bin/bash appuser && \
    chown -R appuser:appuser /app
USER appuser

# Expose port
EXPOSE 8080

# Health check
HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
    CMD curl -f http://localhost:8080/health/live || exit 1

# Default command (override as needed)
# CMD ["python", "-m", "vision_service"]
CMD ["python", "src/main.py"]
