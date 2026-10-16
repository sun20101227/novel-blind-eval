"""Bounded protocol adapters. No secrets, prompts or upstream error bodies in errors."""
import json
import http.client
import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from contextlib import contextmanager

PROTOCOLS = ("openai", "responses", "anthropic", "gemini")
MAX_RESPONSE = 4 * 1024 * 1024
# DNS is an OS call that cannot be cancelled by closing the HTTP socket. Bound
# abandoned resolver workers; they may only return addresses, never send a request.
_resolver_slots = threading.BoundedSemaphore(4)


class ModelError(ValueError):
    def __init__(self, message, *, code=None, retryable=False, uncertain=False):
        super().__init__(message)
        self.code, self.retryable, self.uncertain = code, retryable, uncertain


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        fp.close()
        raise ModelError("模型服务重定向已停止，请填写最终 API 地址", code=code)


def normalize_url(value, protocol="openai", *, legacy=False):
    value = str(value).strip().rstrip("/")
    if "://" not in value:
        value = "https://" + value
    parsed = urllib.parse.urlsplit(value)
    if (not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment
            or (parsed.scheme != "https" and not (parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1", "::1")))):
        raise ValueError("API 地址须为 HTTPS 根地址，不含账户、查询或片段；回环地址可使用 HTTP")
    if legacy:
        return value
    value = re.sub(r"/(chat/completions|responses|messages|models)$", "", value).rstrip("/")
    if not urllib.parse.urlsplit(value).path:
        value += "/v1beta" if protocol == "gemini" else "/v1"
    return value


def headers(protocol, key):
    result = {"Content-Type": "application/json", "Accept": "application/json", "User-Agent": "novel-blind-eval/2.3"}
    if protocol == "anthropic":
        result.update({"x-api-key": key, "anthropic-version": "2023-06-01"})
    elif protocol == "gemini":
        result["x-goog-api-key"] = key
    else:
        result["Authorization"] = "Bearer " + key
    return result


class _Deadline:
    """Interrupt the owned sockets, including buffered/header/chunk-header reads."""
    def __init__(self, timeout):
        self.end = time.monotonic() + timeout
        self.lock = threading.Lock()
        self.sockets = []
        self.expired = self.finished = False
        self.timer = threading.Timer(timeout, self.abort)
        self.timer.daemon = True
        self.timer.start()

    def check(self):
        remaining = self.end - time.monotonic()
        if self.expired or remaining <= 0:
            raise TimeoutError('model deadline')
        return remaining

    @staticmethod
    def stop(sock):
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        sock.close()

    def watch(self, sock):
        with self.lock:
            if self.expired or time.monotonic() >= self.end:
                self.stop(sock)
                raise TimeoutError('model deadline')
            sock.settimeout(self.check())
            self.sockets.append(sock)
        return sock

    def connect(self, address, timeout=None, source_address=None):
        if not _resolver_slots.acquire(timeout=self.check()):
            raise TimeoutError('model DNS deadline')
        ready, result = threading.Event(), []
        def resolve():
            try:
                result.append(socket.getaddrinfo(*address, type=socket.SOCK_STREAM))
            except Exception as exc:
                result.append(exc)
            finally:
                _resolver_slots.release()
                ready.set()
        threading.Thread(target=resolve, daemon=True).start()
        if not ready.wait(self.check()):
            raise TimeoutError('model DNS deadline')
        self.check()
        if isinstance(result[0], Exception):
            raise result[0]
        last_error = OSError('No addresses returned')
        for family, kind, proto, _, target in result[0]:
            self.check()
            sock = self.watch(socket.socket(family, kind, proto))
            try:
                if source_address:
                    sock.bind(source_address)
                sock.connect(target)
                self.check()
                return sock
            except OSError as exc:
                last_error = exc
                sock.close()
        raise last_error

    def abort(self):
        with self.lock:
            if not self.finished:
                self.expired = True
                for sock in self.sockets:
                    self.stop(sock)

    def close(self):
        with self.lock:
            self.finished = True
            self.timer.cancel()
            for sock in self.sockets:
                sock.close()


class _HTTPConnection(http.client.HTTPConnection):
    def __init__(self, host, *, deadline, **kwargs):
        super().__init__(host, **kwargs)
        self._create_connection = deadline.connect


class _HTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, *, deadline, **kwargs):
        super().__init__(host, **kwargs)
        self.deadline = deadline
        self._create_connection = deadline.connect

    def connect(self):
        http.client.HTTPConnection.connect(self)
        self.sock = self._context.wrap_socket(self.sock, server_hostname=self._tunnel_host or self.host,
                                              do_handshake_on_connect=False)
        self.deadline.watch(self.sock)
        self.sock.do_handshake()


class _HTTPHandler(urllib.request.HTTPHandler):
    def __init__(self, deadline):
        super().__init__()
        self.deadline = deadline

    def http_open(self, req):
        return self.do_open(lambda host, **kw: _HTTPConnection(host, deadline=self.deadline, **kw), req)


class _HTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, deadline):
        super().__init__()
        self.deadline = deadline

    def https_open(self, req):
        return self.do_open(lambda host, **kw: _HTTPSConnection(host, deadline=self.deadline, **kw), req)


@contextmanager
def open_request(request, timeout):
    deadline = _Deadline(timeout)
    try:
        opener = urllib.request.build_opener(NoRedirect, _HTTPHandler(deadline), _HTTPSHandler(deadline))
        with opener.open(request, timeout=deadline.check()) as response:
            deadline.check()
            yield response
            deadline.check()
    except urllib.error.HTTPError as exc:
        exc.close()
        hints = {400: "参数或协议不兼容", 401: "密钥失效", 403: "此分组没有权限", 404: "接口或模型不存在", 429: "限流或额度不足"}
        raise ModelError(f"模型服务 HTTP {exc.code}：{hints.get(exc.code, '服务暂时不可用' if exc.code >= 500 else '请求被拒绝')}",
                         code=exc.code, retryable=exc.code == 429 or 500 <= exc.code < 600) from None
    except (TimeoutError, OSError, urllib.error.URLError, http.client.HTTPException):
        raise ModelError("连接中断或超时，上游结果未确认；请检查连接后明确重试", uncertain=request.data is not None) from None
    finally:
        deadline.close()


def response_blocks(response, deadline):
    size = 0
    read = getattr(response, 'read1', response.read)
    while True:
        if time.monotonic() >= deadline:
            raise ModelError('模型请求超时，结果未确认', uncertain=True)
        block = read(min(65536, MAX_RESPONSE + 1 - size))
        if time.monotonic() >= deadline:
            raise ModelError('模型请求超时，结果未确认', uncertain=True)
        if not block:
            if getattr(response, 'length', 0):
                raise ModelError('模型响应中断，结果未确认', uncertain=True)
            return
        size += len(block)
        if size > MAX_RESPONSE:
            raise ModelError('模型响应超过大小限制')
        yield block


def response_lines(response, deadline):
    pending = bytearray()
    for block in response_blocks(response, deadline):
        pending.extend(block)
        parts = pending.split(b'\n')
        pending = bytearray(parts.pop())
        for part in parts:
            yield bytes(part) + b'\n'
    if pending:
        yield bytes(pending)


def read_json(response, deadline):
    if time.monotonic() > deadline:
        raise ModelError("模型请求超时", uncertain=True)
    raw = b''.join(response_blocks(response, deadline))
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeError):
        raise ModelError("服务没有返回有效 JSON，请检查 API 地址和协议") from None
    if not isinstance(data, dict):
        raise ModelError("模型响应格式不正确")
    return data


