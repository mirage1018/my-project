"""离线规则 AI 插件：不连接任何模型也能完成"总结 / 关键词 / 图表建议"。

对应需求「完全本地运行，即使断开与本地模型的连接仍然能够完成任务，只是精度有所下降」：
它用统计方法（词频、位置权重、句子打分）模拟模型能力，作为主模型的兜底实现。
没有网络调用，没有外部依赖，速度在毫秒级。
"""
from __future__ import annotations

import re
from collections import Counter

from .base import AIAssistPlugin

#: 常见中文停用词 + 英文停用词（离线模式只做粗过滤，精度低于模型属正常）
_STOP = set(
    "的 了 和 是 在 我 有 就 不 人 都 一 一个 上 也 很 到 说 要 去 你 会 着 "
    "没有 看 好 自己 这 那 与 及 或 而 但 并 被 把 让 使 对 从 向 为 以 于 "
    "之 其 等 中 内 外 前 后 里 时 年 月 日 个 些 呢 吗 啊 吧 呀 哦 嗯 我们 "
    "他们 你们 这个 那个 可以 已经 还是 因为 所以 如果 但是 而且 以及 通过 "
    "the a an and or of to in on for with is are was were be been it its this that "
    "these those as at by from not no but if then than so such can will would should"
    .split()
)

_CJK_RUN = re.compile(r"[\u4e00-\u9fff]+")
_LATIN = re.compile(r"[A-Za-z][A-Za-z0-9_+#.\-]{1,}")
_SENT_SPLIT = re.compile(r"(?<=[。！？!?；;…])|\n+")
_PUNCT = re.compile(r"[\s\u3000，。！？、；：“”‘’（）【】《》…—\-·,.!?;:\"'()\[\]{}<>/\\|@#$%^&*~`+=]+")

#: 虚词/助词。2-gram 的首尾如果是这些字，基本都是切分噪声（如「了前」「前所」）
_FUNC_CHARS = set(
    "的了着过是在和与及或就也都而很更最又还只把被让给对从向于以为其此该本各样些"
    "我你他她它们这那哪上下中里个不没有会能可应所如果虽然但因为所以么什怎"
)


def _clean_token(token: str) -> bool:
    """过滤 2-gram 里首尾是虚词的噪声片段，并去掉纯数字/纯符号。"""
    if not token.isprintable():
        return False
    if token.isdigit():
        return False
    return token[0] not in _FUNC_CHARS and token[-1] not in _FUNC_CHARS


# ----------------------------------------------------------------------
# 纯函数：分词 / 关键词 / 摘要（也可被其它模块复用、便于单测）
# ----------------------------------------------------------------------
def simple_tokens(text: str) -> list[str]:
    """粗粒度分词：英文按词、中文按 2~3 字滑窗取词。

    中文没有词典时用 n-gram 是常见兜底方案：精度不如 jieba/spaCy，
    但足以支撑"高频词"这一级别的统计结论，而且完全不依赖外部资源。
    """
    if not text:
        return []
    text = str(text)
    tokens: list[str] = [w.lower() for w in _LATIN.findall(text)]
    for run in _CJK_RUN.findall(text):
        if len(run) <= 2:
            tokens.append(run)
            continue
        tokens.extend(run[i:i + 2] for i in range(len(run) - 1))
    return [t for t in tokens if len(t) > 1 and t not in _STOP and _clean_token(t)]


def keyword_counter(texts) -> Counter:
    """整批文本的词频。"""
    counter: Counter = Counter()
    for t in texts or []:
        counter.update(simple_tokens(t))
    return counter


