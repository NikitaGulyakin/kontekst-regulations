#!/bin/sh
# Run an already-downloaded model service with direct network access blocked.
set -eu
: "${OLLAMA_MODELS:?Set OLLAMA_MODELS to the directory containing the local model}"
script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
export OLLAMA_HOST=127.0.0.1:11437 OLLAMA_NO_CLOUD=1 OLLAMA_NOPRUNE=1
exec env -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY -u http_proxy -u https_proxy -u all_proxy \
  NO_PROXY='*' no_proxy='*' /usr/bin/sandbox-exec -f "$script_dir/ollama-loopback.sb" ollama serve
