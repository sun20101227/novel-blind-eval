"""Compatibility surface for the original default inventory plan."""
from contextlib import nullcontext

from . import accounts, auth, config, generation_control as control
from . import human_ai_plans as plans

SCHEMA = """
CREATE TABLE IF NOT EXISTS human_ai_inventory_tasks(
 task_id TEXT PRIMARY KEY, revision INTEGER NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS human_ai_inventory_service(
 owner TEXT PRIMARY KEY, last_served REAL NOT NULL DEFAULT 0);
""" + plans.SCHEMA
DEFAULT = plans.DEFAULT


class BudgetWait(control.Paused):
    pass


def require(ok, message, status=400):
    if not ok:
        raise auth.AuthError(message, status)


def audience(c):
    # Host account store is authoritative in Drive mode; lock order is DB -> accounts.
    with (accounts.connect() if config.STORAGE_BACKEND == 'drive' and accounts.ready() else nullcontext(c)) as identity:
        return [dict(row) for row in identity.execute('SELECT participant_id,username FROM users WHERE disabled=0 AND verified=1 ORDER BY id')]


settings = plans.settings
save = plans.save
usage = plans.usage
status = plans.status
check = plans.check
check_budget = plans.check_budget
tick = plans.tick
