#!/usr/bin/env bash
# 在 Linux 服务器（Debian / Ubuntu，其他发行版先自己装好 git 和 python3）上安装novel-blind-eval。仓库是私有的也行：
# 用一个只读令牌克隆；装好以后在网页的管理页「从 GitHub 更新」就能更新，不用再登录服务器。
#
#   sudo GITHUB_TOKEN=github_pat_xxx bash install.sh
#
# 这个脚本也在私有仓库里，可以用同一个令牌下载：
#   curl -fsSL -H "Authorization: Bearer github_pat_xxx" -H "Accept: application/vnd.github.raw" \
#     https://api.github.com/repos/sun20101227/novel-blind-eval/contents/deploy/install.sh -o install.sh
#
# 令牌：GitHub → Settings → Developer settings → Fine-grained tokens → Generate new token，
#       Repository access 只选这个仓库，Permissions 里 Contents 选 Read-only，其他都不用开。
# 再运行一次就是更新到最新版（已有的 .env 和数据都不动）。
# 可以改的：REPO（所有者/仓库名）、BRANCH、DIR（装到哪）、APP_USER（运行网站的用户）、PORT
set -euo pipefail
umask 077

REPO="${REPO:-sun20101227/novel-blind-eval}"
BRANCH="${BRANCH:-main}"
DIR="${DIR:-/opt/novel-blind-eval}"
APP_USER="${APP_USER:-novel-blind-eval}"
PORT="${PORT:-8000}"
SOURCE_DIR="${SOURCE_DIR:-}"

say() { printf '\n== %s\n' "$*"; }
die() { printf '\n安装没有完成：%s\n' "$*" >&2; exit 1; }

case "$DIR" in
  /*) ;;
  *) die "DIR 必须是绝对路径：$DIR" ;;
esac
case "$DIR" in
  /|/opt|/srv|*'|'*|*' '*|*'	'*) die "DIR 不能是系统根目录、包含空格或包含 |：$DIR" ;;
esac
[ "$APP_USER" != "root" ] || die "APP_USER 不能是 root"

# 把 token 放进 Git 的临时配置环境，不放进 remote URL，也尽量不放在进程参数里。
git_auth() {
  if [ -n "${GITHUB_TOKEN:-}" ]; then
    local header major minor
    header="Authorization: Basic $(printf 'x-access-token:%s' "$GITHUB_TOKEN" | base64 | tr -d '\n')"
    major=$(git --version | sed -n 's/.* \([0-9][0-9]*\)\..*/\1/p')
    minor=$(git --version | sed -n 's/.* [0-9][0-9]*\.\([0-9][0-9]*\).*/\1/p')
    if [ "${major:-0}" -gt 2 ] || { [ "${major:-0}" -eq 2 ] && [ "${minor:-0}" -ge 31 ]; }; then
      GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=http.extraHeader GIT_CONFIG_VALUE_0="$header" \
        git "$@"
    else
      git -c "http.extraHeader=$header" "$@"
    fi
  else
    git "$@"
  fi
}

[ "$(id -u)" -eq 0 ] || die "请用 root 运行：sudo GITHUB_TOKEN=... bash $0"
if [ -z "${GITHUB_TOKEN:-}" ]; then
  read -rsp "GitHub 只读令牌（输入时不显示）：" GITHUB_TOKEN
  echo
fi
[ -n "$GITHUB_TOKEN" ] || die "没有令牌，拿不到私有仓库的代码"

say "检查 git 和 Python 3"
if ! command -v git >/dev/null || ! command -v python3 >/dev/null; then
  if command -v apt-get >/dev/null; then
    apt-get update -qq && apt-get install -y -qq git python3 ca-certificates >/dev/null
  elif command -v dnf >/dev/null; then
    dnf install -y -q git python3 ca-certificates
  else
    die "请先装好 git 和 python3（3.12 以上）"
  fi
fi
python3 -c 'import sys; sys.exit(sys.version_info < (3, 12))' || die "Python 太老了，要 3.12 以上"

