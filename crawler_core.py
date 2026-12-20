"""爬虫核心逻辑（Beta 可执行功能清单版本）。

这个模块把抓取流程拆成可复用的函数，供两种入口调用：

* ``Spider.py``   —— 命令行入口（支持 --resume / --dry-run / --audit 等）
* ``web_app.py``  —— 本地网页界面

流程：EasySpider/CSV/JSON URL → 域名与页数范围 → robots.txt（含 Crawl-delay）
→ Crawl4AI 正文清洗（稳定/灰度解析）→（可选）ScrapeGraphAI 结构化提取
→ 去重与隐私过滤 → JSON / CSV / 审计 JSONL。

设计约束（Beta 清单 P0）：
* 默认只抓公开页面；不提供验证码破解、伪造登录态、付费墙绕过能力。
* 默认 UA 透明，包含名称、版本和联系方式；默认单并发、1 秒间隔。
* 默认连接/页面超时 10 秒；超时、连接错误、5xx、429 有限重试并退避。
* 默认最多 10 页、链接深度 2；超出范围不入队。
* 中断时保存断点，``--resume`` 不重复抓取已完成页面。
"""

from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import json
import os
import random
import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field, fields
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen
from urllib.robotparser import RobotFileParser

import requests
from crawl4ai import AsyncWebCrawler, BrowserConfig, CacheMode, CrawlerRunConfig
from crawl4ai.markdown_generation_strategy import DefaultMarkdownGenerator

try:
    from crawl4ai.models import CrawlResultContainer as _CrawlResultContainer
except ImportError:  # 兼容旧版 Crawl4AI
    _CrawlResultContainer = None

try:  # Crawl4AI 0.9.6+ 推荐使用 lxml 版本，速度约为旧版的 10 倍
    from crawl4ai.content_filter_strategy import PruningContentFilterLXML as _PruningFilter
except ImportError:  # 兼容旧版本 Crawl4AI
    from crawl4ai.content_filter_strategy import PruningContentFilter as _PruningFilter


# ================= 默认配置 =================
DEFAULT_USER_AGENT = "CoursePracticeBot/1.0 (+contact@example.com)"
DEFAULT_EXTRACTION_PROMPT = "提取页面中的标题、作者、发布日期和核心段落内容，以 JSON 格式返回。"
DEFAULT_MODEL = "openai/gpt-4o-mini"
DEFAULT_OLLAMA_BASE_URL = "http://127.0.0.1:11434/v1"
DEFAULT_OLLAMA_MODEL = "qwen2.5-coder:7b"
MODEL_PROVIDERS = ("ollama",)
REQUIREMENT_SYSTEM_PROMPT = """你是网页抓取需求解析器。请把用户的中文需求转换成后续页面提取要用的字段计划。

只返回一个 JSON 对象，不要 Markdown 代码块，不要解释。格式：
{
  "summary": "一句话概括要抓取什么",
  "fields": [
    {"name": "字段名", "description": "该字段在页面中的含义/取值方式", "type": "string"}
  ],
  "filters": "用户要求的筛选、排序或格式限制；没有就写空字符串"
}

要求：
- fields 最多 20 个，name 必须简短、唯一；type 只能是 string、number、array、object。
- 只根据用户明确提出的内容设计字段，不要臆造页面不存在的信息。
- 如果用户要求抓取列表/多条记录，在 fields 中给出每条记录应包含的字段即可。
- 如果用户只说了“抓取正文”，可以返回文本字段 summary 和正文 content。
- 不要要求绕过登录、验证码、付费墙或抓取非公开数据。"""
DEFAULT_OUTPUT_DIR = "output"
FEEDBACK_EMAIL = "contact@example.com"
FEEDBACK_URL = "mailto:contact@example.com?subject=Crawler%20Beta%20feedback"

DEFAULT_PAGE_TIMEOUT = 10  # 秒
DEFAULT_RETRIES = 2  # 首次之外再重试 2 次，总尝试 3 次
DEFAULT_DELAY = 1.0  # 秒
DEFAULT_CONCURRENCY = 1
DEFAULT_MAX_PAGES = 10
DEFAULT_MAX_DEPTH = 2
DEFAULT_GRAY_PERCENT = 20
DEFAULT_PREVIEW_COUNT = 5

# EasySpider / 常见导出文件中可能出现的 URL 列名
URL_COLUMN_NAMES = ("url", "链接", "链接地址", "网址", "link", "href", "地址")

# 可写入输出文件的字段白名单；默认包含旧版全部字段
OUTPUT_FIELD_NAMES = (
    "index",
    "url",
    "status",
    "http_status",
    "title",
    "author",
    "publish_date",
    "content_chars",
    "elapsed_ms",
    "error",
    "error_type",
    "ai_error",
    "data",
    "content",
    "attempts",
    "depth",
    "parser_used",
    "fingerprint",
    "duplicate",
    "skipped_reason",
    "fetched_at",
)

# AI 数据中的敏感字段（默认不落盘）
SENSITIVE_KEY_RE = re.compile(
    r"(email|e-mail|mail|phone|mobile|tel|地址|住址|邮箱|手机号|电话|身份证|id_card|passport|银行卡|bank_card)",
    re.I,
)
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PHONE_RE = re.compile(r"(?<!\d)(?:\+?86[- ]?)?1[3-9]\d{9}(?!\d)")
ID_CARD_RE = re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")

# 不抓取的静态资源后缀，避免链接发现把图片/CSS 当成页面
SKIP_LINK_EXTENSIONS = (
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".ico", ".bmp",
    ".css", ".js", ".mjs", ".json", ".xml", ".rss", ".pdf", ".zip", ".rar",
    ".7z", ".gz", ".tar", ".mp3", ".mp4", ".avi", ".mov", ".woff", ".woff2",
    ".ttf", ".eot", ".exe", ".dmg", ".apk",
)

# 解析模式
PARSER_MODES = ("stable", "beta", "gray")
# ============================================


class ConfigError(ValueError):
    """配置有误，可直接展示给用户。"""


class CrawlCancelled(Exception):
    """内部取消信号。"""


class RequirementError(ConfigError):
    """用户中文需求无法解析成可执行字段。"""


# ---------------------------------------------------------------------------
# 数据结构
# ---------------------------------------------------------------------------
@dataclass
class CrawlOptions:
    """一次抓取任务的参数。"""

    user_agent: str = DEFAULT_USER_AGENT
    check_robots: bool = True
    robots_on_error: str = "skip"  # robots.txt 读取失败时：skip=跳过，allow=放行
    page_timeout: int = DEFAULT_PAGE_TIMEOUT  # 秒
    retries: int = DEFAULT_RETRIES  # 首次之外的重试次数
    delay: float = DEFAULT_DELAY  # 同一域名两次请求的最小间隔（秒）
    concurrency: int = DEFAULT_CONCURRENCY
    max_pages: int = DEFAULT_MAX_PAGES
    max_depth: int = DEFAULT_MAX_DEPTH
    allowed_domains: tuple[str, ...] = ()
    follow_links: bool = False
    ai_extract: bool = False
    # 课程设计版默认只调用本地 Ollama；以下 api_key/base_url/model 仅作为
    # “拓展界面”的演示字段保留，不参与实际请求。
    api_key: str | None = None
    base_url: str | None = None
    model: str = DEFAULT_MODEL
    model_provider: str = "ollama"
    ollama_base_url: str = DEFAULT_OLLAMA_BASE_URL
    ollama_model: str = DEFAULT_OLLAMA_MODEL
    prompt: str = DEFAULT_EXTRACTION_PROMPT
    user_need: str = ""  # 用户中文需求；开启本地 Ollama 后先解析成字段计划
    dry_run: bool = False
    preview_count: int = DEFAULT_PREVIEW_COUNT
    resume: bool = False
    state_file: str = ""
    parser_mode: str = "stable"
    gray_percent: int = DEFAULT_GRAY_PERCENT
    deduplicate: bool = True
    privacy_mode: bool = True
    output_fields: tuple[str, ...] = ()
    verify_ssl: bool = True
    purpose: str = ""
    contact: str = ""

    def public_dict(self) -> dict[str, Any]:
        """用于写日志/输出文件的配置，永远不包含 API Key。"""
        return {
            "user_agent": self.user_agent,
            "check_robots": self.check_robots,
            "robots_on_error": self.robots_on_error,
            "page_timeout": self.page_timeout,
            "retries": self.retries,
            "delay": self.delay,
            "concurrency": self.concurrency,
            "max_pages": self.max_pages,
            "max_depth": self.max_depth,
            "allowed_domains": list(self.allowed_domains),
            "follow_links": self.follow_links,
            "ai_extract": self.ai_extract,
            "model_provider": self.model_provider if self.ai_extract else "",
            "ollama_model": self.ollama_model if self.ai_extract else "",
            "ollama_base_url": self.ollama_base_url if self.ai_extract else "",
            "model": self.model if self.ai_extract else "",
            "base_url": (self.base_url or "") if self.ai_extract else "",
            "prompt": self.prompt if self.ai_extract else "",
            "user_need": self.user_need if self.ai_extract else "",
            "dry_run": self.dry_run,
            "preview_count": self.preview_count,
            "parser_mode": self.parser_mode,
            "gray_percent": self.gray_percent,
            "deduplicate": self.deduplicate,
            "privacy_mode": self.privacy_mode,
            "output_fields": list(self.output_fields),
            "verify_ssl": self.verify_ssl,
            "purpose": self.purpose,
            "contact": self.contact,
            "resume": self.resume,
        }


