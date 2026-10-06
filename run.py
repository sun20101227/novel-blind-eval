"""启动网站和日常命令（Windows / Linux 通用）：

  python run.py                         启动网站（正式使用）
  python run.py --demo                  带几条演示数据启动，方便先看看效果
  python run.py --port 9000             换个端口
  python run.py import 书.txt --n 20     把小说导入成“续写情境”（不写文件就导入 <数据目录>/raw/ 下所有 txt）
  python run.py backup                  立即备份数据库到 <数据目录>/backups/
  python run.py export                  导出完整数据到 <数据目录>/exports/
  python run.py info                    查看数据目录、配置和数据量
"""
import argparse
import os
import sys

for s in (sys.stdout, sys.stderr):        # Windows 下重定向输出时中文不乱码
    try:
        s.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass

ap = argparse.ArgumentParser(description="novel-blind-eval", formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
ap.add_argument("cmd", nargs="?", default="serve", choices=["serve", "import", "backup", "export", "info"])
ap.add_argument("files", nargs="*", help="import：要导入的 txt 文件")
ap.add_argument("--port", type=int)
ap.add_argument("--host")
ap.add_argument("--data-dir", help="数据目录（也可以在 .env 里设 DATA_DIR）")
ap.add_argument("--demo", action="store_true", help="放入演示数据（单独的数据库文件 demo.db）")
ap.add_argument("--n", type=int, default=20, help="import：每本书抽几章")
ap.add_argument("--genre", default="", help="import：题材标签")
ap.add_argument("--seed", type=int, help="import：抽章的随机种子")
a = ap.parse_args()
if a.demo:
    os.environ["STORAGE_BACKEND"] = "local"
if a.port:
    os.environ["PORT"] = str(a.port)
if a.host:
    os.environ["HOST"] = a.host
if a.data_dir:
    os.environ["DATA_DIR"] = a.data_dir
from novel_blind_eval import config, db, seed  # noqa: E402  环境变量设置好之后再导入
if config.STORAGE_BACKEND == "drive":
    if a.cmd != "serve":
        raise SystemExit("Drive 模式请打开 /settings，在网页进行导入、备份、导出和配置。")
    from novel_blind_eval import cloud
    cloud.bootstrap()

if a.demo and "DB_PATH" not in os.environ:
    config.DB_PATH = config.DATA_DIR / "demo.db"     # 演示数据和正式数据分开

if a.cmd == "import":
    from novel_blind_eval import novel
    novel.run(a.files, a.n, a.genre, a.seed)
elif a.cmd == "backup":
    db.init()
    print("已备份到", db.backup("manual"))
elif a.cmd == "export":
    from novel_blind_eval import server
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
    from novel_blind_eval import server
    if config.STORAGE_BACKEND == "local":
        db.init()
        seed.seed(demo=a.demo)
    server.serve()
