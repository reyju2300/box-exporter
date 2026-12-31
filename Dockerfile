FROM python:3.12-slim

# Zéro dépendance : le script n'utilise que la bibliothèque standard, donc pas de pip.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app
COPY box_exporter.py /app/box_exporter.py

EXPOSE 9706

HEALTHCHECK --interval=60s --timeout=6s --start-period=30s --retries=3 \
  CMD python -c "import os,urllib.request;urllib.request.urlopen('http://127.0.0.1:%s/healthz' % os.getenv('PORT','9706'), timeout=4)"

CMD ["python", "-u", "box_exporter.py"]
