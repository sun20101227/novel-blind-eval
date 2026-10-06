"""Read-only disk accounting for a website deployment (does not import GPU libraries)."""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def size(path, excluded=()):
    if not path.exists():
        return 0
    if path.is_file():
        return path.stat().st_size
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file() and not f.is_symlink()
               and not any(p in excluded for p in f.relative_to(path).parts))


def report(data):
    code = sum(size(ROOT / p, {"__pycache__"}) for p in ("novel_blind_eval", "static", "train", "deploy", "tools", "docs"))
    code += sum(p.stat().st_size for p in ROOT.iterdir() if p.is_file() and p.suffix in (".py", ".md", ".sh"))
    database = sum(size(p) for p in data.glob("*.db*"))
    backups = size(data / "backups")
    total_data = size(data)
    return dict(code_bytes=code, database_bytes=database, backup_bytes=backups,
                other_data_bytes=total_data-database-backups, total_app_bytes=code+total_data,
                total_app_GB=round((code+total_data)/1_000_000_000, 6),
                note="十进制 GB；不含操作系统、Python/git、.git、Windows 包和 GPU 环境/模型。默认 14 份自动备份约需额外 14×数据库大小；手动备份、更新备份、原文和导出另计。")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data-dir", default=str(ROOT / "data"))
    args = ap.parse_args()
    print(json.dumps(report(Path(args.data_dir).resolve()), ensure_ascii=False, indent=2))
