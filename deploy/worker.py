"""Fixed subprocess jobs launched by the web administrator (no shell commands)."""
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from novel_blind_eval import config, db, integrations, novel, trainset


def main():
    request = Path(sys.argv[1])
    args = json.loads(request.read_text(encoding='utf-8'))
    db.init()
    with db.connect() as c:
        integrations.apply_config(c)
    kind, jid = args['kind'], args['jid']
    if kind == 'import':
        total = sum(novel.import_book(p, args['n'], args['genre']) for p in args['books'])
        if not total:
            raise SystemExit('没有导入新章节，请检查日志中的原因')
        print('已导入情境：', total)
    elif kind == 'export-train':
        trainset.run(args['books'], beats=args['beats'])
    else:
        from novel_blind_eval.drive_backup import ArtifactStore
        if kind == 'upload':
            store = ArtifactStore(args['output'])
            print(store.publish(store.root))
            return
        if kind == 'download':
            cmd = ['-m', 'novel_blind_eval.drive_backup', args['output'], '--download', args['subdir'],
                   '--to', str(config.DATA_DIR / 'models' / jid)]
        else:
            script = {'sft': 'train_sft.py', 'dpo': 'train_dpo.py', 'merge': 'merge_lora.py'}[kind]
            cmd = [str(config.ROOT / 'train' / script), '--out', str(config.DATA_DIR / 'outputs' / jid)]
            if kind == 'merge':
                cmd += ['--lora', args['lora']]
            else:
                cmd += ['--model', args['model'], '--data', args['data'], '--epochs', str(args['epochs']), '--max-len', str(args['max_len'])]
        # Inherit DATA_DIR/DB_PATH so the GPU child reads the same web-managed credentials.
        raise SystemExit(subprocess.call([sys.executable, '-X', 'utf8', '-u', *cmd]))


if __name__ == '__main__':
    main()
