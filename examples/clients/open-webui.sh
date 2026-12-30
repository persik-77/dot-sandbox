#!/bin/sh
# Same host/network namespace only; do not overwrite an existing deployment's settings.
set +x
set -eu
: "${DOT_LOCAL_API_KEY:?Set DOT_LOCAL_API_KEY}"
export OPENAI_API_BASE_URL=http://127.0.0.1:18861/v1
export OPENAI_API_KEY="$DOT_LOCAL_API_KEY"
export ENABLE_OLLAMA_API=false
export ENABLE_OPENAI_API=true
exec open-webui serve --host 127.0.0.1
