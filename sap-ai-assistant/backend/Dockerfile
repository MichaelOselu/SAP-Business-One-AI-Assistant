FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv/app

COPY backend/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY backend/app ./app
COPY frontend /srv/frontend

RUN useradd --create-home --uid 10001 mike && mkdir -p /srv/app/data && chown -R mike /srv/app
USER mike
ENV DATABASE_PATH=/srv/app/data/assistant.db APP_ENV=production DOCS_ENABLED=false
VOLUME ["/srv/app/data"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --retries=3 CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health').status==200 else 1)"

# One worker: the login limiter, rate limiter and SQLite store are per-process.
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--proxy-headers"]
