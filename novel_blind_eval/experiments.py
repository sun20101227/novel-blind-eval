"""Small, auditable experiments. Holdout books never feed prompt or training work."""
import hashlib
import json
import random
import unicodedata
from collections import Counter, defaultdict


SCHEMA = """
CREATE TABLE IF NOT EXISTS batches(
 id INTEGER PRIMARY KEY, name TEXT NOT NULL, genre TEXT NOT NULL,
 model TEXT NOT NULL, base_url TEXT NOT NULL, temperature REAL NOT NULL,
 baseline_id INTEGER NOT NULL, candidate_ids TEXT NOT NULL,
 frozen_candidate INTEGER, status TEXT NOT NULL DEFAULT 'development',
 created_at TEXT NOT NULL, frozen_at TEXT, revealed_at TEXT, report TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS batch_premises(
 batch_id INTEGER NOT NULL, premise_id INTEGER NOT NULL,
 split TEXT NOT NULL CHECK(split IN ('development','holdout')),
 book TEXT NOT NULL, spec TEXT NOT NULL, PRIMARY KEY(batch_id,premise_id));
CREATE TABLE IF NOT EXISTS batch_variants(
 batch_id INTEGER NOT NULL, variant_id INTEGER NOT NULL, fingerprint TEXT NOT NULL,
 PRIMARY KEY(batch_id,variant_id));
CREATE TABLE IF NOT EXISTS batch_readers(
 batch_id INTEGER NOT NULL, participant_id TEXT NOT NULL,
 mode TEXT NOT NULL CHECK(mode IN ('judge','battle')),
 PRIMARY KEY(batch_id,participant_id));
CREATE TABLE IF NOT EXISTS book_usage(
 book TEXT NOT NULL, purpose TEXT NOT NULL, created_at TEXT NOT NULL,
 PRIMARY KEY(book,purpose));
CREATE INDEX IF NOT EXISTS ix_batch_books ON batch_premises(book,split);
"""


from . import config, db, llm


class ExperimentError(ValueError):
    """A controlled, user-visible experiment validation message."""


def check(condition, message):
    if not condition:
        raise ExperimentError(message)


def book_key(source):
    return unicodedata.normalize("NFKC", (source or "").rsplit("#", 1)[0]).strip().casefold()


