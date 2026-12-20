"""文本清洗：内置正则清洗，TPTK 存在时做探测性增强。"""
import re
import unicodedata

try:
    import TPTK  # noqa: F401
    HAS_TPTK = True
except Exception:
    HAS_TPTK = False

_EMOJI = re.compile(
    "[\U0001F600-\U0001F64F\U0001F300-\U0001F5FF"
    "\U0001F680-\U0001F6FF\U0001F1E0-\U0001F1FF"
    "\U00002700-\U000027BF\U0001F900-\U0001F9FF"
    "\U00002600-\U000026FF]+",
    flags=re.UNICODE,
)
_URL = re.compile(r"https?://\S+|www\.\S+")
# 注意：这里必须用「有界」字符类。早期写成 r"\S+@\S+\.\S+"，
# 在超长且不含空格、又缺少域名点的文本上会触发指数级回溯（实测 8 万字符要 9 秒，
# 200 万字符要一个多小时）。下面这种写法匹配单个邮箱是线性的。
_EMAIL = re.compile(
    r"[A-Za-z0-9._%+\-]{1,64}@[A-Za-z0-9\-]{1,255}(?:\.[A-Za-z0-9\-]{1,63})*\.[A-Za-z]{2,24}"
)
_HTML = re.compile(r"<[^>]+>")


def clean_text(text, remove_emoji=True, remove_url=True, remove_html=True):
    """基础清洗：HTML、URL、邮箱、emoji、控制字符、多余空白。"""
    if not isinstance(text, str):
        return ""
    if remove_html:
        text = _HTML.sub(" ", text)
    if remove_url:
        text = _URL.sub(" ", text)
    text = _EMAIL.sub(" ", text)
    if remove_emoji:
        text = _EMOJI.sub(" ", text)
    text = text.replace("\n", " ").replace("\t", " ").replace("\r", " ")
    text = "".join(ch for ch in text if unicodedata.category(ch)[0] != "C")
    text = re.sub(r"\s+", " ", text).strip()
    return text


# ---- TPTK 接入点 -------------------------------------------------
# 不同版本 TPTK 的函数名可能不同。这里给出一个通用的“增强清洗”入口：
# 如果你的 TPTK 版本提供 clean_text / preprocess 等函数，可在这里调用它，
# 失败则自动回退到内置实现。
def clean_text_enhanced(text, **kwargs):
    if HAS_TPTK:
        try:
            for fn_name in ("clean_text", "preprocess", "clean"):
                fn = getattr(TPTK, fn_name, None)
                if callable(fn):
                    result = fn(text)
                    if isinstance(result, str):
                        return result
        except Exception:
            pass  # 任何异常都回退到内置实现
    return clean_text(text, **kwargs)