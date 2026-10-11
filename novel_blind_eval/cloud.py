"""Drive is authoritative for business data; its SQLite copy is memory-only.

Every commit is uploaded before success is returned. An uncertain network outcome
locks the store until a fresh download reconciles it. No disk fallback exists.
"""
import json
import hashlib
import os
import sqlite3
import time
import threading
from collections import deque
from datetime import datetime, timezone

from . import config, credentials, drive, logs, db


class Unavailable(Exception):
    pass


CAPACITY_WARNING = 0.5      # 主库超过上限的一半提醒，超过 3/4 告警：每次写入都要整库上传
CAPACITY_DANGER = 0.75


def capacity(size, limit=None):
    limit = limit or drive.MAX_FILE
    ratio = size / limit
    level = "danger" if ratio >= CAPACITY_DANGER else "warning" if ratio >= CAPACITY_WARNING else "ok"
    return dict(bytes=size, limit_bytes=limit, ratio=round(ratio, 4), level=level)


def commit_summary(elapsed, failures):
    """最近若干次云盘确认保存的耗时（毫秒）。只统计成功的保存，失败另计。"""
    times = sorted(elapsed)
    def at(q):
        return int(times[min(len(times) - 1, int(q * len(times)))] * 1000) if times else None
    return dict(count=len(times), p50_ms=at(0.5), p95_ms=at(0.95), max_ms=at(1.0) if times else None,
                last_ms=int(elapsed[-1] * 1000) if elapsed else None, failures=failures)