say "运行网站的用户：$APP_USER"
id "$APP_USER" >/dev/null 2>&1 || useradd --system --home-dir "$DIR" --shell /usr/sbin/nologin "$APP_USER"

URL="https://github.com/$REPO.git"
as_app() { runuser -u "$APP_USER" -- env HOME="$DIR" "$@"; }
git_auth_as_app() {
  local header major minor
  header="Authorization: Basic $(printf 'x-access-token:%s' "$GITHUB_TOKEN" | base64 | tr -d '\n')"
  major=$(git --version | sed -n 's/.* \([0-9][0-9]*\)\..*/\1/p')
  minor=$(git --version | sed -n 's/.* [0-9][0-9]*\.\([0-9][0-9]*\).*/\1/p')
  if [ "${major:-0}" -gt 2 ] || { [ "${major:-0}" -eq 2 ] && [ "${minor:-0}" -ge 31 ]; }; then
    as_app env GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=http.extraHeader GIT_CONFIG_VALUE_0="$header" "$@"
  else
    as_app git -c "http.extraHeader=$header" "$@"
  fi
}
if [ -n "$SOURCE_DIR" ]; then
  say "从服务器版 Release 安装代码"
  [ -d "$SOURCE_DIR" ] || die "找不到 SOURCE_DIR：$SOURCE_DIR"
  SOURCE_DIR=$(cd "$SOURCE_DIR" && pwd)
  [ -f "$SOURCE_DIR/run.py" ] && [ -d "$SOURCE_DIR/novel_blind_eval" ] || die "SOURCE_DIR 不是novel-blind-eval服务器版"
  [ ! -e "$SOURCE_DIR/.env" ] || die "Release 包不应该包含 .env"
  if [ -e "$DIR" ]; then
    [ -d "$DIR" ] && [ ! -d "$DIR/.git" ] && [ -f "$DIR/.env" ] || \
      die "$DIR 不是可升级的 archive 安装；git 安装请继续使用网页更新或重新选择空目录"
  else
    mkdir -p "$DIR"
  fi
  # 源包不包含 .env 和真实数据；复制到旧 archive 目录会保留它们。
  cp -a "$SOURCE_DIR"/. "$DIR"/
elif [ -d "$DIR/.git" ]; then
  say "已经装过了，拉取最新代码"
  chown -R "$APP_USER:" "$DIR"
  git_auth_as_app git -C "$DIR" pull --ff-only "$URL" "$BRANCH" \
    || die "拉取失败：令牌不对，或者服务器上改过代码（cd $DIR && git status 看看）"
else
  say "从 GitHub 克隆 $REPO 的 $BRANCH 分支到 $DIR"
  [ ! -e "$DIR" ] || [ -z "$(ls -A "$DIR")" ] || die "$DIR 已经有别的东西了，换个目录：DIR=/srv/novel-blind-eval"
  mkdir -p "$(dirname "$DIR")"
  git_auth clone --quiet --branch "$BRANCH" "$URL" "$DIR" \
    || die "克隆失败：令牌不对、过期了，或者没有这个仓库的读取权限"
fi
cd "$DIR"

if [ ! -f .env ]; then
  say "生成 .env（管理口令随机生成）"
  cp .env.example .env
  ADMIN=$(python3 -c 'import secrets; print(secrets.token_urlsafe(18))')
  sed -i -e "s|^ADMIN_TOKEN=.*|ADMIN_TOKEN=$ADMIN|" -e "s|^PORT=.*|PORT=$PORT|" .env
fi
if [ -n "$SOURCE_DIR" ]; then
  if grep -q '^UPDATE_CHANNEL=' .env; then
    sed -i 's|^UPDATE_CHANNEL=.*|UPDATE_CHANNEL=release|' .env
  else
    printf '\nUPDATE_CHANNEL=release\nUPDATE_RELEASE_PREFIX=server-v\n' >> .env
  fi
fi
PORT=$(sed -n 's/^PORT=//p' .env | head -1)
PORT=${PORT:-8000}

