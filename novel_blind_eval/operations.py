"""Web administration of fixed tasks and data files; no shell or arbitrary paths."""
import hashlib
import importlib.util
import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from contextlib import closing

from . import config, db, integrations
from .auth import AuthError
from .drive_backup import atomic_json

_gate = threading.RLock()
_processes = {}
STARTED = time.time()
MAX_UPLOAD = 100 * 1024 * 1024


def initialize(c):
    """One website process per data volume: previous generation threads no longer exist."""
    c.execute("UPDATE jobs SET status='interrupted', message='服务已重启，原任务已中断，可重新发起', updated_at=? WHERE status='running'", (db.now(),))


def root():
    if config.STORAGE_BACKEND != 'local':
        raise AuthError('本地运维只适用于显式本地模式')
    p = config.DATA_DIR / 'operations'
    p.mkdir(parents=True, exist_ok=True, mode=0o700)
    return p


def bucket(kind):
    choices = {'books': config.RAW_DIR, 'backups': config.BACKUP_DIR, 'train': config.TRAIN_DIR,
               'outputs': config.DATA_DIR / 'outputs', 'models': config.DATA_DIR / 'models'}
    if kind not in choices:
        raise AuthError('未知文件分类')
    return choices[kind]


def file_path(kind, name, *, directory=False):
    base = bucket(kind).resolve()
    if not isinstance(name, str) or not name or '\\' in name or ':' in name or name.startswith('/'):
        raise AuthError('文件名不正确')
    parts = name.split('/')
    if any(x in ('', '.', '..') or x.startswith('.') for x in parts):
        raise AuthError('文件路径不正确')
    p = base
    for part in parts:
        p = p / part
        if p.is_symlink():
            raise AuthError('不允许符号链接')
    if not p.resolve().is_relative_to(base) or not (p.is_dir() if directory else p.is_file()):
        raise AuthError('找不到文件', 404)
    return p


def files(kind):
    base = bucket(kind)
    if not base.exists():
        return []
    result = []
    for p in sorted(base.rglob('*'), reverse=True):
        rel = p.relative_to(base).as_posix()
        if p.is_symlink() or not p.is_file() or any(x.startswith('.') for x in p.relative_to(base).parts):
            continue
        try:
            file_path(kind, rel)
        except AuthError:
            continue
        stat = p.stat()
        result.append(dict(name=rel, bytes=stat.st_size, modified=stat.st_mtime))
        if len(result) >= 500:
            break
    return result


def redact(line):
    # Jobs may print provider errors; don't publish any configured credentials.
    from . import update
    values = integrations.settings()
    secrets = [values.get(k, '') for k in integrations.SECRETS] + [update.token()[0], config.ADMIN_TOKEN]
    for value in sorted(filter(None, secrets), key=len, reverse=True):
        line = line.replace(value, '[已隐藏]')
    return re.sub(r'(?i)(Bearer\s+)[^\s"\']+', r'\1[已隐藏]', line)[:4000]


def job_path(jid):
    if not re.fullmatch(r'[0-9a-f]{32}', str(jid)):
        raise AuthError('任务编号不正确')
    return root() / (jid + '.json')


def jobs():
    out = []
    for p in sorted(root().glob('*.json'), key=lambda p: p.stat().st_mtime, reverse=True)[:30]:
        if not re.fullmatch(r'[0-9a-f]{32}', p.stem):
            continue
        try:
            item = json.loads(p.read_text(encoding='utf-8'))
            if item['state'] == 'running' and p.stem not in _processes:
                item.update(state='interrupted', message='服务重启导致任务中断，可重新开始；上传任务可续传')
                atomic_json(p, item)
            out.append(item)
        except (OSError, ValueError, KeyError):
            continue
    return out


def busy():
    with _gate:
        if any(p.poll() is None for p in _processes.values()):
            return True
    with db.connect() as c:
        return bool(c.execute("SELECT 1 FROM jobs WHERE status='running' LIMIT 1").fetchone())


