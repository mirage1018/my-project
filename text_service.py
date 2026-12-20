"""文本处理智能体后端服务（无 Tkinter 界面）。

把课程设计2（智能体版）里原来由 ui_main.py 负责的智能体指令、参数、
后台流水线、AI 对话与源文件监听，全部搬到网页服务端；
图表状态仍由 text_tool.chart_web.ChartSession 维护，前端页面放在 web/text/。
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
import time

from text_tool import charts, pipeline
from text_tool import chart_web
from text_tool.similarity import ALGOS
from plugins.manager import DEFAULT_BASE_URL, DEFAULT_MODEL, load_ai_plugin

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ALLOWED_EXTS = set(chart_web.ALLOWED_EXT) | {".xls"}


def _build_chart_labels():
    labels = {"自动判断（推荐）": "auto"}
    for _group, kinds in charts.KIND_GROUPS.items():
        for kind in kinds:
            labels[f"{charts.KIND_NAMES[kind]}"] = kind
    labels["不生成图表"] = "none"
    return labels


CHART_LABELS = _build_chart_labels()

RUN_WORDS = ("开始", "处理", "分析", "运行", "跑", "执行", "开工", "干活")

WELCOME_TEXT = r"""👋 你好，我是你的数据处理智能体。

把文件路径直接发给我，再说一句「开始处理」，剩下的交给我：
· 📄 支持 csv / tsv / txt / md / json / jsonl / xlsx / xls，列和分隔符自动识别
· 📊 按数据特征计算每个图表的匹配度，处理完可直接在中间区域选图并绘图
· 💬 也可以直接用需求描述想看的图，例如「我想看各类别的占比」「用词云看关键词」
· 🤖 需要时接入本地 Ollama 做总结与洞察，连不上会自动降级，任务不中断
· ⚙ 算法、TopK、快速模式这些细节，在下方输入框直接说就行
· 🧭 处理过程与结果会实时显示在这块面板和中间图表区里

试试这样说：
  分析 D:\data\movies.csv
  我想看各类别的占比
  用快速模式处理
  换成饼图
  打开输出文件夹"""

HELP_TEXT = r"""我可以帮你做这些事：

📄 处理文件
  · 直接发路径：「分析 D:\data\movies.csv」
  · 只发路径：我先帮你选好文件，再问你要不要开始
  · 也可以点「选择文件」或把文件拖进页面

💬 理解需求
  · 「我想看各类别的占比」→ 饼图
  · 「看看随时间变化的趋势」→ 折线图
  · 「用词云看关键词」「统计词频」→ 词云 / 词频条形图
  · 「按地区画地图」「看看评分分布」→ 行政区划地图 / 评分分布
  · 处理后中间会列出每种图表的匹配度，点「🎯 选图」或说「换一种图」重新选择

⚙ 调参数
  · 「用快速模式」/「完整模式」：跳过或恢复实体识别与句法分析
  · 「跳过相似度」：省掉两两相似度计算
  · 「TopK 30」：调整词频保留数量
  · 「用 cosine 算法」：换相似度算法
  · 「启用本地模型」/「关闭模型」：控制 Ollama 参与
  · 「换成饼图」/「换一种图」：指定图表类型或重新选图

🖥 其他
  · 「打开输出文件夹」「测试连接」「清空对话」「帮助」
  · 页面右上角可以切换图表类型、普通/专业模式、导出 PNG / SVG

