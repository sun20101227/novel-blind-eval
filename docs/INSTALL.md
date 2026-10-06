# 云端安装与网页管理

**默认使用 Drive 主存储。** 首次部署设置 `PUBLIC_URL`、HTTPS 和管理口令；在 `/settings` 授权云盘。初次账号 `admin` 的密码等于管理口令。Python 要求 3.12+。后续邮件、模型、数据和私人仓库更新均有网页入口，详见[云盘部署](云盘部署.md)。下方原有数据卷、Release 更新和训练运维流程，仅用于显式 `STORAGE_BACKEND=local` 的环境。

本项目按“首次安装完成后，不再依赖 SSH”设计。账号、模型、邮箱、Google Drive、更新、任务及备份均由云端管理页管理。SQLite 自动创建和升级，不需要安装 MySQL、创建表或执行 SQL。

## 首次安装（仅此一次使用命令）

在云服务商的网页终端、首次启动脚本或镜像构建阶段完成。推荐 Debian / Ubuntu，网站至少预留 1 GB 内存和 5 GB 应用磁盘；GPU 训练环境和模型空间另计。

**这是私有仓库。** 下载权限属于仓库所有者或获授权的协作者，普通读者无需 GitHub 账号。首次安装使用有此仓库 Contents: Read-only 权限的 token。token 不是网站管理员密码；知道 Release 地址不能绕过仓库权限。

下面通过已认证的 GitHub CLI 下载资产，自动处理 GitHub API 及其下载跳转。不要向 `github.com/.../releases/download/...` 的普通网页地址直接添加 token 来代替 API 认证。

```bash
set -e
sudo apt-get update
sudo apt-get install -y gh git python3 ca-certificates
read -rsp 'GitHub 仓库读取 token：' GITHUB_TOKEN; echo
export GITHUB_TOKEN
NOVEL_BLIND_EVAL_REPO=sun20101227/novel-blind-eval
NOVEL_BLIND_EVAL_VERSION=server-v1.1.1
NOVEL_BLIND_EVAL_STAGE=$(mktemp -d)
gh release download "$NOVEL_BLIND_EVAL_VERSION" --repo "$NOVEL_BLIND_EVAL_REPO" \
  --pattern 'novel-blind-eval-server-*.tar.gz' --pattern SHA256SUMS.txt --dir "$NOVEL_BLIND_EVAL_STAGE"
# 兼容旧版校验文件中的 dist/ 前缀
(cd "$NOVEL_BLIND_EVAL_STAGE"; sed 's|  dist/|  |' SHA256SUMS.txt | sha256sum -c -)
tar -xzf "$NOVEL_BLIND_EVAL_STAGE/novel-blind-eval-server-${NOVEL_BLIND_EVAL_VERSION#server-}.tar.gz" -C "$NOVEL_BLIND_EVAL_STAGE"
sudo --preserve-env=GITHUB_TOKEN env \
  SOURCE_DIR="$NOVEL_BLIND_EVAL_STAGE/novel-blind-eval-server-${NOVEL_BLIND_EVAL_VERSION#server-}" \
  bash "$NOVEL_BLIND_EVAL_STAGE/novel-blind-eval-server-${NOVEL_BLIND_EVAL_VERSION#server-}/deploy/install.sh"
unset GITHUB_TOKEN
```

安装脚本创建 `novel-blind-eval` 系统用户和同名 systemd 服务；默认程序在 `/opt/novel-blind-eval`，授权凭据保存在 `/var/lib/novel-blind-eval-secrets`（权限 600）。业务数据库在网页授权 Drive 后于内存初始化，不创建本地业务目录。安装时可通过 DIR / PORT 改目录和端口。Release 包里没有用户数据、密码或 token。

**首次部署同时完成：** 域名、HTTPS、反向代理、数据卷、自动重启。可使用云平台的域名/证书页面或仓库的 `deploy/nginx.conf.example` 和 `deploy/novel-blind-eval.service.example`。反向代理转发到应用端口，并在首次部署环境设置 `TRUST_PROXY=1`，不要对公网直接开放后端端口。云盘模式由 `python -B launcher.py` 负责网页更新、健康检查与回滚。

只运行网站不需要 GPU 依赖；同机训练应在首次部署时使用已安装 `train/requirements.txt`、CUDA 驱动和兼容 GPU 的镜像。此时请让网站由该 Python 环境启动（systemd ExecStart 指向该环境的 Python）。运行中的网页不会自行安装系统驱动。

## 第一次打开网站

