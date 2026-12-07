# HAProxy Editor - Podman/Docker compatible.
#
# Base image: Red Hat Hardened Image for Python. The same image is used for
# both stages by default; all RUN steps use exec form so no shell is needed.
# The build stage needs pip. If your hardened runtime image ships without pip,
# point BUILDER_IMAGE at its builder variant (same Python version), e.g.:
#   podman build --build-arg BUILDER_IMAGE=registry.access.redhat.com/hi/python:latest-builder -t haproxy-editor .
# Or build on any other Python image:
#   podman build --build-arg BUILDER_IMAGE=docker.io/library/python:3.12-slim \
#                --build-arg RUNTIME_IMAGE=docker.io/library/python:3.12-slim -t haproxy-editor .
ARG RUNTIME_IMAGE=registry.access.redhat.com/hi/python:latest
ARG BUILDER_IMAGE=registry.access.redhat.com/hi/python:latest-builder

FROM ${BUILDER_IMAGE} AS builder
USER 0
WORKDIR /build
COPY requirements.txt .
# Install into a self-contained directory so the runtime image needs no pip.
RUN ["python3", "-m", "pip", "install", "--no-cache-dir", "--no-compile", "--disable-pip-version-check", "--target", "/opt/app/site-packages", "-r", "requirements.txt"]
COPY app /opt/app/app
RUN ["python3", "-m", "compileall", "-q", "/opt/app"]
# Empty data directory for user templates. A named volume mounted here starts
# with this directory's ownership, so UID 1001 can write to it.
RUN ["python3", "-c", "import os; os.makedirs('/opt/data/haproxy-editor', mode=0o755)"]

FROM ${RUNTIME_IMAGE}
LABEL org.opencontainers.image.title="haproxy-editor" \
      org.opencontainers.image.description="Browser-based editor for HAProxy configuration files" \
      org.opencontainers.image.version="0.2.0"
COPY --from=builder /opt/app /opt/app
COPY --from=builder --chown=1001:0 /opt/data/haproxy-editor /var/lib/haproxy-editor
WORKDIR /opt/app
ENV PYTHONPATH=/opt/app/site-packages \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    LISTEN_HOST=0.0.0.0 \
    LISTEN_PORT=8080 \
    HAPROXY_CONFIG_FILES=/etc/haproxy/haproxy.cfg \
    HAPROXY_CONFIG_DIRS=/etc/haproxy/conf.d,/etc/haproxy/certs \
    HAPROXY_TRIGGER_FILE=/run/haproxy-editor/reload.trigger \
    TEMPLATES_FILE=/var/lib/haproxy-editor/templates.json
USER 1001
VOLUME ["/var/lib/haproxy-editor"]
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD ["python3", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=4)"]
ENTRYPOINT ["python3", "-m", "app"]
CMD []
