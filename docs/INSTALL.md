# Linux 服务器部署与网页管理

当前服务器版为 **server-v2.5.0**。默认采用个人 Google Drive 主存储，需要 **Python 3.12+**；推荐 Ubuntu 24.04 或更新版本。首次部署准备 HTTPS、公开域名、管理口令、凭据目录和进程守护，后续业务维护通过网页完成。模型分组、四协议与自动供稿见 [使用说明](MODEL-SERVICES.md)。

## 首次安装

在云服务商的网页终端、首次启动脚本或镜像构建阶段执行。只运行网站不需要 GPU；建议至少预留 1 GB 内存及 5 GB 应用磁盘，代码更新也需要磁盘空间。应用不写本地业务数据库；严格禁止内存落盘的部署还需关闭 swap / core dump 和代理上传缓冲，见[云盘部署说明](云盘部署.md)。

这是私有仓库，下载需要获授权的 GitHub 账号或限定该仓库的 **Contents: Read-only** token。下面使用认证 CLI 下载发布资产并验证 SHA-256。网站管理员口令与 GitHub token 是不同的凭据。

```bash
set -e
sudo apt-get update
sudo apt-get install -y gh git python3 ca-certificates
python3 -c 'import sys; sys.exit(sys.version_info < (3, 12))'
read -rsp 'GitHub 仓库读取 token：' GITHUB_TOKEN; echo
read -rp '网站公开 HTTPS 根地址（如 https://novel.example.com）：' PUBLIC_URL
export GITHUB_TOKEN PUBLIC_URL
NOVEL_BLIND_EVAL_REPO=sun20101227/novel-blind-eval
NOVEL_BLIND_EVAL_VERSION=server-v2.5.0
NOVEL_BLIND_EVAL_STAGE=$(mktemp -d)
gh release download "$NOVEL_BLIND_EVAL_VERSION" --repo "$NOVEL_BLIND_EVAL_REPO" \
  --pattern 'novel-blind-eval-server-*.tar.gz' --pattern SHA256SUMS.txt --dir "$NOVEL_BLIND_EVAL_STAGE"
(cd "$NOVEL_BLIND_EVAL_STAGE" && sha256sum -c SHA256SUMS.txt)
tar -xzf "$NOVEL_BLIND_EVAL_STAGE/novel-blind-eval-server-${NOVEL_BLIND_EVAL_VERSION#server-}.tar.gz" -C "$NOVEL_BLIND_EVAL_STAGE"
sudo --preserve-env=GITHUB_TOKEN,PUBLIC_URL env \
  SOURCE_DIR="$NOVEL_BLIND_EVAL_STAGE/novel-blind-eval-server-${NOVEL_BLIND_EVAL_VERSION#server-}" \
  bash "$NOVEL_BLIND_EVAL_STAGE/novel-blind-eval-server-${NOVEL_BLIND_EVAL_VERSION#server-}/deploy/install.sh"
unset GITHUB_TOKEN
```

安装脚本创建 `novel-blind-eval` 系统用户和同名 systemd 服务，默认代码在 `/opt/novel-blind-eval`，授权凭据在 `/var/lib/novel-blind-eval-secrets`，更新代码及版本指针在 `/var/lib/novel-blind-eval-releases`。服务通过 `launcher.py` 启动。可通过 `DIR`、`APP_USER`、`PORT` 指定首次部署参数。

域名和 HTTPS 需在首次安装时配置；参考 `deploy/nginx.conf.example`。`PUBLIC_URL` 必须与浏览器实际访问的根地址一致。使用 nginx 时设置 `TRUST_PROXY=1`，后端仅向反向代理开放，勿将应用端口直接暴露公网。保存安装输出中的初次管理口令。

## 第一次打开网站

