# Small Debian image with Python 3.11, the version the project already uses
FROM python:3.11-slim

# Skip .pyc files, and send logs straight to `docker logs`
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Dependencies first: this layer is reused until requirements.txt changes
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Only the code the dashboard imports
COPY .streamlit/ .streamlit/
COPY analysis/ analysis/
COPY common/ common/
COPY ingestion/ ingestion/
COPY warehouse/ warehouse/
COPY dashboard/ dashboard/

# Run as a normal user; the app only needs to write to logs/
RUN useradd --create-home appuser \
    && mkdir logs \
    && chown appuser:appuser logs
USER appuser

# Documents the port; `docker run -p` is what publishes it
EXPOSE 8501

# Streamlit's built-in health endpoint; shows as "healthy" in `docker ps`
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://localhost:8501/_stcore/health', timeout=4)"]

# 0.0.0.0 accepts traffic from outside the container, not just from inside it
CMD ["streamlit", "run", "dashboard/app.py", "--server.address=0.0.0.0", "--server.port=8501", "--server.headless=true"]
