ARG DOT_BASE_IMAGE=docker.io/library/python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
FROM ${DOT_BASE_IMAGE} AS common
LABEL org.opencontainers.image.licenses="Apache-2.0" org.opencontainers.image.source="https://github.com/persik-77/dot-sandbox"
ARG DOT_VERSION=0.12.0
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

FROM python-tests AS python
USER root
RUN pip install --only-binary=:all: ruff==0.12.00 mypy==1.15.0
USER 65532:65532

FROM python AS telegram
USER root
RUN pip install aiogram==3.20.0.post0 Pyrogram==2.0.106 redis==5.2.1
USER 65532:65532

FROM docker.io/library/node:22.15.0-bookworm-slim AS node-tools
FROM python AS javascript
USER root
COPY --from=node-tools /usr/local/bin/node /usr/local/bin/node
COPY --from=node-tools /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/npm
ENV NODE_PATH=/usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm && npm install -g --ignore-scripts pnpm@10.10.0
USER 65532:65532

FROM javascript AS typescript
USER root
RUN npm install -g --ignore-scripts typescript@5.8.3 eslint@9.26.0 vitest@3.1.3
USER 65532:65532

FROM typescript AS frontend
USER root
COPY profiles/package.json /opt/dot-web/package.json
RUN cd /opt/dot-web && npm install --package-lock-only --ignore-scripts --no-audit --no-fund \
    && npm ci --ignore-scripts --no-audit --no-fund \
    && npm install -g --ignore-scripts next@15.5.10 \
    && npm cache clean --force
ENV NODE_PATH=/opt/dot-web/node_modules:/usr/local/lib/node_modules PATH=/opt/dot-web/node_modules/.bin:$PATH
COPY examples/react/ /opt/examples/react/
COPY examples/fullstack/ /opt/examples/fullstack/
USER 65532:65532

FROM frontend AS browser
USER root
RUN npm install -g --ignore-scripts playwright@1.52.0
RUN apt-get update && apt-get install -y --no-install-recommends chromium && rm -rf /var/lib/apt/lists/*
ENV PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH=/usr/bin/chromium
USER 65532:65532

FROM common AS go
USER root
RUN apt-get update && apt-get install -y --no-install-recommends golang-go && rm -rf /var/lib/apt/lists/*
ENV GOPROXY=off GOCACHE=/tmp/go-cache CGO_ENABLED=0
RUN --network=none cd /opt && printf 'package probe\nimport "testing"\nfunc TestSum(t *testing.T){if 2+2!=4 { t.Fail() }}\n' > sum_test.go \
    && go test sum_test.go && go test -c -o /opt/go-probe sum_test.go && rm -rf /tmp/go-cache
USER 65532:65532

FROM common AS rust
USER root
RUN apt-get update && apt-get install -y --no-install-recommends rustc cargo gcc libc6-dev && rm -rf /var/lib/apt/lists/*
ENV CARGO_NET_OFFLINE=true CARGO_TARGET_DIR=/tmp/target
RUN --network=none cd /opt && cargo new --lib --vcs none probe && cd probe && cargo test --offline \
    && rustc --test src/lib.rs -o /opt/rust-probe && rm -rf /tmp/target
USER 65532:65532

FROM common AS database
USER root
RUN apt-get update && apt-get install -y --no-install-recommends sqlite3 && rm -rf /var/lib/apt/lists/*

USER 65532:65532

FROM browser AS fullstack
FROM common AS base