def discover(base_url, protocol, key):
    """All pages must succeed before replacing the previous catalogue."""
    base = normalize_url(base_url, protocol, legacy=True)
    url, found, visited = base + "/models", set(), set()
    deadline = time.monotonic() + 60
    for _ in range(30):
        if url in visited or time.monotonic() >= deadline:
            raise ModelError("模型目录分页循环或请求超时")
        visited.add(url)
        with open_request(urllib.request.Request(url, headers=headers(protocol, key)), max(1, deadline-time.monotonic())) as response:
            data = read_json(response, deadline)
        entries = data.get("models") if protocol == "gemini" else data.get("data")
        if not isinstance(entries, list):
            raise ModelError("模型目录格式不正确，请检查该分组的目录协议")
        for entry in entries:
            name = entry.get("id", entry.get("name", "")) if isinstance(entry, dict) else ""
            if isinstance(name, str) and name and len(name) <= 256 and not any(ord(c)<32 for c in name):
                found.add(name.removeprefix("models/") if protocol == "gemini" else name)
        if len(found) > 10000:
            raise ModelError("模型目录过大")
        token = data.get("nextPageToken") if protocol == "gemini" else data.get("last_id") if data.get("has_more") else None
        if not token:
            return sorted(found)
        url = base + "/models?" + urllib.parse.urlencode({"pageToken" if protocol == "gemini" else "after_id" if protocol == "anthropic" else "after": token})
    raise ModelError("模型目录分页超过上限")


