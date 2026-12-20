"""文本相似度：基于 textdistance 的多算法两两比较。"""
import itertools
import textdistance

ALGOS = {
    "levenshtein": textdistance.levenshtein,
    "jaro_winkler": textdistance.jaro_winkler,
    "cosine": textdistance.cosine,
    "jaccard": textdistance.jaccard,
    "dice": textdistance.dice,
    "ratcliff_obershelp": textdistance.ratcliff_obershelp,
}


def pairwise_similarity(texts, algo="jaccard", max_pairs=5000):
    if algo not in ALGOS:
        raise ValueError(f"不支持的算法：{algo}，可选：{list(ALGOS)}")
    n = len(texts)
    total = n * (n - 1) // 2
    if total > max_pairs:
        raise ValueError(
            f"{n} 条文本会产生 {total} 对比较，超过上限 {max_pairs}。"
            f"请减少输入或调大 max_pairs。"
        )
    fn = ALGOS[algo]
    rows = []
    for i, j in itertools.combinations(range(n), 2):
        try:
            score = float(fn(texts[i], texts[j]))
        except Exception:
            score = 0.0
        rows.append({
            "id_i": i,
            "id_j": j,
            "text_i": texts[i][:40],
            "text_j": texts[j][:40],
            "algo": algo,
            "score": round(score, 4),
        })
    return rows