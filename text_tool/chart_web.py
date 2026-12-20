"""本地图表工作台：127.0.0.1 随机端口的 HTTP 服务 + 图表会话状态。

设计目标：
* 完全离线：页面、ECharts、Plotly、中国地图 GeoJSON 都是本地文件；
* 端口自动选择（0 → 系统分配），界面上不出现端口选择；
* 网页只读状态、发动作，真正的数据分析和选图仍然在 Python 里完成；
* 与 Tk 主窗口解耦：Tk 只负责把 ``PipelineResult`` 灌进会话，并在收到
  “上传/粘贴/改表”请求时调度一次处理。
"""

from __future__ import annotations

import io
import json
import math
import os
import re
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import charts, chart_spec

HERE = os.path.dirname(os.path.abspath(__file__))
WEB_DIR = os.path.join(os.path.dirname(HERE), "web")
GEO_PATH = os.path.join(HERE, "data", "china_provinces.json")
UPLOAD_DIR_NAME = "web_uploads"
ALLOWED_EXT = {".csv", ".tsv", ".txt", ".md", ".json", ".jsonl",
               ".xlsx", ".xls", ".xlsm"}
MAX_BODY = 64 * 1024 * 1024


def _brief(value, limit: int = 80) -> str:
    text = str(value if value is not None else "").replace("\n", " ").strip()
    return text if len(text) <= limit else text[:limit] + "…"


def _preview(frame, columns: int = 12, rows: int = 80) -> dict:
    if frame is None or getattr(frame, "empty", True):
        return {"columns": [], "rows": []}
    cols = [str(c) for c in list(frame.columns)[:columns]]
    data = []
    for _, row in frame.head(rows).iterrows():
        data.append([_brief(row[c], 40) for c in cols])
    return {"columns": cols, "rows": data}


