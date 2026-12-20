"""本地 Ollama 模型插件：接入 qwen2.5-coder:7b 等本地部署模型。

工作方式
--------
1. 首选 OpenAI 兼容接口 ``http://<host>/v1``（Ollama 0.3+ 自带）；
   若未安装 ``openai`` 包或调用失败，自动回退到 Ollama 原生接口
   ``/api/chat``，因此只装 ``ollama pull`` 也能跑通。
2. 启动时通过 ``/api/tags`` 校验模型是否存在，并允许按名字自动匹配
   （例如配置 ``qwen2.5-coder`` 也能命中 ``qwen2.5-coder:7b``）。
3. 模型服务不可用时所有方法返回 None，绝不拖垮主流程。
"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request

from .base import AIAssistPlugin

DEFAULT_HOST = "http://localhost:11434"
DEFAULT_MODEL = "qwen2.5-coder:7b"

_DEFAULT_PROMPT_PREFIX = "你是本地部署的中文数据分析助手。"


def _normalize_host(host: str | None) -> str:
    """把 http://localhost:11434/v1 之类的地址规范成主机根地址。"""
    host = (host or DEFAULT_HOST).strip() or DEFAULT_HOST
    if not re.match(r"^https?://", host, re.IGNORECASE):
        host = "http://" + host
    host = host.rstrip("/")
    if host.lower().endswith("/v1"):
        host = host[:-3].rstrip("/")
    return host


