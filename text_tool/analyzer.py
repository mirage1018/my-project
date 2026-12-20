"""NLP 分析：spaCy 分词/词性/NER + NLTK 停用词过滤 + 全局词频。

性能提示（2 479 段中文语料实测，详见 benchmark_report.md）：

    全组件              13.3 s   183 段/s
    去掉 parser         11.4 s   218 段/s   （改用 sentencizer 按标点切句）
    去掉 ner             6.0 s   413 段/s
    去掉 parser + ner    3.9 s   644 段/s   ← fast 模式，约 3.4 倍
    只分词              3.3 s   758 段/s

耗时几乎全在 parser 与 ner 上；batch_size 取 32~256 影响很小（<1%）；
n_process 在这类“结果要回传父进程”的场景反而更慢（实测 4 进程 8.6s），故默认单进程。
"""
from collections import Counter

import spacy

try:
    from nltk.corpus import stopwords as _nltk_sw
    _EN_STOP = set(_nltk_sw.words("english"))
except Exception:
    _EN_STOP = set()

# 简单中文停用词表，可按需扩充
_ZH_STOP = set(
    "的 了 和 是 在 我 有 就 不 人 都 一 一个 上 也 很 到 说 要 去 "
    "你 会 着 没有 看 好 自己 这 那 与 及 或 而 但 并 被 把 让 使 "
    "对 从 向 为 以 于 之 其 等 中 内 外 前 后 里 时 年 月 日 个 "
    "些 呢 吗 啊 吧 呀 哦 嗯".split()
)

#: fast 模式下关闭的组件（句子边界改由 sentencizer 规则切分）
FAST_DISABLED = ("parser", "ner")


def load_nlp(model="zh_core_web_sm"):
    try:
        return spacy.load(model)
    except OSError as e:
        raise RuntimeError(
            f"无法加载 spaCy 模型 '{model}'。\n"
            f"请先安装：python -m spacy download {model}\n"
            f"原始错误：{e}"
        )


def build_nlp(model="zh_core_web_sm", fast=False, use_ner=None, nlp=None):
    """构建（并按需裁剪）spaCy 流水线。

    - fast=True：关闭 parser（用 sentencizer 切句）与 ner，速度约 3.4 倍；
    - use_ner=False：只关 NER，保留句法分析；
    - 传入已有的 nlp 时直接复用，避免重复加载模型。
    """
    if nlp is None:
        nlp = load_nlp(model)
    if use_ner is None:
        use_ner = not fast

    disable = []
    if fast:
        if "parser" in nlp.pipe_names:
            disable.append("parser")
        if "sentencizer" not in nlp.pipe_names:
            nlp.add_pipe("sentencizer", first=True)
    if not use_ner and "ner" in nlp.pipe_names:
        disable.append("ner")
    if disable:
        nlp.select_pipes(disable=disable)
    return nlp


def is_content_token(token):
    """判断是否为有效内容词（排除空白、标点、停用词）。"""
    if token.is_space or token.is_punct or token.is_stop:
        return False
    t = token.text.strip().lower()
    if not t or t in _EN_STOP or t in _ZH_STOP:
        return False
    return True


def analyze_texts(
    texts,
    model="zh_core_web_sm",
    batch_size=128,
    n_process=1,
    fast=False,
    use_ner=None,
    nlp=None,
):
    """批量分析文本，返回 (逐条结果列表, 全局词频 Counter)。

    fast=True 时跳过 parser 与 NER：句子边界按标点规则切分，
    返回结果的 ``entities`` 恒为空，并带 ``ner_enabled=False`` 标记。
    """
    if nlp is None:
        nlp = build_nlp(model, fast=fast, use_ner=use_ner)
    ner_enabled = "ner" in nlp.pipe_names

    results = []
    global_counter = Counter()

    for doc in nlp.pipe(texts, batch_size=batch_size, n_process=n_process):
        tokens, pos_list = [], []
        for t in doc:
            if is_content_token(t):
                tokens.append(t.text)
                global_counter[t.text] += 1
            if not t.is_space:
                pos_list.append((t.text, t.pos_))
        results.append({
            "tokens": tokens,
            "pos": pos_list,
            "entities": [(e.text, e.label_) for e in doc.ents] if ner_enabled else [],
            "num_tokens": len(tokens),
            "num_sents": len(list(doc.sents)),
            "ner_enabled": ner_enabled,
        })
    return results, global_counter


def is_fast_result(results):
    """结果是否来自 fast 模式（用于界面/报告提示）。"""
    return bool(results) and not results[0].get("ner_enabled", True)