def require_idle():
    from . import update
    if busy() or update._job.get('running'):
        raise AuthError('有任务或更新正在运行，请等任务结束或取消后再操作', 409)


def validate_job(body):
    kind = body.get('kind')
    if kind not in ('import', 'export-train', 'sft', 'dpo', 'merge', 'upload', 'download'):
        raise AuthError('未知任务类型')
    args = {'kind': kind}
    if kind in ('import', 'export-train'):
        names = body.get('books', [])
        if not isinstance(names, list) or len(names) > 30:
            raise AuthError('每次最多选择 30 本书')
        args['books'] = [str(file_path('books', n)) for n in names]
        if kind == 'import' and not names:
            raise AuthError('请选择要导入的书')
        args['genre'] = str(body.get('genre', ''))[:20]
        args['n'] = bounded(body.get('n', 20), 1, 200, int)
        args['beats'] = body.get('beats', True) is True
    if kind in ('sft', 'dpo'):
        model = str(body.get('model', '')).strip()
        if model.startswith('local:'):
            model = str(file_path('models', model[6:], directory=True))
        elif not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', model):
            raise AuthError('模型名填写 Hugging Face 的 所有者/模型名')
        args.update(model=model, data=str(file_path('train', body.get('data'))),
                    epochs=bounded(body.get('epochs', 1), 0.1, 20, float),
                    max_len=bounded(body.get('max_len', 4096), 512, 32768, int))
    if kind == 'merge':
        args['lora'] = str(file_path('models', body.get('model'), directory=True))
    if kind in ('upload', 'download'):
        args['output'] = str(file_path('outputs', body.get('output'), directory=True))
    if kind == 'download':
        sub = str(body.get('subdir', 'lora'))
        if sub != '.' and not re.fullmatch(r'[\w-]+', sub):
            raise AuthError('下载子目录不正确')
        args['subdir'] = sub
    if kind in ('sft', 'dpo', 'merge') and not all(importlib.util.find_spec(x) for x in ('unsloth', 'trl', 'datasets')):
        raise AuthError('此实例未安装 GPU 训练环境；首次部署请使用已安装 train/requirements.txt 的 GPU 镜像。网站功能无需 GPU', 409)
    return args


def bounded(value, lo, hi, cast):
    try:
        result = cast(value)
        if not lo <= result <= hi:
            raise ValueError
        return result
    except (ValueError, TypeError):
        raise AuthError(f'数值需在 {lo}–{hi} 之间') from None


def start_job(body):
    with _gate:
        require_idle()
        args = validate_job(body)
        jid = uuid.uuid4().hex
        args['jid'] = jid
        request = root() / (jid + '.request')
        atomic_json(request, args)
        record = dict(id=jid, kind=args['kind'], state='running', created_at=db.now(), lines=[])
        atomic_json(job_path(jid), record)
        env = dict(os.environ, DATA_DIR=str(config.DATA_DIR), DB_PATH=str(config.DB_PATH), PYTHONUTF8='1')
        try:
            p = subprocess.Popen([sys.executable, '-X', 'utf8', '-u', str(config.ROOT / 'deploy' / 'worker.py'), str(request)],
                                 cwd=config.ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 text=True, encoding='utf-8', errors='replace',
                                 start_new_session=os.name != 'nt', creationflags=0x08000000 if os.name == 'nt' else 0)
        except OSError:
            record.update(state='failed', message='无法启动后台任务')
            atomic_json(job_path(jid), record)
            raise AuthError('无法启动后台任务', 503) from None
        _processes[jid] = p

    def monitor():
        try:
            with p.stdout:
                for line in p.stdout:
                    record['lines'].append(redact(line.rstrip()))
                    record['lines'] = record['lines'][-200:]
                    atomic_json(job_path(jid), record)
            code = p.wait()
            record.update(state='complete' if code == 0 else 'failed', exit_code=code, finished_at=db.now())
        finally:
            atomic_json(job_path(jid), record)
            request.unlink(missing_ok=True)
            with _gate:
                _processes.pop(jid, None)
    threading.Thread(target=monitor, daemon=True).start()
    return {'ok': True, 'id': jid}


