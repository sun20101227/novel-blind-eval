"""TXT originals live only in Drive; uploads/readback stay in memory."""
import hashlib
import threading
from pathlib import Path

from . import cloud, drive, novel

_upload_lock = threading.Lock()
MAX_BYTES = 16 * 1024 * 1024


def upload(name, raw):
    name = Path(str(name).replace('\\', '/')).name[:200]
    if not name.lower().endswith('.txt') or not raw or len(raw) > MAX_BYTES:
        raise ValueError('请选择不超过 16 MiB 的小说 TXT 文件')
    digest = hashlib.sha256(raw).hexdigest()
    cloud.store.begin_task()
    try:
        with _upload_lock:
            client = cloud.store.client
            for item in client.raw_by_hash(digest):
                if hashlib.sha256(client.read_file(item['id'], ('raw',))).hexdigest() == digest:
                    return dict(id=item['id'], name=item['name'], sha256=digest, existing=True)
                raise drive.DriveError('已有原文件校验失败，请在云盘中检查文件后重试')
            item = client.create(name, raw, 'raw', properties={'sha256': digest})
            received = client.read_file(item['id'], ('raw',))
            if hashlib.sha256(received).hexdigest() != digest:
                raise drive.DriveError('云盘原文件校验失败，请勿开始导入，重新上传后再试')
            return dict(id=item['id'], name=name, sha256=digest, existing=False)
    finally:
        cloud.store.end_task()


def read(file_id):
    cloud.store.begin_task()
    try:
        client = cloud.store.client
        item = client.file_info(file_id, ('raw',))
        if int(item.get('size') or 0) > MAX_BYTES:
            raise ValueError('云盘 TXT 超过 16 MiB 上限')
        raw = client.read_file(file_id, ('raw',))
        if len(raw) > MAX_BYTES:
            raise ValueError('云盘 TXT 超过 16 MiB 上限')
        digest = item.get('appProperties', {}).get('sha256')
        if digest and hashlib.sha256(raw).hexdigest() != digest:
            raise drive.DriveError('小说原文件已变化，请重新上传为新的云盘原文件')
        return item['name'], raw
    finally:
        cloud.store.end_task()


def preview(file_id):
    name, raw = read(file_id)
    chapters = novel.chapters(novel.decode(raw))
    return dict(name=name, bytes=len(raw), chapters=len(chapters), preview=novel.decode(raw)[:3000])
