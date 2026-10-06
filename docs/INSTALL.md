# 安装与部署

这份文档是安装的唯一入口。先按下面的选择表决定安装位置：

| 目的 | 安装方式 | 需要安装的东西 | 界面 | 是否支持管理页从私有 GitHub 更新 |
|---|---|---|---|---|
| 在自己的 Windows 电脑上运行 | Windows 发布包 | 发布包自带 Python 和 .NET 8；首次启动可能安装 WebView2 | `Renwei.exe` 一个窗口 | 支持，更新网站代码后自动重启 |
| 对外提供网站、多人访问 | Linux 原生安装 | Python 3.9+、git、systemd；安装脚本会自动处理 | 浏览器访问域名 | 支持，推荐这种方式 |
| 已经统一使用容器 | Docker Compose | Docker / Compose | 浏览器访问域名 | 不支持，必须在服务器上拉代码后重建镜像 |

Linux 原生安装和 Windows 客户端使用同一套 Python 网站代码。Windows 发布包不会打开外部浏览器，登录、阅读、管理和设置都在 `Renwei.exe` 的主窗口里完成。

## 一、安装 Linux 服务器版

### 服务器准备

推荐 Debian 12、Ubuntu 22.04 或 Ubuntu 24.04 的 x86_64 服务器。只运行网站时建议至少准备 1 vCPU、1 GB 内存和 **5 GB 可用磁盘**；训练模型的 GPU 机器另行规划，见[训练说明](TRAINING.md)。

安装脚本需要 root 权限、出站 HTTPS 网络和一个能读取私有仓库的 GitHub Fine-grained token。token 只需要：

1. Repository access 只选择本仓库；
2. Repository permissions → Contents → Read-only；
3. 不要给 Issues、Actions、Administration 等权限。

### 方式 A：安装指定服务器 Release

这是私有仓库。没有被邀请到仓库、没有 GitHub 登录权限或没有 Contents: Read-only token 的账号，即使知道 Release 地址也不能下载；GitHub 通常会返回 404/403。服务器管理员需要使用自己的只读 token 认证下载，不能把下面的 URL 当成公开下载地址。版本固定、便于校验，也不需要把 `.git` 目录放在服务器上。下面以 `server-v1.0.2` 为例；实际使用时把版本号替换成 GitHub Releases 页面中的版本。

```bash
read -rsp 'GitHub 只读令牌：' GH_TOKEN; echo
VERSION=server-v1.0.2
ASSET=renwei-server-v1.0.2.tar.gz
curl -fL \
  -H "Authorization: Bearer $GH_TOKEN" \
  -H 'Accept: application/octet-stream' \
  "https://github.com/sun20101227/novel-blind-eval/releases/download/$VERSION/$ASSET" \
  -o "/tmp/$ASSET"
SUMS=$(curl -fsSL \
  -H "Authorization: Bearer $GH_TOKEN" \
  -H 'Accept: application/octet-stream' \
  "https://github.com/sun20101227/novel-blind-eval/releases/download/$VERSION/SHA256SUMS.txt")
EXPECTED=$(printf '%s\n' "$SUMS" | awk '{print $1}')
ACTUAL=$(sha256sum "/tmp/$ASSET" | awk '{print $1}')
[ "$EXPECTED" = "$ACTUAL" ] || { echo '服务器包校验失败，停止安装。' >&2; exit 1; }
tar -xzf "/tmp/$ASSET" -C /tmp
sudo env GITHUB_TOKEN="$GH_TOKEN" SOURCE_DIR="/tmp/renwei-server-v1.0.2" \
  bash "/tmp/renwei-server-v1.0.2/deploy/install.sh"
rm -rf "/tmp/$ASSET" /tmp/renwei-server-v1.0.2
unset GH_TOKEN
```

Release 包安装后是 archive 模式：管理页仍能用保存在数据目录里的只读 token 从私有 GitHub 检查、测试、更新和回退。升级到新 Release 时可以对同一个 archive 目录再次运行安装命令，脚本会保留原来的 `.env`、SQLite 数据库和 `data/`；git 安装目录不能用 Release 覆盖。日常升级优先使用管理页。

### 方式 B：从私有仓库一键安装

下面的写法不会把 token 写进仓库地址。默认仓库是 `sun20101227/novel-blind-eval`；如果使用别的私有仓库，把下面 URL 中的所有者和仓库名一起替换，并在运行脚本时设置同样的 `REPO`。`DIR` 和 `PORT` 可以按需要修改。默认目录是 `/opt/renwei-arena`，运行用户是 `renwei`。