class ChartSession:
    """保存一次分析结果，并按需生成网页状态（不依赖 Tk）。"""

    def __init__(self):
        self.lock = threading.RLock()
        self.changed = threading.Condition(self.lock)
        self.version = 0
        self.result = None
        self.params: dict = {}
        self.kind = ""
        self.highlight = ""
        self.extra_note = ""
        self.running = False
        self.status_text = "还没有载入数据"
        self.history: list[dict] = []
        self.server_url = ""
        self.mode = "normal"          # normal | pro
        self.drill = ""               # 下钻到的省份简称
        self.drill_adcode = ""

    def _touch(self):
        """版本号 +1 并唤醒所有 SSE 客户端。"""
        self.version += 1
        self.changed.notify_all()

    # ------------------------------------------------------------------
    def load(self, result, params: dict | None = None):
        with self.lock:
            self.result = result
            self.params = dict(params or {})
            info = getattr(result, "chart", None) or {}
            self.kind = info.get("kind") or ""
            self.highlight = info.get("highlight") or ""
            self.extra_note = ""
            self.drill = ""
            self.drill_adcode = ""
            self.running = False
            name = os.path.basename(getattr(result.dataset, "path", "") or "")
            rows = len(result.dataset.frame) if result.dataset is not None else 0
            self.status_text = f"已载入 {name or '数据'} · {rows} 行"
            title = f"分析 {name}" if name else "文本处理"
            self.history.insert(0, {"title": title, "time": time.strftime("%H:%M:%S")})
            self.history = self.history[:8]
            self._touch()

    def set_running(self, text: str):
        with self.lock:
            self.running = True
            self.status_text = text
            self._touch()

    # ------------------------------------------------------------------
    def _drill_available(self, province: str) -> bool:
        if self.result is None or not province:
            return False
        profile = getattr(self.result, "profile", {}) or {}
        frame = self.result.dataset.frame if self.result.dataset is not None else None
        if frame is None or not charts.province_adcode(province):
            return False
        cities, _label = charts.city_values(frame, profile, province)
        return len(cities) >= 2

    def wait_change(self, since: int, timeout: float = 15.0) -> bool:
        """SSE 用：版本变了返回 True，超时返回 False。"""
        with self.changed:
            if self.version != since:
                return True
            return self.changed.wait(timeout)

    # ------------------------------------------------------------------
    def _allowed(self) -> list[str]:
        profile = getattr(self.result, "profile", {}) or {}
        allowed = [k for k in charts.CHART_KINDS if charts.kind_allowed(k, profile)]
        return allowed

    def _tier_detail(self, label: str) -> dict:
        result = self.result
        if result is None or not label:
            return {"text": "", "records": []}
        profile = result.profile or {}
        frame = result.dataset.frame if result.dataset is not None else None
        rows = charts.tier_record(frame, label, profile, limit=10)
        if rows is None or getattr(rows, "empty", True):
            return {"text": f"【{label}】没有可展示的记录。", "records": []}
        cols = charts.detail_columns(frame, 5)
        total = len(rows)
        lines = [f"【{label}】{total} 条，下面是其中最典型的 {min(total, 10)} 条："]
        records = []
        for index, (_, row) in enumerate(rows.head(10).iterrows(), 1):
            cells = [f"{c}：{_brief(row.get(c), 42)}" for c in cols if str(row.get(c, "")) != ""]
            head = _brief(row.get(cols[0], ""), 48) if cols else f"记录 {index}"
            lines.append(f"{index}. {head}")
            if len(cells) > 1:
                lines.append("   " + "；".join(cells[1:3]))
            records.append({"title": f"{index}. {head}",
                            "lines": cells[1:4]})
        return {"text": "\n".join(lines), "records": records}

    # ------------------------------------------------------------------
    def state(self) -> dict:
        with self.lock:
            result = self.result
            if result is None:
                return {
                    "ok": True,
                    "version": self.version,
                    "empty": True,
                    "mode": self.mode,
                    "status": {"text": self.status_text, "running": self.running},
                    "history": self.history,
                }
            profile = result.profile or {}
            frame = result.dataset.frame if result.dataset is not None else None
            freq_rows = []
            if getattr(result, "freq_df", None) is not None and not result.freq_df.empty:
                freq_rows = list(zip(result.freq_df["word"], result.freq_df["count"]))
            info = dict(getattr(result, "chart", None) or {})
            kind = self.kind if self.kind in charts.CHART_KINDS else info.get("kind", "bar")
            allowed = self._allowed()
            if kind not in allowed and allowed:
                kind = allowed[0]
            scores = charts.chart_match_scores(profile)
            score_by_kind = {item["kind"]: item for item in scores}
            match = score_by_kind.get(kind) or {
                "kind": kind, "percent": 0, "reason": "",
            }
            original_kind = str(info.get("kind") or "")
            reason = info.get("reason") or ""
            if original_kind and original_kind != kind:
                reason = (f"已切换为「{charts.KIND_NAMES.get(kind, kind)}」，"
                          f"与当前数据匹配度 {match.get('percent', 0)}%")
            title = info.get("title") or ""
            subtitle = info.get("subtitle") or ""
            spec = chart_spec.build_spec(
                kind, profile, frame, freq_rows, result.texts or [],
                title=title, subtitle=subtitle, highlight=self.highlight or None,
                drill=({"province": self.drill, "adcode": self.drill_adcode}
                       if self.drill else None),
            )
            tiers = []
            if kind == "tier":
                tiers = [{"label": r["label"], "count": r["count"],
                          "share": round(r["share"] * 100, 1)}
                         for r in charts.tier_table(frame, profile)]
            detail = {"text": "", "records": []}
            if kind == "tier" and self.highlight:
                detail = self._tier_detail(self.highlight)
            paths = getattr(result, "paths", {}) or {}
            files = [{"key": str(k), "name": os.path.basename(str(v)),
                      "path": str(v)} for k, v in paths.items()]
            if getattr(result, "ai_report_path", None):
                files.append({"key": "ai_report",
                              "name": os.path.basename(result.ai_report_path),
                              "path": result.ai_report_path})
            dataset = result.dataset
            rows = len(frame) if frame is not None else 0
            score_col = info.get("tier_column") or ""
            return {
                "ok": True,
                "version": self.version,
                "empty": False,
                "status": {"text": self.status_text, "running": self.running},
                "dataset": {
                    "name": os.path.basename(getattr(dataset, "path", "") or ""),
                    "rows": rows,
                    "columns": len(frame.columns) if frame is not None else 0,
                    "text_col": getattr(dataset, "text_col", None),
                    "kind": getattr(dataset, "kind", ""),
                    "editable": rows <= 80,
                    "preview": _preview(frame),
                    "text_preview": [str(t)[:300] for t in (result.texts or [])[:3]],
                },
                "chart": spec,
                "mode": self.mode,
                "drill": spec["echarts"].get("_drill"),
                "drillable": spec["echarts"].get("_drillable") or {},
                "info": {
                    "reason": reason,
                    "data_type": info.get("data_type_name") or info.get("data_type") or "",
                    "source": info.get("source") or "",
                    "note": spec.get("note") or self.extra_note or "",
                    "score_column": score_col,
                },
                "chart_scores": scores,
                "match": {
                    "kind": kind,
                    "percent": int(match.get("percent") or 0),
                    "reason": match.get("reason") or "",
                },
                "tiers": tiers,
                "highlight": self.highlight,
                "detail": detail,
                "files": files,
                "params": {
                    "algo": self.params.get("algo", ""),
                    "topk": self.params.get("topk", ""),
                    "fast": bool(self.params.get("fast")),
                    "chart": self.params.get("chart", "auto"),
                },
                "options": chart_spec.chart_options(),
                "allowed": allowed,
                "history": self.history,
                "output_dir": os.path.dirname(str(paths.get("analysis", ""))) if paths else "",
            }

    # ------------------------------------------------------------------
    def action(self, payload: dict) -> dict:
        action = str(payload.get("action") or "")
        with self.lock:
            if action == "kind":
                kind = str(payload.get("kind") or "")
                if kind in self._allowed():
                    self.kind = kind
                    self.highlight = ""
                    self.drill = ""
                    self.drill_adcode = ""
                    self._touch()
            elif action == "tier":
                self.highlight = str(payload.get("label") or "")
                self._touch()
            elif action == "mode":
                mode = "pro" if str(payload.get("mode")) == "pro" else "normal"
                self.mode = mode
                if mode != "pro":
                    self.drill = ""
                    self.drill_adcode = ""
                self._touch()
            elif action == "drill":
                province = str(payload.get("province") or "")
                if self.mode == "pro" and self._drill_available(province):
                    self.drill = province
                    self.drill_adcode = charts.province_adcode(province)
                    self.extra_note = ""
                else:
                    self.extra_note = f"「{province}」没有可下钻的城市数据"
                self._touch()
            elif action == "drill_back":
                self.drill = ""
                self.drill_adcode = ""
                self.extra_note = ""
                self._touch()
            elif action == "refresh":
                self._touch()
            elif action == "clear_tier":
                self.highlight = ""
                self._touch()
        return self.state()


