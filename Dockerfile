FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOST=0.0.0.0 \
    PORT=8770 \
    DATEN_DIR=/data

WORKDIR /app
RUN useradd --system --uid 10001 --home /app lernseiten \
 && mkdir /data && chown lernseiten /data
COPY server.py mcp_stdio.py ./
COPY vorlage ./vorlage

USER lernseiten
EXPOSE 8770
VOLUME /data
# start-interval: schon 1 s nach dem Start „healthy“, damit der Proxy nicht ~30 s „no available server“ zeigt
HEALTHCHECK --interval=30s --timeout=5s --retries=3 --start-period=60s --start-interval=1s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8770/login', timeout=4)"
CMD ["python", "server.py"]