def extract_keywords(text: str, k: int = 3, counter: Counter | None = None) -> list[str]:
    """单条文本的关键词：优先取「全批高频且在本条出现过」的词。"""
    tokens = simple_tokens(text)
    if not tokens:
        return []
    local = Counter(tokens)
    if counter is None:
        return [w for w, _ in local.most_common(k)]
    scored = sorted(
        local,
        key=lambda w: (local[w] * (1 + counter.get(w, 0)) / max(1, len(w))),
        reverse=True,
    )
    picked: list[str] = []
    for w in scored:
        if any(w in p or p in w for p in picked):
            continue
        picked.append(w)
        if len(picked) >= k:
            break
    return picked


def split_sentences(text: str) -> list[str]:
    parts = [p.strip() for p in _SENT_SPLIT.split(str(text or "")) if p.strip()]
    return parts if parts else ([str(text).strip()] if str(text or "").strip() else [])


def extractive_summary(texts, max_sentences: int = 5,
                       counter: Counter | None = None) -> str:
    """抽取式摘要：按「关键词密度 + 靠前位置」给句子打分，取前 N 句并按原序输出。"""
    sentences: list[tuple[int, str]] = []
    for t in texts or []:
        for s in split_sentences(t):
            sentences.append((len(sentences), s))
    if not sentences:
        return ""
    counter = counter if counter is not None else keyword_counter(texts)
    total = sum(counter.values()) or 1

    def score(idx: int, sent: str) -> float:
        toks = simple_tokens(sent)
        if not toks:
            return 0.0
        density = sum(counter.get(w, 0) for w in toks) / (total * len(toks) ** 0.5)
        length_penalty = abs(len(sent) - 40) / 120.0
        position_bonus = 0.35 if idx < 3 else 0.0
        return density + position_bonus - length_penalty

    ranked = sorted(sentences, key=lambda item: score(*item), reverse=True)
    picked = sorted(ranked[: max(1, int(max_sentences))])
    out = "".join(s for _, s in picked)
    return out if len(out) <= 600 else out[:600] + "…"


def pick_distinct_keywords(counter: Counter, k: int = 6) -> list[str]:
    """挑出互不重叠的关键词。

    2-gram 会切出「算力 / 力资 / 资源」这种相互重叠的片段，直接把前 k 个
    拼成标题会显得很怪；这里只要与已选词有共同字符就跳过。
    """
    picked: list[str] = []
    for word, _ in counter.most_common():
        if not word:
            continue
        if any(set(word) & set(w) for w in picked):
            continue
        picked.append(word)
        if len(picked) >= k:
            break
    return picked


def compose_insight(stats_summary: str, texts=None, max_keywords: int = 6) -> str:
    """用模板 + 统计拼一段中文洞察，作为模型不可用时的替代品。"""
    counter = keyword_counter(texts or [])
    words = pick_distinct_keywords(counter, max_keywords)
    parts = []
    if stats_summary:
        parts.append(str(stats_summary).strip().rstrip("。；"))
    if words:
        parts.append("高频词集中在 " + "、".join(words))
        parts.append("主题偏向「" + "·".join(words[:3]) + "」相关的表述")
    texts = list(texts or [])
    if texts:
        lengths = [len(str(t)) for t in texts]
        avg = sum(lengths) / len(lengths)
        parts.append(f"文本平均长度约 {avg:.0f} 字")
        longest = max(range(len(lengths)), key=lambda i: lengths[i])
        head = str(texts[longest]).strip()[:40]
        if head:
            parts.append(f"最长的一条以「{head}…」开头，信息量最大")
    if not parts:
        return "（离线模式）没有足够的文本信息可供总结。"
    return "（离线规则引擎）" + "；".join(parts) + "。总体看，这批文本围绕上述高频词展开，适合先按主题聚类再做人工复核。"