def cancel(jid):
    job_path(jid)
    with _gate:
        p = _processes.get(jid)
        if not p or p.poll() is not None:
            raise AuthError('任务已经结束')
        if os.name == 'nt':
            p.terminate()
        else:
            os.killpg(p.pid, signal.SIGTERM)
    return {'ok': True}


def receive(stream, length, kind, name):
    if kind not in ('books', 'backups', 'train') or not isinstance(name, str) or not re.fullmatch(r'[^/\\:\x00-\x1f]{1,120}', name):
        raise AuthError('上传文件名不正确')
    if name.startswith('.') or not name.lower().endswith({'books':'.txt','backups':'.db','train':'.jsonl'}[kind]):
        raise AuthError('小说需要 TXT，备份需要 DB，训练集需要 JSONL')
    if not 0 < length <= MAX_UPLOAD:
        raise AuthError('文件大小需要在 1 字节至 100 MB 之间', 413)
    base = bucket(kind)
    base.mkdir(parents=True, exist_ok=True)
    dest = base / name
    temp = base / ('.upload-' + uuid.uuid4().hex)
    try:
        with temp.open('xb') as f:
            os.chmod(temp, 0o600)
            left = length
            while left:
                block = stream.read(min(left, 1024 * 1024))
                if not block:
                    raise AuthError('上传未完成，请重试')
                f.write(block)
                left -= len(block)
        if kind == 'backups':
            validate_database(temp)
        if kind == 'train':
            try:
                with temp.open(encoding='utf-8-sig') as f:
                    for line in f:
                        if line.strip() and not isinstance(json.loads(line), dict):
                            raise ValueError
            except (ValueError, UnicodeError):
                raise AuthError('训练集应为每行一个 JSON 对象的 UTF-8 文件') from None
        with _gate:
            if dest.exists() or dest.is_symlink():
                raise AuthError('同名文件已存在，请重命名后再上传', 409)
            os.replace(temp, dest)
    finally:
        temp.unlink(missing_ok=True)
    return {'ok': True, 'name': name}


def receive_chunk(stream, length, kind, name, upload_id, offset, total):
    """Small authenticated requests also work behind existing 1–2 MB proxies."""
    if not re.fullmatch(r'[0-9a-f]{32}', upload_id or '') or not 0 < length <= 512 * 1024:
        raise AuthError('上传分块不正确')
    if not 0 <= offset < total <= MAX_UPLOAD or offset + length > total:
        raise AuthError('上传偏移不正确')
    chunk_dir = root() / 'uploads'
    chunk_dir.mkdir(exist_ok=True, mode=0o700)
    part, meta = chunk_dir / (upload_id+'.part'), chunk_dir / (upload_id+'.json')
    with _gate:
        if not meta.exists():
            if offset:
                raise AuthError('上传已过期，请重新选择文件')
            # Bound abandoned uploads; don't leave 100 MB partial files forever.
            for old in chunk_dir.iterdir():
                if old.stat().st_mtime < time.time() - 86400:
                    old.unlink(missing_ok=True)
            atomic_json(meta, dict(kind=kind,name=name,total=total))
        if json.loads(meta.read_text(encoding='utf-8')) != dict(kind=kind,name=name,total=total):
            raise AuthError('上传信息不一致')
        if (part.stat().st_size if part.exists() else 0) != offset:
            raise AuthError('上传偏移不一致，请重新上传', 409)
        block = stream.read(length)
        if len(block) != length:
            raise AuthError('上传中断')
        with part.open('ab') as f:
            os.chmod(part, 0o600)
            f.write(block)
        if offset+length == total:
            try:
                with part.open('rb') as f:
                    return receive(f, total, kind, name)
            finally:
                part.unlink(missing_ok=True)
                meta.unlink(missing_ok=True)
    return {'ok':True, 'received':offset+length}


