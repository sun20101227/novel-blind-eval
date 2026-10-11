#!/usr/bin/env python3
"""Run the model-evolution pre-release checks without contacting a model.

The gate is intentionally small and dependency-free so it can run in a local
checkout and in CI.  The regression tests use synthetic models and temporary
databases and loopback HTTP servers; this command never calls a real LLM,
publishes a production variant, creates a tag, or changes release metadata.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]

TEST_GATES = (
    ("plot logic leaderboard regression", "test_plot_logic.py"),
    ("long context regression", "test_long_context_arena.py"),
    ("long context score dashboard and redaction", "test_long_context_score_dashboard.py"),
    ("deterministic long context calibration", "test_long_context_calibration.py"),
    ("offline evolution cost and rollback rehearsal", "test_self_evolution.py"),
    ("model evolution admin API contract", "test_model_evolution_integration.py"),
    ("continuous worker recovery and model budgets", "test_continuous_evolution.py"),
    ("frozen human feedback split consumer contract", "test_evolution_feedback.py"),
    ("holdout contamination and rollback revocation P0 regressions", "test_evolution_revocation.py"),
    ("production candidate publish and rollback", "test_prompt_evolution_safety.py"),
    ("primary administrator HTTP permission boundary", "test_auth_integration_regression.py"),
)

# These patterns identify credential-shaped values, rather than harmless field
# names such as ``api_key`` or synthetic values used by unit tests.
SECRET_PATTERNS = (
    re.compile(r"-----BEGIN (?:RSA|OPENSSH|EC|DSA|PRIVATE) KEY-----"),
    re.compile(r"\bsk-[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bAIza[A-Za-z0-9_-]{30,}\b"),
    re.compile(r"\bGOCSPX-[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{20,}\b"),
)


def _run_test(label: str, pattern: str) -> None:
    print(f"[gate] {label}")
    command = [sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests", "-p", pattern]
    result = subprocess.run(command, cwd=ROOT, text=True)
    if result.returncode:
        raise SystemExit(result.returncode)


def _run_calibration_cli() -> None:
    print("[gate] deterministic calibration CLI")
    result = subprocess.run([sys.executable, "-B", "tools/calibrate_long_context.py", "--seed", "20261007"],
                            cwd=ROOT, text=True, capture_output=True)
    if result.returncode:
        print(result.stdout, end="")
        print(result.stderr, end="", file=sys.stderr)
        raise SystemExit(result.returncode)
    import json
    try:
        payload = json.loads(result.stdout)
    except (TypeError, ValueError) as exc:
        raise RuntimeError("calibration CLI did not return JSON") from exc
    if payload.get("reproducible") is not True:
        raise RuntimeError("calibration result is not reproducible")
    rows = payload.get("strategies", [])
    if {row.get("strategy") for row in rows} != {"full", "tail", "rolling_summary", "hierarchical", "character_memory", "event_memory", "retrieval"}:
        raise RuntimeError("calibration strategy matrix is incomplete")
    for row in rows:
        if row.get("retry_count") != 1 or row.get("recovered_runs") != 1 or row.get("recovery_rate") != 1.0:
            raise RuntimeError(f"retry recovery gate failed for {row.get('strategy')}")
        print(f"[gate][retry-alert] {row['strategy']}: recovered retry verified")


def _changed_files() -> set[str]:
    """Include committed branch changes and a developer's dirty worktree."""
    names: set[str] = set()
    for command in (
        ["git", "diff", "--name-only", "origin/main...HEAD"],
        ["git", "diff", "--name-only"],
        ["git", "diff", "--name-only", "--cached"],
        ["git", "ls-files", "--others", "--exclude-standard"],
    ):
        result = subprocess.run(command, cwd=ROOT, check=True, capture_output=True, text=True)
        names.update(line.strip().replace("\\", "/") for line in result.stdout.splitlines() if line.strip())
    return names


def _policy_gate() -> None:
    print("[gate] offline policy and release metadata")
    evolution = (ROOT / "novel_blind_eval" / "self_evolution.py").read_text(encoding="utf-8")
    # 管理路由从 server.py 拆到了 admin_http.py，两处一起检查
    server = "\n".join((ROOT / "novel_blind_eval" / name).read_text(encoding="utf-8") for name in ("server.py", "admin_http.py"))

    required = ("max_calls", "max_tokens", "reserved_calls", "reserved_tokens", "_model_snapshot")
    missing = [name for name in required if name not in evolution]
    if missing:
        raise RuntimeError(f"self-evolution cost/snapshot guard missing: {', '.join(missing)}")
    if re.search(r"\bllm\.chat\s*\(", evolution):
        raise RuntimeError("self-evolution must remain offline and cannot call llm.chat")
    if re.search(r"(?is)(?:insert\s+into|update|delete\s+from)\s+variants\b", evolution):
        raise RuntimeError("self-evolution must not mutate production variants")
    if "/publish/" in server or "publish" in evolution.lower():
        # The route is intentionally absent; the word in normal documentation
        # or an unrelated server feature is not a failure by itself.  Only the
        # evolution handler is checked by the API contract test below.
        if re.search(r"self-evolution[^\n]{0,160}publish|publish[^\n]{0,160}self-evolution", server, re.I):
            raise RuntimeError("self-evolution must not expose a publish route")

    changed = _changed_files()
    if ".novel-blind-eval-release.json" in changed:
        raise RuntimeError("release metadata version must be changed by the release controller only")
    if any(path.startswith("docs/releases/server-v") and path.endswith(".md") for path in changed):
        raise RuntimeError("feature branches must not add server-v* release notes")


def _secret_scan() -> None:
    print("[gate] tracked source sensitive-information scan")
    result = subprocess.run(
        ["git", "ls-files", "-co", "--exclude-standard", "-z"],
        cwd=ROOT,
        check=True,
        capture_output=True,
    )
    findings: list[str] = []
    for raw_path in result.stdout.split(b"\0"):
        if not raw_path:
            continue
        path = ROOT / raw_path.decode("utf-8", errors="replace")
        try:
            data = path.read_bytes()
        except OSError:
            continue
        if b"\0" in data or len(data) > 4 * 1024 * 1024:
            continue
        text = data.decode("utf-8", errors="replace")
        for pattern in SECRET_PATTERNS:
            if pattern.search(text):
                findings.append(path.relative_to(ROOT).as_posix())
                break
    if findings:
        raise RuntimeError("credential-shaped value found in: " + ", ".join(sorted(findings)))


def main() -> int:
    print(f"Evolution release gates in {ROOT}")
    _policy_gate()
    _secret_scan()
    _run_calibration_cli()
    for label, pattern in TEST_GATES:
        _run_test(label, pattern)
    print("[gate] all model-evolution release gates passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
