ARG BUILD_FROM=registry.redhat.io/ubi9/ubi-minimal:latest
FROM ${BUILD_FROM}

RUN microdnf install -y --nodocs python3.11 python3.11-pip \
    && microdnf clean all \
    && useradd -m -u 1001 appuser \
    && mkdir -p /data /config \
    && chown 1001:0 /data /config

WORKDIR /srv
COPY requirements.txt .
RUN python3.11 -m pip install --no-cache-dir -r requirements.txt

COPY --chown=1001:0 app/ /srv/app/

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 DATA_DIR=/data CONFIG_DIR=/config

USER 1001
CMD ["python3.11", "-m", "app.main"]
