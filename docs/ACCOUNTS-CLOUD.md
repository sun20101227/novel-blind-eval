# 账号、邮件与存储模式

服务器 2.5.003 增加 **我的上传** 与个人 API 密钥：用户可上传小说、粘贴文本、查看自己的写法投稿，真实提交账户自动记录。个人密钥无管理、生成、自动化供稿或投票权限，详情及脚本见 [用户上传与 API 使用说明](USER-UPLOADS.md)。

默认 `STORAGE_BACKEND=drive`：先在 `/settings` 用首次管理口令授权 Google Drive。云盘数据库初始化后，新管理员用户名为 `admin`，初始密码等于该管理口令；已有账号密码不会被重置。随后登录 `/login`，在 `/account` 改密码、绑定邮箱；管理员可停用读者并撤销其会话。

在 `/settings` 配置 SMTP、验证邮件和模型服务（`/integrations` 会转到对应设置）。SMTP 密码、模型密钥和 OAuth 刷新令牌保存在服务器受限凭据文件；账户以同一凭据卷中的独立 SQLite 为准，保存用户名、邮箱、密码哈希、验证记录、会话和必要的邮件／邀请配置。云盘故障时仍可注册和登录；重启不丢账号。详细迁移、存储边界和恢复限制见 [账户存储](ACCOUNT-STORAGE.md)。读者是否必须验证邮箱取决于管理员设置；旧匿名 Cookie 不授予投票权限，旧投票数据保留。已有登录会话兼容旧 Cookie 名。

`/settings` 提供云盘授权、模型、TXT 导入、导出、恢复和私人 GitHub 更新。每次数据库变更等待云盘确认，失败则暂停读写；不会建立本地业务数据库或运维日志。定期 Drive 备份暂不开放，参见 [云盘部署说明](云盘部署.md) 中的条款说明。

以下旧流程仅用于显式 `STORAGE_BACKEND=local` 的离线演示或 GPU 训练环境；会产生本地业务数据，并不适用于无业务落盘部署。本地新管理员初始密码为 `admin`，应立即更换。


## 初次配置

1. 启动程序，使用 **admin / admin** 登录。Windows 在软件窗口内操作，Linux 访问部署的网站。
2. 在“账户”修改管理员密码。此默认账号仅首次建库时创建，重启、更新不会重置密码。
3. 在“邮件与云盘设置”填写 SMTP 主机、端口、加密方式、用户名、密码和发件人。支持 STARTTLS（通常 587）和 SSL（通常 465）。点保存，再填写自己的邮箱发送测试邮件。
4. 读者填写用户名、邮箱和至少 8 位密码注册；输入邮件中的 6 位验证码后登录。验证码 10 分钟过期，最多尝试 5 次，重发间隔至少一分钟。

SQLite 自动建立用户、验证码、会话、集成配置等表，无需额外数据库服务。密码以加盐 scrypt 哈希保存，会话令牌仅存哈希；Cookie 为 HttpOnly / SameSite=Lax。通过 HTTPS 反向代理部署时设置 `TRUST_PROXY=1`，并由代理传入 `X-Forwarded-Proto: https`，Cookie 会加 Secure。旧的 `ADMIN_TOKEN` 仅为脚本管理接口保留，界面无需复制令牌。

管理员可在账户页停用/启用读者；停用立即撤销其登录会话，历史投票保留。读者身份绑定数据库账号，换浏览器登录也沿用同一身份。原来匿名读者的历史票保留，但不会依据旧匿名 Cookie 自动转给新账号。修改密码会退出所有设备。设置中的密码和令牌不会通过读取接口返回；空着保存表示保持原值。

管理员可在账户页绑定邮箱（需当前密码和邮箱验证码），读者可用同一流程修改邮箱。登录页“忘记密码”发送找回验证码，重设密码后退出所有设备。找回与注册验证码相互独立，10 分钟有效、最多尝试 5 次、使用后失效。请先配置 SMTP 并绑定管理员邮箱，避免忘记密码后需要维护数据库。

## 在网页授权个人 Google Drive