@dataclass
class PageResult:
    """单个页面的抓取结果。"""

    index: int
    url: str
    status: str = "pending"  # success / failed / skipped
    http_status: int | None = None
    title: str = ""
    author: str = ""
    publish_date: str = ""
    content: str = ""
    content_chars: int = 0
    data: Any = None
    ai_raw: str = ""
    ai_error: str = ""
    error: str = ""
    error_type: str = ""
    elapsed_ms: int = 0
    attempts: int = 0
    depth: int = 0
    parser_used: str = ""
    fingerprint: str = ""
    duplicate: bool = False
    skipped_reason: str = ""
    fetched_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "url": self.url,
            "status": self.status,
            "http_status": self.http_status,
            "title": self.title,
            "author": self.author,
            "publish_date": self.publish_date,
            "content": self.content,
            "content_chars": self.content_chars,
            "data": self.data,
            "ai_raw": self.ai_raw,
            "ai_error": self.ai_error,
            "error": self.error,
            "error_type": self.error_type,
            "elapsed_ms": self.elapsed_ms,
            "attempts": self.attempts,
            "depth": self.depth,
            "parser_used": self.parser_used,
            "fingerprint": self.fingerprint,
            "duplicate": self.duplicate,
            "skipped_reason": self.skipped_reason,
            "fetched_at": self.fetched_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PageResult":
        allowed = {item.name for item in fields(cls)}
        return cls(**{key: value for key, value in data.items() if key in allowed})

    def summary(self) -> dict[str, Any]:
        """网页列表使用的轻量结果，不包含可能很长的正文。"""
        data = self.to_dict()
        for key in ("content", "data", "ai_raw"):
            data.pop(key, None)
        return data


@dataclass
class QueueItem:
    """待抓队列中的一条 URL。"""

    index: int
    url: str
    depth: int = 0


@dataclass
class CrawlReport:
    results: list[PageResult] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)
    metrics: dict[str, Any] = field(default_factory=dict)
    started_at: str = ""
    finished_at: str = ""
    cancelled: bool = False
    options: dict[str, Any] = field(default_factory=dict)
    checkpoint_path: str = ""
    audit: list[dict[str, Any]] = field(default_factory=list)
    requirement: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# 时间 / 错误 / URL / 文件读取
# ---------------------------------------------------------------------------
def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def short_error(value: object, limit: int = 300) -> str:
    """把 Crawl4AI / Playwright 的多行堆栈压缩成一行可读信息。"""
    text = str(value or "").strip()
    if not text:
        return ""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    picked = next((line for line in lines if line.startswith("Error:")), lines[0])
    return picked[:limit]


def classify_error(value: object) -> str:
    """把异常归类，便于审计和重试判断。"""
    text = str(value or "").lower()
    if any(token in text for token in ("timeout", "timed out", "时间超时")):
        return "timeout"
    if any(token in text for token in ("ssl", "certificate", "cert_verify")):
        return "ssl"
    if any(token in text for token in ("selector", "waiting for selector", "no element")):
        return "selector"
    if any(token in text for token in ("429", "too many requests")):
        return "http_429"
    if any(token in text for token in ("502", "503", "504", "500")):
        return "http_5xx"
    if any(token in text for token in ("connection", "net::err", "econnreset", "dns", "name or service")):
        return "connection"
    if any(token in text for token in ("browser", "playwright", "chromium")):
        return "browser"
    return "unknown"


def friendly_error(value: object, error_type: str = "") -> str:
    """把技术异常转成普通用户能照着处理的一句话。"""
    kind = error_type or classify_error(value)
    raw = short_error(value)
    if kind == "timeout":
        return f"请求超时（默认 {DEFAULT_PAGE_TIMEOUT} 秒）；可适当增大“超时”，或检查网络/目标站点。原始信息：{raw}"
    if kind == "connection":
        return f"连接失败；请检查 URL、网络、代理或目标站点是否可访问。原始信息：{raw}"
    if kind == "ssl":
        return f"SSL 证书校验失败；请检查证书，或仅在明确知情时临时开启“忽略证书错误”。原始信息：{raw}"
    if kind == "selector":
        return f"选择器未匹配；请检查 CSS 选择器与页面结构是否一致。原始信息：{raw}"
    if kind == "http_429":
        return f"目标站点限流（HTTP 429）；程序会按 Retry-After/退避等待，避免硬刷。原始信息：{raw}"
    if kind == "http_5xx":
        return f"目标站点暂时不可用（HTTP 5xx）；程序会有限重试。原始信息：{raw}"
    return raw or "未知错误"


def is_retryable_error(value: object) -> bool:
    return classify_error(value) in ("timeout", "connection", "http_5xx", "http_429", "browser")


def normalize_url(value: str) -> str | None:
    """补全协议并校验 URL；不是 http(s) 时返回 None。"""
    url = (value or "").strip().strip('"').strip("'")
    if not url:
        return None
    if url.startswith("//"):
        url = "https:" + url
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", url):
        url = "https://" + url
    parsed = urlparse(url)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return None
    return url


def normalize_urls(values: Iterable[str]) -> list[str]:
    """规范化、去重并保持原有顺序。"""
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        url = normalize_url(str(value))
        if url and url not in seen:
            seen.add(url)
            result.append(url)
    return result


def parse_urls_text(text: str) -> list[str]:
    """解析粘贴的 URL 文本：支持换行、空格、中英文逗号分隔。"""
    tokens = re.split(r"[\s,，]+", text or "")
    return normalize_urls([token for token in tokens if token.strip()])


def decode_text(raw: bytes) -> str:
    """兼容 EasySpider 可能导出的 UTF-8 / GBK 文件。"""
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _urls_from_csv_text(text: str) -> list[str]:
    reader = csv.DictReader(io.StringIO(text))
    fieldnames = [name for name in (reader.fieldnames or []) if name]
    if not fieldnames:
        raise ValueError("CSV 文件为空，或第一行不是表头。")

    # 先精确匹配，再按关键字匹配，兼容 “url”“URL”“链接”“网址” 等列名
    normalized = {name.strip().lower(): name for name in fieldnames}
    url_field = next((normalized[name] for name in URL_COLUMN_NAMES if name in normalized), None)
    if url_field is None:
        url_field = next(
            (
                name
                for name in fieldnames
                if "url" in name.lower() or "链接" in name or "网址" in name or "地址" in name
            ),
            None,
        )
    if url_field is None:
        raise ValueError(f"CSV 中未找到 URL 列，现有列：{fieldnames}")

    urls: list[str] = []
    for row in reader:
        value = (row.get(url_field) or "").strip()
        if value:
            urls.append(value)
    return urls


def _urls_from_json_records(records: list[Any]) -> list[str]:
    urls: list[str] = []
    for record in records:
        if isinstance(record, str):
            urls.append(record)
            continue
        if not isinstance(record, dict):
            continue
        for key, value in record.items():
            if str(key).strip().lower() in URL_COLUMN_NAMES or "url" in str(key).lower():
                if isinstance(value, str) and value.strip():
                    urls.append(value)
                    break
    return urls


def load_urls_from_bytes(raw: bytes, filename: str = "") -> list[str]:
    """从上传的 CSV / JSON / 纯文本内容中提取 URL。"""
    text = decode_text(raw)
    suffix = Path(filename or "").suffix.lower()

    if suffix == ".csv":
        urls = _urls_from_csv_text(text)
    elif suffix == ".json":
        data = json.loads(text)
        if isinstance(data, list):
            records = data
        elif isinstance(data, dict):
            records = next(
                (data[key] for key in ("records", "data", "results", "items", "list") if isinstance(data.get(key), list)),
                None,
            )
            if records is None:
                # 兼容只有一个记录对象的 JSON，例如 {"链接地址": "https://..."}
                records = [data]
        else:
            raise ValueError("JSON 顶层必须是数组或对象。")
        urls = _urls_from_json_records(records)
    else:
        # 未知后缀：先尝试 JSON，再尝试按行解析
        stripped = text.lstrip()
        if stripped.startswith(("{", "[")):
            return load_urls_from_bytes(raw, "upload.json")
        urls = [line.strip() for line in text.splitlines() if line.strip()]

    return normalize_urls(urls)


def load_urls_from_easyspider(filepath: str | Path) -> list[str]:
    """读取 EasySpider 导出的 CSV 或 JSON，返回去重后的 URL 列表。"""
    path = Path(filepath)
    if not path.exists():
        raise FileNotFoundError(f"未找到 EasySpider 输出文件：{path}")
    return load_urls_from_bytes(path.read_bytes(), path.name)


def normalize_domain(value: str) -> str | None:
    """把 example.com / https://example.com/path 统一成小写 hostname。"""
    text = (value or "").strip().lower()
    if not text:
        return None
    parsed = urlparse(text if "://" in text else "//" + text)
    host = (parsed.hostname or "").strip(".")
    if not host or "." not in host or any(char.isspace() for char in host):
        return None
    return host


