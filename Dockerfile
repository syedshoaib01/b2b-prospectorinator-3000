FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt \
 && useradd --uid 1000 --create-home appuser \
 && mkdir -p /data/imports /data/exports /data/db \
 && chown -R appuser:appuser /data
COPY prospector ./prospector
COPY config ./config
USER appuser
ENTRYPOINT ["python", "-m", "prospector"]