```bash
read -rsp 'GitHub 只读令牌：' GH_TOKEN; echo
curl -fsSL \
  -H "Authorization: Bearer $GH_TOKEN" \
  -H 'Accept: application/vnd.github.raw' \
  https://api.github.com/repos/sun20101227/novel-blind-eval/contents/deploy/install.sh \
  -o /tmp/renwei-install.sh
chmod 700 /tmp/renwei-install.sh
sudo env GITHUB_TOKEN="$GH_TOKEN" bash /tmp/renwei-install.sh
unset GH_TOKEN
rm -f /tmp/renwei-install.sh
```

使用其他仓库时，例如：

```bash
curl -fsSL -H "Authorization: Bearer $GH_TOKEN" \
  -H 'Accept: application/vnd.github.raw' \
  https://api.github.com/repos/OWNER/REPO/contents/deploy/install.sh \
  -o /tmp/renwei-install.sh
sudo env GITHUB_TOKEN="$GH_TOKEN" REPO=OWNER/REPO bash /tmp/renwei-install.sh
```

自定义安装目录或端口：

```bash
sudo env GITHUB_TOKEN="$GH_TOKEN" \
  DIR=/srv/renwei-arena APP_USER=renwei PORT=8000 \
  bash /tmp/renwei-install.sh
```

脚本会：

- 安装 git、Python 3 和 CA 证书；
- 创建无登录权限的 `renwei` 系统用户；
- 把私有仓库克隆到安装目录，token 不会写进 `.git/config`；
- 生成 `.env`，创建 SQLite 数据目录，并把文件权限限制给运行用户；
- 创建并启用 `renwei.service`，开机启动、崩溃重启、网页更新后自动重启；
- 把 token 保存为数据目录下只有网站用户可读的 `.github_token`，供管理页更新使用。

安装结束后先确认服务：

```bash
sudo systemctl status renwei --no-pager
sudo journalctl -u renwei -n 50 --no-pager
```

浏览器打开脚本最后打印的地址。首次登录使用 `admin / admin`，然后立即到“账户”修改密码。这个默认账号只在数据库第一次创建时生成，重复运行安装脚本不会重置密码。

### 首次配置

编辑配置文件：

```bash
sudoedit /opt/renwei-arena/.env
sudo systemctl restart renwei
```

至少检查这些项目：

| 配置 | 什么时候需要 | 说明 |
|---|---|---|
| `DATA_DIR` | 数据量较大或数据盘独立 | 建议使用 `/srv/renwei-data`，并确保运行用户可写 |
| `ACCESS_TOKEN` | 只允许指定人访问 | 读者登录后还要输入这个额外口令 |
| `SMTP_*` | 开放读者注册 | 没有 SMTP，读者无法完成邮箱验证 |
| `LLM_*` | 自动生成文章 | 不配置时仍可手工添加文章和阅读 |
| `DRIVE_*` | 自动把训练成果传到个人 Google Drive | 授权方法见 [账号与云盘配置](ACCOUNTS-CLOUD.md) |
| `UPDATE_REPO` / `UPDATE_BRANCH` | 仓库不是默认仓库 | 使用 `所有者/仓库名` 和分支名 |

网站代码目录必须归 `renwei` 用户所有，因为管理页的更新功能需要写入代码和 `.git`：

```bash
sudo chown -R renwei:renwei /opt/renwei-arena
```

### 对外发布：nginx + HTTPS

直接把 8000 端口暴露到公网只适合临时测试。正式使用时，让网站只作为 nginx 后端，并用 HTTPS 保护登录 Cookie、邮箱验证码和管理员操作。

```bash
sudo apt-get update
sudo apt-get install -y nginx certbot python3-certbot-nginx
sudo cp /opt/renwei-arena/deploy/nginx.conf.example /etc/nginx/sites-available/renwei
sudoedit /etc/nginx/sites-available/renwei   # 把 server_name 改成自己的域名
sudo ln -s /etc/nginx/sites-available/renwei /etc/nginx/sites-enabled/renwei
sudo nginx -t && sudo systemctl reload nginx
sudo certbot --nginx -d example.com
```

证书配置完成后，在 `.env` 里设置：

```dotenv
TRUST_PROXY=1
HOST=127.0.0.1
```

然后重启网站。防火墙只放行 80/443，不要把 8000 对外开放：

```bash
sudo ufw allow 80/tcp
sudo ufw allow 443/tcp
sudo ufw delete allow 8000/tcp 2>/dev/null || true
```

### 从网页更新服务器

Release 安装会固定跟踪 `server-v*` 服务器 Release；从私有仓库一键安装的 git 版本会跟踪 `.env` 中的 `UPDATE_BRANCH`。管理员登录后进入“版本更新”：

1. 点击“检查有没有新版本”；
2. 确认提交记录；
3. 点击“更新”。

服务会先把新代码放到临时目录，编译 Python 文件并运行测试；检查失败就保留旧版本。成功后自动备份将被替换的文件，网站退出并由 systemd 自动重启。`.env`、数据库、小说原文和训练数据不会被更新覆盖。

