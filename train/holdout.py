"""按来源组（书）切验证集，给 train_sft.py 用。只用标准库（不用装训练依赖也能测）。

同一本书的章节彼此很像，后一章的前文还包含前一章；按行随机切的话，验证集里的书训练时都见过，
验证 loss 只能说明“同一本书里的章节学得怎样”，说明不了换一本没见过的书会不会写。所以整本书一起进验证集。
"""
import random


def eval_groups(sizes, frac=0.05, seed=42):
    """sizes：{组名: 样本数}。返回整组放进验证集的组名集合。

    按随机顺序挑整组，凑到约 frac 的样本为止；比目标大一倍以上的组跳过（整本留出太浪费训练数据），
    每组都太大时挑最小的一组。至少留一组给训练；不到两组时返回空集合，也就是没有独立的验证集。"""
    names = sorted(sizes)
    if len(names) < 2:
        return set()
    random.Random(seed).shuffle(names)
    want = max(1, round(sum(sizes.values()) * frac))
    out, n = set(), 0
    for g in names:
        if n >= want or len(out) == len(names) - 1:
            break
        if n + sizes[g] <= 2 * want:
            out.add(g)
            n += sizes[g]
    if not out:
        out.add(min(names, key=lambda g: (sizes[g], g)))
    return out


def group_of(row):
    """一条样本的来源组。老的导出没有 group 字段，就从 source（“书名#章号”）里取书名。"""
    return row.get("group") or str(row.get("source") or "").rsplit("#", 1)[0]
