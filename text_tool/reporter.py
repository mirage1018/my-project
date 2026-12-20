"""结果输出：pandas 汇总、CSV 导出、终端报告、Vizify 可选可视化。"""
import os
import pandas as pd


def build_analysis_df(results):
    return pd.DataFrame([{
        "id": i,
        "num_tokens": r["num_tokens"],
        "num_sents": r["num_sents"],
        "num_entities": len(r["entities"]),
        "tokens_preview": " ".join(r["tokens"][:15]),
    } for i, r in enumerate(results)])


def build_frequency_df(counter, topk=20):
    return pd.DataFrame(counter.most_common(topk), columns=["word", "count"])


def build_stats_summary(analysis_df, freq_df):
    """把统计结果压成一段文字，作为本地模型的输入上下文。"""
    if analysis_df is None or analysis_df.empty:
        return "有效文本数：0"
    parts = [f"有效文本数：{len(analysis_df)}"]
    parts.append(f"总句子数：{int(analysis_df['num_sents'].sum())}")
    parts.append(f"平均有效词数：{analysis_df['num_tokens'].mean():.1f}")
    if freq_df is not None and not freq_df.empty:
        parts.append("Top 5 词频：" + "、".join(freq_df.head(5)["word"].tolist()))
    return "；".join(parts)


def save_ai_report(outdir, insight, per_text_rows, model="", base_url="",
                   summary=None, mode=None, degraded=False, chart=None):
    """把 AI 总结、洞察、逐条要点与可视化说明写成 markdown，便于放进实验报告。

    ``summary``/``mode``/``degraded``/``chart`` 是后加的参数，保持旧调用方式可用。
    """
    os.makedirs(outdir, exist_ok=True)
    path = os.path.join(outdir, "ai_report.md")
    with open(path, "w", encoding="utf-8") as f:
        f.write("# AI 数据处理报告\n\n")
        if model:
            f.write(f"- 模型：{model}\n")
        if base_url:
            f.write(f"- 服务地址：{base_url}\n")
        mode_name = {"model": "本地 Ollama 模型", "offline": "离线规则引擎"}.get(mode or "", "")
        if mode_name:
            f.write(f"- 运行模式：{mode_name}\n")
        if degraded:
            f.write("- 说明：本地模型不可用，已自动降级到离线规则引擎，"
                    "统计与图表照常生成，总结精度有所下降。\n")
        f.write("\n")

        if summary:
            title = (summary.get("title") or "").strip()
            if title:
                f.write(f"## 内容总结：{title}\n\n")
            else:
                f.write("## 内容总结\n\n")
            body = (summary.get("summary") or "").strip()
            if body:
                f.write(body + "\n\n")
            points = [str(p).strip() for p in (summary.get("points") or []) if str(p).strip()]
            if points:
                f.write("要点：\n\n")
                for point in points[:10]:
                    f.write(f"- {point}\n")
                f.write("\n")
            keywords = [str(k).strip() for k in (summary.get("keywords") or []) if str(k).strip()]
            if keywords:
                f.write("关键词：" + "、".join(keywords[:12]) + "\n\n")

        f.write("## 智能洞察\n\n")
        f.write((insight or "（未生成）").strip() + "\n\n")

        if per_text_rows:
            f.write("## 逐条要点与关键词\n\n")
            f.write("| # | 关键词 | 要点 |\n|---|---|---|\n")
            for row in per_text_rows:
                kw = "、".join(row.get("keywords") or []) or "-"
                text = (row.get("summary") or "").replace("|", "/")
                f.write(f"| {row.get('index', 0) + 1} | {kw} | {text} |\n")
            f.write("\n")

        if chart:
            kind_name = chart.get("kind_name") or chart.get("kind") or ""
            source = {"user": "用户指定", "ai": "本地模型建议", "rule": "内置规则"}.get(
                chart.get("source"), chart.get("source") or "")
            f.write("## 可视化\n\n")
            f.write(f"- 图表类型：{kind_name}（来源：{source}）\n")
            if chart.get("reason"):
                f.write(f"- 选择理由：{chart['reason']}\n")
            if chart.get("path"):
                f.write(f"- 图片文件：{os.path.basename(chart['path'])}\n")
    return path