class _Handler(BaseHTTPRequestHandler):
    server_version = "TextChart/1.0"

    def log_message(self, fmt, *args):  # 静默：本地页面不需要控制台刷日志
        pass

    # ------------------------------------------------------------------
    def _send(self, code: int, body: bytes, content_type: str,
              extra: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store, max-age=0")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, data, code: int = 200):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self._send(code, body, "application/json; charset=utf-8")

    def _file(self, path: str, content_type: str):
        try:
            with open(path, "rb") as fh:
                body = fh.read()
        except OSError:
            self._send(404, b"not found", "text/plain; charset=utf-8")
            return
        self._send(200, body, content_type)

    # ------------------------------------------------------------------
    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)
        if path in ("/", "/index.html"):
            self._file(os.path.join(WEB_DIR, "index.html"), "text/html; charset=utf-8")
            return
        if path == "/api/state":
            self._json(self.server.session.state())
            return
        if path == "/api/events":
            self._stream_events()
            return
        if path == "/api/geo":
            if query.get("level") == ["city"]:
                province = (query.get("province") or [""])[0]
                adcode = charts.province_adcode(province)
                if not adcode:
                    self._json({"ok": False, "message": "没有这个省份的边界数据"}, 404)
                    return
                self._file(os.path.join(HERE, "data", "cities", f"{adcode}.json"),
                           "application/json; charset=utf-8")
                return
            self._file(GEO_PATH, "application/json; charset=utf-8")
            return
        if path.startswith("/assets/"):
            name = os.path.basename(path)
            content_type = {
                ".js": "application/javascript; charset=utf-8",
                ".css": "text/css; charset=utf-8",
                ".png": "image/png",
                ".svg": "image/svg+xml",
                ".json": "application/json; charset=utf-8",
            }.get(os.path.splitext(name)[1].lower(), "application/octet-stream")
            self._file(os.path.join(WEB_DIR, "assets", name), content_type)
            return
        self._send(404, b"not found", "text/plain; charset=utf-8")

    def _stream_events(self):
        """SSE：状态一变就推一帧，客户端不用轮询。"""
        session: ChartSession = self.server.session
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        self.close_connection = True
        last = -1
        try:
            while not self.server.stopping:
                state = session.state()
                if state["version"] != last:
                    last = state["version"]
                    payload = json.dumps(state, ensure_ascii=False)
                    self.wfile.write(f"data: {payload}\n\n".encode("utf-8"))
                    self.wfile.flush()
                if not session.wait_change(last, timeout=12.0):
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def do_POST(self):
        session: ChartSession = self.server.session
        path = urllib.parse.urlparse(self.path).path
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            self._json({"ok": False, "message": "文件太大（上限 64MB）"}, 413)
            return
        body = self.rfile.read(length) if length else b""
        if path == "/api/action":
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
            except (ValueError, UnicodeDecodeError):
                self._json({"ok": False, "message": "请求格式不正确"}, 400)
                return
            handler = self.server.action_handler
            if handler is not None:
                try:
                    handler(payload)
                except Exception as exc:
                    self._json({"ok": False, "message": str(exc)}, 500)
                    return
            self._json(session.action(payload))
            return
        if path == "/api/upload":
            name = urllib.parse.unquote(self.headers.get("X-Filename") or "upload.csv")
            name = os.path.basename(name).replace("\x00", "")
            ext = os.path.splitext(name)[1].lower()
            if ext not in ALLOWED_EXT:
                self._json({"ok": False, "message": f"不支持的格式：{ext}"}, 400)
                return
            upload_dir = os.path.join(os.path.dirname(HERE), "test_output", UPLOAD_DIR_NAME)
            os.makedirs(upload_dir, exist_ok=True)
            safe = re.sub(r"[^\w\u4e00-\u9fa5.\-]+", "_", name) or "upload.csv"
            target = os.path.join(upload_dir, f"{time.strftime('%H%M%S')}_{safe}")
            with open(target, "wb") as fh:
                fh.write(body)
            handler = self.server.upload_handler
            if handler is not None:
                handler(target)
            self._json({"ok": True, "path": target, "name": os.path.basename(target)})
            return
        if path == "/api/paste":
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
            except (ValueError, UnicodeDecodeError):
                self._json({"ok": False, "message": "请求格式不正确"}, 400)
                return
            text = str(payload.get("text") or "")
            if not text.strip():
                self._json({"ok": False, "message": "没有粘贴内容"}, 400)
                return
            try:
                target = _save_pasted_table(text)
            except Exception as exc:
                self._json({"ok": False, "message": f"解析表格失败：{exc}"}, 400)
                return
            handler = self.server.upload_handler
            if handler is not None:
                handler(target)
            self._json({"ok": True, "path": target})
            return
        if path == "/api/table":
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
            except (ValueError, UnicodeDecodeError):
                self._json({"ok": False, "message": "请求格式不正确"}, 400)
                return
            columns = payload.get("columns") or []
            rows = payload.get("rows") or []
            if not columns or not rows:
                self._json({"ok": False, "message": "表格为空"}, 400)
                return
            try:
                target = _save_table(columns, rows)
            except Exception as exc:
                self._json({"ok": False, "message": f"保存表格失败：{exc}"}, 400)
                return
            handler = self.server.upload_handler
            if handler is not None:
                handler(target)
            self._json({"ok": True, "path": target})
            return
        self._json({"ok": False, "message": "unknown api"}, 404)