say "保存授权凭据（不创建业务数据目录）"
SECRETS_DIR=/var/lib/novel-blind-eval-secrets
mkdir -p "$SECRETS_DIR"
export SECRETS_FILE="$SECRETS_DIR/credentials.json"
export GITHUB_TOKEN
python3 -B - <<'PYCODE'
import os
from novel_blind_eval import credentials, config
credentials.save({"github_token": os.environ["GITHUB_TOKEN"], "admin_token": config.ADMIN_TOKEN})
PYCODE
chown -R "$APP_USER:" "$DIR" "$SECRETS_DIR"
chmod 600 .env "$SECRETS_FILE"
chmod 700 "$SECRETS_DIR"
if ! grep -q '^SECRETS_FILE=' .env; then
  printf '\nSECRETS_FILE=%s\n' "$SECRETS_FILE" >> .env
fi
if [ -n "${PUBLIC_URL:-}" ]; then
  SITE_URL="$PUBLIC_URL" python3 -B - <<'PYCODE'
import os
from pathlib import Path
from urllib.parse import urlsplit
value = os.environ['SITE_URL'].rstrip('/')
u = urlsplit(value)
if u.scheme not in ('http', 'https') or not u.hostname or u.path or u.query or u.fragment or u.username or u.password:
    raise SystemExit('PUBLIC_URL 需要网站根地址')
p = Path('.env')
s = p.read_text(encoding='utf-8')
p.write_text('\n'.join('PUBLIC_URL='+value if line.startswith('PUBLIC_URL=') else line for line in s.splitlines())+'\n', encoding='utf-8')
PYCODE
fi
say "检查 Python 模块（首次云盘授权在网页完成）"
as_app env SECRETS_FILE="$SECRETS_FILE" PYTHONUTF8=1 python3 -B -c 'from novel_blind_eval import server' \
  || die "Python 或授权凭据目录检查失败"

if ! command -v systemctl >/dev/null || [ ! -d /run/systemd/system ]; then
  cat <<EOF

代码和配置都装好了，但这台机器没有 systemd，没法设成开机自启。手动启动（更新完也会自动重启）：
  cd $DIR && runuser -u $APP_USER -- ./start.sh
EOF
  exit 0
fi
say "配置 systemd 服务 novel-blind-eval（开机自启；崩溃或者网页更新完自动重启）"
sed -e "s|/opt/novel-blind-eval|$DIR|g" -e "s|^User=.*|User=$APP_USER|" deploy/novel-blind-eval.service.example > /etc/systemd/system/novel-blind-eval.service
systemctl daemon-reload
systemctl enable novel-blind-eval >/dev/null 2>&1
systemctl restart novel-blind-eval

say "等网站启动"
ok=""
for _ in $(seq 1 30); do
  if python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:$PORT/api/config', timeout=2)" 2>/dev/null; then
    ok=1
    break
  fi
  sleep 1
done
[ -n "$ok" ] || die "网站没有起来，看日志：journalctl -u novel-blind-eval -n 50"

IP=$(hostname -I 2>/dev/null | awk '{print $1}')
ADMIN=$(sed -n 's/^ADMIN_TOKEN=//p' .env | head -1)
cat <<EOF

装好了，代码目录 $DIR
  网站：    http://${IP:-服务器地址}:$PORT
  管理页：  http://${IP:-服务器地址}:$PORT/settings    初次管理口令：$ADMIN
  更新：    系统设置 → 版本更新（令牌已经存好了）
接下来：
  - 首先在系统设置授权 Google Drive。新建管理员账号为 admin，初始密码等于上面的管理口令；已有账号不重置。
  - 授权后在账户页修改密码，在邮件与服务配置 SMTP；系统设置提供数据导入、恢复、模型和私人仓库更新。
  - 域名和 HTTPS：参考 deploy/nginx.conf.example；放在 nginx 后面时，.env 里设 TRUST_PROXY=1
  - 防火墙要放行端口 $PORT（或者 nginx 的 80 / 443）
  - 看日志：journalctl -u novel-blind-eval -f
EOF