class Store:
    def __init__(self):
        self.lock = threading.RLock()
        # Readers use only the last Drive-confirmed image. Never wait for a
        # writer's network request or expose its unconfirmed working copy.
        self.read_lock = threading.RLock()
        self.read_local = threading.local()
        self.read_memory = None
        self.read_data = None
        self.read_available = False
        self.read_epoch = 0
        self.client = None
        self.memory = None
        self.durable = b""
        self.error = "请先在系统设置中授权 Google Drive"
        self.saved_at = ""
        self.maintenance = False
        self.backup_error = ""
        self.last_backup = ""
        self.active_tasks = 0
        self.account_sync = False
        self.account_baseline = None
        self.connections = 0
        self.pending_write = None
        self.commit_elapsed = deque(maxlen=200)
        self.commit_failures = 0
        from .storage_recovery import Coordinator
        self.recovery = Coordinator(self)

    def begin_task(self):
        with self.lock:
            self.require()
            self.active_tasks += 1

    def end_task(self):
        with self.lock:
            self.active_tasks = max(0, self.active_tasks - 1)

    def require(self):
        if self.error or self.memory is None or self.maintenance:
            raise Unavailable(self.error or "正在更新或恢复，请稍后再试")

    @staticmethod
    def database(data=None):
        c = sqlite3.connect(":memory:", check_same_thread=False)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA temp_store=MEMORY")
        c.execute("PRAGMA trusted_schema=OFF")
        try:
            if data:
                if not data.startswith(b"SQLite format 3\x00") or len(data) > drive.MAX_FILE:
                    raise Unavailable("不是受支持的 SQLite 数据库")
                # Online SQLite backups may retain the WAL header. There is no WAL file in memory.
                data = data[:18] + b"\x01\x01" + data[20:]
                c.deserialize(data)
                if c.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise Unavailable("云盘数据库校验失败，已停止加载")
                tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if not {"premises", "variants", "texts", "participants", "judgments", "meta"} <= tables:
                    raise Unavailable("数据库缺少必要的数据表")
            c.execute("PRAGMA journal_mode=MEMORY")
            c.execute("PRAGMA foreign_keys=ON")
            return c
        except Exception:
            c.close()
            raise

    def attach(self, client):
        return self.recovery.reconnect(client)

    def _attach(self, client, *, automatic=False, check=lambda: None):
        from . import auth, db, seed
        with self.lock:
            if self.active_tasks:
                raise Unavailable("后台请求尚未结束，请稍后重新连接")
            if self.memory is not None and not self.error:
                if self.memory.execute("SELECT 1 FROM jobs WHERE status='running' LIMIT 1").fetchone():
                    raise Unavailable("请等生成或导入任务结束再重新连接")
            self.read_available = False
            self.read_epoch += 1
            try:
                data = client.open()
                check()
                if automatic:
                    if not data:
                        raise drive.DriveError('自动恢复未核对到主文件，请在网页确认后重连', category='not_found')
                    pending = self.pending_write
                    if pending:
                        actual = hashlib.sha256(data).hexdigest()
                        if ((pending['file_id'] and pending['file_id'] != getattr(client, 'file_id', '')) or
                                actual not in (pending['before'], pending['after'])):
                            raise drive.Conflict('未确认写入期间远端内容或身份变化，请人工核对')
                        self.recovery.reconciliation = 'confirmed' if actual == pending['after'] else 'not_applied'
            except Exception as exc:
                self.error = str(exc) if isinstance(exc, drive.DriveError) else '读取云盘失败，请重新连接核对'
                raise
            self.client = client
            memory = None
            try:
                memory = self.database(data)
                from .migration import sanitize
                sanitize(memory)
            except Exception:
                if memory is not None:
                    memory.close()
                self.error = "云盘数据库校验失败，请在本页选择云盘备份恢复"
                raise Unavailable(self.error) from None
            if self.memory is not None:
                self.memory.close()
            self.memory, self.client, self.durable = memory, client, data or b""
            self.pending_write = None
            self.error = ""
            self.maintenance = False
            self.account_sync = False
            try:
                db.init()
                self.initialize_accounts()
                seed.seed()
                from .generation_control import recover
                recover()
                from . import automation
                automation.recover()
                from . import downloads
                downloads.recover()
                settings.apply()
                clear_caches()
                from . import maintenance
                admins = maintenance.snapshot(self.memory)
                maintenance.confirmed(self.memory, admins)
                check()
                self.read_available = True
            except Exception as exc:
                self.error = str(exc) if isinstance(exc, (auth.AuthError, drive.DriveError, Unavailable)) else "加载云盘数据失败，请重新连接或检查备份"
                error = Unavailable(self.error)
                error.storage_failure = getattr(exc, 'storage_failure', exc)
                raise error from None

    def connect(self):
        if getattr(self.read_local, "depth", 0):
            return self.read()
        self.lock.acquire()
        try:
            self.require()
            if self.account_sync and not self.connections:
                from . import accounts
                try:
                    accounts.project(self.memory)
                    # Projection may open a SQLite transaction. Finish it in
                    # memory so callers can BEGIN; only Store.commit confirms
                    # durability, and no reader may see unconfirmed changes.
                    self.memory.commit()
                except Exception as exc:
                    self.restore_memory()
                    self.error = str(exc) if isinstance(exc, accounts.auth.AuthError) else '账户同步失败，请重新连接核对；账户库保持不变'
                    raise Unavailable(self.error) from None
                self.account_baseline = accounts.snapshot(self.memory)
            self.connections += 1
            return Connection(self)
        except Exception:
            self.lock.release()
            raise

    def read(self, *, timeout=None):
        acquired = self.read_lock.acquire() if timeout is None else self.read_lock.acquire(timeout=timeout)
        if not acquired:
            raise Unavailable('云盘快照正忙，请稍后重试')
        try:
            epoch = self.read_epoch
            self.require()
            if not self.read_available or not self.durable:
                raise Unavailable("正在加载云盘数据，请稍后再试")
            depth = getattr(self.read_local, "depth", 0)
            if depth and self.read_local.epoch != self.read_epoch:
                raise Unavailable("云盘数据已重新加载，请重试")
            data = self.durable
            if not depth and self.read_data is not data:
                # This image was validated/created locally and confirmed by
                # Drive. Cache one separate SQLite copy, not one per HTTP poll.
                candidate = sqlite3.connect(":memory:", check_same_thread=False)
                try:
                    candidate.row_factory = sqlite3.Row
                    candidate.execute("PRAGMA temp_store=MEMORY")
                    candidate.execute("PRAGMA trusted_schema=OFF")
                    candidate.deserialize(data[:18] + b"\x01\x01" + data[20:])
                    candidate.execute("PRAGMA query_only=ON")
                except BaseException:
                    candidate.close()
                    raise
                if self.read_memory is not None:
                    self.read_memory.close()
                self.read_memory, self.read_data = candidate, data
            if not depth:
                self.read_local.epoch = epoch
            if epoch != self.read_epoch or not self.read_available:
                raise Unavailable("云盘数据已重新加载，请重试")
            self.read_local.depth = depth + 1
            return ReadConnection(self)
        except BaseException:
            self.read_lock.release()
            raise

    def commit(self):
        self.require()
        self.memory.commit()
        data = self.memory.serialize()
        if data == self.durable:
            return
        from . import maintenance
        admins = maintenance.snapshot(self.memory)
        try:
            maintenance.prepare(admins)
        except (OSError, ValueError):
            self.restore_memory()
            raise Unavailable('管理员恢复凭据无法安全更新，请检查服务器凭据目录的写入权限') from None
        started = time.monotonic()
        pending = dict(before=hashlib.sha256(self.durable).hexdigest(), after=hashlib.sha256(data).hexdigest(),
                       file_id=getattr(self.client, 'file_id', ''))
        try:
            self.client.save_primary(data)
            elapsed = time.monotonic() - started
            self.commit_elapsed.append(elapsed)
            logs.event("drive.commit", elapsed=elapsed)
        except Exception as exc:
            self.commit_failures += 1
            number = logs.event("drive.commit", error=exc, elapsed=time.monotonic() - started)
            self.restore_memory()
            self.pending_write = pending
            self.error = "云盘保存未确认成功，读写已暂停；请点击重新连接核对云端状态（错误编号 " + number + "）"
            if isinstance(exc, drive.DriveError):
                self.error += "。" + str(exc)
            self.recovery.notify(exc)
            error = Unavailable(self.error)
            error.storage_failure = exc
            raise error from None
        self.durable = data
        self.saved_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        if self.account_sync:
            from . import accounts
            try:
                accounts.confirmed(self.memory, self.account_baseline)
                self.account_baseline = accounts.snapshot(self.memory)
            except Exception:
                self.error = '账户同步尚未确认，请重新连接核对；账户登录仍使用服务器账户库'
                raise Unavailable(self.error) from None
        maintenance.confirmed(self.memory, admins)

    def initialize_accounts(self):
        from . import accounts
        accounts.initialize(self.memory)
        self.account_sync = True
        self.account_baseline = accounts.snapshot(self.memory)
        self.commit()

    def restore_memory(self):
        self.memory.rollback()
        if self.durable:
            self.memory.deserialize(self.durable[:18] + b"\x01\x01" + self.durable[20:])
        else:
            self.memory.close()
            self.memory = self.database()

    def status(self):
        # Status must remain reachable while save_primary holds the writer lock.
        client, error, data = self.client, self.error, self.durable
        return dict(backend="drive", ready=self.ready(),
                    error=error, saved_at=self.saved_at, bytes=len(data),
                    backup_error=self.backup_error, last_backup=self.last_backup,
                    recovery_available=bool(client and client.folder), active_tasks=self.active_tasks,
                    folder_url=(f"https://drive.google.com/drive/folders/{client.folder}" if client else ""),
                    authorized=bool(credentials.get("google_refresh_token")), recovery=self.recovery.snapshot(),
                    capacity=capacity(len(data)), commits=commit_summary(list(self.commit_elapsed), self.commit_failures))

    def ready(self):
        """Lock contention is ordinary work, not an outage or maintenance mode."""
        return self.read_available and not self.error and self.memory is not None and not self.maintenance

    def backup(self, tag="manual"):
        with self.lock:
            self.require()
            self.commit()
            kind = "auto-backup" if tag == "auto" else "backup"
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
            try:
                item = self.client.create(f"novel-blind-eval-{stamp}-{tag}.sqlite", self.durable, kind)
            except Exception:
                self.backup_error = "最近一次云盘备份失败，请检查连接并重试"
                raise
            self.backup_error = ""
            self.last_backup = datetime.now(timezone.utc).isoformat(timespec="seconds")
            if tag == "auto":
                for old in self.client.files(kind)[max(1, config.BACKUP_KEEP):]:
                    self.client.trash(old["id"])
            return item

    def restore(self, data):
        self.recovery.cancel()
        from . import db
        candidate = self.database(data)
        try:
            from .migration import sanitize
            sanitize(candidate)
            data = candidate.serialize()
        finally:
            candidate.close()
        with self.lock:
            if self.active_tasks or self.maintenance:
                raise Unavailable("请等后台任务结束再恢复数据")
            if not self.client or not self.client.folder:
                raise Unavailable("请先授权 Google Drive 并连接工作目录")
            if not self.error and self.memory.execute("SELECT 1 FROM jobs WHERE status='running' LIMIT 1").fetchone():
                raise Unavailable("请等后台任务结束再恢复数据")
            # Do not serve the old snapshot while a restore is inspecting
            # backups or replacing the primary file.
            previous_readable, previous_durable = self.read_available, self.durable
            self.read_available = False
            self.read_epoch += 1
            if self.error:
                previous = self.client.open()
                if previous:
                    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
                    try:
                        old = self.database(previous)
                    except (Unavailable, sqlite3.DatabaseError):
                        old = None
                    if old is not None:
                        try:
                            sanitize(old)
                            self.client.create(f"novel-blind-eval-{stamp}-before-recovery.sqlite", old.serialize(), "backup")
                        finally:
                            old.close()
                self.durable = b""
            else:
                try:
                    self.backup("before-restore")
                except Exception:
                    # A failed backup creation need not invalidate the primary.
                    # backup() first commits: keep reads paused if that write was
                    # uncertain or published a different confirmed image. Leave
                    # the epoch advanced so previously opened reads still retry.
                    self.read_available = previous_readable and not self.error and self.durable is previous_durable
                    if not self.read_available and not self.error:
                        self.error = '恢复准备未完成，业务读写已暂停；请重新连接核对云盘状态'
                    raise
            if self.memory:
                self.memory.close()
            self.memory = self.database(data)
            self.error = ""
            self.account_sync = False
            try:
                db.init()
                self.initialize_accounts()
                with db.connect() as c:
                    c.execute("UPDATE jobs SET status='interrupted', message='从备份恢复，原任务已中断，请重新发起' WHERE status='running'")
                from . import automation
                automation.recover()
                from . import downloads
                downloads.recover()
                self.commit()
                settings.apply()
                clear_caches()
                from . import maintenance
                admins = maintenance.snapshot(self.memory)
                maintenance.prepare(admins)
                maintenance.confirmed(self.memory, admins)
                self.read_available = True
                self.recovery.succeeded()
            except Exception:
                self.restore_memory()
                if not self.error:
                    self.error = '恢复尚未完成，业务读写已暂停；请重新连接核对，账户登录仍可使用'
                raise


