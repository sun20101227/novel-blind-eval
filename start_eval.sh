#!/usr/bin/env bash
# Linux / macOS 启动盲评服务器。用法：./start_eval.sh --port 8765 --token 口令
set -e
cd "$(dirname "$0")"
export PYTHONUTF8=1
PY=$(command -v python3 || command -v python)
exec "$PY" nbe.py serve "$@"