def validate_database(path):
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as c:
            if c.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                raise ValueError
            names = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {'users', 'participants', 'judgments', 'texts', 'variants', 'meta'} <= names:
                raise ValueError
            if not c.execute("SELECT 1 FROM users WHERE role='admin' AND disabled=0 AND verified=1").fetchone():
                raise ValueError
    except (sqlite3.DatabaseError, ValueError):
        raise AuthError('不是有效的本站数据库备份，当前数据没有改变') from None


def schedule_restore(name):
    from . import update
    with _gate:
        require_idle()
        if not update.supervised():
            raise AuthError('当前部署未配置进程守护，无法自动恢复并重启。首次安装需要 systemd 或平台的自动重启策略', 409)
        src = file_path('backups', name)
        validate_database(src)
        pending = root() / 'restore.db'
        shutil.copyfile(src, pending)
        os.chmod(pending, 0o600)
        atomic_json(root() / 'restore.json', {'sha256': hashlib.sha256(pending.read_bytes()).hexdigest(), 'name': name})
        update._restart_soon()
    return {'ok': True, 'message': '恢复将在自动重启时执行，随后请用备份中的账号重新登录'}


def apply_pending_restore():
    """Only at process startup, before any request/worker has a database connection."""
    marker = root() / 'restore.json'
    if not marker.exists():
        return
    pending = root() / 'restore.db'
    temp = config.DB_PATH.with_name(config.DB_PATH.name + '.restoring')
    try:
        info = json.loads(marker.read_text(encoding='utf-8'))
        if hashlib.sha256(pending.read_bytes()).hexdigest() != info['sha256']:
            raise AuthError('待恢复文件校验失败')
        validate_database(pending)
        if config.DB_PATH.exists():
            db.backup('before-restore')
        config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(pending)) as src, closing(sqlite3.connect(temp)) as dst:
            src.backup(dst)
            dst.execute('DELETE FROM sessions')
            dst.execute("UPDATE jobs SET status='interrupted' WHERE status='running'")
            dst.commit()
            dst.execute('PRAGMA journal_mode=DELETE')
        os.chmod(temp, 0o600)
        # No processes hold the old WAL now; checkpoint before replacing its main file.
        if config.DB_PATH.exists():
            with closing(sqlite3.connect(config.DB_PATH)) as old:
                old.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        os.replace(temp, config.DB_PATH)
        atomic_json(root() / 'restore-result.json', dict(ok=True, at=db.now(), name=info['name']))
    except Exception:
        atomic_json(root() / 'restore-result.json', dict(ok=False, at=db.now(), message='恢复失败，原数据库保留'))
    finally:
        marker.unlink(missing_ok=True)
        pending.unlink(missing_ok=True)
        temp.unlink(missing_ok=True)


def status():
    from . import update
    usage = shutil.disk_usage(config.DATA_DIR)
    with db.connect() as c:
        counts = {k: c.execute('SELECT COUNT(*) FROM ' + k).fetchone()[0] for k in ('users', 'texts', 'battles', 'judgments')}
    outputs = bucket('outputs')
    runs = [p.name for p in outputs.iterdir() if p.is_dir() and not p.is_symlink()] if outputs.exists() else []
    result = root() / 'restore-result.json'
    events = root() / 'events.json'
    return dict(uptime_seconds=int(time.time() - STARTED), counts=counts, database_bytes=config.DB_PATH.stat().st_size,
                disk_free=usage.free, disk_total=usage.total, supervised=update.supervised(),
                gpu_dependencies=all(importlib.util.find_spec(k) for k in ('unsloth', 'trl', 'datasets')),
                runs=sorted(runs), jobs=jobs(), events=json.loads(events.read_text(encoding='utf-8')) if events.exists() else [],
                restore=json.loads(result.read_text(encoding='utf-8')) if result.exists() else None)


def event(message):
    with _gate:
        p = root() / 'events.json'
        try:
            history = json.loads(p.read_text(encoding='utf-8')) if p.exists() else []
            history.append({'at': db.now(), 'message': redact(message)})
            atomic_json(p, history[-100:])
        except (OSError, ValueError):
            pass
