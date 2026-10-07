"""Deterministic, offline calibration for the long-context research lane.

The calibration harness deliberately owns a temporary database and a synthetic
model.  It exercises every compression strategy, injects one transient model
failure per strategy, scores every recovered turn, and returns only stable
metrics so two runs with the same seed can be compared byte-for-byte.
"""

from __future__ import annotations

import hashlib
import json
import re
import tempfile
from pathlib import Path
from unittest.mock import patch

from . import config, db, llm, long_context_arena

DEFAULT_SEED = 20261007
CALIBRATION_TURNS = 3
MIN_SEED = -(2**31)
MAX_SEED = 2**31 - 1
MODEL_SNAPSHOTS = (
    {'model': 'synthetic-openai', 'revision': 1, 'base_url': 'http://synthetic.invalid/v1', 'protocol': 'openai'},
    {'model': 'synthetic-group', 'revision': 2, 'group_id': 'calibration-group', 'profile_id': 'calibration-profile', 'endpoint_revision': 4},
    {'model': 'synthetic-legacy', 'revision': 3},
)


def _seed(value):
    if type(value) is not int or not MIN_SEED <= value <= MAX_SEED:
        raise ValueError(f'校准 seed 必须是 {MIN_SEED}–{MAX_SEED} 的整数')
    return value


def _stable_int(seed, strategy, turn, dimension):
    raw = hashlib.sha256(f'{seed}:{strategy}:{turn}:{dimension}'.encode()).digest()
    return raw[0] % 6


def _dimensions(seed, strategy, turn):
    return {key: _stable_int(seed, strategy, turn, key) for key in long_context_arena.DIMENSIONS}


class SyntheticModel:
    """A deterministic model double with one recoverable failure per run."""

    def __init__(self, seed, strategy):
        self.seed = seed
        self.strategy = strategy
        self.calls = 0
        self.failed_turns = set()

    def __call__(self, messages, **kwargs):
        self.calls += 1
        prompt = messages[-1]['content']
        match = re.search(r'这是第\s*(\d+)/(\d+)\s*轮', prompt)
        turn = int(match.group(1)) - 1 if match else self.calls - 1
        # Turn 2 fails only once. The checkpoint from turn 1 must be reused by
        # retry(), so the second attempt reaches the same deterministic output.
        if turn == 1 and turn not in self.failed_turns:
            self.failed_turns.add(turn)
            raise RuntimeError(f'synthetic transient failure: {self.strategy}:{turn}')
        digest = hashlib.sha256(f'{self.seed}:{self.strategy}:{turn}'.encode()).hexdigest()[:16]
        return f'校准样本 {self.strategy} seed={self.seed} turn={turn} digest={digest}。因为前一轮已保存，所以保持时间线和人物动机。'


def _source(seed):
    return ('固定种子校准：雨夜的旧宅、未寄出的信和门后的钥匙构成同一条因果链。'
            f'样本编号 {seed}。\n\n' * 80).strip()


def _snapshot_for(index, seed):
    snapshot = dict(MODEL_SNAPSHOTS[index % len(MODEL_SNAPSHOTS)])
    if index == 0:
        snapshot['revision'] = seed
    return snapshot


def _stable_summary(seed, strategy, run, model):
    row = next((item for item in run.get('strategies', []) if item.get('strategy') == strategy), {})
    run_alert = next((item.get('retry_alert', {}) for item in run.get('runs', []) if item.get('strategy') == strategy), {})
    return {
        'strategy': strategy,
        'seed': seed,
        'turns': CALIBRATION_TURNS,
        'completed_turns': row.get('completed_turns', 0),
        'retry_count': row.get('retried_runs', 0),
        'recovered_runs': row.get('recovered_runs', 0),
        'recovery_rate': row.get('recovery_rate'),
        'retry_alert': run_alert,
        'model_calls': model.calls,
        'logic': row.get('logic', {}),
        'consistency': row.get('consistency', {}),
    }


def run_calibration(seed=DEFAULT_SEED):
    """Run all strategy calibrations in an isolated temporary database.

    The returned structure contains no run IDs, timestamps, source text,
    prompts, responses, model metadata or error strings, making it suitable
    for deterministic comparison and safe local CI output.
    """
    seed = _seed(seed)
    summaries = []
    with tempfile.TemporaryDirectory(prefix='long-context-calibration-') as directory:
        cfg = patch.multiple(config, STORAGE_BACKEND='local', DB_PATH=Path(directory) / 'calibration.db')
        cfg.start()
        try:
            db.init()
            for index, strategy in enumerate(long_context_arena.STRATEGIES):
                model = SyntheticModel(seed, strategy)
                snapshot = _snapshot_for(index, seed)
                with patch.object(long_context_arena.blind_protocol, 'resolve', return_value=snapshot), \
                     patch.object(long_context_arena.llm, 'chat', side_effect=model):
                    with db.connect() as c:
                        created = long_context_arena.create(c, {
                            'name': f'校准-{strategy}', 'source': _source(seed),
                            'turns': CALIBRATION_TURNS, 'strategy': strategy,
                            'model_snapshot': snapshot,
                        })
                    try:
                        long_context_arena.run(created['id'])
                    except RuntimeError:
                        pass
                    with db.connect() as c:
                        long_context_arena.retry(c, created['id'], acknowledge_uncertain=True)
                    long_context_arena.run(created['id'])
                    with db.connect() as c:
                        detail = long_context_arena.dashboard(c, created['id'])
                        for turn in range(CALIBRATION_TURNS):
                            long_context_arena.score(c, created['id'], turn, _dimensions(seed, strategy, turn), scorer='calibration')
                        detail = long_context_arena.dashboard(c, created['id'])
                summaries.append(_stable_summary(seed, strategy, detail, model))
        finally:
            cfg.stop()
    payload = {'seed': seed, 'strategies': summaries}
    payload['fingerprint'] = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    return payload


calibrate = run_calibration


if __name__ == '__main__':
    print(json.dumps(run_calibration(), ensure_ascii=False, indent=2, sort_keys=True))
