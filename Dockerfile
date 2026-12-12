ARG DOT_BASE_IMAGE=docker.io/library/python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
FROM ${DOT_BASE_IMAGE} AS common
LABEL org.opencontainers.image.licenses="Apache-2.0" org.opencontainers.image.source="https://github.com/persik-77/dot-sandbox"
ARG DOT_VERSION=0.3.0
ARG DOT_REVISION=unknown
LABEL org.opencontainers.image.version="$DOT_VERSION" org.opencontainers.image.revision="$DOT_REVISION"
RUN apt-get update && apt-get install -y --no-install-recommends \
      git ripgrep \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.lock /tmp/dot-requirements.lock
RUN python -m pip --isolated install --disable-pip-version-check --no-cache-dir --no-deps --only-binary=:all: --require-hashes -r /tmp/dot-requirements.lock
COPY LICENSE NOTICE /usr/share/doc/dot-sandbox/
ENV HOME=/tmp PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 GIT_CONFIG_NOSYSTEM=1
WORKDIR /workspace
USER 65532:65532
ENTRYPOINT ["coding-tools-mcp", "--workspace", "/workspace", "--permission-mode", "safe"]
CMD ["--stdio"]

FROM common AS python-tests
USER root
COPY requirements-test.lock /tmp/dot-requirements-test.lock
RUN python -m pip --isolated install --disable-pip-version-check --no-cache-dir --no-deps --only-binary=:all: --require-hashes -r /tmp/dot-requirements-test.lock
ENV PYTEST_DISABLE_PLUGIN_AUTOLOAD=1
USER 65532:65532

FROM common AS pdf-ocr
USER root
RUN apt-get update && apt-get install -y --no-install-recommends poppler-utils tesseract-ocr tesseract-ocr-eng \
    && rm -rf /var/lib/apt/lists/*
USER 65532:65532

FROM common AS base
