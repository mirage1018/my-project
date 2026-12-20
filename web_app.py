"""本地网页工作台（整合版）：爬虫工作台 + 文本处理智能体。

同一页面里切换两个工具：
  · 爬虫工作台：EasySpider URL → Crawl4AI 清洗 →（可选）ScrapeGraphAI 提取
  · 数据处理：课程设计2 的智能体文本处理与图表工作台（/text/，不需要 Tk 窗口）

只使用 Python 标准库做 HTTP 服务，不依赖 Flask / FastAPI。启动::

    python web_app.py
    python web_app.py --port 8080 --no-browser

服务只监听 127.0.0.1，任务和结果都保存在本机内存/``output/`` 目录中。
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import binascii
import json
import os
import re
import threading
import time
import traceback
import urllib.request
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import metadata
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlparse

import crawler_core as core

BASE_DIR = Path(__file__).resolve().parent
WEB_DIR = BASE_DIR / "web"
OUTPUT_DIR = BASE_DIR / core.DEFAULT_OUTPUT_DIR

MAX_URLS = 500
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
MAX_BODY_BYTES = 12 * 1024 * 1024
JOB_LIMIT = 30
PET_SCRIPTS = {"assets.js", "spine-canvas.js", "mesh-renderer.js", "pet.js", "pet-scale.js"}

TEXT_WEB_DIR = WEB_DIR / "text"
TEXT_UPLOAD_DIR = BASE_DIR / "test_output" / "web_uploads"
TEXT_UPLOAD_BYTES = 64 * 1024 * 1024
TEXT_UPLOAD_EXTS = {".csv", ".tsv", ".txt", ".md", ".json", ".jsonl", ".xlsx", ".xls", ".xlsm"}
TEXT_ASSET_TYPES = {
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".json": "application/json; charset=utf-8",
}

_TEXT_SERVICE: Any = None
_TEXT_LOCK = threading.Lock()


def _text_service() -> Any:
    """数据处理智能体服务按需加载（避免爬虫功能被数据处理依赖拖慢/拖垮）。"""
    global _TEXT_SERVICE
    with _TEXT_LOCK:
        if _TEXT_SERVICE is None:
            from text_service import TextService

            _TEXT_SERVICE = TextService()
        return _TEXT_SERVICE


# ---------------------------------------------------------------------------
# 任务
# ---------------------------------------------------------------------------
class Job:
    def __init__(self, urls: list[str], options: core.CrawlOptions):
        self.id = uuid.uuid4().hex[:10]
        self.urls = urls
        self.options = options
        self.public_options = options.public_dict()
        self.results: list[dict[str, Any]] = []
        self.logs: list[dict[str, Any]] = []
        self.audit: list[dict[str, Any]] = []
        self.log_seq = 0
        self.current_url = ""
        self.status = "queued"
        self.error = ""
        self.save_error = ""
        self.files: dict[str, str] = {}
        self.dry_run = bool(options.dry_run)
        self.total = len(urls)
        self.stats: dict[str, Any] = {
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
        self.metrics: dict[str, Any] = {}
        self.requirement: dict[str, Any] = {}
        self.rate = 0.0
        self.eta_ms = 0

        self.created_at = core.now_iso()
        self.created_ts = time.time()
        self.started_at = ""
        self.started_ts = 0.0
        self.finished_at = ""
        self.finished_ts = 0.0
        self.cancel_event = threading.Event()
        self.lock = threading.RLock()
        self.save_lock = threading.Lock()

    # ---- 事件 ----
    def emit(self, event: dict[str, Any]) -> None:
        event_type = event.get("type")
        with self.lock:
            if event_type == "log":
                self.log_seq += 1
                self.logs.append(
                    {
                        "seq": self.log_seq,
                        "time": str(event.get("time") or core.now_iso()),
                        "level": str(event.get("level") or "info"),
                        "message": str(event.get("message") or ""),
                    }
                )
                if len(self.logs) > 2000:
                    del self.logs[:500]
            elif event_type == "url_start":
                self.current_url = str(event.get("url") or "")
            elif event_type == "progress":
                self.total = int(event.get("total") or self.total)
                self.rate = float(event.get("rate") or 0)
                self.eta_ms = int(event.get("eta_ms") or 0)
                if isinstance(event.get("stats"), dict):
                    self.stats.update(event["stats"])
            elif event_type == "need":
                if isinstance(event.get("requirement"), dict):
                    self.requirement = dict(event["requirement"])
            elif event_type == "audit":
                if len(self.audit) < 10000:
                    self.audit.append(
                        {key: value for key, value in event.items() if key != "type"}
                    )
            elif event_type == "result":
                result = event.get("result")
                if isinstance(result, dict):
                    self.results.append(result)


    # ---- 查询 ----
    def progress(self) -> dict[str, Any]:
        with self.lock:
            results = list(self.results)
            stats = dict(self.stats)
            total = self.total
            rate = self.rate
            eta_ms = self.eta_ms
        return {
            "total": total,
            "done": len(results),
            "success": sum(1 for item in results if item.get("status") == "success"),
            "failed": sum(1 for item in results if item.get("status") == "failed"),
            "skipped": sum(1 for item in results if item.get("status") == "skipped"),
            "duplicates": int(stats.get("duplicates", 0)),
            "requests": int(stats.get("requests", 0)),
            "retries": int(stats.get("retries", 0)),
            "retry_success": int(stats.get("retry_success", 0)),
            "rate": round(float(rate), 3),
            "eta_ms": int(eta_ms),
        }


    def elapsed_ms(self) -> int:
        if not self.started_ts:
            return 0
        end = self.finished_ts or time.time()
        return int((end - self.started_ts) * 1000)

    def summary(self, since_log: int = 0) -> dict[str, Any]:
        with self.lock:
            results = [core.summarize_result(item) for item in self.results]
            logs = [dict(entry) for entry in self.logs if entry["seq"] > since_log]
            status = self.status
            error = self.error
            current_url = self.current_url
            save_error = self.save_error
            log_seq = self.log_seq
            metrics = dict(self.metrics)
            audit_count = len(self.audit)
            dry_run = self.dry_run
            requirement = dict(self.requirement)
            files = {fmt: bool(path) for fmt, path in self.files.items()} if self.results else {}
        return {
            "job_id": self.id,
            "status": status,
            "error": error,
            "save_error": save_error,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "elapsed_ms": self.elapsed_ms(),
            "current_url": current_url,
            "progress": self.progress(),
            "metrics": metrics,
            "audit_count": audit_count,
            "dry_run": dry_run,
            "requirement": requirement,
            "results": results,
            "logs": logs,
            "log_seq": log_seq,
            "files": files,
            "ai_enabled": bool(self.public_options.get("ai_extract")),
        }


    def detail(self, index: int) -> dict[str, Any] | None:
        with self.lock:
            for result in self.results:
                if result.get("index") == index:
                    return dict(result)
        return None

    # ---- 保存 ----
    def save_files(self) -> None:
        if self.dry_run:
            return
        with self.save_lock:
            if self.files:
                return
            with self.lock:
                results = [dict(item) for item in self.results]
                stats = dict(self.stats)
                metrics = dict(self.metrics)
                audit = [dict(item) for item in self.audit]
                requirement = dict(self.requirement)
            successful = self.status == "done" and int(stats.get("success") or 0) > 0
            stem = None if successful else f"crawl_{self.id}"
            try:
                self.files = core.save_results(
                    results=results,
                    stats=stats,
                    options=self.public_options,
                    output_dir=OUTPUT_DIR,
                    stem=stem,
                    started_at=self.started_at,
                    finished_at=self.finished_at or core.now_iso(),
                    cancelled=self.status == "cancelled",
                    metrics=metrics,
                    audit=audit,
                    requirement=requirement,
                )
                if self.files:
                    names = " / ".join(Path(path).name for path in self.files.values())
                    self.emit({"type": "log", "level": "info", "message": f"结果文件：{names}"})
            except Exception as exc:  # 磁盘权限 / 路径异常
                self.save_error = str(exc)
                self.emit({"type": "log", "level": "error", "message": f"保存结果失败：{exc}"})


    # ---- 执行 ----
    def run(self) -> None:
        with self.lock:
            if self.status == "queued":
                self.status = "running"
        self.started_at = core.now_iso()
        self.started_ts = time.time()
        self.emit(
            {
                "type": "log",
                "level": "info",
                "message": (
                    f"任务启动：{len(self.urls)} 个 URL，robots.txt "
                    f"{'开启' if self.options.check_robots else '关闭'}，"
                    f"并发 {self.options.concurrency}，间隔 {self.options.delay:g}s，"
                    f"最多 {self.options.max_pages} 页，解析 {self.options.parser_mode}，"
                    f"本地模型 {'开启 (' + self.options.ollama_model + ')' if self.options.ai_extract else '关闭'}"
                    f"{'（预览模式）' if self.dry_run else ''}。"
                ),
            }
        )

        try:
            report = asyncio.run(
                core.crawl_all(self.urls, self.options, on_event=self.emit, cancel_event=self.cancel_event)
            )
            with self.lock:
                self.status = "cancelled" if report.cancelled else "done"
                self.stats = dict(report.stats)
                self.metrics = dict(report.metrics or {})
                self.audit = list(report.audit or self.audit)
                self.requirement = dict(report.requirement or self.requirement)
                self.total = len(report.results)
        except Exception as exc:
            with self.lock:
                self.status = "error"
            self.error = str(exc)
            self.emit({"type": "log", "level": "error", "message": f"任务失败：{exc}"})
            self.emit(
                {
                    "type": "log",
                    "level": "info",
                    "message": f"反馈与问题：{core.FEEDBACK_URL}；如已保存，请附 output/ 中的审计 JSONL。",
                }
            )
            if not isinstance(exc, core.ConfigError):
                traceback.print_exc()
        finally:
            # 任务不再需要 API Key，避免长时间驻留内存
            self.options.api_key = None
            self.finished_at = core.now_iso()
            self.finished_ts = time.time()
            self.save_files()
            if self.dry_run:
                message = "预览完成：未写入正式 JSON/CSV/审计文件。"
            elif self.status == "done":
                message = "任务完成，结果已保存到 output/ 目录。"
            elif self.status == "cancelled":
                message = "任务已取消，已保存已完成部分的结果。"
            elif self.status == "error":
                message = "任务异常结束，已保存已完成部分的结果（如果有）。"
            else:
                message = "任务结束。"
            self.emit({"type": "log", "level": "info", "message": message})



class JobManager:
    def __init__(self, limit: int = JOB_LIMIT):
        self.limit = limit
        self.jobs: dict[str, Job] = {}
        self.lock = threading.Lock()

    def create(self, urls: list[str], options: core.CrawlOptions) -> Job:
        job = Job(urls, options)
        with self.lock:
            self.jobs[job.id] = job
            self._cleanup_locked()
        threading.Thread(target=job.run, name=f"crawl-{job.id}", daemon=True).start()
        return job

    def get(self, job_id: str) -> Job | None:
        with self.lock:
            return self.jobs.get(job_id)

    def _cleanup_locked(self) -> None:
        if len(self.jobs) <= self.limit:
            return
        finished = [job for job in self.jobs.values() if job.status in ("done", "error", "cancelled")]
        finished.sort(key=lambda job: job.created_ts)
        while len(self.jobs) > self.limit and finished:
            old = finished.pop(0)
            self.jobs.pop(old.id, None)


JOBS = JobManager()


# ---------------------------------------------------------------------------
# 参数校验
# ---------------------------------------------------------------------------
def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on", "是")
    return default


def _int_field(value: Any, default: int, low: int, high: int, label: str) -> int:
    """缺失/空值用默认值；显式传入非法数字必须报错，而不是静默夹取。"""
    if value is None or (isinstance(value, str) and not value.strip()):
        return default
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} 必须是整数。") from exc
    if number < low or number > high:
        raise ValueError(f"{label} 必须在 {low} 到 {high} 之间。")
    return number


def _float_field(value: Any, default: float, low: float, high: float, label: str) -> float:
    if value is None or (isinstance(value, str) and not value.strip()):
        return default
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} 必须是数字。") from exc
    if number < low or number > high:
        raise ValueError(f"{label} 必须在 {low:g} 到 {high:g} 之间。")
    return number


def _clean_text(value: Any, limit: int = 200) -> str:
    return re.sub(r"[\r\n]+", " ", str(value or "")).strip()[:limit]


def _csv_tuple(value: Any, limit: int = 20) -> tuple[str, ...]:
    if isinstance(value, str):
        raw = value.replace("，", ",").split(",")
    elif isinstance(value, list):
        raw = value
    else:
        raw = []
    cleaned = [str(item).strip()[:200] for item in raw if str(item).strip()]
    return tuple(dict.fromkeys(cleaned))[:limit]


def _ollama_info() -> tuple[bool, list[str], str]:
    """读取本机 Ollama 模型列表；失败时返回空列表，不阻塞页面。"""
    base = core.DEFAULT_OLLAMA_BASE_URL.rstrip("/")
    if base.endswith("/v1"):
        base = base[:-3]
    try:
        request = urllib.request.Request(
            f"{base}/api/tags",
            headers={"Accept": "application/json", "User-Agent": "CrawlerUI/1.0"},
        )
        with urllib.request.urlopen(request, timeout=1.5) as response:
            payload = json.loads(response.read().decode("utf-8"))
        models = sorted(
            str(item.get("name") or "").strip()
            for item in (payload.get("models") or [])
            if isinstance(item, dict) and str(item.get("name") or "").strip()
        )
        default = core.DEFAULT_OLLAMA_MODEL if core.DEFAULT_OLLAMA_MODEL in models else (models[0] if models else "")
        return bool(models), models, default
    except Exception:
        return False, [], ""


def parse_options(data: Any) -> core.CrawlOptions:
    raw = data if isinstance(data, dict) else {}

    user_agent = _clean_text(raw.get("user_agent"), 200) or core.DEFAULT_USER_AGENT
    robots_on_error = str(raw.get("robots_on_error") or "skip").strip().lower()
    if robots_on_error not in ("skip", "allow"):
        robots_on_error = "skip"

    base_url = _clean_text(raw.get("base_url"), 500)
    api_key = _clean_text(raw.get("api_key"), 500) or None
    model = _clean_text(raw.get("model"), 200) or core.DEFAULT_MODEL
    model_provider = str(raw.get("model_provider") or "ollama").strip().lower()
    ollama_model = _clean_text(raw.get("ollama_model"), 200) or core.DEFAULT_OLLAMA_MODEL
    prompt = _clean_text(raw.get("prompt"), 4000) or core.DEFAULT_EXTRACTION_PROMPT
    user_need = str(raw.get("user_need") or "").strip()[:4000]
    parser_mode = str(raw.get("parser") or "stable").strip().lower()
    if parser_mode not in core.PARSER_MODES:
        raise ValueError("解析模式只能是 stable、beta 或 gray。")

    return core.CrawlOptions(
        user_agent=user_agent,
        check_robots=_as_bool(raw.get("check_robots"), True),
        robots_on_error=robots_on_error,
        page_timeout=_int_field(raw.get("page_timeout"), core.DEFAULT_PAGE_TIMEOUT, 1, 300, "超时"),
        retries=_int_field(raw.get("retries"), core.DEFAULT_RETRIES, 0, 10, "重试次数"),
        delay=_float_field(raw.get("delay"), core.DEFAULT_DELAY, 0.0, 60.0, "间隔"),
        concurrency=_int_field(raw.get("concurrency"), core.DEFAULT_CONCURRENCY, 1, 10, "并发数"),
        max_pages=_int_field(raw.get("max_pages"), core.DEFAULT_MAX_PAGES, 1, 500, "最大页数"),
        max_depth=_int_field(raw.get("max_depth"), core.DEFAULT_MAX_DEPTH, 0, 10, "最大深度"),
        allowed_domains=_csv_tuple(raw.get("allowed_domains"), 20),
        follow_links=_as_bool(raw.get("follow_links"), False),
        ai_extract=_as_bool(raw.get("ai"), False) or bool(user_need),
        # 这三个字段只作为“拓展界面”演示保留，本地 Ollama 不会使用。
        api_key=api_key,
        base_url=base_url or None,
        model=model,
        model_provider=model_provider,
        ollama_model=ollama_model,
        prompt=prompt,
        user_need=user_need,
        dry_run=_as_bool(raw.get("dry_run"), False),
        preview_count=_int_field(raw.get("preview_count"), core.DEFAULT_PREVIEW_COUNT, 1, 100, "预览条数"),
        resume=_as_bool(raw.get("resume"), False),
        state_file=_clean_text(raw.get("state_file"), 500),
        parser_mode=parser_mode,
        gray_percent=_int_field(raw.get("gray_percent"), core.DEFAULT_GRAY_PERCENT, 0, 100, "灰度比例"),
        deduplicate=_as_bool(raw.get("deduplicate"), True),
        privacy_mode=_as_bool(raw.get("privacy"), True),
        output_fields=_csv_tuple(raw.get("output_fields"), 30),
        verify_ssl=not _as_bool(raw.get("insecure"), False),
        purpose=_clean_text(raw.get("purpose"), 200),
        contact=_clean_text(raw.get("contact"), 200),
    )



# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------
class CrawlerHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    # Windows 下 SO_REUSEADDR 会允许两个进程绑定同一端口，这里关闭以保证端口冲突可见
    allow_reuse_address = os.name != "nt"


class Handler(BaseHTTPRequestHandler):
    server_version = "CrawlerUI/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        pass

    # ---- 输出 ----
    def _send(
        self,
        status: int,
        body: bytes,
        content_type: str,
        extra_headers: dict[str, str] | None = None,
        cache: str = "no-store",
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, payload: Any) -> None:
        body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _error(self, status: int, message: str) -> None:
        self._json(status, {"error": message})

    def _serve_file(
        self,
        path: Path,
        content_type: str,
        download_name: str | None = None,
        cache: str = "no-store",
    ) -> None:
        if not path.is_file():
            self._error(404, "文件不存在。")
            return
        extra = {}
        if download_name:
            try:
                download_name.encode("ascii")
                fallback = download_name.replace('"', "_")
            except UnicodeEncodeError:
                fallback = f"crawl-output{Path(download_name).suffix}"
            extra["Content-Disposition"] = (
                f'attachment; filename="{fallback}"; '
                f"filename*=UTF-8''{quote(download_name)}"
            )
        self._send(200, path.read_bytes(), content_type, extra, cache=cache)

    # ---- 请求体 ----
    def _read_json(self) -> dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError as exc:
            self.close_connection = True
            raise ValueError("Content-Length 不合法。") from exc
        if length <= 0:
            raise ValueError("请求体为空。")
        if length > MAX_BODY_BYTES:
            self.close_connection = True
            raise ValueError("请求体过大。")
        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("请求体不是合法的 JSON。") from exc
        if not isinstance(payload, dict):
            raise ValueError("请求体 JSON 必须是对象。")
        return payload

    def _discard_body(self) -> None:
        """取消接口不解析请求体，但仍要读掉，避免污染 keep-alive 连接。"""
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self.close_connection = True
            return
        if length <= 0:
            return
        if length > MAX_BODY_BYTES:
            self.close_connection = True
            return
        self.rfile.read(length)

    # ---- 文本分析（课程设计2 的无窗口版本）----
    def _stream_text_events(self) -> None:
        """SSE：文本智能体状态一变就推一帧（聊天、日志、图表状态都走这里）。"""
        service = _text_service()
        session = service.session_obj
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        self.close_connection = True
        last = -1
        try:
            while not getattr(self.server, "stopping", False):
                state = service.state()
                if state["version"] != last:
                    last = state["version"]
                    payload = json.dumps(state, ensure_ascii=False, default=str)
                    self.wfile.write(f"data: {payload}\n\n".encode("utf-8"))
                    self.wfile.flush()
                if not session.wait_change(last, timeout=12.0):
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def _text_geo(self, query: dict[str, list[str]]) -> None:
        from text_tool import chart_web as text_web
        from text_tool import charts as text_charts

        if query.get("level") == ["city"]:
            province = (query.get("province") or [""])[0]
            adcode = text_charts.province_adcode(province)
            if not adcode:
                self._json(404, {"ok": False, "message": "没有这个省份的边界数据"})
                return
            target = Path(text_web.HERE) / "data" / "cities" / f"{adcode}.json"
            self._serve_file(target, "application/json; charset=utf-8")
            return
        self._serve_file(Path(text_web.GEO_PATH), "application/json; charset=utf-8")

    def _handle_text_post(self, path: str) -> None:
        try:
            service = _text_service()
            if path == "/text/api/action":
                payload = self._read_json()
                self._json(200, service.action(payload))
                return

            if path == "/text/api/upload":
                name = unquote(self.headers.get("X-Filename") or "upload.csv")
                name = os.path.basename(name).replace("\x00", "")
                ext = os.path.splitext(name)[1].lower()
                if ext not in TEXT_UPLOAD_EXTS:
                    raise ValueError(f"不支持的格式：{ext or '无扩展名'}")
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                except ValueError as exc:
                    self.close_connection = True
                    raise ValueError("Content-Length 不合法。") from exc
                if length <= 0:
                    raise ValueError("文件内容为空。")
                if length > TEXT_UPLOAD_BYTES:
                    self.close_connection = True
                    self._json(413, {"ok": False, "message": "文件太大（上限 64 MB）"})
                    return
                raw = self.rfile.read(length)
                TEXT_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
                safe = re.sub(r"[^\w\u4e00-\u9fa5.\-]+", "_", name) or "upload.csv"
                target = TEXT_UPLOAD_DIR / f"{time.strftime('%H%M%S')}_{safe}"
                target.write_bytes(raw)
                service.ingest(str(target))
                self._json(200, service.state())
                return

            if path == "/text/api/paste":
                from text_tool import chart_web as text_web

                payload = self._read_json()
                text = str(payload.get("text") or "")
                if not text.strip():
                    raise ValueError("没有粘贴内容")
                try:
                    target = text_web._save_pasted_table(text)
                except Exception as exc:
                    raise ValueError(f"解析表格失败：{exc}") from exc
                service.ingest(str(target))
                self._json(200, service.state())
                return

            if path == "/text/api/table":
                from text_tool import chart_web as text_web

                payload = self._read_json()
                columns = payload.get("columns") or []
                rows = payload.get("rows") or []
                if not columns or not rows:
                    raise ValueError("表格为空")
                try:
                    target = text_web._save_table(columns, rows)
                except Exception as exc:
                    raise ValueError(f"保存表格失败：{exc}") from exc
                service.ingest(str(target))
                self._json(200, service.state())
                return

            self._json(404, {"ok": False, "message": "接口不存在。"})
        except ValueError as exc:
            self._json(400, {"ok": False, "message": str(exc)})
        except Exception:
            traceback.print_exc()
            self._json(500, {"ok": False, "message": "服务器内部错误，请查看终端输出。"})

    # ---- GET ----
    def do_GET(self) -> None:  # noqa: N802
        try:
            parsed = urlparse(self.path)
            path = unquote(parsed.path)

            if path in ("/", "/index.html"):
                self._serve_file(WEB_DIR / "index.html", "text/html; charset=utf-8")
                return
            if path == "/style.css":
                self._serve_file(WEB_DIR / "style.css", "text/css; charset=utf-8", cache="no-cache")
                return
            if path == "/app.js":
                self._serve_file(WEB_DIR / "app.js", "text/javascript; charset=utf-8", cache="no-cache")
                return
            if path == "/favicon.svg":
                self._serve_file(WEB_DIR / "favicon.svg", "image/svg+xml", cache="max-age=86400")
                return
            if path.startswith("/pet/"):
                name = path[len("/pet/"):]
                if name in PET_SCRIPTS:
                    self._serve_file(
                        WEB_DIR / "pet" / name,
                        "text/javascript; charset=utf-8",
                        cache="no-cache",
                    )
                    return

            # ---- 数据处理：页面与接口 ----
            if path == "/text":
                self.send_response(302)
                self.send_header("Location", "/text/")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if path == "/text/":
                self._serve_file(TEXT_WEB_DIR / "index.html", "text/html; charset=utf-8")
                return
            if path == "/text/style.css":
                self._serve_file(
                    TEXT_WEB_DIR / "style.css", "text/css; charset=utf-8", cache="no-cache"
                )
                return
            if path == "/text/app.js":
                self._serve_file(
                    TEXT_WEB_DIR / "app.js", "text/javascript; charset=utf-8", cache="no-cache"
                )
                return
            if path.startswith("/text/assets/"):
                name = os.path.basename(path)
                content_type = TEXT_ASSET_TYPES.get(
                    os.path.splitext(name)[1].lower(), "application/octet-stream"
                )
                self._serve_file(TEXT_WEB_DIR / "assets" / name, content_type, cache="no-cache")
                return
            if path == "/text/api/state":
                self._json(200, _text_service().state())
                return
            if path == "/text/api/events":
                self._stream_text_events()
                return
            if path == "/text/api/geo":
                self._text_geo(parse_qs(parsed.query))
                return

            parts = [part for part in path.strip("/").split("/") if part]
            if parts == ["api", "health"]:
                ollama_available, ollama_models, ollama_default = _ollama_info()
                self._json(
                    200,
                    {
                        "ok": True,
                        "crawl4ai": _package_version("crawl4ai"),
                        "scrapegraphai": _package_version("scrapegraphai"),
                        "has_env_key": bool(os.getenv("OPENAI_API_KEY")),
                        "default_model": ollama_default or core.DEFAULT_OLLAMA_MODEL,
                        "model_provider": "ollama",
                        "ollama_available": ollama_available,
                        "ollama_models": ollama_models,
                        "ollama_default": ollama_default,
                        "ollama_base_url": core.DEFAULT_OLLAMA_BASE_URL,
                        "time": core.now_iso(),
                    },
                )
                return

            if len(parts) >= 3 and parts[:2] == ["api", "jobs"]:
                job = JOBS.get(parts[2])
                if job is None:
                    self._error(404, "任务不存在或已被清理。")
                    return

                if len(parts) == 3:
                    query = parse_qs(parsed.query)
                    try:
                        since = int((query.get("since") or ["0"])[0])
                    except ValueError as exc:
                        raise ValueError("since 必须是整数。") from exc
                    self._json(200, job.summary(max(0, since)))
                    return

                if len(parts) == 5 and parts[3] == "results":
                    try:
                        index = int(parts[4])
                    except ValueError as exc:
                        raise ValueError("结果序号必须是整数。") from exc
                    detail = job.detail(index)
                    if detail is None:
                        self._error(404, "结果不存在。")
                        return
                    self._json(200, detail)
                    return

                if len(parts) == 4 and parts[3] == "download":
                    fmt = (parse_qs(parsed.query).get("format") or ["json"])[0].strip().lower()
                    if fmt not in ("json", "csv", "audit"):
                        raise ValueError("format 只能是 json、csv 或 audit。")
                    if job.status in ("queued", "running", "cancelling"):
                        self._error(409, "任务仍在运行，完成后才能下载。")
                        return
                    if not job.files:
                        job.save_files()
                    file_path = job.files.get(fmt)
                    if not file_path or not Path(file_path).is_file():
                        self._error(404, "结果文件尚未生成。")
                        return
                    content_type = {
                        "json": "application/json; charset=utf-8",
                        "csv": "text/csv; charset=utf-8",
                        "audit": "application/x-ndjson; charset=utf-8",
                    }[fmt]
                    self._serve_file(Path(file_path), content_type, download_name=Path(file_path).name)
                    return


            self._error(404, "页面不存在。")
        except ValueError as exc:
            self._error(400, str(exc))
        except Exception:
            traceback.print_exc()
            self._error(500, "服务器内部错误，请查看终端输出。")

    # ---- POST ----
    def do_POST(self) -> None:  # noqa: N802
        try:
            path = unquote(urlparse(self.path).path)

            if path.startswith("/text/api/"):
                self._handle_text_post(path)
                return

            if path == "/api/parse-file":
                payload = self._read_json()
                filename = str(payload.get("filename") or "upload.csv")[:200]
                encoded = payload.get("b64")
                if not isinstance(encoded, str) or not encoded:
                    raise ValueError("缺少文件内容。")
                try:
                    raw = base64.b64decode(encoded, validate=True)
                except (binascii.Error, ValueError) as exc:
                    raise ValueError("文件内容不是合法的 base64。") from exc
                if len(raw) > MAX_UPLOAD_BYTES:
                    raise ValueError("文件不能超过 10 MB。")
                try:
                    urls = core.load_urls_from_bytes(raw, filename)
                except json.JSONDecodeError as exc:
                    raise ValueError(f"JSON 解析失败：第 {exc.lineno} 行第 {exc.colno} 列。") from exc
                except ValueError as exc:
                    raise ValueError(str(exc)) from exc
                if not urls:
                    raise ValueError("文件中没有识别到 URL。")
                self._json(200, {"urls": urls, "count": len(urls), "filename": filename})
                return

            if path == "/api/jobs":
                payload = self._read_json()
                urls_raw = payload.get("urls")
                if not isinstance(urls_raw, list):
                    raise ValueError("urls 必须是数组。")
                urls = core.normalize_urls([item for item in urls_raw if isinstance(item, str)])
                options = parse_options(payload.get("options") or {})
                if not urls and not options.resume:
                    raise ValueError("请至少提供一个有效的 http/https URL；从断点继续时可留空。")
                if len(urls) > MAX_URLS:
                    raise ValueError(f"一次最多抓取 {MAX_URLS} 个 URL。")

                try:
                    core.raise_for_options(options, None if options.resume else urls, OUTPUT_DIR)
                except core.ConfigError as exc:
                    raise ValueError(str(exc)) from exc

                job = JOBS.create(urls, options)
                self._json(201, {"job_id": job.id, "total": min(len(urls), options.max_pages)})
                return


            parts = [part for part in path.strip("/").split("/") if part]
            if len(parts) == 4 and parts[:2] == ["api", "jobs"] and parts[3] == "cancel":
                self._discard_body()
                job = JOBS.get(parts[2])
                if job is None:
                    self._error(404, "任务不存在或已被清理。")
                    return
                if job.status in ("done", "error", "cancelled"):
                    raise ValueError("任务已经结束，无法取消。")
                job.cancel_event.set()
                with job.lock:
                    if job.status in ("queued", "running"):
                        job.status = "cancelling"
                job.emit({"type": "log", "level": "warn", "message": "收到取消请求，当前页面处理完后停止。"})
                self._json(200, job.summary(0))
                return

            self._error(404, "接口不存在。")
        except ValueError as exc:
            self._error(400, str(exc))
        except Exception:
            traceback.print_exc()
            self._error(500, "服务器内部错误，请查看终端输出。")


def _package_version(name: str) -> str | None:
    try:
        return metadata.version(name)
    except Exception:
        return None


# ---------------------------------------------------------------------------
# 启动
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="简易爬虫网页操作界面（本地）")
    parser.add_argument("--port", type=int, default=8000, help="监听端口（默认 8000）")
    parser.add_argument("--no-browser", action="store_true", help="启动后不自动打开浏览器")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    if not (WEB_DIR / "index.html").is_file():
        print(f"[错误] 未找到前端文件：{WEB_DIR / 'index.html'}")
        return 1

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    try:
        server = CrawlerHTTPServer(("127.0.0.1", args.port), Handler)
    except OSError as exc:
        print(f"[错误] 端口 {args.port} 无法监听：{exc}")
        print("       可以换一个端口，例如：python web_app.py --port 8080")
        return 1
    server.stopping = False  # type: ignore[attr-defined]

    url = f"http://127.0.0.1:{args.port}/"
    print("=" * 58)
    print("  本地网页工作台（爬虫工作台 + 数据处理智能体）")
    print(f"  地址：{url}")
    print(f"  数据处理：{url}text/")
    print(f"  爬虫结果目录：{OUTPUT_DIR}")
    print("  按 Ctrl+C 停止服务")
    print("=" * 58)

    if not args.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever(poll_interval=0.3)
    except KeyboardInterrupt:
        print("\n服务已停止。")
    finally:
        server.stopping = True  # type: ignore[attr-defined]
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