def save_outputs(outdir, analysis_df, freq_df, sim_df, sim_algo):
    os.makedirs(outdir, exist_ok=True)
    paths = {}

    p = os.path.join(outdir, "analysis.csv")
    analysis_df.to_csv(p, index=False, encoding="utf-8-sig")
    paths["analysis"] = p

    p = os.path.join(outdir, "frequency.csv")
    freq_df.to_csv(p, index=False, encoding="utf-8-sig")
    paths["frequency"] = p

    if sim_df is not None and not sim_df.empty:
        p = os.path.join(outdir, f"similarity_{sim_algo}.csv")
        sim_df.to_csv(p, index=False, encoding="utf-8-sig")
        paths["similarity"] = p
    return paths


def print_report(analysis_df, freq_df, sim_df, note=None):
    print("\n" + "=" * 62)
    print(" 文本处理报告（Beta）")
    print("=" * 62)
    print(f" 处理文本数        : {len(analysis_df)}")
    print(f" 平均有效 token 数 : {analysis_df['num_tokens'].mean():.2f}")
    print(f" 总句子数          : {int(analysis_df['num_sents'].sum())}")
    if note:
        print(f" 识别到的实体总数  : （快速模式已关闭 NER）")
    else:
        print(f" 识别到的实体总数  : {int(analysis_df['num_entities'].sum())}")
    print("-" * 62)
    print(" Top 词频：")
    for _, row in freq_df.head(10).iterrows():
        print(f"   {row['word']:<16} {row['count']}")
    if sim_df is not None and not sim_df.empty:
        print("-" * 62)
        print(f" 相似度 Top 5（算法：{sim_df.iloc[0]['algo']}）：")
        top = sim_df.sort_values("score", ascending=False).head(5)
        for _, row in top.iterrows():
            print(f"   {row['score']:.4f}  [{row['id_i']}] {row['text_i']}  <->  "
                  f"[{row['id_j']}] {row['text_j']}")
    print("=" * 62)


def try_vizify(outdir, analysis_df, freq_df, sim_df):
    """尝试用 Vizify 生成可视化。

    注意：Vizify 各版本 API 差异较大，下面按常见入口做探测。
    如果你的版本入口不同，请直接修改本函数中的调用部分。
    """
    try:
        import vizify
    except ImportError:
        print("[Vizify] 未安装，跳过可视化。安装：pip install vizify")
        return None

    try:
        # 入口 1：create_dashboard(...)
        if hasattr(vizify, "create_dashboard"):
            dash = vizify.create_dashboard(title="Text Tool Beta")
            dash.add_table(analysis_df, name="analysis")
            dash.add_table(freq_df, name="frequency")
            if sim_df is not None and not sim_df.empty:
                dash.add_table(sim_df, name="similarity")
            out = os.path.join(outdir, "vizify_dashboard")
            dash.save(out)
            print(f"[Vizify] 仪表盘已保存：{out}")
            return out

        # 入口 2：report(data, output=...)
        if hasattr(vizify, "report"):
            out = os.path.join(outdir, "vizify_report.html")
            data = {"analysis": analysis_df, "frequency": freq_df}
            if sim_df is not None and not sim_df.empty:
                data["similarity"] = sim_df
            vizify.report(data, output=out)
            print(f"[Vizify] 报告已保存：{out}")
            return out

        print("[Vizify] 已安装，但未识别到已知入口。请参考其官方文档调整 try_vizify()。")
        return None
    except Exception as e:
        print(f"[Vizify] 调用失败（可能需按版本调整 API）：{e}")
        return None