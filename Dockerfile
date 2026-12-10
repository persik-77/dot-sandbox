FROM docker.io/library/python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
RUN apt-get update && apt-get install -y --no-install-recommends \
      git ripgrep \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.lock /tmp/dot-requirements.lock
RUN python -m pip --isolated install --disable-pip-version-check --no-cache-dir --no-deps --only-binary=:all: --require-hashes -r /tmp/dot-requirements.lock
ENV HOME=/tmp PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 GIT_CONFIG_NOSYSTEM=1
WORKDIR /workspace
USER 65532:65532
ENTRYPOINT ["coding-tools-mcp", "--workspace", "/workspace", "--permission-mode", "safe"]
CMD ["--stdio"]