也可以直接问问题和闲聊；开了本地模型时，我会让模型来回答。"""

TIPS = r"""我暂时没接住这句话 🙈 试试这些：
· 分析 D:\data\movies.csv
· 我想看各类别的占比
· 用词云看关键词
· 用快速模式处理
· 换成饼图 / 换一种图
· 打开输出文件夹
· 帮助"""

#: 自然语言需求关键词 → 图表类型（比精确的中文图表名更宽松）
REQUIREMENT_RULES = (
    (("饼图", "饼状图", "占比", "比例", "份额", "构成", "组成", "百分比"), "pie"),
    (("环形图", "环形", "甜甜圈"), "donut"),
    (("矩形树图", "矩形树", "树状图", "树图"), "treemap"),
    (("堆叠柱状图", "堆叠柱", "堆叠"), "stacked"),
    (("散点图", "散点"), "scatter"),
    (("相关热图", "相关热力", "相关性", "相关系数", "相关", "热力图", "热力"), "corr"),
    (("网络图", "网络关系", "关系网络", "关系图谱", "图谱"), "network"),
    (("词云图", "词云", "关键词", "标签云"), "wordcloud"),
    (("词频条形图", "词频", "高频词", "热词", "出现次数", "词条统计"), "wordbar"),
    (("情感分布", "情感", "情绪", "正负面", "褒贬", "态度"), "sentiment"),
    (("共现网络", "共现", "共词"), "conet"),
    (("平行坐标", "平行"), "parallel"),
    (("降维散点", "降维", "主成分", "pca"), "pca"),
    (("雷达图", "雷达"), "radar"),
    (("聚合气泡图", "聚合气泡", "聚类", "分群", "气泡图", "气泡"), "cluster"),
    (("行政区划地图", "行政区划", "地图", "省份分布", "地区分布", "地域分布",
      "区域分布", "按省", "按地区", "按城市", "地域"), "regionmap"),
    (("评分分布", "评分段", "分数段", "分档"), "tier"),
    (("层级折线", "层级", "上下级", "下属地区"), "hierarchy"),
    (("时间热图", "时间热力", "日期热力"), "timeheat"),
    (("堆叠面积图", "堆叠面积", "面积图", "面积"), "area"),
    (("阶梯图", "阶梯"), "step"),
    (("折线图", "折线", "趋势", "走势", "随时间", "时间序列", "逐年", "逐月",
      "按月", "按年", "日期变化", "变化"), "line"),
    (("柱状图", "柱状", "排名", "排行", "对比", "比较", "数量", "多少", "频数",
      "统计"), "bar"),
    (("直方图", "直方", "分布"), "bar"),
    (("关系", "关联"), "scatter"),
    (("选图", "图表推荐", "画个图", "画一张图", "画图", "可视化", "出图",
      "图表", "图形", "展示", "显示", "看图"), "open"),
)


class TextSession(chart_web.ChartSession):
    """在图表会话上增加智能体对话、流水日志与监听状态。"""

    def __init__(self):
        super().__init__()
        self.chat: list[dict] = []
        self.logs: list[dict] = []
        self.watch = False

    def say(self, role: str, text: str):
        with self.lock:
            self.chat.append({"role": str(role), "text": str(text),
                              "time": time.strftime("%H:%M:%S")})
            self.chat = self.chat[-200:]
            self._touch()

    def append_log(self, text: str):
        with self.lock:
            self.logs.append({"time": time.strftime("%H:%M:%S"), "text": str(text)})
            self.logs = self.logs[-400:]
            self._touch()

    def state(self) -> dict:
        data = super().state()
        with self.lock:
            data["chat"] = list(self.chat)
            data["logs"] = list(self.logs)
            data["watch"] = bool(self.watch)
        return data


class TextService:
    """无界面版本的文本处理智能体：指令解析 + 流水线 + 上传/监听。"""

    def __init__(self, output_dir: str | None = None):
        self.session = TextSession()
        self.file_path = ""
        self.output_dir = os.path.abspath(output_dir or os.path.join(BASE_DIR, "output"))
        self.algo = "jaccard"
        self.topk = "20"
        self.no_sim = False
        self.fast = False
        self.enable_ai = True
        self.ai_model = DEFAULT_MODEL
        self.ai_base_url = DEFAULT_BASE_URL
        self.ai_per_text = "3"
        self.chart_label = "自动判断（推荐）"
        self.offline = True
        self.running = False
        self.last_result = None
        self.chart_context = None
        self.last_chart = None
        self.awaiting_choice = False
        self._watch = False
        self._watch_mtime = 0.0
        os.makedirs(self.output_dir, exist_ok=True)
        self.session.say("agent", WELCOME_TEXT)
        threading.Thread(target=self._watch_loop, daemon=True).start()

    # ------------------------------------------------------------------
    # 给 HTTP 层调用的小工具
    # ------------------------------------------------------------------
    @property
    def session_obj(self):
        return self.session

    def state(self) -> dict:
        data = self.session.state()
        data["settings"] = {
            "file_path": self.file_path,
            "output_dir": self.output_dir,
            "algo": self.algo,
            "topk": self.topk,
            "no_sim": self.no_sim,
            "fast": self.fast,
            "enable_ai": self.enable_ai,
            "ai_model": self.ai_model,
            "ai_base_url": self.ai_base_url,
            "ai_per_text": self.ai_per_text,
            "chart": self.chart_label,
            "offline": self.offline,
        }
        scores = data.get("chart_scores") or []
        recommended = next((row.get("kind") for row in scores
                            if row.get("recommended")), "")
        data["chart_picker"] = {
            "open": bool(self.awaiting_choice and not data.get("empty")),
            "recommended": recommended,
        }
        return data

    def set_watch(self, on: bool):
        self._watch = bool(on)
        self.session.watch = bool(on)
        with self.session.lock:
            self.session._touch()
        if not on:
            self.session.append_log("📡 已关闭源文件监听")
            return
        try:
            self._watch_mtime = os.path.getmtime(self.file_path) if self.file_path else 0.0
        except OSError:
            self._watch_mtime = 0.0
        self.session.append_log("📡 已开启源文件监听：文件一改就自动重画")

    def _watch_loop(self):
        while True:
            time.sleep(1.5)
            if not self._watch or self.running:
                continue
            if not self.file_path:
                continue
            try:
                mtime = os.path.getmtime(self.file_path)
            except OSError:
                continue
            if mtime > self._watch_mtime + 0.5:
                self._watch_mtime = mtime
                self.session.say("agent", "📡 源文件有更新，重新处理一次…")
                self.start_processing()

    # ------------------------------------------------------------------
    # 文件处理入口
    # ------------------------------------------------------------------
    def ingest(self, path: str):
        """上传 / 粘贴 / 表格编辑后的文件：设为当前文件并立即处理。"""
        if self.running:
            self.session.say("agent", "⏳ 当前任务还在跑，等它结束再处理新文件。")
            return
        path = os.path.abspath(path)
        if not os.path.isfile(path):
            self.session.say("agent", f"❌ 读不了这个文件：{path}")
            return
        self.file_path = path
        self.session.say("agent", f"📄 收到文件：{os.path.basename(path)}\n开始处理…")
        self.start_processing()

    def open_output_dir(self):
        try:
            os.makedirs(self.output_dir, exist_ok=True)
            os.startfile(self.output_dir)
        except Exception as e:  # noqa: BLE001 - 打开失败只提示
            self.session.say("agent", f"📁 打开输出目录失败：{e}")
            return False
        return True

    def open_registered_file(self, path: str) -> bool:
        """只允许打开本次处理结果里登记过的文件。"""
        result = self.last_result or getattr(self.session, "result", None)
        allowed = set()
        if result is not None:
            paths = getattr(result, "paths", None) or {}
            if isinstance(paths, dict):
                allowed.update(str(v) for v in paths.values() if v)
            report = getattr(result, "ai_report_path", None)
            if report:
                allowed.add(str(report))
        target = os.path.normcase(os.path.abspath(path or ""))
        for item in allowed:
            if target and os.path.normcase(os.path.abspath(item)) == target:
                try:
                    os.startfile(item)
                    return True
                except Exception:  # noqa: BLE001
                    break
        self.session.say("agent", "这个文件不在本次结果里，不能直接打开。")
        return False

    # ------------------------------------------------------------------
    # 智能体指令解析（移植自 ui_main.py）
    # ------------------------------------------------------------------
    def handle_text(self, text: str):
        text = (text or "").strip()
        if not text:
            return
        self.session.say("user", text)
        low = text.lower()

        if any(k in text for k in ("帮助", "help", "怎么用", "用法", "你能做什么", "能干嘛")):
            self.session.say("agent", HELP_TEXT)
            return
        if any(k in text for k in ("清空对话", "清空聊天", "清除对话", "重新开始")):
            with self.session.lock:
                self.session.chat = []
                self.session._touch()
            self.session.say("agent", "🧹 已清空对话。直接把文件路径发给我就能开始。")
            return
        if any(k in text for k in ("关闭参数", "收起参数", "关闭面板", "收起面板", "关掉参数")):
            self.session.say("agent", "⚙ 这里没有单独的参数面板，直接发指令就能改设置：\n"
                                      + self._settings_snapshot())
            return
        if any(k in text for k in ("打开参数", "参数面板", "设置面板", "改参数", "调参数")):
            self.session.say("agent", "⚙ 用指令就能改参数（快速模式 / 跳过相似度 / TopK 30 / "
                                      "用 cosine 算法 / 启用本地模型 / 换成饼图）。\n"
                                      + self._settings_snapshot())
            return
        if any(k in text for k in ("打开输出", "输出文件夹", "输出目录", "打开结果")):
            if self.open_output_dir():
                self.session.say("agent", f"📁 已打开输出目录：{self.output_dir}")
            return
        if any(k in text for k in ("测试连接", "测一下连接", "测试模型", "连上了吗", "连接测试")):
            self.session.say("agent", "🔌 正在测试本地模型连接，结果稍后显示。")
            threading.Thread(target=self._test_ai_worker, daemon=True).start()
            return
        if any(k in text for k in ("预览图表", "看看图", "预览一下", "查看图表")):
            if not self.last_chart:
                self.session.say("agent", "📊 还没有图表。先把文件发给我并说「开始处理」。")
            else:
                self.session.say("agent", "🖥 图表就在中间的图表区，可以悬停、缩放、双击放大。")
            return

        file_arg, raw_path = self._extract_path(text)
        if raw_path and not file_arg:
            self.session.say(
                "agent",
                f"🤔 我没找到这个文件：\n{raw_path}\n"
                "请确认路径是否正确（可以直接把文件拖进来，或点「📂 选择文件」）。")
            return

        notes = []
        if "快速" in text and not any(
                k in text for k in ("完整", "关闭快速", "取消快速", "不用快速", "不要快速")):
            self.fast = True
            notes.append("⚡ 快速模式")
        elif any(k in text for k in ("完整模式", "关闭快速", "取消快速",
                                     "不用快速", "不要快速", "全量分析")):
            self.fast = False
            notes.append("完整模式")
        if any(k in text for k in ("跳过相似度", "不算相似度", "关闭相似度", "不要相似度")):
            self.no_sim = True
            notes.append("跳过相似度")
        elif any(k in text for k in ("开启相似度", "计算相似度", "恢复相似度")):
            self.no_sim = False
            notes.append("计算相似度")
        m = re.search(r"(?:top\s*k|topk|词频|前)\s*[:：]?\s*(\d{1,4})", text, re.I)
        if m:
            self.topk = m.group(1)
            notes.append(f"TopK={m.group(1)}")
        algo = next((a for a in ALGOS if a in low), None)
        if algo:
            self.algo = algo
            notes.append(f"算法={algo}")
        ai_off = (any(k in text for k in ("关闭ai", "关闭模型", "不用模型", "关掉模型"))
                  or ("关闭" in text and "ai" in low))
        ai_on = any(k in low for k in ("开启ai", "启用ai", "用模型", "开启模型", "启用模型"))
        if ai_on and not ai_off:
            self.enable_ai = True
            notes.append("启用本地模型")
        elif ai_off:
            self.enable_ai = False
            notes.append("关闭本地模型")

        understood = None
        req_label = self._match_chart_label(text)
        requirement_kind = CHART_LABELS.get(req_label, "") if req_label else ""
        requirement_keyword = ""
        if req_label:
            understood = req_label
        else:
            sem = self._requirement_chart(text)
            if sem:
                kind, requirement_keyword = sem
                if kind == "open":
                    self._open_chart_picker()
                    return
                requirement_kind = kind
                understood = charts.KIND_NAMES.get(kind, kind)
                if understood in CHART_LABELS:
                    req_label = understood

        chart_label = req_label
        if chart_label:
            self.chart_label = chart_label
            notes.append(f"图表={chart_label}")

        if file_arg:
            self.file_path = file_arg

        if any(k in text for k in RUN_WORDS):
            if self.running:
                self.session.say("agent", "⏳ 正在处理中，等这次完成再开始下一次。")
                return
            if not (file_arg or (self.file_path and os.path.isfile(self.file_path))):
                understood_text = ""
                if chart_label and requirement_kind not in ("", "auto", "none"):
                    understood_text = (f"🎯 已理解你的需求：用「{chart_label}」呈现"
                                       + (f"（识别到关键词「{requirement_keyword}」）"
                                          if requirement_keyword else "") + "。\n")
                self.session.say(
                    "agent",
                    understood_text
                    + "📄 还没有选文件。请直接发文件路径（例如 D:\\data\\movies.csv），"
                      "或点右上角「📂 选择文件」/把文件拖进页面，选好后我会开始处理。")
                return
            self.start_processing()
            return

        if chart_label:
            if CHART_LABELS.get(chart_label) == "none":
                self.session.say("agent", "🎨 已设为「不生成图表」，下次处理不会出图。")
                return
            if not self.chart_context:
                self.session.say(
                    "agent",
                    f"🎯 已理解你的需求：用「{chart_label}」呈现"
                    + (f"（识别到关键词「{requirement_keyword}」）"
                       if requirement_keyword else "")
                    + "。\n把文件发给我并说「开始处理」，或者点「📂 选择文件」，"
                      "处理完成后我会按这个类型出图。")
                return
            self.chart_label = chart_label
            if requirement_kind == "auto":
                self.awaiting_choice = False
                self.rerender_chart()
                return
            if requirement_kind not in self.session._allowed():
                pct = self._match_percent(requirement_kind)
                rec = self._recommended_kind()
                self.chart_label = "自动判断（推荐）"
                self.awaiting_choice = True
                with self.session.lock:
                    self.session._touch()
                self.session.say(
                    "agent",
                    f"🤔 我理解你想用「{understood}」，但它和当前数据不匹配（匹配度 {pct}%）。\n"
                    f"更推荐：{rec}。\n已打开图表选择面板，可以从匹配度高的图表里挑一个。")
                return
            self.awaiting_choice = False
            self.rerender_chart()
            return
        if any(k in text for k in ("换一种图", "换个图", "换张图", "换图",
                                   "换一张图", "重新画", "再画一张")):
            if not self.chart_context:
                self.session.say("agent", "📊 还没有处理过数据，先发文件并说「开始处理」。")
                return
            self._open_chart_picker()
            return

        if notes:
            self.session.say("agent", "✅ 已更新：" + "、".join(notes) + "\n" + self._settings_snapshot())
            return

        if file_arg:
            self.session.say(
                "agent",
                f"📄 已选好文件：{os.path.basename(file_arg)}\n"
                "要现在开始分析吗？直接说「开始」或「分析这个文件」就行。")
            return

        if self.enable_ai:
            self.session.say("agent", "● 思考中…")
            threading.Thread(target=self._ask_model_worker, args=(text,), daemon=True).start()
        else:
            self.session.say("agent", TIPS)

    def _settings_snapshot(self):
        return (f"当前：{'⚡ 快速' if self.fast else '完整模式'}"
                f" · 算法 {self.algo} · TopK {self.topk}"
                f" · 图表 {self.chart_label}"
                f" · 本地模型{'开' if self.enable_ai else '关'}")

    def _chart_menu_text(self):
        common = ["评分分布", "折线图", "柱状图", "饼图", "环形图", "散点图",
                  "词云", "词频条形图", "情感分布"]
        return ("🎨 已打开图表选择面板（匹配度从高到低）。也可以直接说「换成<类型>」：\n  "
                + " · ".join(common)
                + "\n\n全部 23 种类型也可以点右上角的图表类型下拉框选择。")

    def _requirement_chart(self, text):
        """从自然语言需求里猜图表类型，返回 (kind, keyword) 或 None。"""
        low = (text or "").lower()
        for keywords, kind in REQUIREMENT_RULES:
            for kw in keywords:
                if kw in low:
                    return kind, kw
        return None

    def _current_allowed(self):
        result = self.session.result
        if result is None:
            return None
        profile = getattr(result, "profile", {}) or {}
        try:
            return [k for k in charts.CHART_KINDS if charts.kind_allowed(k, profile)]
        except Exception:  # noqa: BLE001
            return None

    def _match_percent(self, kind):
        result = self.session.result
        if result is None:
            return 0
        try:
            for row in charts.chart_match_scores(getattr(result, "profile", {}) or {}):
                if row.get("kind") == kind:
                    return int(row.get("percent") or 0)
        except Exception:  # noqa: BLE001
            pass
        return 0

    def _recommended_kind(self):
        result = self.session.result
        if result is not None:
            try:
                for row in charts.chart_match_scores(getattr(result, "profile", {}) or {}):
                    if row.get("recommended"):
                        return f"{row.get('name')}（{row.get('percent')}%）"
            except Exception:  # noqa: BLE001
                pass
        return "自动判断"

    def _open_chart_picker(self):
        if not self.chart_context or self.session.result is None:
            self.session.say(
                "agent",
                "📊 还没有处理好的数据。先发文件或点「📂 选择文件」，"
                "处理完成后我再让你按匹配度选图。")
            return False
        self.awaiting_choice = True
        with self.session.lock:
            self.session._touch()
        self.session.say(
            "agent",
            "🎨 已打开图表选择面板：中间会按数据匹配度从高到低列出可用图表"
            "（推荐项已标出），点一种就能在中间原地绘图。")
        return True

    def _match_chart_label(self, text):
        text = text or ""
        for phrase in ("自动判断", "自动选图", "自动决定", "让ai选"):
            if phrase in text:
                return "自动判断（推荐）"
        for phrase in ("不生成图表", "不要图表", "不用图表", "不要图"):
            if phrase in text:
                return "不生成图表"
        for label in sorted(CHART_LABELS, key=len, reverse=True):
            if label in text:
                return label
        return None

    def _clean_path_text(self, raw):
        text = str(raw).strip().strip('"\'`“”‘’')
        text = text.rstrip("。，、；：！？）】》」,.;:!?)]}>")
        m = re.search(r"\.(?:csv|tsv|txt|md|json|jsonl|xlsx|xls)\b", text, re.I)
        if m:
            text = text[:m.end()]
        return text.strip()

    def _extract_path(self, text):
        text = text or ""
        candidates = []
        for pattern in (r'["“]([^"”]+)["”]', r"['‘]([^'’]+)['’]"):
            for m in re.finditer(pattern, text):
                cleaned = self._clean_path_text(m.group(1))
                if cleaned:
                    candidates.append(cleaned)
        for m in re.finditer(r"([A-Za-z]:[\\/][^\r\n]+)", text):
            cleaned = self._clean_path_text(m.group(1))
            if cleaned:
                candidates.append(cleaned)
        for m in re.finditer(
                r"([^\s\"'，。；、（）()\[\]{}]+\.(?:csv|tsv|txt|md|json|jsonl|xlsx|xls))",
                text, re.I):
            cleaned = self._clean_path_text(m.group(1))
            if cleaned:
                candidates.append(cleaned)
        for candidate in candidates:
            resolved = self._resolve_path(candidate)
            if resolved:
                return resolved, candidate
        return (None, candidates[0] if candidates else None)

    def _resolve_path(self, raw):
        if not raw:
            return None
        text = self._clean_path_text(raw)
        if not text:
            return None
        variants = [text]
        parts = text.split()
        for n in range(len(parts) - 1, 0, -1):
            variants.append(" ".join(parts[:n]))
        for candidate in variants:
            candidate = candidate.strip().strip('"\'`')
            if not candidate:
                continue
            paths = [os.path.expanduser(candidate)]
            if not os.path.isabs(candidate):
                paths.append(os.path.join(os.getcwd(), candidate))
                paths.append(os.path.join(BASE_DIR, candidate))
                paths.append(os.path.join(BASE_DIR, os.path.basename(candidate)))
            for p in paths:
                try:
                    if os.path.isfile(p):
                        return os.path.abspath(os.path.normpath(p))
                except OSError:
                    continue
        return None

    # ------------------------------------------------------------------
    # AI 对话 / 连接测试
    # ------------------------------------------------------------------
    def _ask_model_worker(self, text):
        try:
            plugin = load_ai_plugin(
                enabled=True,
                model=self.ai_model or DEFAULT_MODEL,
                base_url=self.ai_base_url or DEFAULT_BASE_URL,
                offline_fallback=bool(self.offline),
            )
            info = plugin.check_connection()
            if not info.get("ok"):
                self.session.say("agent", "🤖 本地模型还没连上（" + str(info.get("message"))
                                 + "）。\n" + TIPS)
                return
            prompt = ("你是「数据处理智能体」的对话助手。用户正在使用一个本地数据处理工具"
                      "（数据处理、词频、相似度、图表）。\n"
                      f"用户说：{text}\n"
                      "请用中文简短回答（不超过 120 字）。如果用户想看某种图表，"
                      "请直接说明图表类型；如果用户想处理文件，"
                      "提醒他直接发文件路径并说「开始处理」。")
            reply = plugin.chat(prompt)
            if reply:
                self.session.say("agent", str(reply).strip())
            else:
                self.session.say("agent", "🤖 模型没有给出回答。\n" + TIPS)
        except Exception as e:  # noqa: BLE001
            self.session.say("agent", f"🤖 对话失败：{e}\n" + TIPS)

    def _test_ai_worker(self):
        try:
            plugin = load_ai_plugin(enabled=True,
                                    model=self.ai_model or DEFAULT_MODEL,
                                    base_url=self.ai_base_url or DEFAULT_BASE_URL)
            info = plugin.check_connection()
            ok = bool(info.get("ok"))
            self.session.append_log(f"[AI 自检] {info.get('message')}")
            self.session.say("agent", "🔌 连接测试：" + ("成功，本地模型可用。" if ok
                                                     else f"失败（{info.get('message')}）。"))
        except Exception as e:  # noqa: BLE001
            self.session.append_log(f"[AI 自检] 出错：{e}")
            self.session.say("agent", f"🔌 连接测试出错：{e}")

    # ------------------------------------------------------------------
    # 主流程
    # ------------------------------------------------------------------
    def start_processing(self):
        if self.running:
            self.session.say("agent", "⏳ 正在处理中，等这次完成再开始下一次。")
            return
        file_path = (self.file_path or "").strip()
        if not file_path or not os.path.exists(file_path):
            self.session.say(
                "agent",
                "📄 还没选到有效文件。\n"
                "直接把文件路径发给我（例如 D:\\data\\movies.csv），或者点「📂 选择文件」。")
            return
        try:
            topk = int(self.topk)
            if topk <= 0:
                raise ValueError
        except Exception:  # noqa: BLE001
            self.topk = "20"
            self.session.say("agent", "🔢 词频 TopK 需要是正整数，我已经帮你改回 20 了。再发一次「开始」就行。")
            return
        try:
            ai_per_text = int(self.ai_per_text or 0)
        except Exception:  # noqa: BLE001
            ai_per_text = 0

        self.running = True
        self.last_chart = None
        self.chart_context = None
        self.awaiting_choice = False
        params = {
            "file_path": file_path,
            "outdir": self.output_dir,
            "algo": self.algo,
            "topk": topk,
            "no_sim": self.no_sim,
            "fast": self.fast,
            "enable_ai": self.enable_ai,
            "ai_model": self.ai_model or DEFAULT_MODEL,
            "ai_base_url": self.ai_base_url or DEFAULT_BASE_URL,
            "ai_per_text": ai_per_text,
            "chart": CHART_LABELS.get(self.chart_label, "auto"),
            "offline": bool(self.offline),
        }
        mode = "⚡ 快速模式" if self.fast else "完整模式"
        self.session.set_running(f"正在处理 {os.path.basename(file_path)}…")
        self.session.say(
            "agent",
            f"🚀 开始处理：{os.path.basename(file_path)}\n"
            f"模式：{mode} · 算法：{self.algo} · TopK：{topk}"
            f" · 图表：{self.chart_label}\n"
            f"输出目录：{self.output_dir}\n"
            "处理过程会实时显示在日志里，完成后我会汇总结果。")
        threading.Thread(target=self.run_pipeline, args=(params,), daemon=True).start()

    def run_pipeline(self, params):
        ai_plugin = load_ai_plugin(
            enabled=params["enable_ai"],
            model=params["ai_model"],
            base_url=params["ai_base_url"],
            offline_fallback=params.get("offline", True),
        )
        ok = False
        try:
            options = pipeline.PipelineOptions(
                path=params["file_path"],
                outdir=params["outdir"],
                algo=params["algo"],
                topk=params["topk"],
                no_sim=params["no_sim"],
                fast=params.get("fast", False),
                enable_ai=params["enable_ai"],
                ai_model=params["ai_model"],
                ai_base_url=params["ai_base_url"],
                ai_per_text=params.get("ai_per_text", 0),
                offline_fallback=params.get("offline", True),
                chart=params.get("chart", "auto"),
                ai_plugin=ai_plugin,
            )
            result = pipeline.run(options, log=self.session.append_log)

            freq_rows = []
            if result.freq_df is not None and not result.freq_df.empty:
                freq_rows = list(zip(result.freq_df["word"], result.freq_df["count"]))
            self.chart_context = {
                "profile": result.profile or {},
                "frame": result.dataset.frame if result.dataset else None,
                "freq_rows": freq_rows,
                "texts": result.texts,
                "outdir": params["outdir"],
                "palette": "viridis",
            }
            self.last_result = result
            self.last_chart = getattr(result, "chart", None) or None
            self.session.load(result, params)
            info = getattr(result, "chart", None) or {}
            self.awaiting_choice = bool(
                params.get("chart") == "auto" and info.get("kind"))
            if self.awaiting_choice:
                with self.session.lock:
                    self.session._touch()
            self.session.say("agent", self._compose_summary(result, params))
            ok = True
        except Exception as e:  # noqa: BLE001
            self.session.append_log(f"\n❌ 运行出错: {e}")
            hint = ""
            if params["enable_ai"]:
                try:
                    hint = ai_plugin.explain_error(str(e), context="网页版文本处理流程") or ""
                except Exception:  # noqa: BLE001
                    hint = ""
                if hint:
                    self.session.append_log(f"💡 AI 排错建议：{hint}")
            self.session.say(
                "agent",
                f"❌ 处理失败：{e}\n" + (f"💡 建议：{hint}" if hint else "")
                + "\n检查文件格式/路径后再试一次，或在输入框里调整设置。")
        finally:
            self.running = False
            if not ok:
                with self.session.lock:
                    self.session.running = False
                    self.session.status_text = "处理失败，请查看对话"
                    self.session._touch()

    def _compose_summary(self, result, params):
        lines = []
        n = len(result.texts) if result.texts is not None else 0
        lines.append(f"✅ 处理完成，共分析 {n:,} 条有效文本。")
        if params.get("fast"):
            lines.append("模式：⚡ 快速（跳过实体识别与句法分析）")
        if getattr(result, "degraded", False):
            lines.append("本地模型不可用，已自动降级到离线规则引擎，结果仍然可用。")
        chart = getattr(result, "chart", None) or {}
        if chart:
            lines.append(f"📊 图表：{chart.get('kind_name', '')}"
                         f"（{chart.get('reason', '')}）")
            if chart.get("path"):
                lines.append(f"   {os.path.basename(chart['path'])}")
        else:
            lines.append("📊 本次未生成图表。")
        paths = getattr(result, "paths", None) or {}
        if isinstance(paths, dict) and paths:
            names = [os.path.basename(str(v)) for v in paths.values() if v]
            if names:
                lines.append("📁 输出文件：" + "、".join(names[:8]))
        report = getattr(result, "ai_report_path", None)
        if report:
            lines.append("🤖 AI 报告：" + os.path.basename(str(report)))
        lines.append("目录：" + os.path.abspath(params.get("outdir") or "output"))
        if getattr(self, "awaiting_choice", False):
            lines.append("🎨 中间区域已按匹配度列出可用图表（推荐项已标出），"
                         "选一种后直接在中间图表区绘图，不会弹出新窗口。")
        elif chart and chart.get("kind") == "tier":
            lines.append("中间图表区里可以直接点柱子看每档代表作品，也能悬停看数、缩放和双击放大；"
                         "想换图直接说「换成饼图」或点「🎯 选图」。")
        elif chart:
            lines.append("中间图表区里可以悬停看数、缩放、导出图片；"
                         "想换一种图直接说「换成饼图」或点「🎯 选图」。")
        else:
            lines.append("想再跑一次或调整参数，直接告诉我就行。")
        return "\n".join(lines)

    def rerender_chart(self):
        key = CHART_LABELS.get(self.chart_label, "auto")
        ctx = self.chart_context
        if not ctx:
            self.session.say("agent", "📊 还没有处理过数据，先把文件发给我并说「开始处理」。")
            return
        if key == "none":
            self.session.say("agent", "🎨 当前选择是「不生成图表」，换一种类型后再试。")
            return
        prefer = "auto" if key == "auto" else key
        try:
            info = charts.build_chart(
                ctx["profile"], ctx["frame"], ctx["freq_rows"], ctx["outdir"],
                prefer=prefer, texts=ctx["texts"], palette=ctx.get("palette", "viridis"),
            )
        except Exception as e:  # noqa: BLE001
            self.session.say("agent", f"❌ 换图失败：{e}")
            return
        self.last_chart = info
        self.awaiting_choice = False
        try:
            self.session.action({"action": "kind", "kind": info["kind"]})
        except Exception:  # noqa: BLE001
            pass
        self.session.append_log(
            f"🔁 已重新出图：{info['kind_name']}（{info['reason']}）"
            f"→ {os.path.basename(info['path'])}")
        self.session.say(
            "agent",
            f"🎨 已换成「{info['kind_name']}」。\n理由：{info.get('reason', '')}\n"
            f"文件：{os.path.basename(info.get('path') or '')}")

    # ------------------------------------------------------------------
    # 覆盖 ChartSession.action：接管指令/监听/打开文件/打开目录
    # ------------------------------------------------------------------
    def action(self, payload: dict) -> dict:
        if not isinstance(payload, dict):
            return self.state()
        action = str(payload.get("action") or "")
        if action == "command":
            text = payload.get("text") or payload.get("value") or ""
            threading.Thread(target=self.handle_text, args=(str(text),), daemon=True).start()
            return self.state()
        if action == "watch":
            self.set_watch(bool(payload.get("on")))
            return self.state()
        if action == "open_output":
            self.open_output_dir()
            return self.state()
        if action == "open_file":
            self.open_registered_file(str(payload.get("path") or ""))
            return self.state()
        if action == "kind":
            kind = str(payload.get("kind") or "")
            try:
                allowed = self.session._allowed()
            except Exception:  # noqa: BLE001
                allowed = []
            if kind in allowed:
                name = charts.KIND_NAMES.get(kind)
                if name and name in CHART_LABELS:
                    self.chart_label = name
                self.awaiting_choice = False
                self.session.action(payload)
                pct = self._match_percent(kind)
                with self.session.lock:
                    if not self.session.chat or self.session.chat[-1].get("text") != (
                            f"🎯 已选择图表：{charts.KIND_NAMES.get(kind, kind)}"
                            f"（数据匹配度 {pct}%）"):
                        self.session.chat.append({
                            "role": "agent",
                            "text": (f"🎯 已选择图表：{charts.KIND_NAMES.get(kind, kind)}"
                                     f"（数据匹配度 {pct}%）"),
                            "time": time.strftime("%H:%M:%S"),
                        })
                        self.session.chat = self.session.chat[-200:]
                    self.session._touch()
                return self.state()
            if kind:
                self.session.say("agent", "这个图表类型和当前数据不匹配，请从图表选择面板里选择可用类型。")
            return self.state()
        if action == "open_picker":
            self._open_chart_picker()
            return self.state()
        if action == "dismiss_picker":
            self.awaiting_choice = False
            with self.session.lock:
                self.session._touch()
            return self.state()
        self.session.action(payload)
        return self.state()
