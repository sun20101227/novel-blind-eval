"""启动网站和日常命令（Windows / Linux 通用）：

  python run.py                         启动网站（正式使用）
  python run.py --demo                  带几条演示数据启动，方便先看看效果
  python run.py --port 9000             换个端口
  python run.py import 书.txt --n 20     把小说导入成“续写情境”（不写文件就导入 <数据目录>/raw/ 下所有 txt）
  python run.py bible 书.txt            给已经导入的续写情境补设定卡（--force 全部重新生成）
  python run.py export-train            导出训练数据（SFT / DPO）到 <数据目录>/train/，训练方法见 docs/TRAINING.md
  python run.py backup                  立即备份数据库到 <数据目录>/backups/
  python run.py export                  导出完整数据到 <数据目录>/exports/
  python run.py info                    查看数据目录、配置和数据量
  python run.py generate --dry-run      预览所有写法的缺口和模型调用次数
  python run.py generate --variant 名字 补齐指定写法，等待生成完成
"""
import argparse
import os
import sys

for s in (sys.stdout, sys.stderr):        # Windows 下重定向输出时中文不乱码
    try:
        s.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass

ap = argparse.ArgumentParser(description="人味擂台", formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
ap.add_argument("cmd", nargs="?", default="serve", choices=["serve", "import", "export-train", "backup", "export", "info", "generate", "bible"])
ap.add_argument("files", nargs="*", help="import / bible / export-train：小说 txt 文件")
ap.add_argument("--no-bible", action="store_true", help="import：不生成设定卡（以后可以用 bible 命令补）")
ap.add_argument("--force", action="store_true", help="bible：已有设定卡的情境也重新生成")
ap.add_argument("--port", type=int)
ap.add_argument("--host")
ap.add_argument("--data-dir", help="数据目录（也可以在 .env 里设 DATA_DIR）")
ap.add_argument("--demo", action="store_true", help="放入演示数据（单独的数据库文件 demo.db）")
ap.add_argument("--n", type=int, default=20, help="import：每本书抽几章")
ap.add_argument("--genre", default="", help="import：题材标签")
ap.add_argument("--seed", type=int, help="import：抽章的随机种子")
ap.add_argument("--max-chapters", type=int, default=0, help="export-train：每本训练书最多用几章，0 = 全部")
ap.add_argument("--no-beats", action="store_true", help="export-train：不让模型概括每章剧情要点，只给前文")
ap.add_argument("--min-judges", type=int, default=2, help="export-train：擂台文章至少被读几次才用")
ap.add_argument("--margin", type=float, default=0.5, help="export-train：DPO 配对至少差多少读者综合分")
ap.add_argument("--min-human", type=float, default=0.5, help="export-train：AI 文章像人分至少多少才拿来蒸馏")
ap.add_argument("--variant", help="generate：写法的名字或编号；不填则补齐所有已通过的提示词写法")
ap.add_argument("--dry-run", action="store_true", help="generate：只预览，不生成、不作废旧文章")
ap.add_argument("--samples", type=int, choices=range(1, 6), default=1, help="generate：每个情境补到几篇（1–5）")
ap.add_argument("--mode", choices=["fill", "extra"], default="fill", help="generate：fill 补齐 / extra 额外生成")
a = ap.parse_args()
if a.port:
    os.environ["PORT"] = str(a.port)
if a.host:
    os.environ["HOST"] = a.host
if a.data_dir:
    os.environ["DATA_DIR"] = a.data_dir
from renwei import config, db, seed  # noqa: E402  环境变量设置好之后再导入

if a.demo and "DB_PATH" not in os.environ:
    config.DB_PATH = config.DATA_DIR / "demo.db"     # 演示数据和正式数据分开
if a.cmd != "serve":
    import logging
    from renwei import logs
    logs.setup(console=logging.WARNING)    # 命令行自己会打印进度；日志文件照常记，终端里只多显示警告和错误

if a.cmd == "import":
    from renwei import novel
    novel.run(a.files, a.n, a.genre, a.seed, bible=not a.no_bible)
elif a.cmd == "bible":
    from renwei import novel
    novel.fill_bibles(a.files, force=a.force)
elif a.cmd == "export-train":
    from renwei import trainset
    trainset.run(a.files, a.max_chapters, not a.no_beats, a.min_judges, a.margin, a.min_human)
elif a.cmd == "generate":
    import time
    from renwei import llm
    db.init()
    with db.connect() as c:
        vs = list(c.execute("SELECT id,name FROM variants WHERE kind='prompt' AND status='approved' ORDER BY id"))
        if a.variant:
            vs = [v for v in vs if v["name"] == a.variant or str(v["id"]) == a.variant]
        if not vs:
            ap.error("没有找到已通过的提示词写法")
        plans = [llm.generation_plan(c, v["id"], samples=a.samples, mode=a.mode) for v in vs]
    for p in plans:
        print(f"#{p['variant_id']} {p['name']}：生成 {p['total']} 篇，约 {p['calls']} 次模型调用，作废 {p['stale']} 篇过期文章"
              + (f"；任务 #{p['running_job']} 进行中" if p["running_job"] else ""))
    print(f"合计 {sum(p['total'] for p in plans)} 篇，约 {sum(p['calls'] for p in plans)} 次调用（不含重试）")
    if not a.dry_run:
        jobs, failed = [], False
        for p in plans:
            try:
                jobs.append(llm.start_job(p["variant_id"], samples=a.samples, mode=a.mode))
            except ValueError as e:
                print(f"#{p['variant_id']}：{e}", file=sys.stderr)
                failed = True
        while jobs:
            with db.connect() as c:
                states = [dict(c.execute("SELECT * FROM jobs WHERE id=?", (j,)).fetchone()) for j in jobs]
            for j in states:
                if j["status"] != "running":
                    print(f"任务 #{j['id']}：成功 {j['done']} 篇，失败 {j['failed']} 篇" + (f"；{j['message']}" if j["message"] else ""))
                    failed = failed or j["failed"] > 0 or j["done"] + j["failed"] < j["total"]
                    jobs.remove(j["id"])
            if jobs:
                time.sleep(0.2)
        if failed:
            sys.exit(1)
elif a.cmd == "backup":
    db.init()
    print("已备份到", db.backup("manual"))
elif a.cmd == "export":
    from renwei import server
    db.init()
    with db.connect() as c:
        print("已导出到", server.save_export(c))
elif a.cmd == "info":
    db.init()
    print(f"数据目录：{config.DATA_DIR}")
    print(f"数据库：  {config.DB_PATH}")
    print(f"读者口令：{'已设置' if config.PRIVATE else '未设置'}")
    print(f"大模型：  {config.LLM_MODEL or '未配置'}")
    with db.connect() as c:
        for name, sql in [("情境", "SELECT COUNT(*) FROM premises"),
                          ("其中续写情境", "SELECT COUNT(*) FROM premises WHERE context != ''"),
                          ("写法（已通过）", "SELECT COUNT(*) FROM variants WHERE status='approved'"),
                          ("文章", "SELECT COUNT(*) FROM texts"),
                          ("判断", "SELECT COUNT(*) FROM judgments"),
                          ("划线", "SELECT COUNT(*) FROM highlights")]:
            print(f"{name}：{c.execute(sql).fetchone()[0]}")
else:
    from renwei import server
    db.init()
    seed.seed(demo=a.demo)
    server.serve()
