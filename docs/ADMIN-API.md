# 管理员 API 密钥

普通读者请使用 [个人 API 与用户上传](USER-UPLOADS.md)。`nbe_user_` 密钥不能使用任何管理员接口；即使它属于管理员账号或同时携带管理员 Cookie/旧口令，也不会获得管理权限。

管理员上传仍使用 `POST /api/admin/system/books`，请求体为 `{"name":"小说.txt","data":"文件字节的Base64"}`，最大 16 MiB。新增返回 `uploaded_at`、`uploader` 字段，列表也显示上传者。网页登录上传记录实际账号；全局管理凭据只标记 `admin_api` / `admin_token`，不会假定是某个管理员。原始文件仅保存到 Drive，不自动触发模型。

服务器 2.5.0 起，在 **系统设置 → 访问权限 → 管理员 API 密钥** 生成密钥。
完整值仅在生成或重置成功时返回一次。复制并保存后关闭显示；离开页面会清除页面中的完整值，浏览器不保存它。

这是一把全局管理凭据，没有自动过期时间，权限等同**主管理员**，可访问 `/api/admin/` 下的全部管理接口，包括：

- 账户管理 `/api/admin/users`、`/api/admin/accounts`：列表、详情、审计、停用、改角色、撤销会话和重置密码。以主管理员身份执行，审计记录为主管理员；主管理员账户本身不能被改动。
- 全站模型预算 `/api/admin/model-governance`、提示词演进 `/api/admin/evolution/`、人工 AI 库存计划、未知结果确认等原来只限“已登录主管理员会话”的操作。
- 快速配置与就绪检查 `/api/admin/setup/`（见下方）。

接口原有的数据校验、确认字段（例如 `confirm`、`acknowledge_uncertain`）、调用额度和存储要求仍然适用。
旧的站点管理口令 `X-Admin-Token` 保持原来的权限，不获得主管理员操作。
它独立于管理员账号密码、站点管理口令 `ADMIN_TOKEN` 和自动上传令牌。
网页继续用账号登录；旧的 `X-Admin-Token` 接入保持兼容。

## 调用

将密钥放入请求头 `X-API-Key`。例如，已在运行环境中设置 `NOVEL_ADMIN_API_KEY` 后：

```sh
curl --fail-with-body \
  -H "X-API-Key: $NOVEL_ADMIN_API_KEY" \
  https://novel.yachiyo8000.cn/api/admin/jobs
```

密钥不用于读者登录、投票或 `/api/automation/v1/`。
自动上传协议继续使用自己的 `Authorization: Bearer ...` 令牌；该令牌没有管理员权限。
显式提供错误或空的 `X-API-Key` 将返回 401，即使请求同时带有有效 Cookie 或旧管理口令。
不要把管理员密钥放入网址或查询参数。

## 密钥管理接口

这些接口支持管理员会话、管理员 API 密钥或现有管理口令鉴权。
Cookie 会话的写操作需要 `X-CSRF-Token`；请求携带 Origin 时必须满足本站来源规则。

| 方法与路径 | 返回值 |
| --- | --- |
| `GET /api/admin/system/admin-api-key` | `exists`、`masked_key`、`created_at`，不返回完整密钥或摘要 |
| `POST /api/admin/system/admin-api-key/regenerate`，JSON `{}` | `key` 及上述状态；新值替换旧值 |
| `DELETE /api/admin/system/admin-api-key`，空请求体 | `{"ok":true}`；重复撤销也成功 |

所有响应禁止缓存。重置后旧密钥立即失效，撤销后新请求不能再使用它。
上传在读取正文前及执行操作前重新验证，读取过程中撤销的密钥不能提交该上传。
已经获准启动的后台任务继续运行，需到任务页面单独取消。
生成响应丢失时，通过管理员账号或旧管理口令重新生成即可。

## 存储、迁移和恢复

- 密钥包含 256 位随机数据，以 `nbe_admin_` 开头。主机只保存 SHA-256 摘要、掩码及创建时间。
- 文件为 `SECRETS_FILE` 同目录下的 `admin-api-key.json`，采用受限权限和原子替换。Docker 继续挂载原凭据目录。
- 凭据保存失败会保留旧密钥；不会返回一个尚未保存的新密钥。
- 旧版本升级后默认未启用，现有账号、密码和管理口令均不重置。
- 业务数据库和 Drive 备份不包含此凭据，恢复旧业务数据不会复活撤销的密钥。
- 云盘未连接时，仍可用旧管理口令或已生效的管理员 API 密钥管理凭据及调用原有恢复入口。
- 回退到 2.4.x 时新鉴权方式不可用，仍可用原账号及管理口令；旧版凭据解析不会受独立文件影响。

本功能不记录完整密钥、请求正文或凭据摘要。生成与撤销仅记录操作类别。

## 快速配置与就绪检查

| 方法与路径 | 说明 |
| --- | --- |
| `POST /api/admin/setup/quick`，JSON `{"base_url","api_key","model","protocol"}` | 一步完成：保存分组、获取目录（服务商不提供目录时按 `model` 试调用）、绑定模型、设为生成默认模型（素材处理和反馈改进已有可用模型时保持不变）并测试。返回 `steps` 逐步结果。只填地址和密钥时会返回 `needs_model` 和目录，再带 `group_id` 和 `model` 调一次即可。 |
| `POST /api/admin/setup/manual-model`，JSON `{"group_id","model","protocol"}` | 给已有分组手动添加模型 ID，试调用成功才加入可选模型。 |
| `GET /api/admin/setup/readiness`，可加 `?library=1` | 人工 vs AI、长篇、自动任务各自还差什么；`library=1` 会列云盘公共书库核对可用于盲测的 TXT。 |

试调用和测试会发送一条简短请求，可能计费。