1. 在 `/settings` 输入首次管理口令。云盘尚未授权时，这个页面仍可访问。
2. 在创建 OAuth Client ID 的同一个 Google Cloud 项目里[启用 Google Drive API](https://console.cloud.google.com/apis/library/drive.googleapis.com)（顶部先选项目；显示“管理”表示已经启用）。填写 Google OAuth **Web application** Client ID / Secret，在 Google Cloud 登记页面显示的回调地址，然后授权个人 Google 账号。申请范围为 `drive.file`。
3. 云盘初始化后，在 `/login` 用用户名 `admin` 和首次管理口令登录；到 `/account` 修改账号密码。已有云盘账号不会被重置。
4. 在 `/settings` →「邮件与验证」配置 SMTP、验证开关及邮件模板，在 `/account` 绑定邮箱。默认要求读者验证邮箱；关闭后可以直接登录，但邀请口令要求仍保留。
5. 在 `/settings` 填写模型、私人 GitHub 仓库、分支和只读 token。安装脚本保存的 GitHub token 可复用；过期后在网页更换。

服务器只保留授权凭据和代码。账号、邮箱、密码哈希、会话、文章、投票和非密钥设置随内存数据库同步保存到个人 Drive。每次变更经云盘确认才返回成功；连接失败暂停读写，不创建本地业务数据库。Google 授权、SMTP 和模型可用性需用自己的服务配置完成验证。

### 密码的传输与保存

注册、登录和修改密码等需要校验密码的操作，通过同源 HTTPS 请求提交原始密码。浏览器开发者工具的 Network / Payload 会显示浏览器持有的请求内容，这不能说明网络上以明文传输。公网部署必须使用 HTTPS；浏览器到 HTTPS 终结点之间由 TLS 加密。反向代理到应用的连接也应限制在本机或受保护的网络内。

服务器使用每个密码独立的随机盐和 `scrypt` 计算密码哈希，账户表只保存哈希，不保存原始账号密码。不要用可重放的前端哈希代替 HTTPS。2.1.3 起，邮箱验证只发送邮箱与验证码，请求找回验证码只发送邮箱；注册完成或切换账户操作时清空原密码框。

### Google 授权后仍无法连接

2.0.1 的授权结果页区分授权交换、服务器凭据保存、云盘初始化三个阶段。显示“凭据已保存 · 未连接”说明已经保存离线凭据，但不能证明凭据仍有效；具体原因会保留在系统设置的存储状态中。

- **Drive API 未启用**：在 OAuth Client ID 所属项目启用 API，等几分钟后点击“重新连接云盘”，无需重新创建客户端或反复授权。
- **客户端配置无效**：确认 Client ID 与 Client Secret 来自同一个 Web 应用，填写正确值后重新授权。
- **浏览器校验失败**：浏览器访问域名须与 `PUBLIC_URL` 的回调域名一致；允许本站 Cookie，在同一个浏览器中完成。
- **授权会话过期**：从设置重新开始，10 分钟内完成，期间勿重启服务器。此部署应运行单个业务实例。
- **空间、额度或网络问题**：按提示处理后重连；读写继续暂停，业务数据不会改存本地。

2.0.0 只显示笼统错误，不能据此判断具体原因。先检查同项目的 Drive API 开关并重连。连接恢复后可从网页安装 2.0.1；若仍无法连接，旧版更新器依赖可用的云盘，此时需从云服务商部署面板更新程序到 2.0.1，保留原凭据目录、环境配置及云盘数据，再按新提示排查。发布 Release 本身不会替换正在运行的服务器程序。

## 日常网页入口

| 要做什么 | 网页位置 |
|---|---|
| Google OAuth、重新连接、查看保存状态 | `/settings` → 云盘与保存 |
| 模型地址、密钥、生成和阅读设置 | `/settings` → 网站与模型 |
| 邮箱验证开关、SMTP、邮件模板、预览和测试邮件 | `/settings` → 邮件与验证（也可使用 `/integrations`） |
| 上传小说 TXT、导入续写情境 | `/settings` → 导入小说 |
| 文件、导出、手动备份、数据库恢复 | `/settings` → 文件与恢复 |
| 私人仓库 token、检查更新、安装和代码回滚 | `/settings` → 项目更新 |
| SMTP、测试邮件、独立模型密钥 | `/integrations` |
| 写法审核、生成任务、偏好总结、禁用词 | `/admin` |
| 修改密码、绑定邮箱、停用读者 | `/account` |
| 邮件找回密码 | `/login` → 忘记密码 |

Drive 主文件每次修改后立即保存。定期 Drive 备份暂不开放；手动备份和更新前恢复点也需结合 Google 条款评估用途，见[存储规则](云盘部署.md)。备份包含私人账号和业务数据，勿公开分享。原始 TXT 与独立文件需要分别保留。

### 管理员账号与密码

新建 Drive 数据库的管理员用户名为 `admin`，初始登录密码是创建数据库时的管理口令 `ADMIN_TOKEN`。未手动设置时，口令由程序随机生成，首次启动输出并存入主机 `SECRETS_FILE` 的 `admin_token`。已有数据库、迁入账号和已修改的密码全部沿用，不会因更新而重置；数据库只保存密码哈希，不能反查当前密码。

`/settings` 的管理口令和 `/login` 的账号密码初始相同，此后独立：更换管理口令不会自动修改管理员登录密码。登录后在 `/account` 改密并绑定邮箱；忘记已修改的密码可使用已验证邮箱找回。显式本地演示首次创建的账号仍为 `admin/admin`；旧默认密码账号迁入云盘后必须先改密。

### 验证开关与邮件模板

开关默认开启，升级不改变已有验证要求。关闭时注册仍需填写邮箱，但不发送注册验证码、可直接登录；系统保留该邮箱未验证状态，不允许用它找回密码。读者可以主动验证或在账户页绑定验证邮箱。重新开启后，未验证账号的登录及已有会话均暂停访问，验证成功后恢复。绑定或更换邮箱、找回密码始终要求验证码。

模板支持纯文本或 HTML，自定义主题和正文。HTML 邮件同时带纯文本版本，插入的站名及用户名会转义。注册、绑定和找回共用模板，`{purpose}` 自动区分用途；另支持 `{site_name}`、`{username}`、`{code}`、`{minutes}`。正文必须有 `{code}`；不执行模板表达式或代码。

可直接粘贴的 HTML 正文示例：

```html
<div style="padding:24px;background:#f5f2ec;color:#333">
  <h2>{site_name}</h2><p>你好，{username}：</p>
  <p>本次操作：{purpose}</p>
  <strong style="font-size:28px">{code}</strong>
  <p>{minutes} 分钟内有效。请勿转发；如非本人操作请忽略。</p>
</div>
```

「预览当前模板」只渲染示例，不保存也不发邮件；「用已保存模板发送测试邮件」才会发送。测试验证码不具备验证账户的效力。开关与模板随云盘数据库保留，SMTP 密码继续仅存在主机凭据文件。

## 后续代码更新

使用 2.0 配套启动器完成安装后，`/settings` 固定下载已确认的 GitHub 提交，验证更新协议、路径和 Python 语法。切换前暂停新模型步骤，等待当前请求保存检查点并创建云盘恢复点；启动健康检查失败时自动恢复旧代码和更新前云盘快照。支持当前数据结构的代码可直接回滚；不支持时须先在“文件与恢复”选择对应升级前恢复点。

升级 Python、基础系统、启动器协议、证书或 Docker 基础镜像属于部署层操作。Docker 默认方案同样由启动器支持兼容代码的网页更新，基础镜像仍从云平台部署面板更新。

## 从 1.x 迁移

2.0 改变了发布包名、Python 包名、启动协议和默认存储。**1.x 更新器不能直接安装这个包**；不要将它当成一次普通的旧站网页更新。

先在旧站“云端运维”下载数据库备份，并保留旧站及其独立禁用词、原始 TXT。通过云服务商控制台部署 Python 3.12+ 和新的启动器；新站授权 Drive 后，从 `/settings` 上传旧 SQLite 数据库恢复，账号和投票随数据库迁移。独立禁用词从管理页粘贴，原始 TXT 从网页上传。确认迁移结果后再处理旧副本；本程序不会自动删除旧服务器文件。

这次基础部署迁移之后，授权、模型、邮件、数据维护与兼容代码更新均在网页中进行。主机离线、DNS 或证书故障仍需使用云服务商控制台恢复。

## 显式本地 / GPU 模式

`STORAGE_BACKEND=local` 保留旧工作流：`/operations` 管理本地文件、训练集、备份和 GPU 任务，`/update` 使用 Release / Git 更新及回滚，`/integrations` 管理服务配置。这一模式会写本地数据库、日志、缓存和训练成果，不符合“业务数据只在个人云盘”的要求。

GPU 环境需在首次部署时准备 CUDA、硬件和 `train/requirements.txt`，当前没有跨实例训练调度。详见 [训练说明](TRAINING.md)。Windows 客户端的独立打包方式见 `windows/README.md`；本 Release 仅提供服务器包。


## 模型测试、页面导航与小说原文件（2.2.0）

在「系统设置 → 模型服务」添加分组 Key，系统自动获取目录，再勾选模型和设置调用协议。新模型不提供手填 ID；目录不可用时在原分组显示原因。默认流式接收，可在绑定参数中关闭。公网服务填写可从网站服务器访问的 HTTPS 地址，Docker 内的 `127.0.0.1` 仅指网站容器自身。

已登录管理员进入系统设置不必再次输入管理口令；尚未配置云盘或没有管理员会话时保留口令入口。站内切换采用局部导航，更新后第一次刷新或检测到资源版本变化时会完整载入新版。

「内容管理 → 导入小说与云端素材」可单独保存 TXT（最大 16 MiB），并从云盘小说库预览及再次导入。上传后的原文件直接存于 Drive，解析读取也走 Drive；无需将小说放入 Docker 卷。部署层仍须按云盘部署说明关闭请求磁盘缓冲、swap 和 core dump，才能避免操作系统或代理写出内存副本。

「内容管理 → 编辑/复制写法 → 写作流程」可启用分场景审稿流程。预览确认调用量后再开始，失败后选择补缺可复用成功阶段。旧写法仍使用原流程，不会静默混合新旧实验数据。详细迁移、验收限制及降级注意事项见 [2.2.0 发布说明](releases/server-v2.2.0.md)。

## 2.5 管理员 API 密钥迁移

系统设置 → 访问权限可生成独立管理员 API 密钥。新安装与升级默认均未启用。它只用于 `/api/admin/...`，不替换登录密码、旧管理口令或自动上传令牌。示例及接口见 [管理员 API](ADMIN-API.md)。

主机凭据目录新增 `admin-api-key.json`，仅存 SHA-256 摘要、掩码和创建时间。文件必须对服务账户可写并受限访问；Docker 部署继续持久挂载原凭据目录。它不随 Drive 数据恢复，搬迁主机时单独迁移该文件或重新生成密钥。凭据写入失败保留旧密钥；重置响应丢失可用管理员账号或旧管理口令再次重置。不要将凭据目录打进发布包或 Git。

发布服务器包不等于部署完成。升级后先检查实际运行版本，再完成 Drive、SMTP 和模型的有限调用验收；本轮未替用户执行生产升级。
