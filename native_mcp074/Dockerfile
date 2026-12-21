# Build only with the explicit, minimal context in docs/native-mcp074.md.
ARG DOT_BASE_IMAGE=docker.io/library/python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
FROM ${DOT_BASE_IMAGE} AS native-mcp074
RUN apt-get update && apt-get install -y --no-install-recommends git libseccomp2 \
    && rm -rf /var/lib/apt/lists/*
COPY LICENSE NOTICE /usr/share/doc/dot-sandbox/
COPY policy.py /opt/dot/
COPY native_mcp074/*.py /opt/dot/native_mcp074/
WORKDIR /opt/dot
USER 65532:65532
ENTRYPOINT ["python", "-ISB", "/opt/dot/native_mcp074/serve.py", "--disposable", "/workspace", "--state", "/state"]