# ----------------------------------------------------------------------
# 插件实现
# ----------------------------------------------------------------------
class OfflineAIPlugin(AIAssistPlugin):
    """不依赖任何模型的规则版 AI：永远可用，精度低于本地大模型。"""

    name = "offline"
    mode = "offline"
    degraded = True

    def __init__(self, max_keywords: int = 6):
        self.max_keywords = int(max_keywords)
        self.last_error = ""

    # ---- 基础能力 ----
    def is_available(self) -> bool:
        return True

    def check_connection(self) -> dict:
        return {
            "ok": True,
            "mode": "offline",
            "degraded": True,
            "model": "offline-rules",
            "host": "local",
            "message": "离线规则引擎可用：不连接任何模型，精度低于本地大模型",
        }

    # ---- 需求 1：总结 ----
    def generate_insight(self, stats_summary: str, sample_texts=None):
        return compose_insight(stats_summary, sample_texts, self.max_keywords)

    def summarize(self, texts, stats_summary: str = "", max_sentences: int = 5):
        texts = [str(t) for t in (texts or []) if str(t).strip()]
        if not texts:
            return None
        counter = keyword_counter(texts)
        keywords = pick_distinct_keywords(counter, self.max_keywords)
        title = "（离线）" + ("、".join(keywords[:3]) if keywords else "文本") + " 主题摘要"
        return {
            "title": title,
            "summary": extractive_summary(texts, max_sentences=max_sentences, counter=counter),
            "points": [s[:60] for s in split_sentences("".join(texts))[:3]],
            "keywords": keywords,
            "mode": "offline",
        }

    def analyze_texts(self, texts, max_items: int = 3):
        texts = [str(t).strip() for t in (texts or []) if str(t).strip()]
        if not texts:
            return []
        counter = keyword_counter(texts)
        rows = []
        for i, t in enumerate(texts[: max(1, int(max_items))]):
            sents = split_sentences(t)
            rows.append({
                "index": i,
                "text": t[:60],
                "keywords": extract_keywords(t, k=3, counter=counter),
                "summary": (sents[0] if sents else t)[:60],
                "mode": "offline",
            })
        return rows

    # ---- 需求 1/2：AI 辅助词云与图表选择 ----
    def suggest_wordcloud(self, freq_rows, stats_summary: str = ""):
        pairs = [(str(w), float(c)) for w, c in (freq_rows or []) if str(w).strip() and c > 0]
        if not pairs:
            return None
        words = [w for w, _ in pairs][:3]
        return {
            "title": "（离线）" + "、".join(words) + " 关键词云" if words else "关键词云",
            "keywords": [{"word": w, "weight": c} for w, c in pairs[:80]],
            "palette": "viridis",
            "mode": "offline",
        }

    def suggest_chart(self, profile: dict, options=None):
        from text_tool.charts import rule_choice  # 复用同一套规则，避免两处判断不一致

        if isinstance(profile, str):  # 兼容只传了描述文本的调用方
            profile = {}
        choice = rule_choice(profile or {})
        kind = choice["kind"]
        if options and kind not in options:
            kind = options[0]
        return {"kind": kind, "reason": choice["reason"], "mode": "offline"}

    # ---- 其它接口 ----
    def suggest_cleaning_rule(self, column_desc: str):
        return (
            "（离线建议）通用清洗：`text = re.sub(r'<[^>]+>|https?://\\S+|www\\.\\S+', ' ', text)`，"
            "再 `re.sub(r'\\s+', ' ', text).strip()` 压缩空白；"
            f"列说明「{column_desc}」未识别出特殊格式，建议先抽样人工确认。"
        )

    def explain_error(self, error_msg: str, context: str = ""):
        msg = str(error_msg or "")
        if "No module named" in msg:
            return "（离线建议）缺少依赖包：按提示执行 pip install <包名> 后重试。"
        if "找不到列" in msg or "KeyError" in msg:
            return "（离线建议）列名不匹配：先用 --list-columns 查看真实列名，再指定 --text-col。"
        if "FileNotFoundError" in msg or "找不到输入文件" in msg:
            return "（离线建议）路径不存在：检查输入路径是否含空格/中文，或改用绝对路径。"
        return "（离线建议）先确认输入文件格式与列名，再查看控制台上一条日志定位失败步骤。"

    def chat(self, prompt: str):
        return None
