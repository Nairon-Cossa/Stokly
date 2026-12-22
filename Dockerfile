FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 STOKLY_DB=/data/stokly.sqlite3
RUN apt-get update && apt-get install -y --no-install-recommends postgresql-client && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd --uid 10001 --create-home stokly && mkdir -p /data /backups && chown -R stokly:stokly /data /backups
COPY app.py schema.sql schema_postgres.sql backup.py restore.py migrate_sqlite_to_postgres.py ./
COPY static ./static
USER stokly
EXPOSE 8000
CMD ["python","-m","uvicorn","app:app","--host","0.0.0.0","--port","8000","--workers","1"]
