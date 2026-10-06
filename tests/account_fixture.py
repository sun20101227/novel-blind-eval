"""Verified reader fixtures for the existing vote/generation regression tests."""
import secrets
import time
import uuid

from novel_blind_eval import auth, db


def reader_session():
    name = "reader_" + uuid.uuid4().hex
    raw, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    with db.write(), db.connect() as c:
        uid = auth.create_user(c, name, name + "@example.com", "test-password", verified=True)
        pid = c.execute("SELECT participant_id FROM users WHERE id=?", (uid,)).fetchone()[0]
        c.execute("INSERT INTO sessions VALUES(?,?,?,?)", (auth.digest(raw), uid, csrf, time.time() + 3600))
    return "rw_session=" + raw, csrf, pid
