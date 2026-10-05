"""统一入口（Windows / Linux 通用）：python nbe.py <命令> [参数]

  prepare   切章、划分训练/评测书         scripts/01_prepare.py
  generate  抽样并生成各提示词版本         scripts/02_generate.py
  serve     启动盲评网页                   scripts/serve_eval.py
  report    盲评报告（各提示词胜率等）     scripts/03_report.py
  suggest   根据盲评反馈起草下一版提示词   scripts/04_suggest_prompt.py
  export    导出训练数据（训练暂缓）       scripts/05_export_train.py
  info      查看当前数据目录和配置

每个命令加 -h 查看参数，例如：python nbe.py generate -h
"""
import runpy
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
COMMANDS = {
    "prepare": "01_prepare.py",
    "generate": "02_generate.py",
    "serve": "serve_eval.py",
    "report": "03_report.py",
    "suggest": "04_suggest_prompt.py",
    "export": "05_export_train.py",
}


def info():
    from common import CONFIG_PATH, DATA, load_config
    print(f"项目目录: {ROOT}")
    print(f"数据目录: {DATA}")
    if not CONFIG_PATH.exists():
        print("config.json: 不存在（复制 config.example.json 改一份）")
        return
    cfg = load_config()
    print("生成器:")
    for g in cfg.get("generators", []):
        extra = f" + 润色 {g['polish_prompt']}" if g.get("polish_prompt") else ""
        print(f"  {g['name']}: {g['endpoint']} / 提示词 {g.get('prompt', 'v1_baseline')}{extra}")
    for sub in ("gen/eval.jsonl", "eval/judgments.jsonl"):
        p = DATA / sub
        n = sum(1 for _ in p.open(encoding="utf-8")) if p.exists() else 0
        print(f"{sub}: {n} 条")


def main():
    # 中文输出在 Windows 管道/重定向时不乱码
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    sys.path.insert(0, str(ROOT / "scripts"))
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help", "help"):
        print(__doc__)
        return
    cmd = sys.argv[1]
    if cmd == "info":
        return info()
    if cmd not in COMMANDS:
        raise SystemExit(f"未知命令 {cmd}\n{__doc__}")
    script = ROOT / "scripts" / COMMANDS[cmd]
    sys.argv = [str(script)] + sys.argv[2:]
    runpy.run_path(str(script), run_name="__main__")


if __name__ == "__main__":
    main()
