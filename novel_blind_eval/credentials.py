"""Only authentication credentials live on the host. Never store business data here."""
import json
import os
import threading
from pathlib import Path

_lock = threading.RLock()
ALLOWED = {"admin_token", "google_client_id", "google_client_secret", "google_refresh_token",
           "github_token", "llm_api_key", "smtp_password", "other_llm_api_key"}


def path():
    return Path(os.environ.get("SECRETS_FILE", str(Path(__file__).resolve().parent.parent / ".secrets" / "credentials.json"))).resolve()


def read():
    with _lock:
        try:
            result = json.loads(path().read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        if not isinstance(result, dict) or set(result) - ALLOWED:
            raise RuntimeError("授权凭据文件格式不正确")
        return result


def get(key, default=""):
    return read().get(key, default)


def save(values):
    if set(values) - ALLOWED:
        raise ValueError("不能把业务数据写入服务器凭据文件")
    with _lock:
        current = read()
        current.update(values)
        dst = path()
        dst.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temp = dst.with_suffix(".new")
        fd = os.open(str(temp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                json.dump(current, out, ensure_ascii=False)
                out.flush()
                os.fsync(out.fileno())
            os.chmod(temp, 0o600)
            os.replace(temp, dst)
        finally:
            temp.unlink(missing_ok=True)


def model_secret(reference, value=None):
    """Opaque references only; keep the legacy credential format rollback-compatible."""
    import re
    if not re.fullmatch(r"[a-f0-9]{32}", reference):
        raise ValueError("模型凭据引用无效")
    with _lock:
        dst = path().with_name("model-credentials.json")
        values = json.loads(dst.read_text(encoding="utf-8")) if dst.exists() else {}
        if value is None:
            return values.get(reference, "")
        if not isinstance(value, str) or len(value) > 4000 or any(ord(x) < 32 for x in value):
            raise ValueError("模型密钥格式无效")
        if value.strip():
            values[reference] = value.strip()
        else:
            values.pop(reference, None)
        dst.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temp = dst.with_suffix(".new")
        fd = os.open(str(temp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                json.dump(values, out)
                out.flush()
                os.fsync(out.fileno())
            os.chmod(temp, 0o600)
            os.replace(temp, dst)
        finally:
            temp.unlink(missing_ok=True)
        return ""


def automation_digest(value=None):
    """Separate credential file: old releases can still parse their strict schema."""
    import re
    with _lock:
        dst = path().with_name('automation-token.sha256')
        if value is None:
            try:
                value = dst.read_text(encoding='ascii').strip()
            except FileNotFoundError:
                return ''
            if not re.fullmatch('[0-9a-f]{64}', value):
                raise ValueError('自动上传凭据文件无效')
            return value
        if not isinstance(value, str) or not re.fullmatch('[0-9a-f]{64}', value):
            raise ValueError('自动上传凭据摘要无效')
        dst.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temp = dst.with_suffix('.new')
        fd = os.open(str(temp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, 'w', encoding='ascii') as out:
                out.write(value)
                out.flush()
                os.fsync(out.fileno())
            os.chmod(temp, 0o600)
            os.replace(temp, dst)
        finally:
            temp.unlink(missing_ok=True)