def request_body(ep, messages, max_tokens, temperature, stream):
    protocol, base, model = ep.get("protocol", "openai"), ep["base_url"].rstrip("/"), ep["model"]
    options = ep.get("parameters", {})
    limit = min(max_tokens, options.get("max_tokens", max_tokens))
    temp = options.get("temperature", temperature)
    reasoning = options.get("reasoning", "")
    system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
    rest = [m for m in messages if m["role"] != "system"]
    if protocol == "openai":
        body = dict(model=model, messages=messages, max_tokens=limit, stream=stream)
        if reasoning:
            body["reasoning_effort"] = reasoning
        url = base + "/chat/completions"
    elif protocol == "responses":
        body = dict(model=model, input=rest, max_output_tokens=limit, stream=stream)
        if system:
            body["instructions"] = system
        if reasoning:
            body["reasoning"] = {"effort": reasoning}
        url = base + "/responses"
    elif protocol == "anthropic":
        body = dict(model=model, messages=rest, max_tokens=limit, stream=stream)
        if system:
            body["system"] = system
        if reasoning:
            body["thinking"] = {"type": "enabled", "budget_tokens": {"low": 1024, "medium": 4096, "high": 8192}[reasoning]}
            if temp is not None or body["thinking"]["budget_tokens"] >= limit:
                raise ModelError("Claude 思考模式需要温度选服务商默认，且输出上限大于思考预算")
        url = base + "/messages"
    elif protocol == "gemini":
        body = {"contents": [{"role": "model" if m["role"] == "assistant" else "user", "parts": [{"text": m["content"]}]} for m in rest],
                "generationConfig": {"maxOutputTokens": limit}}
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
        if reasoning:
            body["generationConfig"]["thinkingConfig"] = {"thinkingBudget": {"low": 1024, "medium": 4096, "high": 8192}[reasoning]}
        if temp is not None:
            body["generationConfig"]["temperature"] = temp
        url = base + "/models/" + urllib.parse.quote(model, safe="") + (":streamGenerateContent?alt=sse" if stream else ":generateContent")
    else:
        raise ModelError("不支持的模型协议")
    if protocol != "gemini" and temp is not None:
        body["temperature"] = temp
    return url, body


@dataclass
class Result:
    text: str
    model: str
    usage: dict
    finish_reason: str
    request_id: str = ""
    elapsed: float = 0


LENGTH_STOPS = frozenset(('length', 'max_tokens', 'MAX_TOKENS'))


def response_finish(data):
    if data.get('status') == 'incomplete':
        reason = (data.get('incomplete_details') or {}).get('reason')
        return 'max_tokens' if reason == 'max_output_tokens' else reason or 'incomplete'
    return data.get('status')


def unpack(data, protocol):
    if data.get("error"):
        raise ModelError("模型返回错误，请检查协议和参数")
    if protocol == "openai":
        choice = (data.get("choices") or [{}])[0]
        return (choice.get("message") or {}).get("content") or "", choice.get("finish_reason"), data.get("usage") or {}
    if protocol == "responses":
        text = "".join(p.get("text", "") for item in data.get("output", []) if item.get("type") == "message"
                       for p in item.get("content", []) if p.get("type") == "output_text")
        return text, response_finish(data), data.get("usage") or {}
    if protocol == "anthropic":
        return "".join(p.get("text", "") for p in data.get("content", []) if p.get("type") == "text"), data.get("stop_reason"), data.get("usage") or {}
    candidate = (data.get("candidates") or [{}])[0]
    return "".join(p.get("text", "") for p in candidate.get("content", {}).get("parts", []) if not p.get("thought")), candidate.get("finishReason"), data.get("usageMetadata") or {}


