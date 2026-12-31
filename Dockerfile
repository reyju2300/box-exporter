FROM python:3.14-slim

# No dependency: the script uses only the standard library, so no pip to install anything.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

# Debian packages follow the security archive at every rebuild: build --pull refreshes nothing
# while the base digest holds (lesson of 2026-11-27). pip and its launchers are then removed —
# nothing installs anything at runtime and they carried their own advisories (6 GHSA at the
# 2026-12-31 grype scan).
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get -y --no-install-recommends \
       -o Dpkg::Options::="--force-confdef" -o Dpkg::Options::="--force-confold" upgrade \
    && rm -rf /var/lib/apt/lists/* \
    && rm -rf /usr/local/lib/python*/site-packages/pip* /usr/local/bin/pip*

WORKDIR /app
COPY box_exporter.py /app/box_exporter.py

EXPOSE 9706

HEALTHCHECK --interval=60s --timeout=6s --start-period=30s --retries=3 \
  CMD python -c "import os,urllib.request;urllib.request.urlopen('http://127.0.0.1:%s/healthz' % os.getenv('PORT','9706'), timeout=4)"

CMD ["python", "-u", "box_exporter.py"]
