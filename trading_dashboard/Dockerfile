# registry.redhat.io requires a Red Hat login (401 for the anonymous Supervisor build).
# registry.access.redhat.com serves the same Red Hat UBI image anonymously.
ARG BUILD_FROM=registry.access.redhat.com/ubi9/ubi-minimal:latest
FROM ${BUILD_FROM}

RUN microdnf install -y --nodocs python3.11 python3.11-pip \
    && microdnf clean all \
    && mkdir -p /data /config

WORKDIR /srv
COPY requirements.txt .
RUN python3.11 -m pip install --no-cache-dir -r requirements.txt

COPY app/ /srv/app/

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 DATA_DIR=/data CONFIG_DIR=/config APP_UID=1001

# Starts as root ONLY so it can chown the Supervisor-mounted /data (root-owned),
# then app.main drops to uid/gid APP_UID before any network/IO code runs.
CMD ["python3.11", "-m", "app.main"]
