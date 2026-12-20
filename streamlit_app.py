"""Streamlit 版「数据处理工作台」。

面向 Streamlit Community Cloud 部署：
- 复用 text_tool 的文本处理 / 统计 / 图表内核（与本地 web_app.py 同一套算法）；
- 不用 Tkinter，也不启动额外 HTTP 端口，所有交互由 Streamlit 完成；
- 图表使用 ECharts，通过 streamlit.components.v1.html 在页面内直接绘制；
- 数据处理流程：上传/粘贴数据 → 配置参数 → 处理 → 按匹配度选图 → 原地绘图；
- 另附一个轻量的「爬虫工作台」，仅用 requests + BeautifulSoup 抓取静态页面。
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
from urllib.parse import urljoin, urlparse

import pandas as pd
import requests
import streamlit as st
import streamlit.components.v1 as components
from bs4 import BeautifulSoup

from text_service import (
    CHART_LABELS,
    HELP_TEXT,
    REQUIREMENT_RULES,
    RUN_WORDS,
    TIPS,
    WELCOME_TEXT,
)
from text_tool import chart_spec, charts, pipeline
from text_tool.similarity import ALGOS

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SAMPLE_FILES = {
    "sample_texts.csv（带标签的文本表）": "sample_texts.csv",
    "test_sample.txt（纯文本）": "test_sample.txt",
    "text_sample.txt（长文本）": "text_sample.txt",
}
ALLOWED_EXTS = (".csv", ".tsv", ".txt", ".md", ".json", ".jsonl", ".xlsx", ".xls", ".xlsm")
ALGO_ALIASES = {
    "jaccard": ("jaccard", "杰卡德"),
    "cosine": ("cosine", "余弦"),
    "levenshtein": ("levenshtein", "编辑距离"),
    "dice": ("dice", "骰子"),
    "jaro_winkler": ("jaro", "winkler"),
}

st.set_page_config(
    page_title="数据处理 · Streamlit 工作台",
    page_icon="📊",
    layout="wide",
    initial_sidebar_state="expanded",
)

st.markdown(
    """
    <style>
    .block-container { padding-top: 4.2rem; padding-bottom: 1rem; max-width: 1560px; }
    [data-testid="stBottomBlockContainer"] { padding-bottom: 0.4rem; }
    [data-testid="stSidebar"] { min-width: 330px; }
    [data-testid="stChatMessage"] { padding: 0.35rem 0.1rem; }
    .stButton button { white-space: normal; }
    .pick-badge { display: inline-block; padding: 2px 8px; border-radius: 999px;
                  background: #eef2ff; color: #3b4cca; font-size: 12px; margin-left: 6px; }
    </style>
    """,
    unsafe_allow_html=True,
)


# ---------------------------------------------------------------------------
# 会话状态
# ---------------------------------------------------------------------------
def _now() -> str:
    return time.strftime("%H:%M:%S")


def _init_state() -> None:
    defaults = {
        "messages": [{"role": "assistant", "text": WELCOME_TEXT, "time": _now()}],
        "logs": [],
        "result": None,
        "chart_context": None,
        "chart_scores": [],
        "chart_kind": None,
        "awaiting_choice": False,
        "input_path": "",
        "input_name": "",
        "uploaded_sig": "",
        "algo": "jaccard" if "jaccard" in ALGOS else sorted(ALGOS)[0],
        "topk": 20,
        "no_sim": False,
        "fast": False,
        "enable_ai": False,
        "chart_pref_label": "自动判断（推荐）",
        "session_dir": tempfile.mkdtemp(prefix="streamlit_data_agent_"),
        "crawl_result": None,
        "crawl_logs": [],
        "work_mode": "📊 数据处理",
        "chat_box": "",
    }
    for key, value in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = value


_init_state()


def add_message(role: str, text: str) -> None:
    st.session_state.messages.append(
        {"role": role, "text": str(text), "time": _now()}
    )


# ---------------------------------------------------------------------------
# 输入文件
# ---------------------------------------------------------------------------
def _save_upload(uploaded) -> str:
    suffix = os.path.splitext(uploaded.name)[1].lower() or ".txt"
    safe = re.sub(r'[\\/:*?"<>|]+', "_", os.path.basename(uploaded.name)) or "input"
    path = os.path.join(
        st.session_state.session_dir, f"upload_{int(time.time() * 1000)}_{safe}"
    )
    with open(path, "wb") as fh:
        fh.write(uploaded.getvalue())
    st.session_state.input_path = path
    st.session_state.input_name = uploaded.name
    return path


def _save_paste(text: str) -> str:
    path = os.path.join(
        st.session_state.session_dir, f"paste_{int(time.time() * 1000)}.txt"
    )
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    st.session_state.input_path = path
    st.session_state.input_name = f"粘贴文本_{time.strftime('%H%M%S')}.txt"
    return path


def _extract_chat_path(text: str) -> str | None:
    patterns = (
        r'["“]([^"”]+)["”]',
        r"([A-Za-z]:[\\/][^\s，。;；]+)",
        r"([^\s，。;；'\"“”]+\.(?:csv|tsv|txt|md|json|jsonl|xlsx|xls|xlsm))",
    )
    for pattern in patterns:
        for match in re.finditer(pattern, text, flags=re.I):
            raw = match.group(1).strip()
            candidates = (
                raw,
                os.path.join(BASE_DIR, raw),
                os.path.join(BASE_DIR, os.path.basename(raw)),
            )
            for cand in candidates:
                if os.path.isfile(cand):
                    return cand
    return None


# ---------------------------------------------------------------------------
# 图表匹配与处理
# ---------------------------------------------------------------------------
def _allowed_kinds() -> list[str]:
    result = st.session_state.get("result")
    if not result or not result.profile:
        return []
    try:
        return [k for k in charts.CHART_KINDS if charts.kind_allowed(k, result.profile)]
    except Exception:
        return []


def _match_exact_label(text: str) -> tuple[str | None, str | None]:
    for label in sorted(CHART_LABELS, key=len, reverse=True):
        if label in text:
            return label, CHART_LABELS[label]
    return None, None


def _requirement_kind(text: str) -> tuple[str | None, str | None]:
    label, kind = _match_exact_label(text)
    if kind:
        return label, kind
    low = text.lower()
    for keywords, candidate in REQUIREMENT_RULES:
        if any(k.lower() in low for k in keywords):
            return None, candidate
    return None, None


def _score_of(kind: str) -> int | None:
    for item in st.session_state.get("chart_scores") or []:
        if item.get("kind") == kind:
            return int(item.get("percent", 0))
    return None


def _summary(result) -> str:
    record_count = len(result.texts)
    mode = "快速" if st.session_state.fast else "完整"
    lines = [f"✅ 处理完成：共 {record_count:,} 条有效文本（{mode}模式）。"]
    texts = "; ".join(result.texts[:3])
    if texts:
        snippet = texts if len(texts) <= 60 else texts[:60] + "…"
        lines.append(f"文本预览：{snippet}")

    chart_kind = st.session_state.chart_kind
    chart_scores = st.session_state.chart_scores
    if st.session_state.awaiting_choice:
        lines.append(
            "🎯 数据已分析完毕。右侧已按匹配度列出全部图表类型，"
            "请先选择一张最喜欢的图表，中间区域会直接绘制（不会弹出新窗口）。"
        )
        top = next((s for s in chart_scores if s.get("allowed")), None)
        if top:
            lines.append(f"当前数据匹配度最高：**{top['name']} {top['percent']}%**。")
    elif chart_kind:
        score = _score_of(chart_kind)
        name = charts.KIND_NAMES.get(chart_kind, chart_kind)
        suffix = f"（数据匹配度 {score}%）" if score is not None else ""
        lines.append(f"🎨 已绘制图表：**{name}**{suffix}。")
    else:
        lines.append("本次未生成图表，可在右侧按匹配度选择图表后点击绘制。")

    paths = list((result.paths or {}).values())
    if result.chart and result.chart.get("path"):
        paths.append(result.chart["path"])
    if paths:
        lines.append("输出文件：" + "、".join(os.path.basename(p) for p in paths))
    lines.append("继续输入需求即可调整，例如「我想看各类别的占比」「换成环形图」「选图」。")
    return "\n\n".join(lines)


def run_pipeline(path: str) -> None:
    if not path or not os.path.isfile(path):
        add_message("assistant", f"❌ 找不到文件：{path}")
        return

    st.session_state.input_path = path
    st.session_state.input_name = os.path.basename(path)
    chart_pref = CHART_LABELS.get(st.session_state.chart_pref_label, "auto")
    outdir = os.path.join(st.session_state.session_dir, "output")
    os.makedirs(outdir, exist_ok=True)
    logs: list[str] = []

    def log(message: str) -> None:
        logs.append(str(message))

    options = pipeline.PipelineOptions(
        path=path,
        outdir=outdir,
        algo=st.session_state.algo,
        topk=int(st.session_state.topk),
        no_sim=bool(st.session_state.no_sim),
        fast=bool(st.session_state.fast),
        enable_ai=False,
        offline_fallback=True,
        chart=chart_pref,
    )

    with st.spinner("正在分析数据，请稍候…"):
        try:
            result = pipeline.run(options, log=log)
        except Exception as exc:  # noqa: BLE001
            st.session_state.logs = logs
            add_message(
                "assistant",
                f"❌ 处理失败：{exc}\n\n请确认文件内容不是空的，且格式受支持"
                "（CSV / TSV / TXT / MD / JSON / JSONL / XLSX / XLS）。",
            )
            return

    st.session_state.result = result
    st.session_state.logs = logs
    st.session_state.chart_context = {
        "profile": result.profile or {},
        "frame": result.dataset.frame if result.dataset else None,
        "freq_rows": (
            list(zip(result.freq_df["word"], result.freq_df["count"]))
            if result.freq_df is not None and not result.freq_df.empty
            else []
        ),
        "texts": result.texts,
    }
    try:
        st.session_state.chart_scores = charts.chart_match_scores(result.profile or {})
    except Exception:
        st.session_state.chart_scores = []

    allowed = _allowed_kinds()
    info = result.chart or {}
    explained_kind = info.get("kind")
    st.session_state.chart_kind = None
    st.session_state.awaiting_choice = False

    if chart_pref == "none":
        add_message("assistant", _summary(result))
        return

    if chart_pref in charts.CHART_KINDS:
        name = charts.KIND_NAMES.get(chart_pref, chart_pref)
        if chart_pref in allowed:
            st.session_state.chart_kind = chart_pref
            st.session_state.chart_select = chart_pref
        else:
            st.session_state.awaiting_choice = True
            add_message(
                "assistant",
                f"⚠️ 你指定的「{name}」与当前数据结构不匹配，不能直接绘制。\n"
                "已按匹配度在右侧列出可用图表，请选择一张后再绘图。",
            )
    else:
        # 自动判断：不直接替用户决定，等待按匹配度选图
        if explained_kind and explained_kind in allowed:
            st.session_state.awaiting_choice = True
            st.session_state.chart_select = explained_kind
            add_message(
                "assistant",
                f"🔎 已根据数据判断「{charts.KIND_NAMES.get(explained_kind, explained_kind)}」"
                "匹配度最高。请确认或另选图表（右侧列表已按匹配度排序），"
                "点击绘制后才会在中间区域生成图表。",
            )
        else:
            st.session_state.awaiting_choice = True

    add_message("assistant", _summary(result))


def _select_chart(kind: str) -> None:
    allowed = _allowed_kinds()
    name = charts.KIND_NAMES.get(kind, kind)
    if kind not in allowed:
        add_message("assistant", f"❌ 「{name}」与当前数据不匹配，暂时无法绘制。")
        return
    st.session_state.chart_kind = kind
    st.session_state.awaiting_choice = False
    score = _score_of(kind)
    suffix = f"（数据匹配度 {score}%）" if score is not None else ""
    add_message("assistant", f"🎨 已选择图表：**{name}**{suffix}，正在中间区域绘图。")


def _settings_text() -> str:
    return (
        f"当前参数：算法 `{st.session_state.algo}`，TopK `{st.session_state.topk}`，"
        f"快速模式 {'开' if st.session_state.fast else '关'}，"
        f"跳过相似度 {'是' if st.session_state.no_sim else '否'}，"
        f"默认图表 `{st.session_state.chart_pref_label}`。"
    )


# ---------------------------------------------------------------------------
# 对话处理
# ---------------------------------------------------------------------------
def handle_chat(text: str) -> None:
    raw = (text or "").strip()
    if not raw:
        return
    add_message("user", raw)
    low = raw.lower()

    if any(word in raw for word in ("帮助", "怎么用", "指令", "help")) and len(raw) <= 30:
        add_message("assistant", HELP_TEXT)
        return
    if any(word in raw for word in ("清空对话", "清空聊天", "清除对话")):
        st.session_state.messages = [
            {"role": "assistant", "text": WELCOME_TEXT, "time": _now()}
        ]
        return
    if raw in ("打开参数", "参数", "设置", "查看参数"):
        add_message("assistant", _settings_text())
        return

    changed: list[str] = []
    if "快速模式" in raw or "更快" in raw:
        st.session_state.fast = True
        changed.append("快速模式")
    elif "完整模式" in raw:
        st.session_state.fast = False
        changed.append("完整模式")
    if "跳过相似度" in raw or "不做相似度" in raw:
        st.session_state.no_sim = True
        changed.append("跳过相似度")
    elif "恢复相似度" in raw or "计算相似度" in raw:
        st.session_state.no_sim = False
        changed.append("计算相似度")
    match = re.search(r"(?:top\s*k|词频保留|保留|前)\s*[:：]?\s*(\d+)", low)
    if match:
        topk = max(1, min(200, int(match.group(1))))
        st.session_state.topk = topk
        changed.append(f"TopK={topk}")
    for algo, aliases in ALGO_ALIASES.items():
        if algo in ALGOS and any(alias in low for alias in aliases):
            st.session_state.algo = algo
            changed.append(f"算法={algo}")
            break
    if changed:
        add_message(
            "assistant",
            "✅ 已更新参数：" + "，".join(changed) + "。点击「开始处理」或在对话里说「开始」即可生效。",
        )

    if "测试连接" in raw:
        add_message(
            "assistant",
            "当前 Streamlit 版本默认使用内置规则与本地统计分析，不需要连接本地 Ollama；"
            "即使你在云端，功能也能正常运行。",
        )
        return
    if any(word in raw for word in ("打开输出", "打开文件")):
        add_message("assistant", "云端版不能直接打开本机文件，请在右侧「下载文件」区域下载 CSV / PNG。")
        return
    if "部署" in raw or "streamlit" in low:
        add_message(
            "assistant",
            "本项目就是 Streamlit 应用入口 `streamlit_app.py`。在 Streamlit Community Cloud 选择本仓库、"
            "主文件填 `streamlit_app.py` 即可部署。",
        )
        return
    if "上传" in raw or "怎么选文件" in raw:
        add_message("assistant", "请展开左侧「上传文件」标签页，选择 CSV / TXT / XLSX 等文件，然后点「开始处理」。")
        return

    label, req_kind = _requirement_kind(raw)

    if req_kind == "open":
        if st.session_state.result is None:
            add_message("assistant", "还没有数据。请先上传或粘贴数据并完成处理，再选择图表。")
        else:
            st.session_state.awaiting_choice = True
            st.session_state.chart_kind = None
            add_message(
                "assistant",
                "🎯 已打开选图：右侧列出了全部图表及数据匹配度，"
                "选择一张后点击「绘制所选图表」，中间会直接出图。",
            )
        return

    if req_kind == "none":
        st.session_state.chart_pref_label = "不生成图表"
        st.session_state.chart_kind = None
        st.session_state.awaiting_choice = False
        add_message("assistant", "好的，之后处理时不生成图表。")
        return

    if req_kind and req_kind not in ("open", "none"):
        name = charts.KIND_NAMES.get(req_kind, req_kind)
        if st.session_state.result is not None:
            allowed = _allowed_kinds()
            if req_kind in allowed:
                st.session_state.chart_kind = req_kind
                st.session_state.awaiting_choice = False
                st.session_state.chart_select = req_kind
                score = _score_of(req_kind)
                suffix = f"（数据匹配度 {score}%）" if score is not None else ""
                add_message("assistant", f"🎨 已切换到「{name}」{suffix}，正在中间区域绘图。")
            else:
                st.session_state.awaiting_choice = True
                st.session_state.chart_kind = None
                usable = [s for s in st.session_state.chart_scores if s.get("allowed")][:3]
                top_text = "、".join(f"{s['name']} {s['percent']}%" for s in usable)
                add_message(
                    "assistant",
                    f"「{name}」与当前数据不匹配，暂时不能绘制。\n"
                    f"按匹配度推荐：{top_text or '暂无可用图表'}。\n"
                    "请在右侧点选合适的图表后绘制。",
                )
            return

        # 没有数据：记住需求，等待上传数据
        if label:
            st.session_state.chart_pref_label = label
        else:
            matched_label = next(
                (lbl for lbl, val in CHART_LABELS.items() if val == req_kind), None
            )
            if matched_label:
                st.session_state.chart_pref_label = matched_label
        add_message(
            "assistant",
            f"已理解需求：处理完成后使用「{name}」图表。\n"
            "请先上传或粘贴数据，然后点击「开始处理」或在对话里说「开始」。",
        )
        if not any(word in raw for word in RUN_WORDS):
            return

    if any(word in raw for word in RUN_WORDS) or raw in ("开始", "跑一下", "运行"):
        path = _extract_chat_path(raw) or st.session_state.input_path or None
        if not path:
            pasted = st.session_state.get("paste_text", "")
            if pasted and str(pasted).strip():
                path = _save_paste(str(pasted))
        if not path:
            add_message(
                "assistant",
                "还没有可处理的数据。请在左侧上传文件、粘贴文本，或选择示例数据后再点「开始处理」。",
            )
            return
        run_pipeline(path)
        return

    if not changed:
        add_message("assistant", TIPS)


# ---------------------------------------------------------------------------
# ECharts 渲染
# ---------------------------------------------------------------------------
def _queue_prompt() -> None:
    """在 Streamlit 回调中先把输入排进队列，等下一轮脚本开头（控件实例化前）处理。"""
    text = str(st.session_state.get("chat_box", "")).strip()
    if text:
        st.session_state["_pending_prompt"] = text


def _chart_html(spec: dict) -> str:
    option = json.dumps(spec.get("echarts") or {}, ensure_ascii=False)
    wordcloud_js = ""
    wc_path = os.path.join(BASE_DIR, "web", "text", "assets", "echarts-wordcloud.min.js")
    if os.path.isfile(wc_path):
        with open(wc_path, "r", encoding="utf-8") as fh:
            wordcloud_js = fh.read()
    geo_js = ""
    kind = spec.get("kind")
    series = (spec.get("echarts") or {}).get("series") or []
    if kind == "regionmap" or any(isinstance(s, dict) and s.get("type") == "map" for s in series):
        geo_path = os.path.join(BASE_DIR, "text_tool", "data", "china_provinces.json")
        if os.path.isfile(geo_path):
            with open(geo_path, "r", encoding="utf-8") as fh:
                geo_js = "echarts.registerMap('china', " + fh.read() + ");"

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8"/>
<style>
  html, body {{ margin: 0; padding: 0; background: transparent; }}
  #chart {{ width: 100%; height: 500px; }}
  #fallback {{ display: none; font-family: sans-serif; color: #64748b; padding: 150px 20px; text-align: center; }}
</style>
</head>
<body>
<div id="chart"></div>
<div id="fallback">图表库加载失败，请刷新页面重试。</div>
<script src="/app/static/echarts.min.js"></script>
<script>
  if (!window.echarts) {{
    document.write('<script src="https://cdn.jsdelivr.net/npm/echarts@5.6.0/dist/echarts.min.js"><\\/script>');
  }}
</script>
<script>{wordcloud_js}</script>
<script>
(function () {{
  if (!window.echarts) {{
    document.getElementById('chart').style.display = 'none';
    document.getElementById('fallback').style.display = 'block';
    return;
  }}
  {geo_js}
  var option = {option};
  try {{
    var chart = echarts.init(document.getElementById('chart'), null, {{ renderer: 'canvas' }});
    chart.setOption(option, true);
    window.addEventListener('resize', function () {{ chart.resize(); }});
    window.addEventListener('message', function (event) {{
      if (event.data === 'streamlit:render' || event.data === 'resize') {{ chart.resize(); }}
    }});
  }} catch (err) {{
    document.getElementById('chart').style.display = 'none';
    var fb = document.getElementById('fallback');
    fb.style.display = 'block';
    fb.textContent = '图表渲染失败：' + err;
  }}
}})();
</script>
</body>
</html>"""


def _render_chart() -> None:
    result = st.session_state.get("result")
    if result is None:
        st.info("👈 在左侧上传或粘贴数据，点击「开始处理」后，这里会直接绘制交互式图表。")
        return

    if st.session_state.awaiting_choice and not st.session_state.chart_kind:
        st.info(
            "🎯 数据已分析完成。请先在右侧的图表列表中按匹配度选择一种图表，"
            "点击「绘制所选图表」后，这里会直接出图。"
        )
        return

    kind = st.session_state.chart_kind
    if not kind:
        st.info("本次未选择图表，可在右侧按匹配度选择图表后点击「绘制所选图表」。")
        return

    ctx = st.session_state.get("chart_context") or {}
    try:
        spec = chart_spec.build_spec(
            kind,
            ctx.get("profile") or {},
            ctx.get("frame"),
            freq_rows=ctx.get("freq_rows") or [],
            texts=ctx.get("texts") or [],
        )
    except Exception as exc:  # noqa: BLE001
        st.error(f"图表配置生成失败：{exc}")
        return

    components.html(_chart_html(spec), height=530, scrolling=False)


# ---------------------------------------------------------------------------
# 页面渲染
# ---------------------------------------------------------------------------
pending_prompt = st.session_state.pop("_pending_prompt", None)
if pending_prompt:
    st.session_state["chat_box"] = ""
    handle_chat(str(pending_prompt))

with st.sidebar:
    st.markdown("### 🧭 工作模式")
    st.radio(
        "选择模块",
        ["📊 数据处理", "🕷 爬虫工作台"],
        key="work_mode",
        label_visibility="collapsed",
    )

    mode = st.session_state.work_mode
    uploaded = None
    pasted = ""
    start_upload = start_paste = start_sample = False
    sample_name = ""

    if mode == "📊 数据处理":
        st.divider()
        st.markdown("### 📁 输入数据")
        tab_upload, tab_paste, tab_sample = st.tabs(["上传文件", "粘贴文本", "示例"])

        with tab_upload:
            uploaded = st.file_uploader(
                "选择数据文件",
                type=[ext.lstrip(".") for ext in ALLOWED_EXTS],
                key="uploader",
                help="支持 CSV、TSV、TXT、MD、JSON、JSONL、XLSX、XLS",
            )
            if uploaded is not None:
                sig = getattr(uploaded, "file_id", None) or f"{uploaded.name}:{uploaded.size}"
                if st.session_state.get("uploaded_sig") != sig:
                    _save_upload(uploaded)
                    st.session_state.uploaded_sig = sig
                st.caption(f"已载入：{uploaded.name}")
            start_upload = st.button("🚀 开始处理", type="primary", use_container_width=True, key="start_upload")

        with tab_paste:
            pasted = st.text_area(
                "粘贴文本（UTF-8）",
                height=120,
                key="paste_text",
                placeholder="每行一条文本，或粘贴 CSV / TSV 内容…",
            )
            start_paste = st.button("🚀 处理粘贴文本", use_container_width=True, key="start_paste")

        with tab_sample:
            sample_name = st.selectbox("选择示例数据", list(SAMPLE_FILES.keys()), key="sample_name")
            start_sample = st.button("✨ 运行示例", use_container_width=True, key="start_sample")

        st.divider()
        st.markdown("### ⚙️ 处理参数")
        st.selectbox("相似度算法", list(ALGOS.keys()), key="algo")
        st.number_input("词频 TopK", min_value=1, max_value=200, step=1, key="topk")
        st.toggle("快速模式（跳过实体与句法分析）", key="fast")
        st.toggle("跳过相似度计算", key="no_sim")
        st.toggle("启用本地模型（Ollama，可选）", key="enable_ai")
        st.selectbox("默认图表", list(CHART_LABELS.keys()), key="chart_pref_label")
        st.caption("提示：默认图表选「自动判断」时，处理完会按匹配度让你选图；选具体类型则处理完直接绘图。")

        st.divider()
        with st.expander("💡 可以怎么和智能体说"):
            st.markdown(
                "- `分析 sample_texts.csv`\n"
                "- `我想看各类别的占比`\n"
                "- `换成环形图` / `选图`\n"
                "- `快速模式`、`TopK 30`、`用 cosine 算法`\n"
                "- `帮助`、`清空对话`"
            )
    else:
        st.divider()
        st.markdown("### 🕷 爬虫说明")
        st.caption(
            "Streamlit 云端版提供轻量静态抓取（requests + BeautifulSoup）："
            "只抓取 HTML 标题、描述、正文文本和链接，不执行 JavaScript。"
            "完整爬虫功能仍可使用本地 `web_app.py`。"
        )

if mode == "📊 数据处理":
    if start_sample:
        source = SAMPLE_FILES[sample_name]
        path = os.path.join(BASE_DIR, source)
        if os.path.isfile(path):
            run_pipeline(path)
        else:
            add_message("assistant", f"示例文件不存在：{source}")
    elif start_upload:
        path = st.session_state.input_path if uploaded is not None else ""
        if not path and uploaded is not None:
            path = _save_upload(uploaded)
        if path and uploaded is None:
            path = ""
        if not path:
            add_message("assistant", "请先在上传区域选择一个数据文件。")
        else:
            run_pipeline(path)
    elif start_paste:
        if str(pasted).strip():
            run_pipeline(_save_paste(str(pasted)))
        else:
            add_message("assistant", "请先在粘贴区域输入一些文本。")

    left, center, right = st.columns([1.05, 2.6, 1.3], gap="medium")

    result = st.session_state.result
    with left:
        st.markdown("#### 🤖 数据处理智能体")
        if result is not None:
            top = next((s for s in st.session_state.chart_scores if s.get("allowed")), None)
            if top:
                st.caption(f"📊 当前数据最匹配：**{top['name']} {top['percent']}%**")
        with st.container(height=390):
            for msg in reversed(st.session_state.messages):
                is_user = msg.get("role") == "user"
                with st.container(border=True):
                    label = "🧑 你" if is_user else "🤖 智能体"
                    if msg.get("time"):
                        st.caption(f"{label} · {msg['time']}")
                    else:
                        st.caption(label)
                    st.markdown(msg.get("text", ""))
        input_col, send_col = st.columns([2, 1], gap="small")
        with input_col:
            st.text_input(
                "输入需求",
                key="chat_box",
                label_visibility="collapsed",
                placeholder="输入需求（回车发送）",
                on_change=_queue_prompt,
            )
        with send_col:
            st.button(
                "发送",
                key="chat_send_btn",
                on_click=_queue_prompt,
                use_container_width=True,
            )
        with st.expander(f"📜 处理日志（{len(st.session_state.logs)}）", expanded=False):
            if st.session_state.logs:
                st.code("\n".join(st.session_state.logs[-200:]), language=None)
            else:
                st.caption("暂无日志")

    with center:
        st.markdown("#### 📈 图表预览")
        _render_chart()

    with right:
        st.markdown("#### 🎯 图表选择（按匹配度）")
        if result is None:
            st.caption("处理数据后会在这里列出全部图表类型及匹配度。")
        elif not st.session_state.chart_scores:
            st.caption("暂无匹配度数据。")
        else:
            scores = st.session_state.chart_scores
            allowed_scores = [s for s in scores if s.get("allowed")]
            for item in allowed_scores[:4]:
                st.caption(f"• {item['name']}：**{item['percent']}%**（{item['reason']}）")

            kinds = [s["kind"] for s in scores]
            labels = {
                s["kind"]: f"{'⭐ ' if s.get('recommended') else ''}{s['name']} · 匹配度 {s['percent']}%"
                for s in scores
            }
            if st.session_state.get("chart_select") not in kinds:
                st.session_state.chart_select = (
                    st.session_state.chart_kind
                    if st.session_state.get("chart_kind") in kinds
                    else kinds[0]
                )
            chosen = st.selectbox(
                "选择图表（按匹配度从高到低排序）",
                kinds,
                format_func=lambda k: labels.get(k, k),
                key="chart_select",
            )
            chosen_item = next((s for s in scores if s["kind"] == chosen), None)
            if chosen_item:
                status_text = f"匹配度 {chosen_item['percent']}%：{chosen_item['reason']}"
                st.caption(status_text)
            if st.button(
                "🎨 绘制所选图表",
                type="primary",
                use_container_width=True,
                disabled=not (chosen_item and chosen_item.get("allowed")),
                key="btn_draw_chart",
            ):
                _select_chart(chosen)
                st.rerun()

        st.divider()
        st.markdown("#### 📄 输出信息")
        if result is None:
            st.caption("暂无结果。")
        else:
            dataset = result.dataset
            rows = len(dataset.frame) if dataset is not None and dataset.frame is not None else 0
            cols = len(dataset.frame.columns) if dataset is not None and dataset.frame is not None else 0
            st.markdown(
                f"- 有效文本：**{len(result.texts):,}** 条\n"
                f"- 输入表格：**{rows}** 行 × **{cols}** 列\n"
                f"- 输入文件：`{st.session_state.input_name or '—'}`\n"
                f"- 处理模式：**{'快速' if st.session_state.fast else '完整'}**"
            )
            note = (result.chart or {}).get("note") if isinstance(result.chart, dict) else None
            if st.session_state.chart_kind:
                score = _score_of(st.session_state.chart_kind)
                st.caption(
                    f"当前图表：**{charts.KIND_NAMES.get(st.session_state.chart_kind, st.session_state.chart_kind)}**"
                    + (f"（匹配度 {score}%）" if score is not None else "")
                )
            files = []
            for value in (result.paths or {}).values():
                if value and os.path.isfile(value):
                    files.append(value)
            chart_path = (result.chart or {}).get("path") if isinstance(result.chart, dict) else None
            if chart_path and os.path.isfile(chart_path) and chart_path not in files:
                files.append(chart_path)
            if result.ai_report_path and os.path.isfile(result.ai_report_path):
                files.append(result.ai_report_path)
            with st.expander(f"📂 下载文件（{len(files)}）", expanded=False):
                for i, path in enumerate(files):
                    name = os.path.basename(path)
                    try:
                        data = open(path, "rb").read()
                    except OSError:
                        continue
                    mime = "image/png" if name.lower().endswith(".png") else "text/csv" if name.lower().endswith(".csv") else "text/plain"
                    st.download_button(
                        f"⬇ 下载 {name}",
                        data=data,
                        file_name=name,
                        mime=mime,
                        key=f"download_{i}_{name}",
                        use_container_width=True,
                    )
            if note:
                with st.expander("📝 图表说明"):
                    st.markdown(note)
else:
    from crawler_streamlit import render_crawler

    render_crawler()