class Connection:
    def __init__(self, owner):
        self.owner = owner
        self.closed = False

    def __getattr__(self, name):
        return getattr(self.owner.memory, name)

    def __enter__(self):
        return self

    def __exit__(self, kind, value, traceback):
        try:
            if kind is None:
                self.commit()
            else:
                self.rollback()
        finally:
            self.close()

    def commit(self):
        self.owner.commit()

    def rollback(self):
        self.owner.restore_memory()

    def close(self):
        if not self.closed:
            self.closed = True
            self.owner.connections -= 1
            self.owner.lock.release()


class ReadConnection:
    """A scoped, SQL-enforced read-only view shared by nested read helpers."""
    def __init__(self, owner):
        self.owner = owner
        self.closed = False

    def __getattr__(self, name):
        return getattr(self.owner.read_memory, name)

    def __enter__(self):
        return self

    def __exit__(self, kind, value, traceback):
        try:
            if kind is None:
                self.owner.require()
                if not self.owner.read_available:
                    raise Unavailable("正在加载云盘数据，请稍后再试")
                if self.owner.read_local.epoch != self.owner.read_epoch:
                    raise Unavailable("云盘数据已重新加载，请重试")
        finally:
            self.close()

    def close(self):
        if not self.closed:
            self.closed = True
            self.owner.read_local.depth -= 1
            self.owner.read_lock.release()