def fingerprint(v):
    fields = {k: v.get(k) for k in ("id", "kind", "system_prompt", "pre_steps", "post_steps", "final_prefix", "model", "base_url")}
    if v.get('model_snapshot') not in (None, '', '{}'):
        fields.update(model_snapshot=v['model_snapshot'], workflow=v.get('workflow', 'classic'))
    return hashlib.sha256(json.dumps(fields, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def get(c, batch_id):
    row = c.execute("SELECT * FROM batches WHERE id=?", (int(batch_id),)).fetchone()
    check(row, "实验批次不存在")
    b = dict(row)
    b["candidate_ids"] = json.loads(b["candidate_ids"])
    return b


def heldout_books(c):
    return {r[0] for r in c.execute("SELECT book FROM batch_premises WHERE split='holdout' UNION SELECT book FROM book_usage WHERE purpose='holdout'")}


def excluded_premises(c, purpose="feedback"):
    # Whole books, including other chapters imported before/after batch creation.
    query = "SELECT DISTINCT book FROM batch_premises" if purpose == "issue" else "SELECT DISTINCT book FROM batch_premises WHERE split='holdout'"
    books = {r[0] for r in c.execute(query)}
    books |= {r[0] for r in c.execute("SELECT book FROM book_usage WHERE purpose='holdout'")}
    return {r["id"] for r in c.execute("SELECT id,source FROM premises") if book_key(r["source"]) in books}


def create(c, data):
    from . import models
    kind = data.get('experiment_type', 'legacy')
    check(kind in ('legacy', 'prompt', 'model'), '实验类型无效')
    baseline = int(data["baseline_id"])
    candidates = [int(i) for i in data["candidate_ids"]]
    check((len(candidates) == 2 if kind == 'legacy' else 1 <= len(candidates) <= 2) and len({baseline, *candidates}) == len(candidates)+1, "请选择一个基线和一至两个不同候选")
    dev, hold = [int(x) for x in data["development"]], [int(x) for x in data["holdout"]]
    check(len(dev) == len(hold) == 10 and len(set(dev + hold)) == 20, "请选择 10 个开发情境与 10 个不重复的留出情境")
    premises = {r["id"]: dict(r) for r in c.execute("SELECT * FROM premises WHERE active=1 AND COALESCE(mode,'standard')='standard'")}
    check(set(dev + hold) <= premises.keys(), "情境不存在或未启用")
    genres = {premises[i]["genre"] for i in dev + hold}
    check(len(genres) == 1 and next(iter(genres)), "首轮情境须属于同一个非空题材")
    books = {i: book_key(premises[i]["source"]) for i in dev + hold}
    check(all(books.values()), "实验情境必须有来源书籍，以便防止按章节泄漏")
    check(not {books[i] for i in dev} & {books[i] for i in hold}, "同一本书不能跨开发集与留出集")
    used = {r[0] for r in c.execute("SELECT DISTINCT book FROM book_usage")}
    exposed = {book_key(r[0]) for r in c.execute(
        "SELECT DISTINCT p.source FROM premises p JOIN texts t ON t.premise_id=p.id "
        "WHERE EXISTS(SELECT 1 FROM judgments j WHERE j.text_id=t.id) "
        "OR EXISTS(SELECT 1 FROM battles b WHERE b.text_a=t.id OR b.text_b=t.id) "
        "OR EXISTS(SELECT 1 FROM issues i WHERE i.text_a=t.id OR i.text_b=t.id)")}
    check(not {books[i] for i in hold} & (used | exposed), "留出书籍曾被使用或已发给读者，须换新书")
    check(not {books[i] for i in dev} & heldout_books(c), "留出书籍不能转作开发集")
    variants = {r["id"]: db.row(r) for r in c.execute("SELECT * FROM variants WHERE kind='prompt' AND status='approved' AND COALESCE(internal,0)=0")}
    check({baseline, *candidates} <= variants.keys(), "只能选择已通过的提示词写法")
    endpoints = [llm.endpoint(variants[i]) for i in (baseline, *candidates)]
    check(all(llm.enabled(variants[i]) for i in (baseline, *candidates)), "请先配置本批模型服务")
    snapshots = {}
    if kind == 'legacy':
        check(len({(ep['model'], ep['base_url']) for ep in endpoints}) == 1, '首轮须使用同一个模型及接口')
    else:
        snapshots = {str(vid): llm.generation_record(variants[vid], {'text': ''}) for vid in (baseline, *candidates)}
        check(all(s.get('binding') for s in snapshots.values()), '请先从模型目录创建评测方案')
        if kind == 'prompt':
            check(len({models.encode([s['binding'], s['model'], s['base_url']]) for s in snapshots.values()}) == 1, '写法实验须固定同一模型绑定与参数')
        else:
            check(len({models.encode(models.strategy_body(variants[vid])) for vid in (baseline, *candidates)}) == 1, '模型实验须使用完全相同的写法版本')
            check(len({models.encode([s['binding']['group_id'], s['binding']['protocol'], s['binding']['parameters'], s['model'], s['base_url']]) for s in snapshots.values()}) == len(snapshots), '模型实验请选择不同的模型配置')
    human = db.human_variant_id(c)
    check(all(c.execute("SELECT 1 FROM texts WHERE premise_id=? AND variant_id=? AND archived=0", (i, human)).fetchone() for i in dev + hold), "每个情境都需要真人对照")
    bid = c.execute("INSERT INTO batches(name,genre,model,base_url,temperature,baseline_id,candidate_ids,created_at) VALUES(?,?,?,?,?,?,?,?)",
                    (str(data.get("name") or "首轮实验")[:80], next(iter(genres)), endpoints[0]["model"], endpoints[0]["base_url"],
                     config.LLM_TEMPERATURE, baseline, json.dumps(candidates), db.now())).lastrowid
    for split, ids in (("development", dev), ("holdout", hold)):
        c.executemany("INSERT INTO batch_premises VALUES(?,?,?,?,?)", ((bid, i, split, books[i], llm.spec(premises[i])) for i in ids))
        c.executemany("INSERT OR IGNORE INTO book_usage VALUES(?,?,?)", ((books[i], split, db.now()) for i in ids))
    for vid in (baseline, *candidates):
        c.execute("INSERT INTO batch_variants VALUES(?,?,?)", (bid, vid, fingerprint(variants[vid])))
    c.execute('UPDATE batches SET experiment_type=?,scheme_snapshots=? WHERE id=?', (kind, models.encode(snapshots), bid))
    return get(c, bid)


def add_candidate(c, batch_id, variant_id):
    b, vid = get(c, batch_id), int(variant_id)
    check(b["status"] == "development", "候选已冻结，不能再加入版本")
    check(b.get('experiment_type', 'legacy') != 'model', '模型实验已固定候选，改变比较模型须新建实验')
    v = db.row(c.execute("SELECT * FROM variants WHERE id=?", (vid,)).fetchone())
    check(v and v["kind"] == "prompt" and v["status"] == "approved", "请选择已通过的写法")
    check(v["parent_id"] in b["candidate_ids"], "新候选必须来自本批已有候选的改进版本")
    ep = llm.endpoint(v)
    check((ep["model"], ep["base_url"]) == (b["model"], b["base_url"]), "模型须与本批保持一致")
    if b.get('experiment_type') == 'prompt':
        snapshots = json.loads(b['scheme_snapshots'])
        record = llm.generation_record(v, {'text': ''})
        check(record.get('binding') == snapshots[str(b['baseline_id'])].get('binding'), '模型参数须与本批保持一致')
        snapshots[str(vid)] = record
        c.execute('UPDATE batches SET scheme_snapshots=? WHERE id=?', (json.dumps(snapshots, ensure_ascii=False), batch_id))
    if vid not in b["candidate_ids"]:
        c.execute("UPDATE batches SET candidate_ids=? WHERE id=?", (json.dumps([*b["candidate_ids"], vid]), batch_id))
        c.execute("INSERT INTO batch_variants VALUES(?,?,?)", (batch_id, vid, fingerprint(v)))
    return get(c, batch_id)


def integrity(c, b):
    for p in c.execute("SELECT p.*,bp.spec expected,bp.book expected_book FROM batch_premises bp JOIN premises p ON p.id=bp.premise_id WHERE bp.batch_id=?", (b["id"],)):
        check(p["active"] and llm.spec(dict(p)) == p["expected"] and book_key(p["source"]) == p["expected_book"] and p["genre"] == b["genre"], "实验情境发生变更，须新建批次")
    for r in c.execute("SELECT v.*,bv.fingerprint FROM batch_variants bv JOIN variants v ON v.id=bv.variant_id WHERE bv.batch_id=?", (b["id"],)):
        v = db.row(r)
        check(fingerprint(v) == r["fingerprint"], "实验写法发生原地变更，须新建批次")


def text_ids(c, b, split):
    integrity(c, b)
    vs = {b["baseline_id"], *(b["candidate_ids"] if split == "development" else [b["frozen_candidate"]])}
    human = db.human_variant_id(c)
    variants = {r["id"]: db.row(r) for r in c.execute("SELECT * FROM variants")}
    result = set()
    for t in c.execute("SELECT t.* FROM texts t JOIN batch_premises bp ON bp.premise_id=t.premise_id "
                       "WHERE bp.batch_id=? AND bp.split=? AND t.archived=0", (b["id"], split)):
        if t["variant_id"] == human:
            result.add(t["id"])
        elif t["variant_id"] in vs:
            g = json.loads(t["generation"] or "{}")
            v = variants[t["variant_id"]]
            expected = {k: v.get(k) for k in ("id", "system_prompt", "pre_steps", "post_steps", "final_prefix")}
            if b.get('experiment_type', 'legacy') != 'legacy':
                snapshot = json.loads(b['scheme_snapshots']).get(str(t['variant_id']), {})
                if {k:value for k,value in g.items() if k != 'premise'} == {k:value for k,value in snapshot.items() if k != 'premise'}:
                    result.add(t['id'])
            elif (g.get("model"), g.get("base_url"), g.get("temperature"), g.get("variant")) == (b["model"], b["base_url"], b["temperature"], expected):
                result.add(t["id"])
    return result


def freeze(c, batch_id, candidate):
    b = get(c, batch_id)
    check(b["status"] == "development", "本批候选已经冻结")
    candidate = int(candidate)
    check(candidate in b["candidate_ids"], "只能冻结本批候选")
    integrity(c, b)
    # At least one valid new vote on development data; do not label legacy tickets validated.
    check(c.execute("SELECT 1 FROM judgments WHERE batch_id=? AND split='development' AND fast=0 AND quality_source='issued-v1' "
                    "UNION ALL SELECT 1 FROM battles WHERE batch_id=? AND split='development' AND fast=0 AND quality_source='issued-v1' LIMIT 1", (batch_id, batch_id)).fetchone(), "请先完成开发集盲评与提示词改进")
    c.execute("UPDATE batches SET frozen_candidate=?,status='holdout',frozen_at=? WHERE id=?", (candidate, db.now(), batch_id))
    return get(c, batch_id)


def assign(c, batch_id, participant):
    b = get(c, batch_id)
    check(b["status"] != "revealed", "本批已结束，留出集不再用于验收")
    existing = c.execute("SELECT mode FROM batch_readers WHERE batch_id=? AND participant_id=?", (batch_id, participant)).fetchone()
    if existing:
        return existing[0]
    counts = Counter({r[0]: r[1] for r in c.execute("SELECT mode,COUNT(*) FROM batch_readers WHERE batch_id=? GROUP BY mode", (batch_id,))})
    mode = min(("judge", "battle"), key=lambda m: counts[m])
    c.execute("INSERT INTO batch_readers VALUES(?,?,?)", (batch_id, participant, mode))
    return mode


def issuance(c, batch_id, participant, mode):
    if batch_id is None:
        blocked = excluded_premises(c, "issue")
        return {r[0] for r in c.execute("SELECT id,premise_id FROM texts") if r[1] not in blocked}, ""
    b = get(c, batch_id)
    assigned = assign(c, batch_id, participant)
    check(assigned == mode, "你被分配到单篇评价组" if assigned == "judge" else "你被分配到擂台评价组")
    split = b["status"]
    ids = text_ids(c, b, split)
    # Do not reuse an issue from another scope: its original time/batch binding is immutable.
    seen = {r[0] for r in c.execute("SELECT text_id FROM judgments WHERE participant_id=?", (participant,))}
    for r in c.execute("SELECT text_a,text_b FROM battles WHERE participant_id=?", (participant,)):
        seen.update(r)
    for r in c.execute("SELECT text_a,text_b FROM issues WHERE participant_id=? AND COALESCE(batch_id,0)!=?", (participant, batch_id)):
        seen.update(r)
    return ids - seen, split


def validate_vote(c, issue):
    if not issue["batch_id"]:
        blocked = excluded_premises(c, "issue")
        check(not any(r[0] in blocked for r in c.execute("SELECT premise_id FROM texts WHERE id IN (?,?)", (issue["text_a"], issue["text_b"]))), "文章已加入实验，请重新领题")
        return
    b = get(c, issue["batch_id"])
    check(b["status"] == issue["split"] and b["status"] != "revealed", "实验阶段已改变，请重新领题")
    ids = text_ids(c, b, issue["split"])
    check(issue["text_a"] in ids and (not issue["text_b"] or issue["text_b"] in ids), "文章不属于本批有效版本")


def filter_snapshot(c, purpose="ranking", batch_id=None, split=None):
    c.scope = (purpose, batch_id, split)
    if batch_id is not None:
        b = get(c, batch_id)
        split = split or ("holdout" if b["status"] == "revealed" and purpose == "ranking" else "development")
        check(split != "holdout" or b["status"] == "revealed", "留出集揭晓之前不提供成绩")
        check(purpose not in ("feedback", "training") or split != "holdout", "留出数据不能用于反馈或训练")
        allowed = text_ids(c, b, split)
        for table in ("judgments", "battles"):
            c.execute(f"DELETE FROM {table} WHERE batch_id IS NULL OR batch_id!=? OR split!=? OR quality_source!='issued-v1'", (batch_id, split))
        c.executemany("UPDATE texts SET archived=1 WHERE id=?", ((r[0],) for r in c.execute("SELECT id FROM texts").fetchall() if r[0] not in allowed))
    else:
        blocked = excluded_premises(c, purpose)
        c.executemany("UPDATE texts SET archived=1 WHERE premise_id=?", ((i,) for i in blocked))
    # Keep annotations in the audit DB, never retain orphaned annotations in an analytical view.
    c.execute("DELETE FROM highlights WHERE NOT EXISTS(SELECT 1 FROM judgments j WHERE j.id=highlights.judgment_id AND j.fast=0) "
              "AND NOT EXISTS(SELECT 1 FROM battles b WHERE b.id=highlights.battle_id AND b.fast=0)")


def _interval(values):
    values = sorted(values)
    return [values[int(.025 * len(values))], values[min(len(values) - 1, int(.975 * len(values)))]]


def dual_report(c, batch_id, rounds=2000):
    b = get(c, batch_id)
    check(b["status"] == "revealed", "正式揭晓后才能查看报告")
    baseline, candidate = b["baseline_id"], b["frozen_candidate"]
    votes = defaultdict(list)
    bad = total = 0
    for r in c.execute("SELECT b.*,ta.variant_id va,tb.variant_id vb FROM battles b JOIN texts ta ON ta.id=b.text_a "
                       "JOIN texts tb ON tb.id=b.text_b WHERE b.fast=0 AND ta.archived=0 AND tb.archived=0"):
        if {r["va"], r["vb"]} != {baseline, candidate}:
            continue
        score = .5 if r["winner"] in ("tie", "bad") else float((r["winner"] == "a") == (r["va"] == candidate))
        votes[r["participant_id"]].append(score)
        bad += r["winner"] == "bad"
        total += 1
    marks = defaultdict(list)
    for r in c.execute("SELECT j.participant_id,j.human,t.id,t.premise_id,t.variant_id FROM judgments j JOIN texts t ON t.id=j.text_id "
                       "WHERE j.fast=0 AND t.archived=0 AND t.variant_id IN (?,?)", (baseline, candidate)):
        marks[r["participant_id"]].append(tuple(r)[1:])

    def human_difference(weights):
        articles = defaultdict(lambda: [0, 0])
        for reader, k in weights.items():
            for h, tid, pid, vid in marks[reader]:
                cell = articles[(pid, vid, tid)]
                cell[0] += h * k
                cell[1] += k
        premises = defaultdict(list)
        for (pid, vid, _), (s, n) in articles.items():
            if n:
                premises[(pid, vid)].append(s / n)
        ds = [sum(xs) / len(xs) - sum(premises[(pid, baseline)]) / len(premises[(pid, baseline)])
              for (pid, vid), xs in list(premises.items()) if vid == candidate and premises.get((pid, baseline))]
        return sum(ds) / len(ds) if ds else None

    estimate = sum(map(sum, votes.values())) / total if total else None
    difference = human_difference(dict.fromkeys(marks, 1))
    # Count only readers on the comparable premises, on each side.
    per_variant = defaultdict(set)
    comparable = {pid for rows in marks.values() for _, _, pid, vid in rows if vid == baseline} & {
        pid for rows in marks.values() for _, _, pid, vid in rows if vid == candidate}
    for reader, rows in marks.items():
        for _, _, pid, vid in rows:
            if pid in comparable:
                per_variant[vid].add(reader)
    h_readers = len(per_variant[baseline] | per_variant[candidate])
    rng = random.Random(719)
    p_boot, h_boot = [], []
    if len(votes) >= config.ARENA_MIN_READERS:
        readers = sorted(votes)
        for _ in range(rounds):
            sample = [votes[rng.choice(readers)] for _ in readers]
            p_boot.append(sum(map(sum, sample)) / sum(map(len, sample)))
    if min(len(per_variant[baseline]), len(per_variant[candidate])) >= config.ARENA_MIN_READERS:
        readers = sorted(per_variant[baseline] | per_variant[candidate])
        for _ in range(rounds):
            value = human_difference(Counter(rng.choice(readers) for _ in readers))
            if value is not None:
                h_boot.append(value)
    pc = _interval(p_boot) if p_boot else None
    hc = _interval(h_boot) if len(h_boot) >= .9 * rounds else None
    success = bool(pc and hc and pc[0] > .5 and hc[0] > 0)
    decline = []
    if pc and pc[1] < .5:
        decline.append("阅读偏好退步")
    if hc and hc[1] < 0:
        decline.append("像人程度退步")
    return dict(batch_id=batch_id, status="双指标改善" if success else "、".join(decline) or "证据不足",
                preference=dict(score=estimate, ci95=pc, readers=len(votes), votes=total, bad_rate=bad / total if total else None),
                human_likeness=dict(difference=difference, ci95=hc, readers=h_readers, paired_premises=len(comparable)),
                target_readers=20, recruited=c.execute("SELECT COUNT(*) FROM batch_readers WHERE batch_id=?", (batch_id,)).fetchone()[0],
                baseline_id=baseline, candidate_id=candidate, genre=b["genre"], model=b["model"], experiment_type=b.get('experiment_type','legacy'),
                configurations=json.loads(b.get('scheme_snapshots') or '{}'),
                limitation="结论仅限本批题材、模型与读者；不能据此宣称普遍超过真人。留出集已使用，不再作为未见验证集。")


def generation_request(c, batch_id, vids, premise_ids):
    internal = {r[0] for r in c.execute("SELECT id FROM variants WHERE internal=1")}
    private = {r[0] for r in c.execute("SELECT id FROM premises WHERE mode='human_ai'")}
    check(not set(vids) & internal, "人工对战写法仅用于读者发起的对战")
    check(premise_ids is None or not set(premise_ids) & private, "人工对战片段不能用于批量生成")
    if batch_id is None:
        blocked = excluded_premises(c, "issue")
        if premise_ids is not None:
            check(not set(premise_ids) & blocked, "实验书籍必须在对应批次内生成")
        return vids, premise_ids if premise_ids is not None else [r[0] for r in c.execute("SELECT id FROM premises WHERE active=1 AND COALESCE(mode,'standard')='standard'") if r[0] not in blocked]
    b = get(c, batch_id)
    check(b["status"] != "revealed", "已揭晓批次不能继续生成")
    integrity(c, b)
    eligible = {b["baseline_id"], *(b["candidate_ids"] if b["status"] == "development" else [b["frozen_candidate"]])}
    check(set(vids) <= eligible, "写法不属于当前批次阶段")
    ids = {r[0] for r in c.execute("SELECT premise_id FROM batch_premises WHERE batch_id=? AND split=?", (batch_id, b["status"]))}
    check(premise_ids is None or set(premise_ids) <= ids, "情境不属于当前批次阶段")
    if b.get('experiment_type', 'legacy') == 'legacy':
        check(config.LLM_TEMPERATURE == b["temperature"], "采样温度已改变，请恢复本批固定参数")
    for vid in vids:
        v = db.row(c.execute("SELECT * FROM variants WHERE id=?", (vid,)).fetchone())
        ep = llm.endpoint(v)
        if b.get('experiment_type', 'legacy') == 'legacy':
            check((ep["model"], ep["base_url"]) == (b["model"], b["base_url"]), "模型配置已改变，请恢复本批模型")
        else:
            check(llm.generation_record(v, {'text': ''}) == json.loads(b['scheme_snapshots']).get(str(vid)), '评测方案已改变，请新建实验')
    return vids, sorted(ids if premise_ids is None else premise_ids)