class LocalModelPlugin(AIAssistPlugin):
    """通过 Ollama 调用本地模型完成文本数据处理与洞察生成。"""

    name = "ollama"

    def __init__(
        self,
        base_url: str | None = None,
        model: str | None = None,
        timeout: float = 180.0,
        temperature: float = 0.3,
    ):
        self.host = _normalize_host(base_url or os.getenv("OLLAMA_BASE_URL"))
        self.model = (model or os.getenv("OLLAMA_MODEL") or DEFAULT_MODEL).strip()
        self.timeout = float(timeout)
        self.temperature = float(temperature)

        self.last_error: str = ""
        self._resolved_model: str | None = None
        self._client = None
        self._use_openai: bool | None = None  # None = 尚未探测

    # ------------------------------------------------------------------
    # 基础 HTTP 工具（python 标准库，无需额外依赖）
    # ------------------------------------------------------------------
    def _get_json(self, path: str, timeout: float | None = None) -> dict:
        url = f"{self.host}{path}"
        with urllib.request.urlopen(url, timeout=timeout or self.timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _post_json(self, path: str, payload: dict, timeout: float | None = None) -> dict:
        url = f"{self.host}{path}"
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            url, data=data, headers={"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    # ------------------------------------------------------------------
    # 模型发现
    # ------------------------------------------------------------------
    def available_models(self, timeout: float = 8.0) -> list[str]:
        """列出现有模型名；服务不在线时抛异常。"""
        data = self._get_json("/api/tags", timeout=timeout)
        return [m.get("name", "") for m in data.get("models", []) if m.get("name")]

    def resolve_model(self) -> str:
        """把配置的模型名解析成 Ollama 里真实存在的标签。"""
        if self._resolved_model:
            return self._resolved_model
        try:
            models = self.available_models()
        except Exception:
            self._resolved_model = self.model
            return self._resolved_model

        if not models:
            self._resolved_model = self.model
        elif self.model in models:
            self._resolved_model = self.model
        elif f"{self.model}:latest" in models:
            self._resolved_model = f"{self.model}:latest"
        else:
            base = self.model.split(":")[0]
            candidates = [m for m in models if m.split(":")[0] == base]
            self._resolved_model = candidates[0] if candidates else self.model
        return self._resolved_model

    def check_connection(self) -> dict:
        """返回可读的连通性自检结果，供 UI / CLI 展示。"""
        info = {
            "ok": False,
            "host": self.host,
            "requested_model": self.model,
            "model": self.model,
            "models": [],
            "message": "",
        }
        try:
            models = self.available_models()
        except Exception as e:
            info["message"] = (
                f"无法连接 Ollama 服务 {self.host}：{e}\n"
                f"请确认已运行 `ollama serve`，或检查防火墙/服务地址。"
            )
            return info

        info["models"] = models
        resolved = self.resolve_model()
        info["model"] = resolved

        if not models:
            info["message"] = (
                "Ollama 已启动但没有可用模型，请先执行："
                f"ollama pull {self.model}"
            )
            return info
        if resolved not in models:
            info["message"] = (
                f"Ollama 已启动，但未找到模型 `{self.model}`；"
                f"现有模型：{', '.join(models)}。请执行 `ollama pull {self.model}`。"
            )
            return info

        info["ok"] = True
        info["message"] = f"连接成功：{self.host} → 使用模型 {resolved}（共 {len(models)} 个模型可用）"
        return info

    def is_available(self) -> bool:
        return bool(self.check_connection().get("ok"))

    # ------------------------------------------------------------------
    # 对话核心
    # ------------------------------------------------------------------
    def _get_client(self):
        if self._client is None:
            from openai import OpenAI

            self._client = OpenAI(
                base_url=f"{self.host}/v1",
                api_key=os.getenv("OLLAMA_API_KEY", "ollama"),
                timeout=self.timeout,
            )
        return self._client

    def _chat_via_openai(self, messages: list[dict], temperature: float) -> str:
        client = self._get_client()
        resp = client.chat.completions.create(
            model=self.resolve_model(),
            messages=messages,
            temperature=temperature,
            timeout=self.timeout,
        )
        return (resp.choices[0].message.content or "").strip()

    def _chat_via_native(self, messages: list[dict], temperature: float) -> str:
        payload = {
            "model": self.resolve_model(),
            "messages": messages,
            "stream": False,
            "options": {"temperature": temperature},
        }
        data = self._post_json("/api/chat", payload)
        return ((data.get("message") or {}).get("content") or "").strip()

    def _chat(self, prompt: str, system: str | None = None, temperature: float | None = None) -> str:
        """统一对话入口：OpenAI 兼容接口优先，失败自动回退原生接口。"""
        temperature = self.temperature if temperature is None else temperature
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})

        if self._use_openai is None:
            try:
                import openai  # noqa: F401

                self._use_openai = True
            except Exception:
                self._use_openai = False

        errors: list[str] = []
        if self._use_openai:
            try:
                return self._chat_via_openai(messages, temperature)
            except Exception as e:
                errors.append(f"OpenAI 兼容接口失败：{e}")
                # 只降级一次，避免后续每次都先等一次失败
                self._use_openai = False
        try:
            return self._chat_via_native(messages, temperature)
        except Exception as e:
            errors.append(f"Ollama 原生接口失败：{e}")

        self.last_error = "；".join(errors)
        raise RuntimeError(self.last_error)

    def chat(self, prompt: str):
        try:
            return self._chat(prompt)
        except Exception as e:
            self.last_error = str(e)
            return None

    # ------------------------------------------------------------------
    # 业务能力：数据处理
    # ------------------------------------------------------------------
    def generate_insight(self, stats_summary: str, sample_texts=None):
        """基于统计摘要（可选样本文本）生成一段中文洞察。"""
        parts = [
            "以下是本地文本处理工具统计出的结果：",
            stats_summary.strip(),
        ]
        if sample_texts:
            samples = [str(t).strip()[:120] for t in list(sample_texts)[:3] if str(t).strip()]
            if samples:
                parts.append("\n代表性文本片段：")
                parts.extend(f"- {s}" for s in samples)
        parts.append(
            "\n请用一段话（不超过 150 字）总结这批文本的核心特征、关注焦点或潜在趋势。"
            "要求：只依据给出的信息，不要编造数据；直接输出总结正文，不要标题、不要分点。"
        )
        try:
            text = self._chat("\n".join(parts), system=_DEFAULT_PROMPT_PREFIX)
            return text or None
        except Exception as e:
            self.last_error = str(e)
            return None

    # ---- 需求 1：结构化总结（标题 + 摘要 + 要点 + 关键词） ----
    mode = "model"
    degraded = False

    def summarize(self, texts, stats_summary: str = "", max_sentences: int = 5):
        texts = [str(t).strip() for t in (texts or []) if str(t).strip()]
        if not texts:
            return None
        sample = "\n".join(f"{i + 1}. {t[:300]}" for i, t in enumerate(texts[:20]))
        parts = [
            "请阅读下面的文本样本并输出结构化总结。",
            f"统计信息：{stats_summary.strip()}" if stats_summary else "",
            "文本样本：",
            sample,
            "",
            "只输出一个 JSON 对象，格式："
            '{"title": "不超过 20 字的标题", "summary": "不超过 200 字的总结", '
            '"points": ["要点1", "要点2", "要点3"], "keywords": ["词1", "词2", "词3"]}。'
            "不要输出解释文字，不要用代码块包裹，不要编造数据里没有的事实。",
        ]
        prompt = "\n".join(p for p in parts if p != "")
        try:
            raw = self._chat(prompt, system=_DEFAULT_PROMPT_PREFIX, temperature=0.3)
        except Exception as e:
            self.last_error = str(e)
            return None
        data = self._extract_json_object(raw)
        if not isinstance(data, dict):
            return None
        summary = str(data.get("summary") or "").strip()
        if not summary:
            return None
        points = data.get("points") or []
        if isinstance(points, str):
            points = [p.strip() for p in re.split(r"[\n；;]", points) if p.strip()]
        keywords = data.get("keywords") or []
        if isinstance(keywords, str):
            keywords = [k.strip() for k in re.split(r"[、,，;；/]", keywords) if k.strip()]
        max_sents = max(1, int(max_sentences))
        return {
            "title": str(data.get("title") or "文本总结").strip()[:60],
            "summary": summary[:600],
            "points": [str(p).strip()[:120] for p in points][:max_sents],
            "keywords": [str(k).strip() for k in keywords][:8],
            "mode": "model",
        }

    # ---- 需求 1/2：AI 辅助词云与图表类型建议 ----
    def suggest_wordcloud(self, freq_rows, stats_summary: str = ""):
        pairs = [(str(w), float(c)) for w, c in (freq_rows or [])[:40] if str(w).strip()]
        if not pairs:
            return None
        words = "、".join(f"{w}({int(c)})" for w, c in pairs[:30])
        prompt = (
            "下面是文本分词后的高频词及其出现次数：\n"
            f"{words}\n"
            f"数据概况：{stats_summary.strip() or '无'}\n\n"
            "请为这些词做一次“适合做词云”的整理：合并同义/近义词，去掉无信息量的词，"
            "保留 15~40 个词并给出相对权重（1~100 的整数，越重要越大）。"
            "只输出一个 JSON 对象："
            '{"title": "词云标题（不超过 16 字）", "keywords": [{"word": "词", "weight": 80}], '
            '"palette": "配色名，从 viridis / plasma / ocean / autumn / cool 中选一个"}。'
            "不要输出解释文字。"
        )
        try:
            raw = self._chat(prompt, system=_DEFAULT_PROMPT_PREFIX, temperature=0.4)
        except Exception as e:
            self.last_error = str(e)
            return None
        data = self._extract_json_object(raw)
        if not isinstance(data, dict):
            return None
        rows = []
        for item in data.get("keywords") or []:
            if isinstance(item, dict) and str(item.get("word") or "").strip():
                try:
                    weight = float(item.get("weight") or 1)
                except (TypeError, ValueError):
                    weight = 1.0
                rows.append({"word": str(item["word"]).strip(), "weight": max(weight, 0.1)})
            elif isinstance(item, str) and item.strip():
                rows.append({"word": item.strip(), "weight": 1.0})
        if len(rows) < 3:
            return None
        palette = str(data.get("palette") or "viridis").strip()
        return {
            "title": str(data.get("title") or "关键词云").strip()[:40],
            "keywords": rows[:60],
            "palette": palette,
            "mode": "model",
        }

    def suggest_chart(self, profile: dict, options=None):
        if not profile:
            return None
        from text_tool import charts

        allowed = [k for k in (options or charts.alternatives(profile)) if k in charts.KIND_NAMES]
        if not allowed:
            allowed = list(charts.CHART_KINDS)
        catalog = "、".join(f"{k}（{charts.KIND_NAMES[k]}）" for k in allowed)
        desc = (
            f"行数 {profile.get('rows')}，列：{profile.get('columns')}；"
            f"数值列：{profile.get('numeric_cols')}；时间列：{profile.get('datetime_cols')}；"
            f"类别列：{profile.get('category_cols')}；文本列：{profile.get('text_col')}"
            f"（平均 {float(profile.get('avg_text_len') or 0):.0f} 字）"
        )
        prompt = (
            "我在为一批数据选择唯一的可视化方式，候选只有这些："
            f"{catalog}。\n"
            f"数据情况：{desc}\n\n"
            "请结合数据的结构（时间/类别/数值/文本）选出最合适的一种，只输出 JSON："
            '{"kind": "line", "reason": "不超过 40 字的中文理由"}。\n'
            f'kind 必须是候选之一，不要输出其它内容。'
        )
        try:
            raw = self._chat(prompt, system=_DEFAULT_PROMPT_PREFIX, temperature=0.2)
        except Exception as e:
            self.last_error = str(e)
            return None
        data = self._extract_json_object(raw)
        if not isinstance(data, dict):
            return None
        kind = str(data.get("kind") or "").strip().lower()
        if kind not in allowed:
            return None
        return {
            "kind": kind,
            "reason": str(data.get("reason") or "").strip()[:120],
            "mode": "model",
        }

    def analyze_texts(self, texts, max_items: int = 3):
        """逐条抽取关键词与一句话要点（AI 参与数据处理的核心能力）。

        先要求模型输出 JSON 数组（7B 级模型对结构化输出更稳定），
        解析失败再退回「序号. 关键词：… | 要点：…」的文本格式。
        """
        texts = [str(t).strip() for t in (texts or []) if str(t).strip()]
        if not texts:
            return []
        items = texts[: max(1, int(max_items))]

        for parser in (self._analyze_as_json, self._analyze_as_lines):
            rows = parser(items)
            if rows:
                return rows
        # 两次都失败：至少把模型原始回答交给调用方，不伪造结果
        if self.last_error:
            return None
        return [{"index": i, "text": t[:60], "keywords": [], "summary": ""} for i, t in enumerate(items)]

    @staticmethod
    def _numbered_lines(items: list[str]) -> str:
        return "\n".join(f"{i + 1}. {t[:200]}" for i, t in enumerate(items))

    def _analyze_as_json(self, items: list[str]):
        prompt = (
            "对下面每段文本抽取 3 个关键词和一句话要点（不超过 40 字）。"
            "只输出一个 JSON 数组，每个元素形如 "
            '{"keywords": ["词1", "词2", "词3"], "summary": "一句话要点"}，'
            "数组长度必须等于输入条数，不要输出任何解释文字、不要用代码块包裹。\n\n"
            + self._numbered_lines(items)
        )
        try:
            raw = self._chat(prompt, system=_DEFAULT_PROMPT_PREFIX, temperature=0.2)
        except Exception as e:
            self.last_error = str(e)
            return None
        data = self._extract_json_array(raw)
        if not isinstance(data, list) or not data:
            return None
        rows = []
        for i, entry in enumerate(data[: len(items)]):
            if not isinstance(entry, dict):
                return None
            keywords = entry.get("keywords") or []
            if isinstance(keywords, str):
                keywords = [k.strip() for k in re.split(r"[、,，;；/]", keywords) if k.strip()]
            summary = str(entry.get("summary") or "").strip()
            rows.append(
                {
                    "index": i,
                    "text": items[i][:60],
                    "keywords": [str(k).strip() for k in keywords][:5],
                    "summary": summary[:120],
                }
            )
        return rows or None

    def _analyze_as_lines(self, items: list[str]):
        prompt = (
            "请对下面每段文本各做一次轻量加工，严格按下面格式逐行输出，"
            "行数与输入条数一致，不要输出任何多余说明：\n"
            "序号. 关键词：词1、词2、词3 | 要点：一句话概括（不超过 40 字）\n\n"
            + self._numbered_lines(items)
        )
        try:
            raw = self._chat(prompt, system=_DEFAULT_PROMPT_PREFIX, temperature=0.2)
        except Exception as e:
            self.last_error = str(e)
            return None
        return self._parse_labelled_lines(raw, items)

    @staticmethod
    def _extract_json_array(raw: str):
        """从模型回答中尽量抠出第一个 JSON 数组。"""
        if not raw:
            return None
        text = re.sub(r"```(?:json)?", "", raw)
        start, end = text.find("["), text.rfind("]")
        if start == -1 or end == -1 or end <= start:
            return None
        try:
            return json.loads(text[start : end + 1])
        except Exception:
            return None

    @staticmethod
    def _extract_json_object(raw: str):
        """从模型回答中尽量抠出第一个 JSON 对象。"""
        if not raw:
            return None
        text = re.sub(r"```(?:json)?", "", raw)
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end == -1 or end <= start:
            return None
        try:
            return json.loads(text[start : end + 1])
        except Exception:
            return None

    @staticmethod
    def _parse_labelled_lines(raw: str, items: list[str]):
        """解析「序号. 关键词：… | 要点：…」格式，宽松兜底。"""
        if not raw:
            return None
        results: list[dict] = []
        pattern = re.compile(r"^\s*(\d+)\s*[.、)）]\s*(.+)$")
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            m = pattern.match(line)
            if not m:
                continue
            idx = int(m.group(1)) - 1
            body = m.group(2)
            keywords: list[str] = []
            summary = body
            if "|" in body:
                left, right = body.split("|", 1)
                summary = right
                kw_text = re.sub(r"^\s*关键词\s*[:：]\s*", "", left)
                keywords = [k.strip() for k in re.split(r"[、,，;；/]", kw_text) if k.strip()]
            summary = re.sub(r"^\s*(要点|摘要)\s*[:：]\s*", "", summary).strip()
            if 0 <= idx < len(items):
                results.append(
                    {
                        "index": idx,
                        "text": items[idx][:60],
                        "keywords": keywords[:5],
                        "summary": summary[:120],
                    }
                )
        return results or None

    def suggest_cleaning_rule(self, column_desc: str):
        prompt = (
            f"我在用一个 Python 文本处理工具清洗数据，列的说明是：{column_desc}。\n"
            "请给出一条可直接执行的正则替换方案（给出 re.sub 的 pattern 和 repl），"
            "并附一句话说明。只输出代码与说明，不要客套话。"
        )
        try:
            return self._chat(prompt, system=_DEFAULT_PROMPT_PREFIX, temperature=0.2) or None
        except Exception as e:
            self.last_error = str(e)
            return None

    def explain_error(self, error_msg: str, context: str = ""):
        prompt = (
            "本地文本处理工具运行出错了，请用中文简明解释原因并给出修复建议"
            "（不超过 120 字）。\n"
            f"错误信息：{error_msg}\n"
            f"上下文：{context or '无'}"
        )
        try:
            return self._chat(prompt, system=_DEFAULT_PROMPT_PREFIX, temperature=0.2) or None
        except Exception as e:
            self.last_error = str(e)
            return None
