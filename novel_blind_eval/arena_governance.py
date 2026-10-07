"""Arena compatibility with releases that predate site model governance."""
import importlib
import importlib.util
from contextlib import nullcontext

from . import generation_control


def request_scope(**identity):
    name = __package__ + '.model_governance'
    scope = getattr(generation_control, 'request_scope', None)
    if importlib.util.find_spec(name) is None:
        if scope is None:
            return nullcontext()  # Only the complete legacy installation is supported.
        raise generation_control.Paused('全站治理模块安装不完整，禁止模型发送')
    try:
        importlib.import_module(name)
        if not callable(scope):
            raise ImportError('request_scope is unavailable')
    except Exception as exc:
        raise generation_control.Paused('全站治理模块初始化失败，禁止模型发送') from exc
    return scope(**identity)