如果网页更新失败，先看日志：

```bash
sudo journalctl -u renwei -n 100 --no-pager
```

服务器上有人直接改过代码时，git 安装的安全检查会拒绝快进更新。保留修改就先备份；确认不要保留本地改动后再执行：

```bash
sudo -u renwei git -C /opt/renwei-arena status
sudo -u renwei git -C /opt/renwei-arena reset --hard
```

这会丢弃安装目录中的代码修改，不会删除数据目录；执行前要确认。也可以直接重新运行 `deploy/install.sh`，但它同样要求工作区没有冲突改动。

### 备份、迁移和卸载

数据库、账号、投票、设置和导出都在 `DATA_DIR`。每天自动备份默认保留 14 份；迁移服务器时停止服务并复制整个数据目录：

```bash
sudo systemctl stop renwei
sudo tar -C /opt -czf renwei-data-backup.tgz renwei-arena/data
sudo systemctl start renwei
```

只删除程序、保留数据：

```bash
sudo systemctl disable --now renwei
sudo rm -f /etc/systemd/system/renwei.service
sudo systemctl daemon-reload
sudo rm -rf /opt/renwei-arena       # 先确认 DATA_DIR 不在这个目录里
```

## 二、安装 Windows 客户端版

### 普通用户安装

Windows 发布包适用于 Windows 10/11 x64。它自带嵌入式 Python 和自包含 `.NET 8`，不需要另外安装 Python 或 .NET：

1. 在 GitHub Releases 下载 `renwei-windows-x64-<版本>.zip`；私有仓库需要先登录 GitHub；
2. 把整个 zip 解压到一个有写权限的目录，例如 `D:\Renwei`；不要只拷贝 `Renwei.exe`；
3. 双击 `Renwei.exe`；
4. 第一次启动如果没有 WebView2 Runtime，程序会运行随包提供的 Microsoft 安装引导程序，首次安装需要联网；
5. 在窗口内用 `admin / admin` 登录，修改管理员密码并配置 SMTP。

阅读、投票、管理员工作台、邮件/云盘设置和版本更新都在这个窗口内。程序不会要求用户去浏览器输入 localhost 地址；关闭窗口会停止它启动的本地服务。

数据默认在 `D:\Renwei\app\data`，配置在 `D:\Renwei\app\.env`。升级 Windows 客户端时，先关闭旧程序，再解压新包到新目录，把旧目录里的 `app\.env` 和 `app\data` 复制过去。网页端更新只能更新 `app` 内的网站代码；`.NET` 桌面外壳升级需要替换新的发布包。

### Windows 客户端从私有 GitHub 更新

第一次打开窗口内“版本更新”，填入只读 GitHub token 并保存。token 保存在 `app\data\.github_token`，不会显示在页面上；更新走源码压缩包模式，不会修改 `.env` 和 `data`。测试通过后程序会自动重启，返回原来的页面。

### 开发者运行方式

如果不使用发布包，可以安装 Python 3.9+ 后双击仓库根目录的 `START.bat`。这个方式是开发/排错入口，会启动 Python 网站并打开系统浏览器；它不代表 Windows 发布包的用户体验。需要编译桌面启动器时再安装 .NET 8 SDK，运行：

```powershell
python windows/package.py
```

默认生成自包含 `.NET 8` 发布包；只有明确需要小体积、且目标电脑已安装 .NET 8 Desktop Runtime 时才使用：

```powershell
python windows/package.py --framework-dependent
```

## 三、Docker 服务器版（可选）

Docker 适合已有容器运维体系的服务器：

```bash
cp .env.example .env
# 编辑 .env
docker compose up -d --build
```

它把代码封装在镜像内，因此管理页不会执行网页端 GitHub 更新。发布新版本时在服务器上执行：

```bash
git pull
docker compose up -d --build
```

如果“必须从网站页面更新私有仓库”，选择上面的 Linux 原生安装，不要选择 Docker。

## 四、安装检查

服务器上可以用以下命令确认实际占用和服务状态：

```bash
sudo bash /opt/renwei-arena/deploy/check.sh /opt/renwei-arena renwei
python3 /opt/renwei-arena/tools/storage_report.py --data-dir /opt/renwei-arena/data
sudo systemctl is-enabled renwei
sudo systemctl is-active renwei
curl -fsS http://127.0.0.1:8000/api/config
```

只运行网站时，应用代码和空数据库远小于 1 GB；建议至少预留 5 GB。数据库大小为 D 时，14 份自动备份约额外占用 14×D；小说原文、导出文件、更新备份和手动备份另计。GPU 训练的模型、缓存和临时文件不属于网站安装空间，应放在独立训练盘；上传 Google Drive 成功后，训练成果文件才会清理。