store = Store()


class Settings:
    # Non-secret settings are part of the database on Drive, never a local JSON file.
    fields = {"SITE_NAME": str, "ACCESS_TOKEN": str, "INVITE_REQUIRED": bool, "LLM_BASE_URL": str, "LLM_MODEL": str,
              "LLM_TEMPERATURE": float, "LLM_CONCURRENCY": int, "LLM_TIMEOUT": int, "LLM_STREAM": bool,
              "CHAPTER_CHARS": int, "EXCERPT_CHARS": int, "CONTEXT_CHARS": int, "CONT_MAX_CHARS": int,
              "BACKUP_EVERY_HOURS": float, "BACKUP_KEEP": int, "REVEAL_AFTER": int,
              "ARENA_MIN_SECONDS": int, "SUBMIT_LIMIT_PER_DAY": int, "RATE_LIMIT_PER_MIN": int,
              "ARENA_REVEAL": bool, "REVEAL_DETAIL": str, "GITHUB_REPOSITORY": str, "GITHUB_REF": str}

    def read(self, *, confirmed=False):
        from . import db
        with (db.read() if confirmed else db.connect()) as c:
            return json.loads(db.get_meta(c, "web_settings") or "{}")

    def public(self):
        from . import integrations
        saved = self.read(confirmed=True)
        values = {key: saved.get(key, getattr(config, key, "main" if key == "GITHUB_REF" else "")) for key in self.fields}
        with db.read() as c:
            values['INVITE_REQUIRED'] = integrations.settings(c)['INVITE_REQUIRED'] != '0'
        values.pop("ACCESS_TOKEN", None)
        return dict(values=values, reader_password_set=bool(config.ACCESS_TOKEN), llm_key_set=bool(config.LLM_API_KEY),
                    github_key_set=bool(credentials.get("github_token")))

    def update(self, values):
        from . import db
        if not isinstance(values, dict) or set(values) - self.fields.keys():
            raise ValueError("设置包含不支持的字段")
        clean = {}
        for key, value in values.items():
            typ = self.fields[key]
            if typ is bool:
                if type(value) is not bool:
                    raise ValueError("开关设置必须为布尔值")
            elif typ in (int, float):
                if isinstance(value, bool) or not isinstance(value, (str, int, float)):
                    raise ValueError("数字设置格式不正确")
                if typ is int and isinstance(value, float) and not value.is_integer():
                    raise ValueError("整数设置不能包含小数")
                value = typ(value)
                if not 0 <= value <= 100000:
                    raise ValueError("数字设置超出范围")
            else:
                if not isinstance(value, str):
                    raise ValueError("文字设置必须为字符串")
                value = value.strip()
                if len(value) > 2000:
                    raise ValueError("设置内容太长")
            clean[key] = value
        for key, low, high in [("LLM_CONCURRENCY", 1, 10), ("LLM_TIMEOUT", 10, 600), ("LLM_TEMPERATURE", 0, 2),
                               ("CHAPTER_CHARS", 200, 10000), ("EXCERPT_CHARS", 100, 5000),
                               ("CONTEXT_CHARS", 100, 20000), ("CONT_MAX_CHARS", 200, 20000),
                               ("BACKUP_KEEP", 1, 100), ("RATE_LIMIT_PER_MIN", 10, 10000)]:
            if key in clean and not low <= clean[key] <= high:
                raise ValueError(f"{key} 需要在 {low} 到 {high} 之间")
        if "REVEAL_DETAIL" in clean and clean["REVEAL_DETAIL"] not in ("kind", "name"):
            raise ValueError("揭晓方式不正确")
        if config.STORAGE_BACKEND == "drive" and clean.get("BACKUP_EVERY_HOURS", 0) > 0:
            raise ValueError("Google Drive 定期备份暂不开放，需先确认 Google 的书面许可；主文件仍在每次修改后立即保存")
        if "ACCESS_TOKEN" in clean and not clean["ACCESS_TOKEN"].isascii():
            raise ValueError("读者口令请使用 ASCII 字符")
        if clean.get("LLM_BASE_URL"):
            from urllib.parse import urlsplit
            parsed = urlsplit(clean["LLM_BASE_URL"])
            if not parsed.hostname or parsed.username or parsed.password or (parsed.scheme != "https" and not (parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1", "::1"))):
                raise ValueError("模型地址需要使用 HTTPS（本机模型可以使用 HTTP）")
        with db.connect() as c:
            saved = json.loads(db.get_meta(c, "web_settings") or "{}")
            saved.update(clean)
            db.set_meta(c, "web_settings", json.dumps(saved, ensure_ascii=False))
        self.apply()

    def apply(self):
        from . import db, integrations
        with db.connect() as c:
            integrations.apply_config(c)
        for key, value in self.read().items():
            if key in self.fields and not key.startswith("GITHUB_"):
                setattr(config, key, value)
        config.BACKUP_EVERY_HOURS = 0
        config.PRIVATE = bool(config.ACCESS_TOKEN)
        config.LLM_API_KEY = credentials.get("llm_api_key", config.LLM_API_KEY)


settings = Settings()


def clear_caches():
    from . import arena, stats
    with stats._cache_lock:
        stats._cache.update(key=None, value=None)
    with arena._cache_lock:
        arena._cache.clear()


def bootstrap():
    if credentials.get("google_refresh_token"):
        try:
            client = drive.Client()
            recovery = os.environ.get("NOVEL_BLIND_EVAL_RECOVER_BACKUP")
            if recovery:
                client.open()
                data = client.read_file(recovery, ("backup", "auto-backup"))
                checked = Store.database(data)
                checked.close()
                client.save_primary(data)
            store.attach(client)
        except Exception as exc:
            store.error = str(exc) if isinstance(exc, (drive.DriveError, Unavailable)) else "连接云盘失败，请在系统设置中重试连接或重新授权"