def domain_in_scope(url: str, allowed_domains: Iterable[str]) -> bool:
    host = (urlparse(url).hostname or "").lower()
    if not host:
        return False
    domains = list(allowed_domains)
    if not domains:
        return True
    return any(host == domain or host.endswith("." + domain) for domain in domains)


def _is_probably_page_link(url: str) -> bool:
    parsed = urlparse(url)
    if parsed.scheme.lower() not in ("http", "https"):
        return False
    path = parsed.path.lower()
    if any(path.endswith(ext) for ext in SKIP_LINK_EXTENSIONS):
        return False
    return True


def fingerprint_content(content: str) -> str:
    """对正文做归一化 SHA-256，用于跨 URL 去重。"""
    normalized = re.sub(r"\s+", " ", content or "").strip().lower()
    return hashlib.sha256(normalized.encode("utf-8", errors="replace")).hexdigest()


def _redact_value(value: Any, key: str = "") -> Any:
    if SENSITIVE_KEY_RE.search(key):
        return "[已脱敏]"
    if isinstance(value, dict):
        return {str(k): _redact_value(v, str(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact_value(item) for item in value]
    if isinstance(value, str):
        redacted = EMAIL_RE.sub("[邮箱已脱敏]", value)
        redacted = PHONE_RE.sub("[手机号已脱敏]", redacted)
        redacted = ID_CARD_RE.sub("[证件号已脱敏]", redacted)
        return redacted
    return value


def redact_sensitive(value: Any) -> Any:
    """递归脱敏 AI 数据中的邮箱、手机号、证件号及敏感键。"""
    return _redact_value(value)


# ---------------------------------------------------------------------------
# 配置校验
# ---------------------------------------------------------------------------
def validate_options(
    options: CrawlOptions,
    urls: Iterable[str] | None = None,
    output_dir: str | Path | None = None,
) -> list[str]:
    """返回配置错误列表；空列表代表通过。"""
    errors: list[str] = []
    ua = (options.user_agent or "").strip()
    if not ua:
        errors.append("User-Agent 不能为空；建议使用“名称/版本 (+联系方式)”格式。")
    if "\n" in ua or "\r" in ua:
        errors.append("User-Agent 不能包含换行。")
    if not 1 <= int(options.concurrency) <= 10:
        errors.append("并发数必须在 1–10 之间。")
    if not 0 <= float(options.delay) <= 60:
        errors.append("请求间隔必须在 0–60 秒之间。")
    if not 1 <= int(options.page_timeout) <= 300:
        errors.append("超时必须在 1–300 秒之间。")
    if not 0 <= int(options.retries) <= 10:
        errors.append("重试次数必须在 0–10 之间。")
    if not 1 <= int(options.max_pages) <= 500:
        errors.append("最多页数必须在 1–500 之间。")
    if not 0 <= int(options.max_depth) <= 10:
        errors.append("最大深度必须在 0–10 之间。")
    if options.parser_mode not in PARSER_MODES:
        errors.append("解析模式只能是 stable、beta 或 gray。")
    if not 0 <= int(options.gray_percent) <= 100:
        errors.append("灰度比例必须在 0–100 之间。")
    if not 1 <= int(options.preview_count) <= 100:
        errors.append("预览条数必须在 1–100 之间。")
    if options.robots_on_error not in ("skip", "allow"):
        errors.append("robots.txt 读取失败策略只能是 skip 或 allow。")
    if options.output_fields:
        unknown = [field for field in options.output_fields if field not in OUTPUT_FIELD_NAMES]
        if unknown:
            errors.append(f"输出字段不在白名单：{', '.join(unknown)}")
    user_need = (options.user_need or "").strip()
    if len(user_need) > 4000:
        errors.append("中文需求不能超过 4000 个字符。")
    if user_need and not options.ai_extract:
        errors.append("使用中文需求时必须开启本地模型提取。")
    if options.model_provider not in MODEL_PROVIDERS:
        errors.append("课程设计版仅支持本地 Ollama；联网 API 为拓展界面演示项。")
    if options.ai_extract:
        ollama_model = (options.ollama_model or "").strip()
        ollama_base = (options.ollama_base_url or "").strip()
        if not ollama_model:
            errors.append("请选择本地 Ollama 模型。")
        if not re.match(r"^https?://", ollama_base, re.I):
            errors.append("Ollama 地址必须以 http:// 或 https:// 开头。")
    if options.allowed_domains:
        for domain in options.allowed_domains:
            if normalize_domain(domain) is None:
                errors.append(f"域名白名单不合法：{domain}")
    if urls is not None:
        normalized = normalize_urls(urls)
        if not normalized:
            errors.append("至少需要一条合法的 http/https URL。")
        if len(normalized) > 500:
            errors.append("单次任务最多 500 条 URL。")
    if options.follow_links and options.max_depth < 0:
        errors.append("跟随链接时最大深度不能为负数。")

    if output_dir is not None:
        try:
            path = Path(output_dir)
            path.mkdir(parents=True, exist_ok=True)
            probe = path / ".write_probe"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
        except OSError as exc:
            errors.append(f"输出目录不可写：{output_dir}（{exc}）")
    return errors


def raise_for_options(
    options: CrawlOptions,
    urls: Iterable[str] | None = None,
    output_dir: str | Path | None = None,
) -> None:
    errors = validate_options(options, urls, output_dir)
    if errors:
        raise ConfigError("配置有误：\n- " + "\n- ".join(errors))


# ---------------------------------------------------------------------------
# robots.txt（含 Crawl-delay）
# ---------------------------------------------------------------------------
class RobotsChecker:
    """带缓存的 robots.txt 检查器；同一站点只下载一次。"""

    def __init__(
        self,
        user_agent: str = DEFAULT_USER_AGENT,
        on_error: str = "skip",
        timeout: float = 10.0,
        verify_ssl: bool = True,
    ):
        self.user_agent = user_agent
        self.on_error = on_error if on_error in ("skip", "allow") else "skip"
        self.timeout = max(1.0, float(timeout))
        self.verify_ssl = verify_ssl
        self._cache: dict[str, RobotFileParser | None] = {}
        self._delays: dict[str, float] = {}
        self._lock = threading.Lock()
        self._session = requests.Session()
        self._session.headers.update(
            {
                "User-Agent": self.user_agent,
                "Accept": "text/plain,*/*;q=0.8",
            }
        )

    def close(self) -> None:
        try:
            self._session.close()
        except Exception:
            pass

    @staticmethod
    def _parse_crawl_delay(text: str, user_agent: str) -> float:
        """解析 Crawl-delay；标准库只认整数，这里额外支持 0.4 这类小数。"""
        product = user_agent.split("/")[0].strip().lower()
        groups: list[tuple[list[str], float | None]] = []
        agents: list[str] = []
        delay: float | None = None
        rules_seen = False

        def flush() -> None:
            nonlocal agents, delay, rules_seen
            if agents:
                groups.append((agents, delay))
            agents = []
            delay = None
            rules_seen = False

        for raw_line in text.splitlines():
            line = raw_line.split("#", 1)[0].strip()
            if not line:
                flush()
                continue
            key, _, value = line.partition(":")
            key = key.strip().lower()
            value = value.strip()
            if key == "user-agent":
                if rules_seen:
                    flush()
                if value:
                    agents.append(value)
            elif key in ("allow", "disallow"):
                rules_seen = True
            elif key == "crawl-delay" and agents:
                try:
                    parsed = float(value)
                except ValueError:
                    continue
                if parsed >= 0:
                    delay = max(delay or 0.0, parsed)
                rules_seen = True
        flush()

        applicable: float | None = None
        for group_agents, group_delay in groups:
            if group_delay is None:
                continue
            matches = False
            for agent in group_agents:
                token = agent.split("/")[0].strip().lower()
                if token == "*":
                    matches = True
                    break
                if token and token in product:
                    matches = True
                    break
            if matches:
                applicable = max(applicable or 0.0, group_delay)
        return float(applicable or 0.0)

    def _load(self, robots_url: str) -> RobotFileParser:
        response = self._session.get(
            robots_url,
            timeout=self.timeout,
            verify=self.verify_ssl,
            allow_redirects=True,
        )
        status = int(response.status_code)
        if status >= 400:
            raise HTTPError(robots_url, status, f"HTTP {status}", None, None)
        raw = response.content[:512_000]
        text = raw.decode(response.encoding or "utf-8", errors="replace")
        parser = RobotFileParser()
        parser.set_url(robots_url)
        parser.parse(text.splitlines())
        self._delays[robots_url] = self._parse_crawl_delay(text, self.user_agent)
        return parser

    def _get_parser(self, robots_url: str) -> tuple[RobotFileParser | None, str]:
        with self._lock:
            if robots_url in self._cache:
                parser = self._cache[robots_url]
                if parser is None:
                    return None, self._error_message("读取失败")
                return parser, ""
            try:
                parser = self._load(robots_url)
                self._cache[robots_url] = parser
                return parser, ""
            except HTTPError as exc:
                parser = RobotFileParser()
                parser.set_url(robots_url)
                if exc.code in (401, 403):
                    # 需要登录的 robots.txt 按“全站禁止”处理，避免越权抓取
                    parser.disallow_all = True
                    self._cache[robots_url] = parser
                    return parser, ""
                if 400 <= exc.code < 500:
                    # 404 等表示站点没有 robots.txt，视为不限制
                    parser.allow_all = True
                    self._cache[robots_url] = parser
                    return parser, ""
                self._cache[robots_url] = None
                return None, self._error_message(f"HTTP {exc.code}")
            except (requests.RequestException, URLError, OSError, ValueError) as exc:
                self._cache[robots_url] = None
                return None, self._error_message(short_error(exc))

    def _error_message(self, detail: str) -> str:
        if self.on_error == "allow":
            return f"robots.txt 读取失败（{detail}），按设置放行"
        return f"robots.txt 读取失败（{detail}），按设置跳过"

    def check(self, url: str) -> tuple[bool, str, float]:
        """返回 (是否允许, 说明, Crawl-delay 秒数)。"""
        parsed = urlparse(url)
        if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
            return False, "URL 不是 http/https 地址", 0.0

        robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
        parser, error = self._get_parser(robots_url)
        if parser is None:
            return self.on_error == "allow", error, 0.0
        if not parser.can_fetch(self.user_agent, url):
            return False, "robots.txt 禁止抓取", 0.0
        crawl_delay = self._delays.get(robots_url, 0.0)
        return True, "robots.txt 允许抓取", float(crawl_delay)

    def allowed(self, url: str) -> tuple[bool, str]:
        """兼容旧接口：返回 (是否允许, 说明)。"""
        allowed, reason, _ = self.check(url)
        return allowed, reason


def is_allowed(url: str, user_agent: str = DEFAULT_USER_AGENT, on_error: str = "skip") -> bool:
    """兼容原脚本的简单函数：判断 URL 是否允许抓取。"""
    return RobotsChecker(user_agent, on_error).allowed(url)[0]


# ---------------------------------------------------------------------------
# 限速 / 重试 / 解析配置
# ---------------------------------------------------------------------------
class DomainRateLimiter:
    """按域名限制请求间隔；即使调大并发也受 Crawl-delay/全局间隔约束。"""

    def __init__(self, default_delay: float, jitter: float = 0.2):
        self.default_delay = max(0.0, float(default_delay))
        self.jitter = max(0.0, min(1.0, float(jitter)))
        self._locks: dict[str, asyncio.Lock] = {}
        self._next_at: dict[str, float] = {}

    async def acquire(self, url: str, robots_delay: float = 0.0) -> None:
        domain = (urlparse(url).hostname or "").lower()
        delay = max(self.default_delay, float(robots_delay or 0.0))
        if delay <= 0:
            return
        lock = self._locks.setdefault(domain, asyncio.Lock())
        async with lock:
            loop = asyncio.get_running_loop()
            now = loop.time()
            next_at = self._next_at.get(domain, 0.0)
            if next_at > now:
                await asyncio.sleep(next_at - now)
                now = loop.time()
            jitter = random.uniform(0.0, delay * self.jitter) if self.jitter else 0.0
            self._next_at[domain] = max(now, next_at) + delay + jitter


def build_cleaning_config(options: CrawlOptions, mode: str = "stable") -> CrawlerRunConfig:
    """构建 Crawl4AI 配置；beta 为灰度解析逻辑，失败时调用方回退 stable。"""
    beta = mode == "beta"
    threshold = 0.42 if beta else 0.48
    threshold_type = "dynamic" if beta else "fixed"
    try:
        content_filter = _PruningFilter(threshold=threshold, threshold_type=threshold_type)
    except Exception:
        content_filter = _PruningFilter(threshold=threshold, threshold_type="fixed")
    return CrawlerRunConfig(
        cache_mode=CacheMode.BYPASS,
        markdown_generator=DefaultMarkdownGenerator(content_filter=content_filter),
        user_agent=options.user_agent,
        page_timeout=max(1, int(options.page_timeout)) * 1000,
        max_retries=0,  # 重试由本模块统一控制，避免嵌套重试
        remove_forms=beta,
        semaphore_count=max(1, int(options.concurrency)),
        verbose=False,
    )


def build_browser_config(options: CrawlOptions) -> BrowserConfig:
    return BrowserConfig(
        headless=True,
        verbose=False,
        ignore_https_errors=not options.verify_ssl,
        user_agent=options.user_agent,
    )


def build_graph_config(options: CrawlOptions) -> dict[str, Any]:
    """构建 ScrapeGraphAI 的本地 Ollama 配置。

    课程设计版固定走 OpenAI 兼容的本地服务；api_key 只是 Ollama 接受的
    占位值，不会访问任何联网大模型。联网 API 字段仅保留在界面演示。
    """
    if options.model_provider != "ollama":
        raise ConfigError("课程设计版仅支持本地 Ollama 模型。")

    model = (options.ollama_model or DEFAULT_OLLAMA_MODEL).strip()
    if not model:
        raise ConfigError("请选择本地 Ollama 模型。")
    if not model.lower().startswith("openai/"):
        model = f"openai/{model}"
    base_url = (options.ollama_base_url or DEFAULT_OLLAMA_BASE_URL).strip()

    return {
        "llm": {
            "api_key": "ollama",
            "model": model,
            "base_url": base_url,
            "model_tokens": 32768,
        },
        "verbose": False,
        "headless": True,
    }


def choose_parser_mode(options: CrawlOptions, url: str) -> str:
    if options.parser_mode == "beta":
        return "beta"
    if options.parser_mode == "gray":
        percent = max(0, min(100, int(options.gray_percent)))
        bucket = int(hashlib.sha256(url.encode("utf-8")).hexdigest()[:8], 16) % 100
        return "beta" if bucket < percent else "stable"
    return "stable"


def parse_json_payload(answer: Any) -> Any | None:
    """从 LLM 回答中提取 JSON；兼容 ```json 代码块和前后说明文字。"""
    if isinstance(answer, (dict, list)):
        return answer

    text = str(answer or "").strip()
    if not text:
        return None

    candidates: list[str] = []
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.S | re.I)
    if fenced:
        candidates.append(fenced.group(1).strip())
    candidates.append(text)

    for candidate in candidates:
        try:
            return json.loads(candidate)
        except (json.JSONDecodeError, TypeError):
            pass

    for opener, closer in (("{", "}"), ("[", "]")):
        start, end = text.find(opener), text.rfind(closer)
        if start != -1 and end > start:
            try:
                return json.loads(text[start : end + 1])
            except (json.JSONDecodeError, TypeError):
                pass
    return None


def unwrap_content_answer(payload: Any) -> Any:
    """拆掉 ScrapeGraphAI 默认的 {"content": ...} 外壳。"""
    if not isinstance(payload, dict) or set(payload) != {"content"}:
        return payload

    inner = payload["content"]
    if isinstance(inner, (dict, list)):
        return inner
    if isinstance(inner, str):
        parsed = parse_json_payload(inner)
        if isinstance(parsed, (dict, list)):
            return parsed
    return payload


def _openai_model_name(model: str) -> str:
    """把 provider/model 转成 OpenAI SDK 需要的 model。"""
    value = (model or DEFAULT_MODEL).strip()
    return value.split("/", 1)[1] if value.lower().startswith("openai/") else value


def _requirement_chat(options: CrawlOptions, messages: list[dict[str, str]]) -> str:
    """调用 OpenAI 兼容接口解析中文需求；只发需求文本，不发送网页内容。"""
    config = build_graph_config(options)
    llm = config["llm"]
    try:
        from openai import OpenAI
    except ImportError as exc:  # pragma: no cover - 依赖已安装时的兜底
        raise RequirementError("解析中文需求需要 openai 包，请先运行 pip install openai。") from exc

    kwargs: dict[str, Any] = {
        "api_key": llm["api_key"],
        "timeout": 120.0,
    }
    if llm.get("base_url"):
        kwargs["base_url"] = llm["base_url"]
    try:
        client = OpenAI(**kwargs)
        response = client.chat.completions.create(
            model=_openai_model_name(llm["model"]),
            messages=messages,
            temperature=0,
            max_tokens=1200,
        )
        content = response.choices[0].message.content or ""
    except Exception as exc:
        raise RequirementError(
            f"无法调用本地 Ollama 模型解析中文需求：{short_error(exc)}"
            "（请确认 Ollama 已启动，并已 ollama pull 对应模型）"
        ) from exc
    return content


def parse_requirement(requirement: str, options: CrawlOptions) -> dict[str, Any]:
    """把中文需求解析成字段计划；解析失败抛出可直接展示的 RequirementError。"""
    text = (requirement or "").strip()
    if not text:
        return {}

    answer = _requirement_chat(
        options,
        [
            {"role": "system", "content": REQUIREMENT_SYSTEM_PROMPT},
            {"role": "user", "content": text},
        ],
    )
    payload = unwrap_content_answer(parse_json_payload(answer))
    if isinstance(payload, list):
        payload = {"fields": payload}
    if not isinstance(payload, dict):
        raise RequirementError("模型没有返回可用的需求解析 JSON，请换一种说法或重试。")

    raw_fields = payload.get("fields")
    if isinstance(raw_fields, dict):
        raw_fields = [{"name": key, "description": value} for key, value in raw_fields.items()]
    if not isinstance(raw_fields, list):
        raw_fields = []

    fields: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in raw_fields:
        if isinstance(item, str):
            item = {"name": item}
        if not isinstance(item, dict):
            continue
        name = re.sub(r"\s+", " ", str(item.get("name") or "")).strip()[:80]
        if not name or name in seen:
            continue
        seen.add(name)
        type_name = str(item.get("type") or "string").strip().lower()
        if type_name not in ("string", "number", "array", "object"):
            type_name = "string"
        fields.append(
            {
                "name": name,
                "description": str(item.get("description") or "").strip()[:500],
                "type": type_name,
            }
        )
        if len(fields) >= 20:
            break

    if not fields:
        raise RequirementError("模型没有解析出可提取字段，请在需求中写清楚要抓取哪些内容。")

    return {
        "summary": str(payload.get("summary") or text).strip()[:500],
        "fields": fields,
        "filters": str(payload.get("filters") or "").strip()[:1000],
    }


def build_requirement_prompt(plan: dict[str, Any]) -> str:
    """根据字段计划生成逐页提取提示词。"""
    type_labels = {"string": "字符串", "number": "数字", "array": "数组", "object": "对象"}
    lines = [
        "请严格按照下面的中文需求提取网页内容。",
        f"需求概述：{plan.get('summary', '')}",
        "需要返回的字段（JSON 的键必须使用字段名）：",
    ]
    for field in plan.get("fields", []):
        if not isinstance(field, dict):
            continue
        description = field.get("description") or ""
        type_name = type_labels.get(str(field.get("type") or "string"), "字符串")
        lines.append(f"- {field.get('name')}（{type_name}）：{description}".rstrip("："))
    filters = str(plan.get("filters") or "").strip()
    if filters:
        lines.append(f"筛选/格式要求：{filters}")
    lines.extend(
        [
            "输出要求：",
            "1. 只返回一个 JSON 对象，不要 Markdown 代码块或解释文字。",
            "2. 如果页面是一组同类记录，返回 {\"items\": [...]}，每条记录包含上述字段。",
            "3. 页面上找不到的字段填 null，不要编造；数字字段尽量输出数字。",
            "4. 不要提取登录信息、验证码、付费内容或与需求无关的个人信息。",
        ]
    )
    return "\n".join(lines)


def extract_with_scrapegraph(
    content: str,
    options: CrawlOptions,
    source_label: str = "",
    prompt_override: str | None = None,
) -> tuple[Any | None, str]:
    """用 SmartScraperGraph 从清洗后的文本中提取结构化 JSON。"""
    from scrapegraphai.graphs import SmartScraperGraph

    graph = SmartScraperGraph(
        prompt=(prompt_override or options.prompt or DEFAULT_EXTRACTION_PROMPT),
        source=content,
        config=build_graph_config(options),
    )
    answer = graph.run()
    return unwrap_content_answer(parse_json_payload(answer)), str(answer)


def _first_text(data: Any, keys: tuple[str, ...]) -> str:
    if not isinstance(data, dict):
        return ""
    for key in keys:
        value = data.get(key)
        if value not in (None, "", [], {}):
            return str(value).strip()
    return ""


def _apply_extracted_fields(result: PageResult, data: Any) -> None:
    if not isinstance(data, dict):
        return
    title = _first_text(data, ("标题", "title", "页面标题", "name"))
    author = _first_text(data, ("作者", "author", "authors"))
    publish_date = _first_text(data, ("发布日期", "发布时间", "publish_date", "date", "published_time"))
    if title:
        result.title = title[:300]
    if author:
        result.author = author[:300]
    if publish_date:
        result.publish_date = publish_date[:100]


def _title_from_markdown(content: str) -> str:
    match = re.search(r"^\s{0,3}#\s+(.+?)\s*$", content, re.M)
    if match:
        return re.sub(r"[*_`]", "", match.group(1)).strip()[:300]
    return ""


def _extract_links(crawl_result: Any, base_url: str) -> list[str]:
    """从 Crawl4AI 结果中提取绝对链接。"""
    links: list[str] = []
    raw_links = getattr(crawl_result, "links", None) or {}
    if not isinstance(raw_links, dict):
        return links
    for group in ("internal", "external"):
        for item in raw_links.get(group, []) or []:
            href = item.get("href") if isinstance(item, dict) else str(item)
            if not href:
                continue
            absolute = normalize_url(urljoin(base_url, str(href)))
            if absolute and _is_probably_page_link(absolute):
                links.append(absolute)
    return list(dict.fromkeys(links))


def _parse_retry_after(headers: Any) -> float:
    if not isinstance(headers, dict):
        return 0.0
    value = next((str(headers[key]) for key in headers if str(key).lower() == "retry-after"), "")
    if not value:
        return 0.0
    try:
        return max(0.0, min(120.0, float(value)))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value)
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return max(0.0, min(120.0, (when - datetime.now(timezone.utc)).total_seconds()))
    except (TypeError, ValueError):
        return 0.0


