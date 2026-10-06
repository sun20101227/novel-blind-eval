#!/usr/bin/env python3
"""Run the deterministic long-context calibration harness."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from novel_blind_eval.long_context_calibration import DEFAULT_SEED, run_calibration


def main(argv=None):
    parser = argparse.ArgumentParser(description='校准三种长上下文压缩策略')
    parser.add_argument('--seed', type=int, default=DEFAULT_SEED)
    args = parser.parse_args(argv)
    first = run_calibration(args.seed)
    second = run_calibration(args.seed)
    reproducible = first['fingerprint'] == second['fingerprint']
    output = dict(first, reproducible=reproducible)
    print(json.dumps(output, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if reproducible else 1


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
