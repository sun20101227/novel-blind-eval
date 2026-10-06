"""Bounded, literal-only email templates. No expressions, attribute access or evaluation."""
import html
import re
from html.parser import HTMLParser

from .auth import AuthError

PLACEHOLDERS = {"site_name", "username", "code", "minutes", "purpose"}
TOKEN = re.compile(r"\{([A-Za-z_][A-Za-z_0-9]*)\}")


def validate(values):
    if values["EMAIL_TEMPLATE_FORMAT"] not in ("text", "html"):
        raise AuthError("邮件格式只能选择纯文本或 HTML")
    subject, body = values["EMAIL_TEMPLATE_SUBJECT"], values["EMAIL_TEMPLATE_BODY"]
    if not subject.strip() or len(subject) > 200 or any(ord(ch) < 32 or ord(ch) == 127 for ch in subject):
        raise AuthError("邮件主题需要 1–200 个字符，不能包含换行或控制字符")
    if not body.strip() or len(body) > 20000 or "{code}" not in body:
        raise AuthError("邮件正文需要 1–20000 个字符，并且包含 {code} 验证码占位符")
    if (set(TOKEN.findall(subject)) | set(TOKEN.findall(body))) - PLACEHOLDERS:
        raise AuthError("模板只支持 {site_name}、{username}、{code}、{minutes}、{purpose}")


def render(values, username, code, purpose):
    validate(values)
    context = dict(site_name=values["SITE_NAME"], username=username or "读者", code=code, minutes="10", purpose=purpose)
    # Replace once: braces supplied in a site/user name are always literal data.
    subject = TOKEN.sub(lambda m: str(context[m[1]]).replace("\r", " ").replace("\n", " "), values["EMAIL_TEMPLATE_SUBJECT"])
    escape = html.escape if values["EMAIL_TEMPLATE_FORMAT"] == "html" else str
    body = TOKEN.sub(lambda m: escape(str(context[m[1]])), values["EMAIL_TEMPLATE_BODY"])
    return subject, body


class PlainText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self.hidden = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("style", "script"):
            self.hidden += 1
        elif not self.hidden and tag in ("p", "div", "br", "li", "tr", "h1", "h2", "h3"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("style", "script"):
            self.hidden = max(0, self.hidden - 1)
        elif not self.hidden and tag in ("p", "div", "li", "tr", "h1", "h2", "h3"):
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def plain_text(body):
    parser = PlainText()
    parser.feed(body)
    return "".join(parser.parts).strip()
