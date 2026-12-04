FROM python:3.12-slim

WORKDIR /app
COPY app.py /app/app.py

RUN mkdir -p /data
ENV SEAM_HOST=0.0.0.0 \
    SEAM_PORT=8787 \
    SEAM_DB_PATH=/data/agent_seam.db \
    SEAM_TTL_DAYS=14 \
    PYTHONUNBUFFERED=1

EXPOSE 8787
VOLUME ["/data"]

HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
  CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8787/health', timeout=2)" || exit 1

CMD ["python3", "/app/app.py"]
