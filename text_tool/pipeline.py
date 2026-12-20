"""统一处理流水线：读取 → 清洗 → 分析 → 统计 → AI → 可视化 → 落盘。

CLI（main.py）与图形界面（ui_main.py）都调用这里，保证两条入口行为一致：

- 输入格式由 ``text_tool.loader`` 自动识别（csv/tsv/txt/md/json/jsonl/xlsx/xls）；
- 统计与可视化都在本地完成，本地模型断线时由 ``plugins.fallback_plugin``
  自动切到离线规则引擎，流程不中断（需求 3）；
- 图表类型由数据本身的结构决定（需求 2），也允许用户/模型指定。
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field

import pandas as pd

from . import analyzer, charts, cleaner, loader, reporter, similarity
from plugins.manager import load_ai_plugin

#: 常用中文停用词（离线引擎与词云兜底共用）
STOPWORDS = {
    "的", "了", "和", "是", "在", "我", "有", "就", "不", "人", "都", "一", "一个",
    "上", "也", "很", "到", "说", "要", "去", "你", "会", "着", "没有", "看", "好",
    "自己", "这", "那", "他", "她", "它", "我们", "你们", "他们", "这个", "那个",
    "可以", "因为", "所以", "但是", "而且", "如果", "然后", "以及", "对于", "通过",
    "the", "and", "for", "with", "that", "this", "are", "was", "were", "from",
}


@dataclass
class PipelineOptions:
    path: str
    outdir: str = "output"
    text_col: str | None = None
    sheet: str | None = None
    algo: str = "jaccard"
    topk: int = 20
    no_sim: bool = False
    fast: bool = False
    batch_size: int = 128
    workers: int = 1
    limit: int | None = None
    enable_ai: bool = False
    ai_model: str | None = None
    ai_base_url: str | None = None
    ai_per_text: int = 3
    offline_fallback: bool = True
    chart: str = "auto"          # auto / 23 种图表键 / none
    palette: str = "viridis"
    max_sentences: int = 5
    max_analyze_rows: int = 5000  # 大表只抽样做文本分析，图表与明细仍用全量
    spacy_model: str = "zh_core_web_sm"
    ai_plugin: object | None = None


@dataclass
class PipelineResult:
    dataset: object = None
    texts: list = field(default_factory=list)
    analysis_df: object = None
    freq_df: object = None
    sim_df: object = None
    profile: dict = field(default_factory=dict)
    chart: dict | None = None
    ai: dict = field(default_factory=dict)
    paths: dict = field(default_factory=dict)
    ai_report_path: str | None = None
    degraded: bool = False
    ai_message: str = ""


def _noop(message):
    pass


def run(options: PipelineOptions, log=None) -> PipelineResult:
    """执行完整流程；``log`` 是可调用对象（print 或界面的日志函数）。"""
    log = log or _noop
    result = PipelineResult()

    # [1] 读取（自动识别格式）
    log("[1/5] 读取输入 ...")
    ds = loader.read_dataset(options.path, text_col=options.text_col,
                             sheet=options.sheet, limit=options.limit)
    profile = loader.profile_frame(ds.frame, ds.text_col)
    result.dataset, result.profile = ds, profile
    log(f"      {loader.describe_profile(profile)}")
    raw = ds.texts
    log(f"      共读取到 {len(raw)} 条文本（来源：{os.path.basename(options.path)}）。")
    if not raw:
        raise ValueError("输入文件里没有可处理的文本")

    # 大表（例如 9 万行的豆瓣电影）只抽样做 NLP，图表/明细仍然基于全量数据，
    # 否则 spaCy 会在大文件上耗掉几十分钟。
    frame = ds.frame
    if options.max_analyze_rows and len(raw) > options.max_analyze_rows:
        step = max(1, len(raw) // options.max_analyze_rows)
        kept = list(range(0, len(raw), step))[: options.max_analyze_rows]
        raw = [raw[i] for i in kept]
        log(f"⚠ 数据量较大（{len(frame)} 行），已等距抽取 {len(raw)} 行做文本分析；"
            f"图表与作品明细仍基于全部 {len(frame)} 行。")

    # [2] 清洗
    log("[2/5] 清洗文本 ...")
    texts = [cleaner.clean_text_enhanced(t) for t in raw]
    texts = [t for t in texts if t]
    if not texts:
        raise ValueError("所有文本清洗后为空，请检查输入内容")
    result.texts = texts
    log(f"      清洗后保留 {len(texts)} 条非空文本。")

    # [3] spaCy 分析
    mode = "⚡ 快速模式：跳过 NER 与句法分析" if options.fast else "完整模式"
    log(f"[3/5] spaCy 分析（模型：{options.spacy_model}，{mode}）...")
    results, counter = analyzer.analyze_texts(
        texts, model=options.spacy_model, batch_size=options.batch_size,
        n_process=options.workers, fast=options.fast,
    )
    if options.fast:
        log("      ⚡ 快速模式：句子按标点切分，实体识别已关闭（num_entities 恒为 0）")

    # [4] 统计与相似度
    log("[4/5] 统计与相似度 ...")
    analysis_df = reporter.build_analysis_df(results)
    freq_df = reporter.build_frequency_df(counter, topk=options.topk)
    result.analysis_df, result.freq_df = analysis_df, freq_df
    sim_df = None
    if not options.no_sim and len(texts) >= 2:
        try:
            rows = similarity.pairwise_similarity(texts, algo=options.algo)
            sim_df = pd.DataFrame(rows)
        except ValueError as e:
            log(f"⚠ 相似度计算跳过：{e}")
    result.sim_df = sim_df

    # [5] 保存统计结果
    log("[5/5] 输出结果 ...")
    paths = reporter.save_outputs(options.outdir, analysis_df, freq_df, sim_df, options.algo)
    result.paths = paths
    log("✅ 处理完成！生成的文件：")
    for key, value in paths.items():
        log(f"  - {key}: {os.path.basename(value)}")

    # 摘要
    log("=" * 40)
    log("📊 文本处理摘要")
    log("=" * 40)
    log(f"有效文本数: {len(analysis_df)}")
    log(f"总句子数: {int(analysis_df['num_sents'].sum())}")
    if options.fast:
        log("实体识别: 已关闭（快速模式）")
    else:
        log(f"识别到的实体数: {int(analysis_df['num_entities'].sum())}")
    log("Top 5 词频:")
    for _, row in freq_df.head(5).iterrows():
        log(f"  {row['word']}: {row['count']} 次")

    # AI 阶段
    plugin = options.ai_plugin
    if plugin is None and options.enable_ai:
        plugin = load_ai_plugin(
            enabled=True, model=options.ai_model, base_url=options.ai_base_url,
            offline_fallback=options.offline_fallback,
        )
    if options.enable_ai:
        _run_ai_stage(plugin, options, result, texts, stats_text=reporter.build_stats_summary(
            analysis_df, freq_df), log=log)

    # 可视化（需求 2：由数据内容自动决定图表类型，只出一张）
    if options.chart != "none":
        _run_chart_stage(options, plugin, result, log=log)

    return result


def _run_ai_stage(plugin, options, result, texts, stats_text, log):
    result.ai_message = ""
    if plugin is None:
        log("[警告] 未加载到 AI 插件，跳过 AI 处理。")
        return
    info = plugin.check_connection()
    result.ai_message = info.get("message", "")
    log(f"🤖 [AI] {info.get('message')}")
    result.degraded = bool(info.get("degraded") or getattr(plugin, "degraded", False))

    if not info.get("ok"):
        log("[警告] 本地模型不可用，已跳过 AI 处理（统计与可视化结果不受影响）。")
        return
    if result.degraded:
        log("⚠ 本地模型未连接，已自动切换到离线规则引擎：任务照常完成，精度有所下降。")

    ai = result.ai
    ai["model"] = info.get("model", options.ai_model)
    ai["host"] = info.get("host", options.ai_base_url)
    ai["mode"] = info.get("mode") or getattr(plugin, "mode", "model")
    ai["degraded"] = result.degraded

    log("🤖 [AI] 正在生成智能洞察，请稍候...")
    insight = plugin.generate_insight(stats_text, sample_texts=texts[:3])
    ai["insight"] = insight
    if insight:
        log("-" * 40)
        log("💡 AI 智能洞察：")
        log(insight)
        log("-" * 40)
    else:
        log(f"[警告] 洞察生成失败：{getattr(plugin, 'last_error', '') or '模型无返回'}")

    log("🤖 [AI] 正在生成内容总结 ...")
    summary = plugin.summarize(texts, stats_summary=stats_text,
                               max_sentences=options.max_sentences)
    ai["summary"] = summary
    if summary:
        log(f"📝 标题：{summary.get('title', '')}")
        if summary.get("summary"):
            log(f"📝 总结：{summary['summary']}")
        for point in summary.get("points") or []:
            log(f"   - {point}")
    else:
        log("[警告] 内容总结生成失败，本次不写入总结段落。")

    per_text_rows = None
    if options.ai_per_text and options.ai_per_text > 0:
        log(f"🤖 [AI] 正在逐条处理前 {options.ai_per_text} 条文本...")
        per_text_rows = plugin.analyze_texts(texts, max_items=options.ai_per_text)
        for row in per_text_rows or []:
            kw = "、".join(row.get("keywords") or []) or "-"
            log(f"  [{row.get('index', 0) + 1}] 关键词：{kw}")
            if row.get("summary"):
                log(f"      要点：{row['summary']}")
        if per_text_rows is None:
            log(f"[警告] 逐条处理失败：{getattr(plugin, 'last_error', '') or '模型无返回'}")
    ai["per_text"] = per_text_rows

    path = reporter.save_ai_report(
        options.outdir, insight, per_text_rows,
        model=str(ai.get("model") or ""), base_url=str(ai.get("host") or ""),
        summary=summary, mode=ai.get("mode"), degraded=result.degraded,
        chart=None,
    )
    result.ai_report_path = path
    log(f"📄 AI 报告已保存：{os.path.basename(path)}")


def _run_chart_stage(options, plugin, result, log):
    profile = result.profile or {}
    freq_rows = []
    if result.freq_df is not None and not result.freq_df.empty:
        freq_rows = list(zip(result.freq_df["word"], result.freq_df["count"]))

    prefer = options.chart if options.chart in charts.CHART_KINDS else "auto"
    ai_hint = None
    palette = options.palette
    title = ""
    subtitle = ""
    allowed = charts.alternatives(profile)
    if plugin is not None and options.enable_ai and not result.degraded:
        try:
            ai_hint = plugin.suggest_chart(profile, options=allowed)
        except TypeError:
            ai_hint = plugin.suggest_chart(profile)
        except Exception:
            ai_hint = None
        if ai_hint:
            log(f"🤖 [AI] 建议图表：{ai_hint.get('kind')}（{ai_hint.get('reason', '')}）")
            choice = charts.choose_chart(profile, prefer=prefer, ai_hint=ai_hint)
            if choice["kind"] == "wordcloud":
                hint = plugin.suggest_wordcloud(freq_rows, stats_summary="")
                if isinstance(hint, dict):
                    palette = hint.get("palette") or palette
                    title = hint.get("title") or ""
                    words = hint.get("keywords") or []
                    merged = [(w.get("word"), w.get("weight", 1)) for w in words
                              if isinstance(w, dict) and w.get("word")]
                    if len(merged) >= 3:
                        freq_rows = merged + freq_rows
    try:
        info = charts.build_chart(
            profile, result.dataset.frame if result.dataset else None, freq_rows,
            options.outdir, prefer=prefer, ai_hint=ai_hint,
            title=title, subtitle=subtitle, palette=palette,
            texts=result.texts,
        )
    except Exception as e:
        log(f"⚠ 可视化生成失败（不影响统计结果）：{e}")
        return
    result.chart = info
    source = {"user": "用户指定", "ai": "本地模型建议", "rule": "内置规则"}.get(
        info.get("source"), info.get("source"))
    log(f"🎨 可视化：{info['kind_name']}（{source}）→ {os.path.basename(info['path'])}")
    log(f"   选择理由：{info['reason']}")
    for row in info.get("tiers") or []:
        log(f"   {row['label']}：{row['count']:,} 条（{row['share'] * 100:.1f}%）")

    if result.ai_report_path:
        try:
            reporter.save_ai_report(
                options.outdir, result.ai.get("insight"), result.ai.get("per_text"),
                model=str(result.ai.get("model") or ""), base_url=str(result.ai.get("host") or ""),
                summary=result.ai.get("summary"), mode=result.ai.get("mode"),
                degraded=result.degraded, chart=info,
            )
        except Exception:
            pass