def _backoff_seconds(attempt: int) -> float:
    """指数退避 + 抖动，最多 30 秒。"""
    base = min(30.0, 1.0 * (2 ** max(0, attempt - 1)))
    return base * random.uniform(0.8, 1.2)


# ---------------------------------------------------------------------------
# 断点
# ---------------------------------------------------------------------------
CHECKPOINT_VERSION = 1


def _default_state_path() -> Path:
    return Path(DEFAULT_OUTPUT_DIR) / "crawl_state.json"


def _save_checkpoint(
    path: Path,
    *,
    queue: deque[QueueItem],
    in_flight: dict[str, QueueItem],
    visited: set[str],
    results: list[PageResult],
    stats: dict[str, Any],
    seen_fingerprints: dict[str, str],
    next_index: int,
    started_at: str,
    options: CrawlOptions,
    requirement: dict[str, Any] | None = None,
) -> None:
    # 已经产出结果的 URL 不再进入待抓队列（取消时 in_flight 可能已写入结果）
    completed_urls = {result.url for result in results}
    pending = [
        item for item in (list(queue) + list(in_flight.values()))
        if item.url not in completed_urls
    ]
    payload = {
        "version": CHECKPOINT_VERSION,
        "saved_at": now_iso(),
        "started_at": started_at,
        "options": options.public_dict(),
        "queue": [{"index": item.index, "url": item.url, "depth": item.depth} for item in pending],
        "visited": sorted(visited),
        "results": [result.to_dict() for result in results],
        "stats": stats,
        "seen_fingerprints": seen_fingerprints,
        "next_index": next_index,
        "requirement": requirement or {},
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(path.suffix + ".tmp")
        temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        temp.replace(path)
    except OSError:
        # 断点失败不应该中断抓取；调用方会记录一次警告
        raise


def _load_checkpoint(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"断点文件无法读取：{path}（{exc}）") from exc
    if not isinstance(data, dict) or data.get("version") != CHECKPOINT_VERSION:
        raise ConfigError(f"断点文件版本不兼容：{path}")
    return data


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def _emit(callback: Callable[[dict[str, Any]], None] | None, event: dict[str, Any]) -> None:
    if callback is None:
        return
    try:
        callback(event)
    except Exception:
        # 界面/日志回调不应该中断抓取
        pass


def _make_metrics(stats: dict[str, Any], results: list[PageResult], duration_ms: int, cancelled: bool) -> dict[str, Any]:
    total = len(results)
    retries = int(stats.get("retries", 0))
    return {
        "duration_ms": duration_ms,
        "total": total,
        "success": int(stats.get("success", 0)),
        "failed": int(stats.get("failed", 0)),
        "skipped": int(stats.get("skipped", 0)),
        "duplicates": int(stats.get("duplicates", 0)),
        "requests": int(stats.get("requests", 0)),
        "retries": retries,
        "retry_success": int(stats.get("retry_success", 0)),
        "completion_rate": round(int(stats.get("success", 0)) / total, 4) if total else 0.0,
        "abort_rate": 1.0 if cancelled else 0.0,
        "retry_success_rate": round(int(stats.get("retry_success", 0)) / retries, 4) if retries else 0.0,
        "avg_elapsed_ms": round(sum(item.elapsed_ms for item in results) / total, 1) if total else 0.0,
        "pages_per_min": round(total / (duration_ms / 60_000), 2) if duration_ms > 0 else 0.0,
    }


async def crawl_all(
    urls: list[str],
    options: CrawlOptions | None = None,
    on_event: Callable[[dict[str, Any]], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> CrawlReport:
    """抓取 URL 列表，返回完整报告。

    事件类型：
      * ``{"type": "url_start", "index": i, "url": ...}``
      * ``{"type": "log", "level": "info|warn|error|ok", "message": ...}``
      * ``{"type": "result", "result": {...}}``
      * ``{"type": "progress", "stats": {...}, "total": n}``
    """
    options = options or CrawlOptions()
    urls = normalize_urls(urls)
    raise_for_options(options, urls if not options.resume else None)

    started_at = now_iso()
    started_ts = time.perf_counter()
    results: list[PageResult] = []
    stats: dict[str, Any] = {
        "total": 0,
        "done": 0,
        "success": 0,
        "failed": 0,
        "skipped": 0,
        "duplicates": 0,
        "requests": 0,
        "retries": 0,
        "retry_success": 0,
        "out_of_scope": 0,
    }
    cancelled = False
    audit: list[dict[str, Any]] = []
    seen_fingerprints: dict[str, str] = {}
    queue: deque[QueueItem] = deque()
    in_flight: dict[str, QueueItem] = {}
    visited: set[str] = set()
    scheduled: set[str] = set()
    next_index = 1
    audit_warning_shown = False
    started_checkpoint = False
    requirement: dict[str, Any] = {}
    extraction_prompt = options.prompt or DEFAULT_EXTRACTION_PROMPT

    state_path = Path(options.state_file).expanduser() if options.state_file else _default_state_path()
    if not state_path.is_absolute():
        state_path = Path.cwd() / state_path
    options.state_file = str(state_path)

    def log(level: str, message: str) -> None:
        _emit(on_event, {"type": "log", "time": now_iso(), "level": level, "message": message})

    log("info", f"透明 User-Agent：{options.user_agent}")

    def audit_event(event: str, **fields: Any) -> None:
        record = {
            "time": now_iso(),
            "event": event,
            "user_agent": options.user_agent,
            "purpose": options.purpose,
            "contact": options.contact,
            **fields,
        }
        audit.append(record)
        _emit(on_event, {"type": "audit", **record})

    def planned_total() -> int:
        return min(int(options.max_pages), len(results) + len(queue) + len(in_flight))

    def save_state() -> None:
        nonlocal audit_warning_shown, started_checkpoint
        if options.dry_run:
            return
        try:
            _save_checkpoint(
                state_path,
                queue=queue,
                in_flight=in_flight,
                visited=visited,
                results=results,
                stats=stats,
                seen_fingerprints=seen_fingerprints,
                next_index=next_index,
                started_at=started_at,
                options=options,
                requirement=requirement,
            )
            started_checkpoint = True
        except OSError as exc:
            if not audit_warning_shown:
                audit_warning_shown = True
                log("warn", f"断点写入失败（不影响本次抓取）：{exc}")

    # ---- 恢复断点 ----
    if options.resume:
        if not state_path.exists():
            raise ConfigError(f"未找到断点文件：{state_path}；请先运行一次并取消，或去掉 --resume。")
        data = _load_checkpoint(state_path)
        saved_requirement = data.get("requirement")
        if isinstance(saved_requirement, dict):
            requirement = saved_requirement
        results = [PageResult.from_dict(item) for item in data.get("results", []) if isinstance(item, dict)]
        visited = {str(item) for item in data.get("visited", []) if item}
        seen_fingerprints = {
            str(key): str(value) for key, value in (data.get("seen_fingerprints") or {}).items()
        }
        saved_stats = data.get("stats") if isinstance(data.get("stats"), dict) else {}
        for key in stats:
            if key in saved_stats:
                stats[key] = saved_stats[key]
        for item in data.get("queue", []) or []:
            if not isinstance(item, dict):
                continue
            url = normalize_url(str(item.get("url") or ""))
            if not url or url in visited:
                continue
            queue.append(QueueItem(index=int(item.get("index") or 0), url=url, depth=int(item.get("depth") or 0)))
        next_index = max([int(data.get("next_index") or 1)] + [item.index + 1 for item in queue] + [r.index + 1 for r in results])
        started_at = str(data.get("started_at") or started_at)
        stats["total"] = len(results)
        stats["done"] = len(results)
        # 恢复时也遵守当前 --max-pages，避免旧断点把范围放大
        capacity = max(0, int(options.max_pages) - len(results))
        if len(queue) > capacity:
            queue = deque(list(queue)[:capacity])
            log("warn", f"断点待抓队列超过 max-pages={options.max_pages}，只保留前 {capacity} 条。")
        log("info", f"已恢复断点：已完成 {len(results)} 页，待抓 {len(queue)} 页。")
        for result in results:
            _emit(on_event, {"type": "result", "result": result.to_dict()})
        if not queue:
            log("info", "断点中没有待抓 URL，任务已结束。")
            finished_at = now_iso()
            duration_ms = int((time.perf_counter() - started_ts) * 1000)
            stats["total"] = len(results)
            return CrawlReport(
                results=results,
                stats=stats,
                metrics=_make_metrics(stats, results, duration_ms, False),
                started_at=started_at,
                finished_at=finished_at,
                options=options.public_dict(),
                checkpoint_path=str(state_path),
                audit=audit,
                requirement=requirement,
            )
    else:
        # ---- 初始范围过滤 ----
        allowed_domains = tuple(
            dict.fromkeys(
                domain
                for domain in (normalize_domain(item) for item in options.allowed_domains)
                if domain
            )
        )
        if not allowed_domains:
            allowed_domains = tuple(
                dict.fromkeys(
                    domain
                    for domain in ((urlparse(url).hostname or "").lower() for url in urls)
                    if domain
                )
            )
        options.allowed_domains = allowed_domains

        in_scope_urls = [url for url in urls if domain_in_scope(url, allowed_domains)]
        stats["out_of_scope"] = len(urls) - len(in_scope_urls)
        if stats["out_of_scope"]:
            log("warn", f"有 {stats['out_of_scope']} 条 URL 不在域名白名单内，已忽略。")

        max_pages = int(options.max_pages)
        if options.dry_run:
            max_pages = min(max_pages, int(options.preview_count))
        capacity = max(0, max_pages)
        selected_urls = in_scope_urls[:capacity]
        if len(in_scope_urls) > len(selected_urls):
            log("warn", f"按 max-pages={max_pages} 只处理前 {len(selected_urls)} 条 URL。")
        for url in selected_urls:
            queue.append(QueueItem(index=next_index, url=url, depth=0))
            scheduled.add(url)
            next_index += 1
        if not queue:
            log("warn", "没有可抓取的 URL。")
            finished_at = now_iso()
            return CrawlReport(
                results=[],
                stats=stats,
                metrics=_make_metrics(stats, [], 0, False),
                started_at=started_at,
                finished_at=finished_at,
                options=options.public_dict(),
                checkpoint_path=str(state_path),
                audit=audit,
                requirement=requirement,
            )

    need_text = (options.user_need or "").strip()
    if need_text:
        log("info", "正在解析中文需求，生成字段计划…")
        requirement = await asyncio.to_thread(parse_requirement, need_text, options)
        field_names = "、".join(str(item.get("name") or "") for item in requirement.get("fields", []))
        log("ok", f"需求解析完成：{requirement.get('summary', '')}")
        log("info", f"将提取字段：{field_names}")
        _emit(on_event, {"type": "need", "time": now_iso(), "requirement": requirement})
        extraction_prompt = build_requirement_prompt(requirement)
    elif requirement:
        log("info", f"沿用断点中的需求：{requirement.get('summary', '')}")
        extraction_prompt = build_requirement_prompt(requirement)

    checker = (
        RobotsChecker(
            options.user_agent,
            options.robots_on_error,
            timeout=max(1.0, float(options.page_timeout)),
            verify_ssl=options.verify_ssl,
        )
        if options.check_robots
        else None
    )
    limiter = DomainRateLimiter(options.delay)
    run_configs: dict[str, CrawlerRunConfig] = {}
    for mode in ("stable", "beta"):
        try:
            run_configs[mode] = build_cleaning_config(options, mode)
        except Exception as exc:
            if mode == "stable":
                raise ConfigError(f"无法构建 Crawl4AI 配置：{short_error(exc)}") from exc
            log("warn", f"beta 解析配置不可用，将使用 stable：{short_error(exc)}")

    crawler = AsyncWebCrawler(config=build_browser_config(options), verbose=False)
    try:
        await crawler.start()
    except Exception as exc:  # 浏览器未安装 / 启动失败
        try:
            await crawler.close()
        except Exception:
            pass
        if checker is not None:
            checker.close()
        raise RuntimeError(
            "无法启动 Crawl4AI 浏览器。请先在项目目录运行 `crawl4ai-setup`，"
            f"或检查 Playwright 浏览器是否安装。原始错误：{short_error(exc)}"
        ) from exc

    def record_result(result: PageResult) -> None:
        results.append(result)
        stats["total"] = len(results)
        stats["done"] = len(results)
        stats[result.status] = int(stats.get(result.status, 0)) + 1
        if result.duplicate:
            stats["duplicates"] = int(stats.get("duplicates", 0)) + 1
        if result.status == "success" and result.attempts > 1:
            stats["retry_success"] = int(stats.get("retry_success", 0)) + 1
        _emit(on_event, {"type": "result", "result": result.to_dict()})
        total = planned_total()
        done = len(results)
        elapsed = max(0.001, time.perf_counter() - started_ts)
        _emit(
            on_event,
            {
                "type": "progress",
                "stats": dict(stats),
                "total": total,
                "done": done,
                "rate": round(done / elapsed, 3),
                "eta_ms": int(((total - done) / (done / elapsed)) * 1000) if done and total > done else 0,
            },
        )
        save_state()

    async def fetch_page(url: str, robots_delay: float) -> tuple[Any | None, int, str]:
        """带重试/退避/灰度回退的抓取。"""
        mode = choose_parser_mode(options, url)
        if mode not in run_configs:
            mode = "stable"
        fallback_used = False
        max_attempts = max(1, int(options.retries) + 1)
        max_total = max_attempts + (1 if mode == "beta" else 0)
        crawl_result: Any = None
        attempt = 0
        for attempt in range(1, max_total + 1):
            if cancel_event is not None and cancel_event.is_set():
                raise CrawlCancelled()
            await limiter.acquire(url, robots_delay)
            stats["requests"] = int(stats.get("requests", 0)) + 1
            if attempt > 1:
                stats["retries"] = int(stats.get("retries", 0)) + 1
            try:
                container = await crawler.arun(url=url, config=run_configs[mode])
                if _CrawlResultContainer is not None and isinstance(container, _CrawlResultContainer):
                    crawl_result = container[0] if len(container) else None
                else:
                    crawl_result = container
            except Exception as exc:
                error_type = classify_error(exc)
                audit_event(
                    "request_error",
                    url=url,
                    attempt=attempt,
                    parser=mode,
                    error_type=error_type,
                    error=short_error(exc),
                )
                if mode == "beta" and not fallback_used and "beta" in run_configs:
                    fallback_used = True
                    mode = "stable"
                    log("warn", "    beta 解析失败，回退 stable 解析并重试本次 URL。")
                    continue
                if attempt < max_attempts and is_retryable_error(exc):
                    wait = _backoff_seconds(attempt)
                    log("warn", f"    第 {attempt} 次请求失败（{error_type}），{wait:.1f}s 后重试。")
                    await asyncio.sleep(wait)
                    continue
                raise

            status = int(getattr(crawl_result, "status_code", 0) or 0) if crawl_result is not None else 0
            retry_after = _parse_retry_after(getattr(crawl_result, "response_headers", {}) or {})
            audit_event(
                "request",
                url=url,
                attempt=attempt,
                parser=mode,
                status=status or None,
                retry_after=retry_after,
                success=bool(getattr(crawl_result, "success", False)),
            )
            if crawl_result is not None and getattr(crawl_result, "success", False) and status < 400:
                return crawl_result, attempt, mode

            retryable = status == 429 or 500 <= status < 600
            if mode == "beta" and not fallback_used and "beta" in run_configs:
                fallback_used = True
                mode = "stable"
                log("warn", "    beta 解析未得到有效结果，回退 stable 解析并重试本次 URL。")
                continue
            if retryable and attempt < max_attempts:
                wait = retry_after or _backoff_seconds(attempt)
                log("warn", f"    HTTP {status or '未知'}，第 {attempt} 次尝试后等待 {wait:.1f}s 重试。")
                await asyncio.sleep(wait)
                continue
            return crawl_result, attempt, mode
        return crawl_result, attempt, mode

    async def process(item: QueueItem) -> tuple[PageResult, list[str]]:
        result = PageResult(index=item.index, url=item.url, depth=item.depth)
        started = time.perf_counter()
        _emit(on_event, {"type": "url_start", "index": item.index, "url": item.url})
        log("info", f"[{item.index}] 开始处理（深度 {item.depth}）：{item.url}")
        robots_delay = 0.0

        if checker is not None:
            allowed, reason, robots_delay = await asyncio.to_thread(checker.check, item.url)
            if not allowed:
                result.status = "skipped"
                result.error_type = "robots"
                result.error = reason
                result.skipped_reason = reason
                result.elapsed_ms = int((time.perf_counter() - started) * 1000)
                result.fetched_at = now_iso()
                audit_event("robots_skip", url=item.url, reason=reason)
                log("warn", f"    跳过：{reason}")
                record_result(result)
                return result, []
            log("info", f"    {reason}" + (f"，Crawl-delay {robots_delay:g}s" if robots_delay else ""))

        try:
            crawl_result, attempts, parser_used = await fetch_page(item.url, robots_delay)
            result.attempts = attempts
            result.parser_used = parser_used
        except CrawlCancelled:
            raise
        except Exception as exc:
            result.status = "failed"
            result.error_type = classify_error(exc)
            result.error = friendly_error(exc, result.error_type)
            result.elapsed_ms = int((time.perf_counter() - started) * 1000)
            result.fetched_at = now_iso()
            audit_event("failure", url=item.url, error_type=result.error_type, error=result.error)
            log("error", f"    抓取失败：{result.error}")
            record_result(result)
            return result, []

        if crawl_result is None:
            result.status = "failed"
            result.error_type = "unknown"
            result.error = "Crawl4AI 未返回结果"
        else:
            status = int(getattr(crawl_result, "status_code", 0) or 0)
            result.http_status = status
            if not getattr(crawl_result, "success", False) or status >= 400:
                result.status = "failed"
                result.error_type = "http_429" if status == 429 else ("http_5xx" if 500 <= status < 600 else "http")
                result.error = friendly_error(
                    getattr(crawl_result, "error_message", "") or f"HTTP {status or '未知'}，服务器返回错误状态",
                    result.error_type,
                )
                if status == 429:
                    result.error = "目标站点限流（HTTP 429）；已按 Retry-After/退避等待，未硬刷。"
            else:
                metadata = getattr(crawl_result, "metadata", None) or {}
                result.title = str(metadata.get("title") or "").strip()[:300]
                result.author = str(metadata.get("author") or "").strip()[:300]
                result.publish_date = str(
                    metadata.get("published_time") or metadata.get("publish_date") or metadata.get("date") or ""
                ).strip()[:100]

                markdown = getattr(crawl_result, "markdown", None)
                fit_markdown = getattr(markdown, "fit_markdown", None) if markdown is not None else None
                raw_markdown = getattr(markdown, "raw_markdown", None) if markdown is not None else None
                content = (fit_markdown or raw_markdown or "").strip()
                if not content and isinstance(markdown, str):
                    content = markdown.strip()
                if not content:
                    content = (getattr(crawl_result, "cleaned_html", "") or "").strip()

                if not content:
                    result.status = "failed"
                    result.error_type = "content"
                    result.error = "未提取到正文（页面可能需要登录，或内容由 JavaScript 动态加载）"
                else:
                    result.content = content
                    result.content_chars = len(content)
                    result.fingerprint = fingerprint_content(content)
                    if options.deduplicate and result.fingerprint in seen_fingerprints:
                        result.status = "skipped"
                        result.duplicate = True
                        result.skipped_reason = f"重复内容，首次出现：{seen_fingerprints[result.fingerprint]}"
                        result.error = result.skipped_reason
                        result.content = ""
                        result.content_chars = 0
                        audit_event(
                            "duplicate",
                            url=item.url,
                            fingerprint=result.fingerprint,
                            first_url=seen_fingerprints[result.fingerprint],
                        )
                        log("warn", f"    跳过重复内容：{result.skipped_reason}")
                    else:
                        seen_fingerprints[result.fingerprint] = item.url
                        result.status = "success"
                        if not result.title:
                            result.title = _title_from_markdown(content)
                        log("ok", f"    抓取成功：HTTP {result.http_status}，正文 {result.content_chars} 字符（{result.parser_used}）")

                        if options.ai_extract:
                            ai_started = time.perf_counter()
                            try:
                                data, raw_answer = await asyncio.to_thread(
                                    extract_with_scrapegraph,
                                    content,
                                    options,
                                    item.url,
                                    extraction_prompt,
                                )
                                result.data = data
                                result.ai_raw = (raw_answer or "")[:50_000]
                                if data is None:
                                    result.ai_error = "模型返回的内容不是合法 JSON，已保留原始回答"
                                    log("warn", "    AI 提取完成，但回答不是合法 JSON")
                                else:
                                    _apply_extracted_fields(result, data)
                                    log("ok", f"    AI 提取完成（{time.perf_counter() - ai_started:.1f}s）")
                            except Exception as exc:
                                result.ai_error = friendly_error(exc)
                                log("warn", f"    AI 提取失败：{result.ai_error}")

        result.elapsed_ms = int((time.perf_counter() - started) * 1000)
        result.fetched_at = now_iso()
        audit_event(
            "result",
            url=item.url,
            status=result.status,
            http_status=result.http_status,
            elapsed_ms=result.elapsed_ms,
            attempts=result.attempts,
            parser=result.parser_used,
            error_type=result.error_type,
            error=result.error,
            fingerprint=result.fingerprint,
            duplicate=result.duplicate,
        )
        if result.status == "failed":
            log("error", f"    失败：{result.error}")
        record_result(result)

        links: list[str] = []
        if options.follow_links and result.status == "success" and crawl_result is not None:
            if item.depth < int(options.max_depth):
                links = _extract_links(crawl_result, item.url)
        return result, links

    try:
        # 初始进度事件，让界面/终端知道计划总量
        if not options.resume:
            _emit(on_event, {"type": "progress", "stats": dict(stats), "total": planned_total(), "done": 0})
        save_state()

        while queue and not cancelled and len(results) + len(in_flight) < int(options.max_pages):
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                break
            batch: list[QueueItem] = []
            while queue and len(batch) < max(1, int(options.concurrency)):
                item = queue.popleft()
                if item.url in visited or item.url in in_flight:
                    continue
                in_flight[item.url] = item
                batch.append(item)
            if not batch:
                break

            tasks = [asyncio.create_task(process(item)) for item in batch]
            outcomes = await asyncio.gather(*tasks, return_exceptions=True)
            for item, outcome in zip(batch, outcomes):
                in_flight.pop(item.url, None)
                visited.add(item.url)
                if isinstance(outcome, CrawlCancelled):
                    cancelled = True
                    continue
                if isinstance(outcome, Exception):
                    fallback = PageResult(
                        index=item.index,
                        url=item.url,
                        depth=item.depth,
                        status="failed",
                        error=f"内部错误：{short_error(outcome)}",
                        error_type="internal",
                        elapsed_ms=0,
                        fetched_at=now_iso(),
                    )
                    audit_event("internal_error", url=item.url, error=short_error(outcome))
                    record_result(fallback)
                    continue
                _, links = outcome
                for link in links:
                    if link in visited or link in in_flight or link in scheduled:
                        continue
                    if not domain_in_scope(link, options.allowed_domains):
                        continue
                    if len(results) + len(queue) + len(in_flight) >= int(options.max_pages):
                        break
                    scheduled.add(link)
                    queue.append(QueueItem(index=next_index, url=link, depth=item.depth + 1))
                    next_index += 1

            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                break

        if cancel_event is not None and cancel_event.is_set():
            cancelled = True

    except asyncio.CancelledError:
        cancelled = True
        save_state()
        raise
    except Exception:
        save_state()
        raise
    finally:
        try:
            await crawler.close()
        except Exception:
            pass
        if checker is not None:
            checker.close()

    save_state()
    if cancelled:
        log("warn", f"任务已取消，断点已保存到 {state_path}；下次可用 --resume 继续。")
    elif options.dry_run:
        log("info", "预览模式结束：未写入正式 JSON/CSV 文件。")
    else:
        try:
            if state_path.exists():
                state_path.unlink()
        except OSError:
            pass

    finished_at = now_iso()
    duration_ms = int((time.perf_counter() - started_ts) * 1000)
    stats["total"] = len(results)
    metrics = _make_metrics(stats, results, duration_ms, cancelled)
    results.sort(key=lambda item: item.index)
    log(
        "info",
        f"任务结束：共 {stats['total']} 个 URL，成功 {stats['success']}，"
        f"失败 {stats['failed']}，跳过 {stats['skipped']}，重复 {stats.get('duplicates', 0)}，"
        f"用时 {duration_ms / 1000:.1f}s。",
    )
    log("info", f"反馈与问题：{FEEDBACK_URL}（诊断日志见输出目录的 *.audit.jsonl）")
    if options.contact:
        log("info", f"本次任务联系人：{options.contact}")
    return CrawlReport(
        results=results,
        stats=stats,
        metrics=metrics,
        started_at=started_at,
        finished_at=finished_at,
        cancelled=cancelled,
        options=options.public_dict(),
        checkpoint_path=str(state_path),
        audit=audit,
        requirement=requirement,
    )


# ---------------------------------------------------------------------------
# 输出
# ---------------------------------------------------------------------------
def summarize_result(result: dict[str, Any]) -> dict[str, Any]:
    """去掉正文/结构化数据，用于网页列表。"""
    return {
        key: value
        for key, value in result.items()
        if key not in ("content", "data", "ai_raw")
    }


def _output_fields(options: dict[str, Any] | None) -> list[str]:
    requested = (options or {}).get("output_fields") or []
    if isinstance(requested, str):
        requested = [item.strip() for item in requested.split(",") if item.strip()]
    selected = [field for field in requested if field in OUTPUT_FIELD_NAMES]
    return selected or list(OUTPUT_FIELD_NAMES)


_CN_DIGITS = "零一二三四五六七八九"
_CN_UNITS = {"十": 10, "百": 100, "千": 1000}
_CN_DIGIT_MAP = {char: index for index, char in enumerate(_CN_DIGITS)}
_CN_DIGIT_MAP["两"] = 2
_OUTPUT_STEM_PATTERN = re.compile(
    r"^第([零一二三四五六七八九十百千两\d]+)次抓取\.(?:json|csv|audit\.jsonl)$"
)
_OUTPUT_STEM_LOCK = threading.Lock()


def _to_chinese_number(number: int) -> str:
    """把 1–9999 转成“一、二……十、百”形式；更大时回退为阿拉伯数字。"""
    if number <= 0:
        return "零"
    if number > 9999:
        return str(number)
    parts: list[str] = []
    zero_pending = False
    for power in range(3, -1, -1):
        digit = (number // (10**power)) % 10
        if digit:
            if zero_pending and parts:
                parts.append("零")
            parts.append(_CN_DIGITS[digit])
            if power:
                parts.append({3: "千", 2: "百", 1: "十"}[power])
            zero_pending = False
        elif parts:
            zero_pending = True
    text = "".join(parts)
    if text.startswith("一十"):
        text = "十" + text[2:]
    return text


def _from_chinese_number(text: str) -> int:
    """解析“十二、一百零三”等中文数字；无法解析时返回 0。"""
    if text.isdigit():
        return int(text)
    total = 0
    current = 0
    for char in text:
        if char in _CN_DIGIT_MAP:
            current = _CN_DIGIT_MAP[char]
        elif char in _CN_UNITS:
            unit = _CN_UNITS[char]
            total += (current or 1) * unit
            current = 0
        else:
            return 0
    return total + current


def next_output_stem(output_dir: str | Path = DEFAULT_OUTPUT_DIR) -> str:
    """返回下一个“第 N 次抓取”文件名（不含扩展名）。"""
    output_path = Path(output_dir)
    highest = 0
    if output_path.is_dir():
        for entry in output_path.iterdir():
            if not entry.is_file():
                continue
            match = _OUTPUT_STEM_PATTERN.match(entry.name)
            if match:
                highest = max(highest, _from_chinese_number(match.group(1)))
    return f"第{_to_chinese_number(highest + 1)}次抓取"


def _reserve_output_stem(output_dir: str | Path) -> str:
    """在锁内抢占下一个编号，避免并发任务写出同名文件。"""
    output_path = Path(output_dir)
    output_path.mkdir(parents=True, exist_ok=True)
    with _OUTPUT_STEM_LOCK:
        for _ in range(1000):
            stem = next_output_stem(output_path)
            candidate = output_path / f"{stem}.json"
            try:
                with candidate.open("x", encoding="utf-8"):
                    pass
                return stem
            except FileExistsError:
                continue
    raise RuntimeError("无法分配输出文件名，请检查 output 目录。")


def save_results(
    results: list[dict[str, Any]],
    stats: dict[str, Any],
    options: dict[str, Any],
    output_dir: str | Path = DEFAULT_OUTPUT_DIR,
    stem: str | None = None,
    started_at: str = "",
    finished_at: str = "",
    cancelled: bool = False,
    metrics: dict[str, Any] | None = None,
    audit: list[dict[str, Any]] | None = None,
    requirement: dict[str, Any] | None = None,
) -> dict[str, str]:
    """把结果写成 JSON、CSV 和审计 JSONL，返回文件路径。"""
    output_path = Path(output_dir)
    output_path.mkdir(parents=True, exist_ok=True)
    stem = stem or _reserve_output_stem(output_path)
    json_path = output_path / f"{stem}.json"
    csv_path = output_path / f"{stem}.csv"
    audit_path = output_path / f"{stem}.audit.jsonl"

    fields_to_save = _output_fields(options)
    privacy_mode = bool((options or {}).get("privacy_mode", True))
    cleaned_results: list[dict[str, Any]] = []
    for result in results:
        output = dict(result)
        if privacy_mode:
            output["data"] = redact_sensitive(output.get("data"))
        cleaned_results.append({field: output.get(field, "") for field in fields_to_save})

    payload = {
        "generated_at": now_iso(),
        "started_at": started_at,
        "finished_at": finished_at,
        "cancelled": cancelled,
        "options": options,
        "stats": stats,
        "metrics": metrics or {},
        "requirement": requirement or {},
        "results": cleaned_results,
    }
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    with csv_path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(fields_to_save)
        for result in cleaned_results:
            row: list[Any] = []
            for field in fields_to_save:
                value = result.get(field, "")
                if field == "data" and value not in (None, ""):
                    value = json.dumps(value, ensure_ascii=False, default=str)
                elif isinstance(value, (dict, list)):
                    value = json.dumps(value, ensure_ascii=False, default=str)
                row.append(value)
            writer.writerow(row)

    if audit is not None:
        with audit_path.open("w", encoding="utf-8", newline="\n") as file:
            for record in audit:
                file.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
    else:
        audit_path = None  # type: ignore[assignment]

    return {
        "json": str(json_path),
        "csv": str(csv_path),
        **({"audit": str(audit_path)} if audit_path else {}),
    }


def save_report(report: CrawlReport, output_dir: str | Path = DEFAULT_OUTPUT_DIR, stem: str | None = None) -> dict[str, str]:
    return save_results(
        results=[result.to_dict() for result in report.results],
        stats=report.stats,
        options=report.options,
        output_dir=output_dir,
        stem=stem,
        started_at=report.started_at,
        finished_at=report.finished_at,
        cancelled=report.cancelled,
        metrics=report.metrics,
        audit=report.audit,
        requirement=report.requirement,
    )
