#!/usr/bin/env bash
# Start the local, free, open-weight model (Qwen2.5-3B-Instruct Q4_K_M) with llama.cpp's OpenAI-compatible server.
set -euo pipefail
cd "$(dirname "$0")/.."
BIN=vendor/llama-b13559
LD_LIBRARY_PATH=$BIN exec $BIN/llama-server -m models/qwen2.5-3b-instruct-q4_k_m.gguf --port 8091 -c 16384 -t 8 --jinja