def stream_result(response, protocol, deadline, on_delta=None):
    chunks, usage, finish, model, ended, size = [], {}, None, "", False, 0
    pending = []
    def event(raw):
        nonlocal usage, finish, model, ended
        if raw == "[DONE]":
            ended = True
            return
        data = json.loads(raw)
        kind, text = data.get("type", ""), ""
        if data.get("error") or kind in ("error", "response.failed"):
            # An in-band error does not prove that the accepted request was
            # unbilled. Keep the reservation and require explicit confirmation.
            raise ModelError("模型服务返回流式错误，完整结果及计费未确认", uncertain=True)
        model = data.get("model", model)
        if protocol == "openai":
            choice = (data.get("choices") or [{}])[0]
            text = choice.get("delta", {}).get("content") or ""
            finish = choice.get("finish_reason") or finish
            usage.update(data.get("usage") or {})
        elif protocol == "responses":
            if kind == "response.output_text.delta":
                text = data.get("delta", "")
            if kind in ("response.completed", "response.incomplete"):
                result = data.get("response", {})
                usage.update(result.get("usage") or {})
                model = result.get("model", model)
                finish, ended = response_finish(result) or kind.removeprefix("response."), True
        elif protocol == "anthropic":
            if kind == "message_start":
                message = data.get("message", {})
                usage.update(message.get("usage") or {})
                model = message.get("model", model)
            if kind == "content_block_delta" and data.get("delta", {}).get("type") == "text_delta":
                text = data["delta"].get("text", "")
            if kind == "message_delta":
                finish = data.get("delta", {}).get("stop_reason") or finish
                usage.update(data.get("usage") or {})
            ended = ended or kind == "message_stop"
        else:
            text, reason, count = unpack(data, protocol)
            finish = reason or finish
            usage.update(count)
            ended = ended or bool(reason)
        if isinstance(text, str) and text:
            chunks.append(text)
            if on_delta:
                on_delta(text)
    lines = iter(response_lines(response, deadline))
    while True:
        if time.monotonic() > deadline:
            raise ModelError("模型请求超时，结果未确认", uncertain=True)
        line = next(lines, b'')
        size += len(line)
        if size > MAX_RESPONSE:
            raise ModelError("模型响应超过大小限制")
        if not line:
            if pending:
                event("\n".join(pending))
            break
        line = line.decode("utf-8").rstrip("\r\n")
        if not line:
            if pending:
                event("\n".join(pending))
                pending = []
            if ended:
                break
        elif line.startswith("data:"):
            pending.append(line[5:].lstrip())
    if not ended and not (protocol == "openai" and finish):
        raise ModelError("模型流式连接中断，结果未确认", uncertain=True)
    return "".join(chunks), finish, usage, model


def complete(ep, messages, max_tokens=8000, temperature=.9, timeout=300, stream=True, on_delta=None, accept_truncated=False):
    started = time.monotonic()
    protocol = ep.get("protocol", "openai")
    url, body = request_body(ep, messages, max_tokens, temperature, stream)
    request = urllib.request.Request(url, json.dumps(body, ensure_ascii=False).encode(), headers(ep.get("protocol", "openai"), ep["key"]))
    try:
        with open_request(request, timeout) as response:
            ctype = response.headers.get("Content-Type", "")
            request_id = (response.headers.get("x-request-id", "") or response.headers.get("request-id", ""))[:160]
            if "event-stream" in ctype:
                text, finish, usage, model = stream_result(response, protocol, started+timeout, on_delta)
            else:
                data = read_json(response, started+timeout)
                text, finish, usage = unpack(data, protocol)
                model = data.get("model", data.get("modelVersion", ""))
    except ModelError:
        raise
    except (TimeoutError, OSError):
        raise ModelError("模型响应中断，结果未确认", uncertain=True) from None
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ModelError("模型响应格式不正确，请检查协议") from None
    if finish in LENGTH_STOPS and not accept_truncated:
        raise ModelError("输出达到上限，正文未完成")
    if finish in ("content_filter", "refusal", "SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT"):
        raise ModelError("模型未提供可用正文（内容被拦截）")
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    if not text:
        raise ModelError("模型未返回正文")
    if finish not in ("stop", "completed", "end_turn", "stop_sequence", "STOP") and finish not in LENGTH_STOPS:
        raise ModelError("模型未确认输出结束，结果未确认", uncertain=True)
    if "total_tokens" not in usage and "input_tokens" in usage and "output_tokens" in usage:
        usage["total_tokens"] = usage["input_tokens"] + usage["output_tokens"]
    if "totalTokenCount" in usage:
        usage["total_tokens"] = usage["totalTokenCount"]
    return Result(text, model or ep["model"], usage, str(finish), request_id, time.monotonic()-started)
