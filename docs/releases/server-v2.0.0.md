服务器部署版：个人 Google Drive 主存储、网页维护与统一的 novel-blind-eval 界面。

- 业务数据只持久保存到个人 Google Drive，SQLite 在内存运行；每次修改等待云盘确认，保存失败则暂停读写。Google 授权凭据、SMTP / 模型密钥和 GitHub 令牌保存在服务器凭据配置。
- `/settings` 提供 Google OAuth、模型设置、TXT 导入、文件与恢复、私人 GitHub 仓库更新与回滚；云盘未连接时仍可打开设置。后续兼容代码更新由 `launcher.py` 负责重启与健康检查。
- 保留管理员 / 读者账号、邮件验证、密码找回、CSRF、投票发题校验、读者偏好总结和多模型写法。
- 统一项目名称与页面导航，使用自托管字体。显式本地 / GPU 模式保留训练集导出、训练运维和原有 Release 更新功能。

### 安装与下载

需要 **Python 3.12+**，推荐 Ubuntu 24.04 或更新版本。下载 `novel-blind-eval-server-v2.0.0.tar.gz` 和 `SHA256SUMS.txt`，按[此版本安装说明](https://github.com/sun20101227/novel-blind-eval/blob/server-v2.0.0/docs/INSTALL.md)通过认证 CLI / API 下载、校验与部署。私有仓库不提供匿名资产下载。

首次部署设置 HTTPS、`PUBLIC_URL`、管理口令、凭据及代码目录权限，并使用 `launcher.py` / 配套 systemd 服务启动。在 `/settings` 授权 Google Drive 后，新管理员用户名为 `admin`，初始密码是首次管理口令；已有云盘账号不会被重置。

### 从 1.x 迁移

**这是一次部署方式变更，不是 1.x 旧更新器的直接兼容包。** 包名、Python 包名、更新协议和默认存储都已改变。旧版更新器不能直接安装本包；请先通过旧站网页下载数据库备份，再通过云平台控制台部署 2.0 环境。Python 和进程守护的升级需要部署层操作。

新站授权 Drive 后，在 `/settings` 上传旧数据库恢复。账号和投票随数据库迁移；独立禁用词和原始 TXT 从网页重新导入。程序不会删除旧服务器上的数据副本。迁移完成后的日常授权、配置、导入、恢复和兼容代码更新均可在网页完成。

Drive 定期备份暂不开放；每次变更直接更新主文件。手动备份及更新前恢复点的用途仍需评估 [Google Drive API 条款](https://developers.google.com/workspace/drive/api/terms)，详见[存储边界与限制](https://github.com/sun20101227/novel-blind-eval/blob/server-v2.0.0/docs/云盘部署.md)。GPU 训练会使用本地文件，仅适用于显式 `STORAGE_BACKEND=local` 的独立环境。

发布流程运行自动测试，并从打包后的归档启动未授权实例，核对网页设置可访问、管理权限、提交编号和不创建本地业务数据库。实际 Google 授权、SMTP 和目标服务器部署仍取决于所配置的服务；本次发布不会自动修改正在运行的服务器。
