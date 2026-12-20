"""主备自动降级：本地 Ollama 模型 + 离线规则引擎。

需求「完全本地运行，即使断开与本地模型的连接仍然能够完成任务，只是精度有所下降」：
本插件先探测模型是否在线；在线就用模型，调用失败 / 返回空 / 连不上时，
自动改用 OfflineAIPlugin（统计方法）完成同一件事，并在结果里标注 ``mode``，
界面与报告据此提示"离线模式（精度下降）"。
"""
from __future__ import annotations

import time

from .base import AIAssistPlugin
from .offline_plugin import OfflineAIPlugin

#: 探测结果缓存秒数，避免每条文本都去 ping 一次 Ollama
PROBE_CACHE_SECONDS = 5.0


class FallbackAIPlugin(AIAssistPlugin):
    """把「本地模型」和「离线规则引擎」组合成永不失联的一个插件。"""

    name = "ollama+offline"

    def __init__(self, primary, backup=None, probe_cache: float = PROBE_CACHE_SECONDS):
        self.primary = primary
        self.backup = backup or OfflineAIPlugin()
        self.probe_cache = float(probe_cache)
        self.last_route = "offline"
        self.last_error = ""
        self._online: bool | None = None
        self._checked_at = 0.0

    # ------------------------------------------------------------------
    # 状态
    # ------------------------------------------------------------------
    @property
    def model(self) -> str:
        return str(getattr(self.primary, "model", "") or "")

    @property
    def host(self) -> str:
        return str(getattr(self.primary, "host", "") or "")

    @property
    def mode(self) -> str:
        # 还没探测过时按"模型在线"汇报，避免报告里把正常状态误标成离线
        return "offline" if self._online is False else "model"

    @property
    def degraded(self) -> bool:
        return self._online is False

    def _probe(self, force: bool = False) -> bool:
        now = time.monotonic()
        if self._online is not None and not force and now - self._checked_at < self.probe_cache:
            return self._online
        try:
            info = self.primary.check_connection()
            self._online = bool(info.get("ok"))
        except Exception as e:  # 探测本身失败也算不可用
            self.last_error = str(e)
            self._online = False
        self._checked_at = now
        return bool(self._online)

    def _mark_offline(self):
        self._online = False
        self._checked_at = time.monotonic()

    # ------------------------------------------------------------------
    # 接口实现
    # ------------------------------------------------------------------
    def is_available(self) -> bool:
        return True  # 总有离线引擎兜底

    def check_connection(self) -> dict:
        if self._probe(force=True):
            try:
                info = self.primary.check_connection()
            except Exception as e:
                info = {"ok": False, "message": str(e)}
            if info.get("ok"):
                info = dict(info)
                info.update({
                    "mode": "model",
                    "degraded": False,
                    "fallback": self.backup.name,
                    "message": info.get("message", "") + f"（失败时自动降级到 {self.backup.name}）",
                })
                return info
        return {
            "ok": True,
            "mode": "offline",
            "degraded": True,
            "model": "offline-rules",
            "requested_model": self.model,
            "host": self.host,
            "fallback": self.backup.name,
            "message": "本地模型不可用，已自动切换到离线规则引擎：功能照常可用，精度有所下降",
        }

    @staticmethod
    def _usable(result) -> bool:
        if result is None or result is False:
            return False
        if isinstance(result, (list, dict, str)) and len(result) == 0:
            return False
        return True

    def _call(self, method: str, *args, offline: bool = True, **kwargs):
        """先模型后规则引擎；返回 (结果, 实际走的通道)。"""
        if self._probe():
            try:
                result = getattr(self.primary, method)(*args, **kwargs)
                if self._usable(result):
                    self.last_route = "model"
                    return result
                self.last_error = getattr(self.primary, "last_error", "") or self.last_error
            except Exception as e:
                self.last_error = str(e)
                self._mark_offline()
        if not offline:
            return None
        result = getattr(self.backup, method)(*args, **kwargs)
        self.last_route = "offline"
        return result

    # ---- 摘要 / 洞察 ----
    def generate_insight(self, stats_summary: str, sample_texts=None):
        return self._call("generate_insight", stats_summary, sample_texts=sample_texts)

    def summarize(self, texts, stats_summary: str = "", max_sentences: int = 5):
        return self._call("summarize", texts, stats_summary=stats_summary,
                          max_sentences=max_sentences)

    # ---- 逐条要点 ----
    def analyze_texts(self, texts, max_items: int = 3):
        return self._call("analyze_texts", texts, max_items=max_items)

    # ---- 可视化建议 ----
    def suggest_chart(self, profile: dict):
        return self._call("suggest_chart", profile)

    def suggest_wordcloud(self, freq_rows, stats_summary: str = ""):
        return self._call("suggest_wordcloud", freq_rows, stats_summary=stats_summary)

    # ---- 其它 ----
    def suggest_cleaning_rule(self, column_desc: str):
        return self._call("suggest_cleaning_rule", column_desc)

    def explain_error(self, error_msg: str, context: str = ""):
        return self._call("explain_error", error_msg, context=context)

    def chat(self, prompt: str):
        return self._call("chat", prompt, offline=False)


def wrap_with_fallback(primary, backup=None) -> FallbackAIPlugin:
    """如果已经是组合插件则原样返回，避免重复包装。"""
    if isinstance(primary, FallbackAIPlugin):
        return primary
    return FallbackAIPlugin(primary, backup)
