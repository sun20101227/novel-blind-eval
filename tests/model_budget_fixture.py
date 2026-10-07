"""Isolated durable ledger for transport tests that exercise public llm.chat."""
import tempfile
from pathlib import Path
from unittest.mock import patch

from novel_blind_eval import config, db, generation_control


def isolate_model_budget(test):
    directory = test.enterContext(tempfile.TemporaryDirectory())
    test.enterContext(patch.multiple(config, STORAGE_BACKEND='local', DB_PATH=Path(directory)/'model-test.db'))
    previous = dict(generation_control.local.__dict__)
    generation_control.local.__dict__.clear()
    test.addCleanup(lambda: (generation_control.local.__dict__.clear(), generation_control.local.__dict__.update(previous)))
    db.init()