def _save_pasted_table(text: str) -> str:
    import pandas as pd

    text = text.replace("\r\n", "\n").replace("\r", "\n").strip("\n")
    try:
        frame = pd.read_csv(io.StringIO(text), sep=None, engine="python")
        if frame.shape[1] <= 1:
            frame = pd.read_csv(io.StringIO(text), sep="\t")
    except Exception:
        frame = pd.read_csv(io.StringIO(text), sep="\t")
    return _write_frame(frame, "paste")


def _save_table(columns: list, rows: list) -> str:
    import pandas as pd

    frame = pd.DataFrame(rows, columns=[str(c) for c in columns])
    return _write_frame(frame, "table")


def _write_frame(frame, prefix: str) -> str:
    upload_dir = os.path.join(os.path.dirname(HERE), "test_output", UPLOAD_DIR_NAME)
    os.makedirs(upload_dir, exist_ok=True)
    target = os.path.join(upload_dir, f"{time.strftime('%H%M%S')}_{prefix}.csv")
    frame.to_csv(target, index=False, encoding="utf-8-sig")
    return target


class ChartServer:
    """把 HTTP 服务跑在后台线程里，端口由系统分配。"""

    def __init__(self, session: ChartSession | None = None):
        self.session = session or ChartSession()
        self.action_handler = None
        self.upload_handler = None
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------------
    @property
    def port(self) -> int:
        return self._httpd.server_address[1] if self._httpd else 0

    def url(self, path: str = "/") -> str:
        port = self.port
        return f"http://127.0.0.1:{port}{path}" if port else ""

    def start(self) -> str:
        if self._httpd is not None:
            return self.url()
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        httpd.daemon_threads = True
        httpd.session = self.session
        httpd.action_handler = self.action_handler
        httpd.upload_handler = self.upload_handler
        httpd.stopping = False
        thread = threading.Thread(target=httpd.serve_forever,
                                  name="chart-web", daemon=True)
        thread.start()
        self._httpd, self._thread = httpd, thread
        return self.url()

    def stop(self):
        if self._httpd is not None:
            try:
                self._httpd.stopping = True
                self._httpd.shutdown()
                self._httpd.server_close()
            except Exception:
                pass
        self._httpd = None
        self._thread = None

    def set_handlers(self, action_handler=None, upload_handler=None):
        self.action_handler = action_handler
        self.upload_handler = upload_handler
        if self._httpd is not None:
            self._httpd.action_handler = action_handler
            self._httpd.upload_handler = upload_handler


def open_in_browser(url: str) -> bool:
    """用系统默认浏览器打开本地页面。"""
    if not url:
        return False
    import webbrowser

    try:
        return bool(webbrowser.open(url, new=2))
    except Exception:
        return False