1. 使用 `admin / admin` 登录，在“账户”修改密码。
2. 在“服务设置”填写 SMTP，发送测试邮件；然后到“账户”绑定管理员邮箱，便于忘记密码时找回。
3. 在“服务设置”填写公开 HTTPS 地址、模型地址、模型名和密钥，保存后测试模型连接。
4. 在同一页连接个人 Google Drive。Google Cloud 的 Web OAuth 客户端创建、回调登记只做一次，之后可直接从本站发起授权；不需要本地脚本。
5. 在“版本更新”确认 GitHub token 已设置。首次安装保存的 token 直接复用；到期后也在这里替换。

上述设置保存在服务器数据库，秘密值不会返回给浏览器；密码输入框留空表示保留，明确勾选“清除”才删除。模型与阅读规则、备份参数保存后对后续操作生效，无需重启。运行任务期间暂不改配置或更新，先等待完成或取消任务。

## 日常操作入口

| 要做什么 | 网页位置 |
|---|---|
| 模型地址、API key、默认模型、并发和超时 | 服务设置 → 默认模型 |
| 网站名称、公开地址、额外读者口令 | 服务设置 → 网站与访问 |
| 阅读与揭晓规则、生成字数 | 服务设置 → 阅读与生成 |
| SMTP 和个人 Google Drive | 服务设置 → 验证邮件 / Google Drive |
| 正式 Release / 开发分支、仓库名 | 服务设置 → 服务器更新 |
| 私有仓库 token、检查/执行更新、回退代码 | 版本更新 |
| 上传 TXT、导入续写情境、导出/下载 SFT 与 DPO 数据 | 云端运维 → 小说与训练数据 |
| 磁盘余量、数据量、任务日志和服务错误 | 云端运维 |
| 手动备份、下载、上传和恢复数据库 | 云端运维 → 数据库备份 |
| 自动备份频率和保留份数 | 服务设置 → 自动备份 |
| 启动/取消 SFT、DPO、合并 LoRA，成果断点续传和下载 | 云端运维 → GPU 训练与云盘续传 |
| 修改密码、绑定/修改邮箱、管理读者启停 | 账户 |
| 忘记密码 | 登录页 → 忘记密码 |
| 重启网站 | 云端运维 → 重启网站 |

上传采用小分块，兼容已有代理的 1–2 MB 请求限制。单个文件上限 100 MB。下载小说及训练集会直接保存到你的浏览器，不必寻找服务器文件路径。训练只可在首次准备好 GPU 环境的实例执行；独立 GPU 实例在它自己的管理页配置、授权和运行任务，当前没有跨服务器调度功能。

## 更新规则

正式服务器选择 **Release 通道**：只查看已发布、非预发布的 `server-v*` Release。压缩包安装通过 GitHub API 携带服务器保存的 token 下载 Release 资产，验证 SHA-256 和包内提交编号；不会把 token 转发给跨域下载地址。分支通道只供开发用途，git 安装在 Release 通道也只快进到发布标签对应的提交。

点击更新时锁定刚刚检查的提交；如果新版发生变化，要求重新检查。代码先进入临时目录，编译和测试通过后备份数据库，使用数据库副本启动新版本并检查接口，再备份旧代码并替换。替换阶段异常会尝试从旧代码备份恢复；结束后自动重启，页面确认新进程已启动后才显示完成。`.env` 和数据目录不会被代码更新覆盖。升级期间暂停新的提交，已保存数据保留。

**回退按钮只回退程序代码。** 数据库需要用“云端运维 → 恢复”单独选择备份。恢复需再次输入管理员密码；新进程启动前校验备份、保存当前数据库，再替换数据，撤销旧登录会话。恢复后使用备份中的账户密码重新登录。SMTP、模型和云盘设置会一起回到备份时的状态。

旧版安装升级：在旧管理页用 GitHub token 更新一次到此版本，然后在“服务设置”选择 Release 通道即可；不要求重新 SSH 或手工修改 `.env`。不要把已有部署目录反复手工覆盖作为日常更新流程。

## 备份范围与故障边界

数据库备份包含账号、阅读/投票数据、文章、写法和网页设置，也含邮箱与云盘凭据，应作为私密文件保管。原始 TXT、训练数据导出、训练模型文件和 `.github_token` 不在 SQLite 备份中；可分别从运维页下载数据文件，训练成果保存在个人 Drive。迁移到新实例后，GitHub token 可以直接在新网页填写。

如果主机停机、磁盘损坏、DNS/证书失效或网站完全无法启动，应用自身的网页无法提供恢复操作。这类故障使用**云服务商的网页控制台**恢复实例或磁盘快照；首次部署请配置平台自动重启及持久卷快照。这仍不要求 SSH，但不能承诺靠一个已经离线的网站修复自身。

Docker 镜像仍由云平台的网页部署面板升级并保留数据卷，不能用应用内的文件更新代替重建镜像。需要应用内 Release 更新时，首次部署选择上述原生 systemd 方案。

Windows 开发入口保留在 `windows/README.md`，本次仅发布云端 Linux 服务器版。
