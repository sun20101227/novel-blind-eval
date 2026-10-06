"""Restartable TXT imports with fixed chapter selection and model configuration."""
import hashlib
import json
import random
import threading
from pathlib import Path

from . import cloud, cloud_books, db, llm, models, novel, logs


def start(file_id, count=20, genre='', request=None):
    from .runtime import background
    from .generation_control import guard
    guard()
    lease = background().reserve()
    task = False
    try:
        cloud.store.begin_task()
        task = True
        return _start(file_id, count, genre, request, lease)
    except BaseException:
        lease.close()
        if task:
            cloud.store.end_task()
        raise


def _start(file_id, count, genre, request, lease):
    from .generation_control import guard
    guard()
    models.require(1 <= count <= 200, '每次导入 1 到 200 章')
    snap = request.get('model_snapshot') if request else models.default_snapshot('analysis')
    models.require(snap is not None or llm.enabled(), '请先在系统设置选择素材处理模型')
    specification = request or dict(kind='import', file_id=file_id, count=count, genre=genre[:20], model_snapshot=snap, provenance_version=1)
    with db.write(), db.connect() as c:
        models.require(not c.execute("SELECT 1 FROM jobs WHERE variant_id IS NULL AND status='running'").fetchone(), '已有导入任务正在运行')
        jid = c.execute("INSERT INTO jobs(status,total,request,message,created_at,updated_at) VALUES('running',?,?,?, ?,?)",
                        (count, models.encode(specification), '正在读取云盘原文件', db.now(), db.now())).lastrowid
    def run():
        try:
            name, raw = cloud_books.read(file_id)
            # New cloud imports identify content independently from its user-supplied filename.
            # Older checkpoints keep their original source convention when explicitly resumed.
            if specification.get('provenance_version'):
                info = cloud.store.client.file_info(file_id, ('raw',))
                specification['source_book'] = Path(name).stem
                if info.get('appProperties', {}).get('uploaded_at'):
                    digest = hashlib.sha256(raw).hexdigest()
                    specification['source_digest'] = digest
                    with db.connect() as c:
                        prior = c.execute('SELECT source FROM premises WHERE source LIKE ? LIMIT 1', ('%:'+digest,)).fetchone()
                    if prior:
                        specification['source_book'] = prior['source'].rsplit('#', 1)[0]
                specification['uploader'] = cloud_books.describe(info)['uploader']
            chapters = novel.chapters(novel.decode(raw))
            models.require(len(chapters) >= 5, '没有识别到足够章节（至少 5 章，每章至少 800 字）')
            if 'indices' not in specification:
                with db.connect() as c:
                    done = {r[0] for r in c.execute('SELECT source FROM premises')}
                source_book = specification.get('source_book') or Path(name).stem
                suffix = ':'+specification['source_digest'] if specification.get('source_digest') else ''
                pool = [i for i in range(2, len(chapters)) if f'{source_book}#{i}{suffix}' not in done]
                random.Random(hashlib.sha256(raw).hexdigest()).shuffle(pool)
                specification['indices'] = sorted(pool[:count])
                with db.connect() as c:
                    c.execute('UPDATE jobs SET request=? WHERE id=?', (models.encode(specification), jid))
            report = {}
            completed = novel.import_content(Path(name).stem, raw, count, genre, log=lambda _: None, report=report,
                                             indices=specification['indices'], model_snapshot=snap, job_id=jid,
                                             source_book=specification.get('source_book'), source_file_id=file_id,
                                             uploader=specification.get('uploader'), source_digest=specification.get('source_digest', ''))
            with db.connect() as c:
                failed = report.get('failed', 0)
                c.execute('UPDATE jobs SET status=?,total=?,done=?,failed=?,message=?,updated_at=? WHERE id=?',
                          ('failed' if failed else 'finished', report.get('total', completed), completed, failed,
                           '部分章节未完成，可从已保存步骤恢复' if failed else '导入完成', db.now(), jid))
        except Exception as exc:
            logs.event('import.job', error=exc)
            try:
                with db.connect() as c:
                    c.execute("UPDATE jobs SET status='failed',failed=1,message=?,updated_at=? WHERE id=?", (str(exc)[:400] if isinstance(exc, (ValueError,llm.LLMError)) else '导入中断，请检查云盘连接后恢复', db.now(), jid))
            except Exception:
                pass
        finally:
            cloud.store.end_task()
    try:
        lease.pool.run(lease, run)
    except BaseException:
        cloud.store.end_task()
        with db.connect() as c:
            c.execute("UPDATE jobs SET status='failed',message='无法启动导入任务，可重试' WHERE id=?", (jid,))
        raise
    return {'job_id': jid, 'file_id': file_id, 'ok': True}