1. 在 Google Cloud 创建项目并启用 **Google Drive API**，配置 OAuth consent screen，创建 **Web application** 类型的 OAuth Client。服务器不需要下载 JSON，也不需要运行项目命令。[Google Web Server OAuth 文档](https://developers.google.com/identity/protocols/oauth2/web-server)
2. 登录服务器网页，用 `admin` 打开“邮件与云盘设置”，先填写 Client ID 和 Client Secret 并保存。页面会显示本服务器的回调地址，把它复制到 Google Cloud 的 Authorized redirect URIs 后保存。
3. 回到设置页点击“连接 Google Drive”，在 Google 页面登录个人账号并允许访问。回调、令牌交换、账号显示和「novel-blind-eval训练成果」文件夹创建都会自动完成。
4. 连接成功后，Refresh Token 和文件夹 ID 保存在 SQLite 的集成设置表中，页面不会显示秘密值；训练脚本会自动读取同一数据库配置。你不需要登录服务器、运行授权命令、填写数据库或手工输入文件夹 ID。
5. 如果训练在另一台独立 GPU 服务器运行，它使用的是另一份配置；需要在那台机器的网页上重新连接同一个 Google 账号，或由管理员以安全方式配置它。网站不会把云盘凭据通过普通读者接口返回。

OAuth 只申请 `drive.file`，程序只能管理自己创建的训练成果文件。服务器必须通过稳定域名访问；本地临时测试也可以用 `http://127.0.0.1:8000`，但这个精确地址必须加入 Google Cloud 的回调白名单。Google 授权页面会在系统浏览器中打开，这是 Google OAuth 的要求；网站其余操作仍在服务器网页内完成。

OAuth 同意屏幕处于 External / Testing 时，Drive 授权的 refresh token 通常 7 天过期；长期自动上传前需按 Google 的流程改为 Production，并重新授权。令牌仍可能因用户撤销或其他 Google 策略失效；失败时程序保留未确认上传的成果。[Google token 有效期说明](https://developers.google.com/identity/protocols/oauth2#expiration)。

## 上传、清理和恢复

服务器日常操作使用“云端运维”：上传小说、导入评测情境、导出和下载训练集；准备好 GPU 的实例可启动/取消训练、合并模型、继续上传及取回 LoRA。下面命令仅为开发调试参考，网页用户无需执行。运行模型仍需要首次部署时准备的 GPU 环境；当前不提供跨实例调度。

SFT、DPO 和合并脚本默认先检查云盘配置与目标文件夹，然后才加载模型。每 200 步生成一次检查点，保存后同步上传；最终 LoRA、tokenizer 和合并模型同样上传。使用 Google 的 resumable upload，每次内存中读取 8 MiB，不生成额外压缩包。[Drive 上传协议](https://developers.google.com/workspace/drive/api/guides/manage-uploads)。

每个文件都有固定远端 ID，断线后查询服务器的已接收偏移量继续上传。只有 Google 返回的文件大小与 MD5 都匹配，且本地文件上传期间没有变化，才删除该本地文件。未完成、校验失败或上传期间被修改的文件会保留，训练中止并提示恢复上传。不同训练请使用不同的 `--out` 空目录。

```bash
# 断网或授权更新后，继续上传剩余文件
python -m novel_blind_eval.drive_backup outputs/sft

# 从本地的小型上传记录找回最终 LoRA，供合并/推理使用
python -m novel_blind_eval.drive_backup outputs/sft --download lora --to models/sft-lora
```

输出目录只长期保留 `.drive-state.json` 小型记录（文件 ID、校验值、云盘链接和未完成上传会话）；请备份记录以便使用命令下载，也可直接在 Drive 网页下载文件夹。凭据、输出目录和上传记录均已加入 `.gitignore`。

为了减小检查点，训练默认 `save_only_model=True`，不保存优化器、学习率调度器或 RNG 状态。因此可以下载模型权重继续开展新训练，但不能精确恢复中断时的训练步状态。[Transformers 保存参数](https://huggingface.co/docs/transformers/main_classes/trainer)。

主动下载的模型、基座缓存、训练数据和 GPU 依赖不会被此功能删除；这些是训练/推理输入，不是自动清理的成果。训练过程仍需要一次保存所需的本地临时空间。网站磁盘估算及测量命令见 README。
