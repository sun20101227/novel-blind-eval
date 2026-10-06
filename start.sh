#!/usr/bin/env bash
# Linux / macOS 启动：./start.sh            正式使用
#                    ./start.sh --demo     带演示数据
#                    ./start.sh import 书.txt --n 20
set -e
cd "$(dirname "$0")"
export PYTHONUTF8=1
PY=$(command -v python3 || command -v python)
case "${1:-}" in
  import|backup|export|info|--demo) exec "$PY" run.py "$@" ;;
  *) exec "$PY" -B launcher.py "$@" ;;
esac
