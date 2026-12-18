FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    ROUTING_DB_PATH=/var/lib/order-routing/routing.db

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY data ./data

# Run as a non-root user; the database lives on a volume so it survives container restarts.
RUN useradd --create-home --uid 10001 appuser \
    && mkdir -p /var/lib/order-routing \
    && chown appuser /var/lib/order-routing
USER appuser
VOLUME ["/var/lib/order-routing"]

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2)" || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
