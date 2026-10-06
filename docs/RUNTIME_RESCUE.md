# 后端有界运行时与独立救援

`launcher.py` 保持监督进程，业务运行在单独子进程；救援 HTTP 监听在监督进程。业务线程池耗尽、Drive 超时、业务进程被终止时，救援不需要查询业务库或调用业务鉴权。部署默认不开端口；启用 `RESCUE_PORT=9001` 后仅监听 `127.0.0.1`，不要加公网反代。

## 部署与配置

这是稳定启动器的升级，单纯网页更新业务代码不会替换已安装的 `launcher.py`。由运维在维护窗口先暂停任务、等云盘保存完成，停止服务，备份稳定启动器，再将本轮 `launcher.py`、`novel_blind_eval/runtime.py`、`novel_blind_eval/rescue.py` 安装到稳定启动器目录；`logs.event(operation, error=...)`、`logs.tail(n)` 保持兼容。业务发布目录也必须包含同版本运行时。不要替换 `.env`、凭据、更新状态或业务数据。

参考 [systemd 配置增量](../deploy/runtime-rescue.service.conf.example)，随后执行 `sudo systemctl daemon-reload` 和 `sudo systemctl restart novel-blind-eval`。这些是部署说明，本分支未操作线上服务。

- `RESCUE_PORT`：默认 `0`（关闭）；云盘模式 supervisor 启用救援。本地模式原有启动方式保持兼容，未接入该救援循环。
- `NOVEL_RUNTIME_CONTROL`：默认 `UPDATES_DIR/control`。目录包含独立 `token`、暂停/排空标记、无正文的运行状态。Linux 新建目录为 `0700`、令牌 `0600`；已有目录及 Windows 须由运维配置仅服务账号/管理员可访问的 ACL。不要放到静态目录、共享盘或公开备份。
- `NOVEL_CHILD_MEMORY_MIB`：默认 `0`。Linux 可设置子进程地址空间上限，例如 `2048`，最少 `256`；不限制 supervisor。它是虚拟地址空间上限，需为 SQLite 快照、线程栈和上传缓冲留余量。Windows 不支持该选项。主机或同一 systemd cgroup 整体被 OOM 杀死时仍需主机控制台。
- HTTP 默认：只读 `8+8`、写入 `4+8`、统计 `2+2`、管理 `2+4`、健康 `2+8`、大上传 `1+1`（工作线程 + 等待额度）；总请求工作线程 19。头部待处理连接最多 128（配置上限 256），另有 1 个接入等待连接和有限内核 backlog。头部最多 16 KiB、3 秒期限；排队超过 250ms 返回 `503`/`Retry-After: 1`。现有请求体大小、读取总期限及权限检查仍生效。
- `HTTP_MAX_WORKERS` 仅调整只读线程（4–64，默认 8）；`HTTP_RESERVED_WORKERS` 调整健康线程（1–4，默认 2）；`HTTP_QUEUE_LIMIT` 调整头部连接额度（16–256）；`HTTP_REQUEST_TIMEOUT` 为请求头/连接初始超时（5–60 秒）。完整头部进入处理器后沿用各业务读取超时。
- 后台生成与导入共用 `BACKGROUND_MAX_JOBS=2`、`BACKGROUND_QUEUE_LIMIT=8`（最大 4、16）。在持久化任务前先预留额度，满载返回 503。单任务默认最多 500 篇（`BACKGROUND_MAX_ARTICLES`，最大 2000）；每任务最多 10 个模型工作线程/待提交 future，全局最多 10 个模型调用、64 个候选等待者。排队任务仍保存为 running，取消在执行前检查，不会调用已取消步骤。
- 模型发现独立 `2+4`；诊断最多 2 个运行任务，不因记录过期丢失运行计数；DNS 解析保留原有最多 4 个解析线程。

## 操作

在服务器上使用只读取令牌文件的客户端，令牌不会出现在 URL 或命令行参数：

```sh
python3 /opt/novel-blind-eval/tools/rescue.py --token-file /var/lib/novel-blind-eval-releases/control/token status
python3 /opt/novel-blind-eval/tools/rescue.py --token-file /var/lib/novel-blind-eval-releases/control/token pause
python3 /opt/novel-blind-eval/tools/rescue.py --token-file /var/lib/novel-blind-eval-releases/control/token restart
```

`restart` 返回接受后，再运行 `status` 核对 `pending`、`result` 和新 PID。暂停不丢弃已返回的模型结果：结果仍走原保存流程，新的步骤和周期任务停止。安全重启等待本轮排空标记对应的新鲜心跳：业务池、后台任务、模型调用、周期任务和云盘写锁均空闲。最多等待 120 秒；未排空则保留进程并报告 blocked，后台保持暂停。救援 status 在等待排空期间仍可用。

`resume` 解除暂停；保存的任务仍通过任务页既有继续/重试流程处理，不会自动重放结果不确定的模型请求。`rollback` 只接受更新状态中记录的 previous，校验安装目录、协议和数据能力，排空后切换代码，保留当前业务数据，不恢复旧备份覆盖新写入。不兼容、升级待确认或恢复中的状态交主机运维处理。

挂死时如明确接受“在途模型/Drive 结果可能不确定”，才执行：

```sh
python3 /opt/novel-blind-eval/tools/rescue.py --token-file /var/lib/novel-blind-eval-releases/control/token --acknowledge-uncertain force-restart
```

重启后保持暂停，先检查云盘权威数据与 uncertain 账本，再决定重试。此操作不能保证保留尚未得到云盘确认的内存内容。没有任意 shell、路径、代码上传或自由选择回滚版本接口。救援记录复用脱敏 `logs.event`，只记录操作名/错误类型/编号，不记录令牌、正文或上游响应。

远程可直接 SSH 执行上述主机命令；或者 `ssh -N -L 9001:127.0.0.1:9001 user@server` 建立隧道，再用本地客户端及安全复制且限制权限的令牌文件访问。拒绝携带浏览器 Origin 的请求，不在网页链接访问者自己的 localhost，不复用网站登录会话。

若 supervisor、整台主机、网络或反代也故障，通过 SSH/云主机控制台运行 `sudo systemctl status novel-blind-eval`、`sudo journalctl -u novel-blind-eval -n 100 --no-pager`，检查资源与权限后再重启服务。不要删除版本标签、覆盖更新状态或未经核对就恢复旧业务备份。

## 接口协作与验证

本分支只在 `generation_control.check/guard` 增加暂停检查；`finish/retry/recover`、管理恢复 API 和结构化日志定义由恢复诊断负责人维护。账号认证、`ready()` 的锁忙/故障判定由账号负责人维护，静态缓存及页面逻辑由前端负责人维护。

`tests/test_runtime.py` 覆盖有界任务预留、提交失败释放、HTTP 耗尽/慢请求头、暂停、独立子进程死亡/挂死、认证、强制重启确认、旧心跳拒绝和回滚范围。`tools/load_test.py` 的假模型通过真实任务调度/模型槽/账本保存运行，假 Drive 延迟和丢失确认可重复注入；业务与救援分处不同进程。压测不是公网或生产容量承诺，实测数据见 [性能报告](PERFORMANCE_LOAD_REPORT.md)。
