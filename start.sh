#!/usr/bin/env bash
# Linux / macOS 启动：./start.sh            正式使用
#                    ./start.sh --demo     带演示数据
#                    ./start.sh import 书.txt --n 20
# 在管理页「从 GitHub 更新」更新完，程序会以退出码 3 结束，这里自动重新启动。
cd "$(dirname "$0")"
export PYTHONUTF8=1 NOVEL_BLIND_EVAL_SUPERVISED=1
PY=$(command -v python3 || command -v python)
case "${1:-}" in
  import|export-train|backup|export|info|--demo) exec "$PY" run.py "$@" ;;
  *) exec "$PY" -B launcher.py "$@" ;;
esac
