#!/usr/bin/env bash
# 检查 Linux 原生安装，不修改代码、配置或数据库。
set -u

ROOT="${1:-/opt/novel-blind-eval}"
SERVICE="${2:-novel-blind-eval}"
errors=0

ok() { printf '  [ok] %s\n' "$*"; }
warn() { printf '  [!!] %s\n' "$*"; errors=$((errors + 1)); }

printf '检查目录：%s\n' "$ROOT"
[ -d "$ROOT" ] || warn "找不到安装目录"
[ -f "$ROOT/run.py" ] && ok "run.py" || warn "缺少 run.py"
[ -f "$ROOT/.env" ] && ok ".env" || warn "缺少 .env（可从 .env.example 复制）"
[ -d "$ROOT/novel_blind_eval" ] && ok "novel_blind_eval 包" || warn "缺少 novel_blind_eval/"
[ -x "$ROOT/start.sh" ] && ok "start.sh 可执行" || warn "start.sh 没有执行权限"

if command -v python3 >/dev/null 2>&1; then
  python3 - <<'PY'
import sys
v = sys.version_info
print(f"  [ok] Python {v.major}.{v.minor}.{v.micro}") if v >= (3, 12) else print("  [!!] Python 需要 3.12 以上")
raise SystemExit(0 if v >= (3, 12) else 1)
PY
  [ $? -eq 0 ] || errors=$((errors + 1))
else
  warn "找不到 python3"
fi

if command -v systemctl >/dev/null 2>&1; then
  systemctl is-enabled --quiet "$SERVICE" && ok "systemd 已启用：$SERVICE" || warn "systemd 未启用：$SERVICE"
  systemctl is-active --quiet "$SERVICE" && ok "systemd 正在运行：$SERVICE" || warn "systemd 未运行：$SERVICE"
else
  printf '  [--] 当前系统没有 systemd，跳过服务检查\n'
fi

if [ -f "$ROOT/.env" ]; then
  mode=$(stat -c '%a' "$ROOT/.env" 2>/dev/null || stat -f '%Lp' "$ROOT/.env" 2>/dev/null || printf 'unknown')
  case "$mode" in
    600|640|400|440) ok ".env 权限为 $mode" ;;
    *) warn ".env 权限为 $mode，建议 chmod 600 $ROOT/.env" ;;
  esac
fi

if [ "$errors" -eq 0 ]; then
  printf '\n安装检查通过。\n'
else
  printf '\n发现 %s 个问题。先查看上面的提示，再执行：journalctl -u %s -n 100 --no-pager\n' "$errors" "$SERVICE"
fi
exit "$errors"
