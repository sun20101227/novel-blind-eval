# 账号、验证邮件和 Google Drive

## 初次配置

1. 启动程序，使用 **admin / admin** 登录。Windows 在软件窗口内操作，Linux 访问部署的网站。
2. 在“账户”修改管理员密码。此默认账号仅首次建库时创建，重启、更新不会重置密码。
3. 在“邮件与云盘设置”填写 SMTP 主机、端口、加密方式、用户名、密码和发件人。支持 STARTTLS（通常 587）和 SSL（通常 465）。点保存，再填写自己的邮箱发送测试邮件。
4. 读者填写用户名、邮箱和至少 8 位密码注册；输入邮件中的 6 位验证码后登录。验证码 10 分钟过期，最多尝试 5 次，重发间隔至少一分钟。

SQLite 自动建立用户、验证码、会话、集成配置等表，无需额外数据库服务。密码以加盐 scrypt 哈希保存，会话令牌仅存哈希；Cookie 为 HttpOnly / SameSite=Lax。通过 HTTPS 反向代理部署时设置 `TRUST_PROXY=1`，并由代理传入 `X-Forwarded-Proto: https`，Cookie 会加 Secure。旧的 `ADMIN_TOKEN` 仅为脚本管理接口保留，界面无需复制令牌。

管理员可在账户页停用/启用读者；停用立即撤销其登录会话，历史投票保留。读者身份绑定数据库账号，换浏览器登录也沿用同一身份。原来匿名读者的历史票保留，但不会依据旧匿名 Cookie 自动转给新账号。修改密码会退出所有设备。设置中的密码和令牌不会通过读取接口返回；空着保存表示保持原值。

## 授权个人 Google Drive

1. 在 Google Cloud 创建项目，启用 **Google Drive API**，配置 OAuth 同意屏幕并创建“桌面应用”客户端，下载客户端 JSON（例如 `client_secret.json`）。
2. 在自己的电脑上运行 `python tools/authorize_drive.py --client-file client_secret.json`。仅这一项 Google 账户授权使用系统浏览器；Google 禁止在应用内嵌浏览器中进行 OAuth 授权，日常软件操作仍在主窗口内。[Google 桌面 OAuth 文档](https://developers.google.com/identity/protocols/oauth2/native-app)。
3. 工具使用本机回调、state 和 PKCE，申请 `drive.file` 权限，只管理本应用创建的文件。授权后自动创建“人味擂台训练成果”文件夹，将四项 `DRIVE_*` 写入本机 `drive-credentials.env`，不向终端打印令牌。
4. 将四项填到管理员设置页并保存，点“检查云盘文件夹”。使用工具创建的文件夹 ID，不要换成未经本应用授权的任意旧文件夹。
5. 若训练在单独的 GPU 服务器运行，把这四项同时加入那台机器仓库根目录的 `.env`。网页配置只对运行同一数据库的机器生效，不会把凭据自动发送到其他机器。

OAuth 同意屏幕处于 External / Testing 时，Drive 授权的 refresh token 通常 7 天过期；长期自动上传前需按 Google 的流程改为 Production，并重新授权。令牌仍可能因用户撤销或其他 Google 策略失效；失败时程序保留未确认上传的成果。[Google token 有效期说明](https://developers.google.com/identity/protocols/oauth2#expiration)。

## 上传、清理和恢复

SFT、DPO 和合并脚本默认先检查云盘配置与目标文件夹，然后才加载模型。每 200 步生成一次检查点，保存后同步上传；最终 LoRA、tokenizer 和合并模型同样上传。使用 Google 的 resumable upload，每次内存中读取 8 MiB，不生成额外压缩包。[Drive 上传协议](https://developers.google.com/workspace/drive/api/guides/manage-uploads)。

每个文件都有固定远端 ID，断线后查询服务器的已接收偏移量继续上传。只有 Google 返回的文件大小与 MD5 都匹配，且本地文件上传期间没有变化，才删除该本地文件。未完成、校验失败或上传期间被修改的文件会保留，训练中止并提示恢复上传。不同训练请使用不同的 `--out` 空目录。

```bash
# 断网或授权更新后，继续上传剩余文件
python -m renwei.drive outputs/sft

# 从本地的小型上传记录找回最终 LoRA，供合并/推理使用
python -m renwei.drive outputs/sft --download lora --to models/sft-lora
```

输出目录只长期保留 `.drive-state.json` 小型记录（文件 ID、校验值、云盘链接和未完成上传会话）；请备份记录以便使用命令下载，也可直接在 Drive 网页下载文件夹。凭据、输出目录和上传记录均已加入 `.gitignore`。

为了减小检查点，训练默认 `save_only_model=True`，不保存优化器、学习率调度器或 RNG 状态。因此可以下载模型权重继续开展新训练，但不能精确恢复中断时的训练步状态。[Transformers 保存参数](https://huggingface.co/docs/transformers/main_classes/trainer)。

主动下载的模型、基座缓存、训练数据和 GPU 依赖不会被此功能删除；这些是训练/推理输入，不是自动清理的成果。训练过程仍需要一次保存所需的本地临时空间。网站磁盘估算及测量命令见 README。
