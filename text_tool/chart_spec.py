"""把分析结果转换成网页图表规格（ECharts 全量 + Plotly 分析模式）。

网页端只负责 ``setOption(spec["echarts"])`` 或 ``Plotly.react(...)``，
图表类型判断、数据挑选、分档统计仍然全部由 Python 完成，离线可用。
"""

from __future__ import annotations

import math

from . import charts

#: ECharts 默认主题色（和页面 CSS 呼应）
COLORS = [
    "#4d6bfe", "#22a06b", "#f59f00", "#e8590c", "#7048e8",
    "#1098ad", "#d6336c", "#5c940d", "#868e96", "#fab005",
]
GRAY = "#c3c9d4"
ANALYSIS_KINDS = {"scatter", "corr", "parallel", "pca", "radar", "cluster"}


def _color(index: int) -> str:
    return COLORS[index % len(COLORS)]


def _base(title: str, subtitle: str, legend: bool = False) -> dict:
    option = {
        "backgroundColor": "transparent",
        "animationDuration": 320,
        "color": COLORS,
        "title": {
            "text": title or "",
            "subtext": subtitle or "",
            "left": "center",
            "top": 4,
            "textStyle": {"fontSize": 16, "fontWeight": "600", "color": "#1f2430"},
            "subtextStyle": {"fontSize": 11, "color": "#8a94a6"},
        },
        "tooltip": {"trigger": "item", "confine": True},
        "grid": {"left": 64, "right": 32, "top": 78, "bottom": 62},
        "toolbox": {
            "right": 12,
            "top": 6,
            "feature": {
                "saveAsImage": {"title": "保存图片", "pixelRatio": 2},
                "dataView": {"readOnly": True, "title": "查看数据"},
                "restore": {"title": "重置"},
            },
        },
    }
    if legend:
        option["legend"] = {"top": 46, "type": "scroll", "textStyle": {"fontSize": 11}}
    return option


def _axis(name: str = "", *, category: list | None = None, rotate: int = 0) -> dict:
    axis = {
        "name": name,
        "nameLocation": "middle",
        "nameGap": 30,
        "nameTextStyle": {"fontSize": 11, "color": "#5b6472"},
        "axisLine": {"lineStyle": {"color": "#d7dbe3"}},
        "axisLabel": {"fontSize": 10, "color": "#5b6472", "rotate": rotate},
        "splitLine": {"lineStyle": {"color": "#edf0f5", "type": "dashed"}},
    }
    if category is not None:
        axis["type"] = "category"
        axis["data"] = category
        axis["boundaryGap"] = True
    return axis


def _value_axis(name: str = "") -> dict:
    axis = _axis(name)
    axis["type"] = "value"
    axis["nameGap"] = 48
    axis.pop("boundaryGap", None)
    return axis


def _series_line(name: str, values: list, color: str, *, smooth=True,
                 step=False, area=False) -> dict:
    series = {
        "name": name,
        "type": "line",
        "data": values,
        "smooth": smooth,
        "showSymbol": len(values) <= 40,
        "symbolSize": 5,
        "lineStyle": {"width": 2, "color": color},
        "itemStyle": {"color": color},
    }
    if step:
        series["step"] = "start"
    if area:
        series["areaStyle"] = {"opacity": 0.16}
    return series


def _cat_line(series: dict, *, step=False, area=False) -> dict:
    """单序列折线（line/step）。"""
    option = _base(series.get("title", ""), series.get("subtitle", ""))
    labels = [str(v) for v in series["labels"]]
    option["xAxis"] = _axis(series.get("xlabel") or "", category=labels,
                            rotate=30 if len(labels) > 12 else 0)
    option["yAxis"] = _value_axis(series.get("ylabel") or "")
    option["series"] = [_series_line(series.get("ylabel") or "数值",
                                     series["values"], _color(0), step=step, area=area)]
    option["tooltip"] = {"trigger": "axis", "confine": True}
    return option


def _multi_lines(labels, data: dict, xlabel: str, ylabel: str, *,
                 step=False, stack=False, area=False):
    option = _base("", "", legend=True)
    option["xAxis"] = _axis(xlabel, category=[str(v) for v in labels],
                            rotate=30 if len(labels) > 12 else 0)
    option["yAxis"] = _value_axis(ylabel)
    series = []
    for i, (name, values) in enumerate(data.items()):
        item = _series_line(str(name), [float(v) for v in values], _color(i),
                            step=step, area=area)
        if stack:
            item["stack"] = "total"
            item["areaStyle"] = {"opacity": 0.7}
        series.append(item)
    option["series"] = series
    option["tooltip"] = {"trigger": "axis", "confine": True}
    return option


# ----------------------------------------------------------------------
# 各图表类型
# ----------------------------------------------------------------------
def _spec_line(profile, frame, meta):
    group = charts.group_line_series(frame, profile, max_series=8)
    if group and len(group.get("series") or {}) > 1:
        option = _multi_lines(group["labels"], group["series"], group.get("xlabel") or "",
                              group.get("ylabel") or "")
        option["title"]["text"] = meta.get("title") or ""
        option["title"]["subtext"] = meta.get("subtitle") or ""
        option["legend"]["top"] = 46
        option["meta_group"] = group.get("group_label")
        return option
    series = charts.line_series(frame, profile)
    option = _cat_line({**series, **meta})
    return option


def _spec_step(profile, frame, meta):
    series = charts.line_series(frame, profile)
    return _cat_line({**series, **meta}, step=True)


def _spec_area(profile, frame, meta):
    data = charts.multi_series(frame, profile, max_series=4)
    if not data["series"]:
        return _cat_line({**charts.line_series(frame, profile), **meta}, area=True)
    option = _multi_lines(data["labels"], data["series"], data.get("xlabel") or "",
                          data.get("ylabel") or "", stack=True, area=True)
    option["title"]["text"] = meta.get("title") or ""
    option["title"]["subtext"] = meta.get("subtitle") or ""
    return option


def _spec_stack(profile, frame, meta, horizontal=False):
    data = charts.multi_series(frame, profile, max_series=5)
    if not data["series"]:
        return _spec_bar(profile, frame, meta)
    option = _base(meta.get("title") or "", meta.get("subtitle") or "", legend=True)
    labels = [str(v) for v in data["labels"]]
    if horizontal:
        option["yAxis"] = _axis(data.get("xlabel") or "", category=labels)
        option["xAxis"] = _value_axis(data.get("ylabel") or "")
    else:
        option["xAxis"] = _axis(data.get("xlabel") or "", category=labels,
                                rotate=30 if len(labels) > 8 else 0)
        option["yAxis"] = _value_axis(data.get("ylabel") or "")
    series = []
    for i, (name, values) in enumerate(data["series"].items()):
        series.append({
            "name": str(name), "type": "bar", "stack": "total",
            "data": [float(v) for v in values],
            "itemStyle": {"color": _color(i)},
            "emphasis": {"focus": "series"},
        })
    option["series"] = series
    option["tooltip"] = {"trigger": "axis", "axisPointer": {"type": "shadow"}, "confine": True}
    return option


def _spec_bar(profile, frame, meta, horizontal=None):
    series = charts.bar_series(frame, profile, top=12)
    option = _base(meta.get("title") or "", meta.get("subtitle") or "")
    labels = [str(v) for v in series["labels"]][::-1]
    values = [float(v) for v in series["values"]][::-1]
    if horizontal is None:
        horizontal = len(labels) > 6
    if horizontal:
        option["xAxis"] = _value_axis(series.get("ylabel") or "")
        option["yAxis"] = _axis(series.get("xlabel") or "", category=labels)
        option["series"] = [{
            "type": "bar", "data": values, "barMaxWidth": 26,
            "itemStyle": {"borderRadius": [0, 5, 5, 0], "color": _color(0)},
            "label": {"show": True, "position": "right", "fontSize": 10},
        }]
    else:
        option["xAxis"] = _axis(series.get("xlabel") or "", category=labels,
                                rotate=30 if len(labels) > 8 else 0)
        option["yAxis"] = _value_axis(series.get("ylabel") or "")
        option["series"] = [{
            "type": "bar", "data": values, "barMaxWidth": 34,
            "itemStyle": {"borderRadius": [5, 5, 0, 0], "color": _color(0)},
            "label": {"show": True, "position": "top", "fontSize": 10},
        }]
    option["tooltip"] = {"trigger": "axis", "axisPointer": {"type": "shadow"}, "confine": True}
    return option


def _pie_pairs(profile, frame, top=10):
    series = charts.share_series(frame, profile, top=top)
    labels = [str(v) for v in series["labels"]]
    values = [max(float(v), 0.0) for v in series["values"]]
    pairs = list(zip(labels, values))
    if pairs:
        total = sum(v for _l, v in pairs) or 1.0
        pairs = [(l, v) for l, v in pairs if v / total >= 0.015][:10]
    return pairs, series.get("xlabel") or ""


def _spec_pie(profile, frame, meta, donut=False):
    pairs, xlabel = _pie_pairs(profile, frame)
    option = _base(meta.get("title") or "", meta.get("subtitle") or "", legend=True)
    option["legend"] = {"type": "scroll", "orient": "vertical", "right": 14,
                        "top": 70, "bottom": 20, "textStyle": {"fontSize": 11}}
    option["tooltip"] = {"trigger": "item", "formatter": "{b}<br/>{c}（{d}%）", "confine": True}
    option["series"] = [{
        "type": "pie",
        "radius": ["42%", "66%"] if donut else ["0%", "64%"],
        "center": ["43%", "54%"],
        "avoidLabelOverlap": True,
        "itemStyle": {"borderColor": "#ffffff", "borderWidth": 2, "borderRadius": 4},
        "label": {"formatter": "{b}\n{d}%", "fontSize": 11},
        "data": [{"name": name, "value": value, "itemStyle": {"color": _color(i)}}
                 for i, (name, value) in enumerate(pairs)],
    }]
    if donut:
        option["graphic"] = [{
            "type": "text", "left": "38%", "top": "48%",
            "style": {"text": xlabel or "合计", "fontSize": 12, "fill": "#8a94a6"},
        }]
    return option


def _spec_treemap(profile, frame, meta):
    pairs, _xlabel = _pie_pairs(profile, frame, top=10)
    option = _base(meta.get("title") or "", meta.get("subtitle") or "")
    option["tooltip"] = {"trigger": "item", "formatter": "{b}<br/>{c}", "confine": True}
    total = sum(v for _l, v in pairs) or 1
    data = [{
        "name": name, "value": round(value, 2),
        "itemStyle": {"color": _color(i)},
    } for i, (name, value) in enumerate(pairs)]
    option["series"] = [{
        "type": "treemap",
        "left": 20, "right": 20, "top": 70, "bottom": 20,
        "roam": False, "nodeClick": False,
        "breadcrumb": {"show": False},
        "label": {"show": True, "formatter": "{b}\n{c}", "fontSize": 11, "color": "#ffffff"},
        "upperLabel": {"show": False},
        "itemStyle": {"borderColor": "#ffffff", "borderWidth": 2, "gapWidth": 2},
        "data": data,
    }]
    return option


def _spec_tier(profile, frame, meta):
    rows = charts.tier_table(frame, profile)
    if not rows:
        return _spec_bar(profile, frame, meta)
    labels = [r["label"] for r in rows]
    counts = [int(r["count"]) for r in rows]
    highlight = meta.get("highlight")
    option = _base(meta.get("title") or "", meta.get("subtitle") or "")
    option["xAxis"] = _axis("分数段", category=labels, rotate=0)
    option["yAxis"] = _value_axis("条数")
    data = []
    total = sum(counts) or 1
    for row, count in zip(rows, counts):
        active = (highlight is not None and row["label"] == highlight)
        data.append({
            "value": count,
            "name": row["label"],
            "itemStyle": {"color": "#f59f00" if active else _color(0),
                          "borderRadius": [5, 5, 0, 0]},
            "label": {"show": True, "position": "top", "fontSize": 10,
                      "formatter": f"{count}\n{count / total * 100:.1f}%"},
        })
    option["series"] = [{
        "type": "bar", "data": data, "barMaxWidth": 46,
        "emphasis": {"itemStyle": {"color": "#e8590c"}},
    }]
    option["tooltip"] = {"trigger": "axis", "axisPointer": {"type": "shadow"}, "confine": True}
    option["_tiers"] = [r["label"] for r in rows]
    return option


def _spec_hierarchy(profile, frame, meta):
    data = charts.hierarchy_series(frame, profile)
    if not data:
        return _spec_line(profile, frame, meta)
    labels = data["labels"]
    option = _base(meta.get("title") or "", meta.get("subtitle") or "", legend=True)
    option["xAxis"] = _axis(data.get("xlabel") or "", category=labels,
                            rotate=30 if len(labels) > 12 else 0)
    option["yAxis"] = _value_axis(data.get("ylabel") or "")
    series = []
    highlight = data.get("highlight") or []
    for index, (name, values) in enumerate(data["series"].items()):
        strong = name in highlight
        color = _color(highlight.index(name)) if strong else GRAY
        item = _series_line(str(name), [float(v) for v in values], color,
                            smooth=False)
        item["lineStyle"]["width"] = 2 if strong else 1
        item["lineStyle"]["opacity"] = 1 if strong else 0.35
        if not strong:
            item["showSymbol"] = False
            item["silent"] = True
            item["emphasis"] = {"disabled": True}
        series.append(item)
    series.append(_series_line("全国均值", [float(v) for v in data["national"]],
                               "#333333", smooth=False))
    series[-1]["lineStyle"] = {"width": 2, "type": "dashed", "color": "#333333"}
    series[-1]["showSymbol"] = False
    option["series"] = series
    option["legend"]["data"] = [str(n) for n in data["series"] if n in highlight]
    option["legend"]["data"].append("全国均值")
    option["tooltip"] = {"trigger": "axis", "confine": True}
    option["_note"] = (f"彩色 = {data.get('value_name') or '指标'} 最高的前 "
                       f"{len(highlight)} 个省份；灰色 = 其他省份")
    return option


def _spec_regionmap(profile, frame, meta):
    drill = meta.get("drill") or {}
    if drill.get("province"):
        city_option = _spec_citymap(profile, frame, meta, drill)
        if city_option is not None:
            return city_option
    values, label = charts.region_values(frame, profile)
    if not values:
        return _spec_bar(profile, frame, meta)
    option = _base(meta.get("title") or "", meta.get("subtitle") or "")
    option["tooltip"] = {"trigger": "item", "confine": True,
                         "formatter": "{b}<br/>" + (label or "数值") + "：{c}"}
    option["visualMap"] = {
        "min": min(values.values()), "max": max(values.values()),
        "left": 18, "bottom": 22, "calculable": True,
        "inRange": {"color": ["#312e81", "#0891b2", "#22a06b", "#facc15"]},
        "textStyle": {"fontSize": 10},
    }
    name_map = {}
    try:
        for feature in charts._load_geo().get("features", []):
            raw = str((feature.get("properties") or {}).get("name") or "")
            short = charts._norm_prov(raw)
            if raw and short:
                name_map[raw] = short
    except Exception:
        name_map = {}
    option["series"] = [{
        "type": "map", "map": "china", "roam": True,
        "nameMap": name_map,
        "zoom": 1.18,
        "layoutCenter": ["50%", "48%"],
        "layoutSize": "118%",
        "label": {"show": True, "fontSize": 8, "color": "#1f2430"},
        "itemStyle": {"borderColor": "#ffffff", "borderWidth": 0.8,
                      "areaColor": "#eef0f3"},
        "emphasis": {"label": {"fontSize": 12}, "itemStyle": {"areaColor": "#f59f00"}},
        "data": [{"name": n, "value": round(v, 3)} for n, v in values.items()],
    }]
    drillable = {}
    for province in values:
        adcode = charts.province_adcode(province)
        if not adcode:
            continue
        cities, _label = charts.city_values(frame, profile, province)
        if len(cities) >= 2:
            drillable[province] = adcode
    option["_drillable"] = drillable
    option["_note"] = f"按省份着色：{label}；专业模式下可点省份下钻到城市"
    return option


def _spec_citymap(profile, frame, meta, drill):
    """省级地图下钻：只画某省的地级市。"""
    province = str(drill.get("province") or "")
    adcode = str(drill.get("adcode") or "") or charts.province_adcode(province)
    values, label = charts.city_values(frame, profile, province)
    geo = charts.load_city_geo(adcode)
    features = geo.get("features") or []
    if not values or not features:
        return None
    name_map = {}
    for feature in features:
        raw = str((feature.get("properties") or {}).get("name") or "")
        short = charts._norm_city(raw)
        if raw and short:
            name_map[raw] = short
    option = _base(meta.get("title") or "", meta.get("subtitle") or "")
    option["tooltip"] = {"trigger": "item", "confine": True,
                         "formatter": "{b}<br/>" + (label or "数值") + "：{c}"}
    option["visualMap"] = {
        "min": min(values.values()), "max": max(values.values()),
        "left": 18, "bottom": 22, "calculable": True,
        "inRange": {"color": ["#312e81", "#0891b2", "#22a06b", "#facc15"]},
        "textStyle": {"fontSize": 10},
    }
    option["series"] = [{
        "type": "map", "map": f"city_{adcode}", "roam": True,
        "nameMap": name_map,
        "zoom": 1.05,
        "layoutCenter": ["50%", "50%"],
        "layoutSize": "112%",
        "label": {"show": True, "fontSize": 9, "color": "#1f2430"},
        "itemStyle": {"borderColor": "#ffffff", "borderWidth": 0.8,
                      "areaColor": "#eef0f3"},
        "emphasis": {"label": {"fontSize": 12}, "itemStyle": {"areaColor": "#f59f00"}},
        "data": [{"name": n, "value": round(v, 3)} for n, v in values.items()],
    }]
    option["_drill"] = {"province": province, "adcode": adcode,
                        "map": f"city_{adcode}", "label": label}
    option["_note"] = f"{province} · {label}；点「返回全国」回到省级地图"
    return option


def _spec_timeheat(profile, frame, meta):
    import numpy as np
    import pandas as pd

    time_col = charts._pick_time(profile)
    if not charts._frame_has(frame, time_col):
        return _spec_line(profile, frame, meta)
    num = charts._pick_numeric(profile)
    ts = pd.to_datetime(frame[time_col], errors="coerce", format="mixed").dropna()
    if ts.empty:
        return _spec_line(profile, frame, meta)
    df = pd.DataFrame({"t": ts})
    if charts._frame_has(frame, num):
        df["v"] = pd.to_numeric(frame.loc[ts.index, num], errors="coerce")
        daily = df.dropna().groupby(df["t"].dt.date)["v"].mean()
        unit = f"{num} 的日均值"
    else:
        daily = df.groupby(df["t"].dt.date).size()
        unit = "记录数"
    daily.index = pd.to_datetime(list(daily.index))
    daily = daily.sort_index()
    start = daily.index.min().normalize()
    start = start - pd.Timedelta(days=int(start.weekday()))
    weeks = int(((daily.index.max() - start).days // 7) + 1)
    if weeks > 60:  # 跨度太长时只看最近 60 周，避免前半段整块空白
        start = daily.index.max().normalize() - pd.Timedelta(weeks=59)
        start = start - pd.Timedelta(days=int(start.weekday()))
        weeks = 60
    weeks = max(1, min(weeks, 60))
    grid = np.full((7, weeks), np.nan)
    for day, value in daily.items():
        col = int((day - start).days // 7)
        if 0 <= col < weeks:
            grid[int(day.weekday()), col] = float(value)
    data = []
    for r in range(7):
        for c in range(weeks):
            v = grid[r, c]
            if not math.isnan(v):
                data.append([c, r, round(float(v), 3)])
    weeks_axis = [(start + pd.Timedelta(weeks=int(c))).strftime("%m-%d")
                  for c in range(weeks)]
    option = _base(meta.get("title") or "", meta.get("subtitle") or "")
    option["grid"] = {"left": 56, "right": 28, "top": 78, "bottom": 58}
    option["xAxis"] = _axis("周次（起始 %s）" % start.strftime("%Y-%m-%d"),
                            category=weeks_axis)
    option["yAxis"] = _axis("", category=["周一", "周二", "周三", "周四", "周五", "周六", "周日"])
    flat = [v for _c, _r, v in data] or [0]
    option["visualMap"] = {"min": min(flat), "max": max(flat), "calculable": True,
                           "orient": "horizontal", "left": "center", "bottom": 6,
                           "textStyle": {"fontSize": 10},
                           "inRange": {"color": ["#eef0f3", "#5b8ff9", "#22a06b", "#facc15"]}}
    option["series"] = [{
        "type": "heatmap", "data": data,
        "label": {"show": weeks <= 26, "fontSize": 8, "formatter": "{c}"},
        "itemStyle": {"borderColor": "#ffffff", "borderWidth": 1},
        "emphasis": {"itemStyle": {"shadowBlur": 8, "shadowColor": "rgba(0,0,0,.3)"}},
    }]
    option["tooltip"] = {"position": "top", "confine": True}
    option["_note"] = unit
    return option


def _numeric_table(profile, frame, max_rows=400):
    import pandas as pd

    nums = [c for c in charts._numeric_cols(profile) if charts._frame_has(frame, c)]
    if len(nums) < 2:
        return nums, None
    mat = frame[nums].apply(pd.to_numeric, errors="coerce")
    mat = mat.dropna(how="all").head(max_rows)
    return nums, mat


def _spec_scatter(profile, frame, meta):
    nums, mat = _numeric_table(profile, frame)
    if mat is None:
        return _spec_bar(profile, frame, meta)
    mat = mat.dropna().head(600)
    if mat.empty:
        return _spec_bar(profile, frame, meta)
    xcol, ycol = nums[0], nums[1]
    cat = charts._pick_cat(profile)
    option = _base(meta.get("title") or "", meta.get("subtitle") or "",
                   legend=bool(charts._frame_has(frame, cat)))
    option["xAxis"] = _value_axis(str(xcol))
    option["yAxis"] = _value_axis(str(ycol))
    option["tooltip"] = {"trigger": "item", "confine": True}
    series = []
    if charts._frame_has(frame, cat):
        cats = frame.loc[mat.index, cat].astype(str)
        uniq = list(dict.fromkeys(cats))[:8]
        for i, name in enumerate(uniq):
            sub = mat[(cats == name).to_numpy()]
            series.append({
                "name": str(name), "type": "scatter", "symbolSize": 9,
                "data": [[round(float(x), 4), round(float(y), 4)]
                         for x, y in zip(sub[xcol], sub[ycol])],
                "itemStyle": {"color": _color(i), "opacity": 0.8},
            })
    else:
        series.append({
            "type": "scatter", "symbolSize": 9,
            "data": [[round(float(x), 4), round(float(y), 4)]
                     for x, y in zip(mat[xcol], mat[ycol])],
            "itemStyle": {"color": _color(0), "opacity": 0.8},
        })
    option["series"] = series
    option["dataZoom"] = [{"type": "inside"}, {"type": "slider", "height": 16, "bottom": 8}]
    return option


def _plotly_scatter(profile, frame, meta):
    nums, mat = _numeric_table(profile, frame)
    if mat is None:
        return None
    mat = mat.dropna().head(600)
    if mat.empty:
        return None
    xcol, ycol = nums[0], nums[1]
    cat = charts._pick_cat(profile)
    traces = []
    if charts._frame_has(frame, cat):
        cats = frame.loc[mat.index, cat].astype(str)
        for i, name in enumerate(list(dict.fromkeys(cats))[:8]):
            sub = mat[(cats == name).to_numpy()]
            traces.append({
                "type": "scatter", "mode": "markers", "name": str(name),
                "x": [round(float(v), 4) for v in sub[xcol]],
                "y": [round(float(v), 4) for v in sub[ycol]],
                "marker": {"size": 8, "color": _color(i), "opacity": 0.8},
            })
    else:
        traces.append({
            "type": "scatter", "mode": "markers",
            "x": [round(float(v), 4) for v in mat[xcol]],
            "y": [round(float(v), 4) for v in mat[ycol]],
            "marker": {"size": 8, "color": _color(0), "opacity": 0.8},
        })
    return {"data": traces, "layout": {
        "title": {"text": meta.get("title") or ""},
        "xaxis": {"title": {"text": str(xcol)}},
        "yaxis": {"title": {"text": str(ycol)}},
        "margin": {"l": 60, "r": 24, "t": 56, "b": 52},
    }}


def _spec_corr(profile, frame, meta):
    nums, mat = _numeric_table(profile, frame, max_rows=2000)
    if mat is None:
        return _spec_bar(profile, frame, meta)
    corr = mat.corr(numeric_only=True)
    if corr.empty:
        return _spec_bar(profile, frame, meta)
    labels = [str(c) for c in corr.columns]
    data = []
    for r, row in enumerate(corr.index):
        for c, col in enumerate(corr.columns):
            v = float(corr.values[r, c])
            data.append([c, r, round(v, 3)])
    option = _base(meta.get("title") or "", meta.get("subtitle") or "")
    option["grid"] = {"left": 90, "right": 28, "top": 86, "bottom": 86}
    option["xAxis"] = _axis("", category=labels, rotate=35)
    option["yAxis"] = _axis("", category=labels)
    option["visualMap"] = {"min": -1, "max": 1, "calculable": True,
                           "orient": "horizontal", "left": "center", "bottom": 8,
                           "inRange": {"color": ["#3b4cc0", "#f7f7f7", "#b40426"]}}
    option["series"] = [{
        "type": "heatmap", "data": data,
        "label": {"show": True, "fontSize": 9, "formatter": "{c}"},
        "itemStyle": {"borderColor": "#ffffff", "borderWidth": 1},
    }]
    option["tooltip"] = {"position": "top", "confine": True}
    return option


def _plotly_corr(profile, frame, meta):
    nums, mat = _numeric_table(profile, frame, max_rows=2000)
    if mat is None:
        return None
    corr = mat.corr(numeric_only=True)
    labels = [str(c) for c in corr.columns]
    return {"data": [{
        "type": "heatmap", "z": [[round(float(v), 3) for v in row] for row in corr.values],
        "x": labels, "y": labels, "colorscale": "RdBu", "zmin": -1, "zmax": 1,
        "text": [[f"{v:.2f}" for v in row] for row in corr.values],
        "texttemplate": "%{text}", "textfont": {"size": 9},
    }], "layout": {"title": {"text": meta.get("title") or ""},
                   "margin": {"l": 90, "r": 24, "t": 56, "b": 80}}}


def _network_data(profile, frame, freq_rows, texts):
    words = charts._network_words(freq_rows, texts, profile)
    if len(words) >= 3:
        counts = charts.cooccurrence(texts or [], words, max_edges=40)
        edges = [(pair, w) for pair, w in counts["edges"] if w >= 2]
        if not edges:
            edges = list(counts["edges"])[:20]
        if edges:
            return words, edges
    cat = charts._pick_cat(profile)
    if charts._frame_has(frame, cat):
        values = frame[cat].astype(str).value_counts().head(12)
        nodes = list(values.index)
        edges = [((nodes[i], nodes[j]), 1)
                 for i in range(len(nodes)) for j in range(i + 1, len(nodes))]
        return nodes, edges
    return [], []


def _spec_graph(profile, frame, freq_rows, texts, meta):
    nodes, edges = _network_data(profile, frame, freq_rows, texts)
    if not nodes:
        return _spec_bar(profile, frame, meta)
    degree = {n: 0 for n in nodes}
    for (a, b), _w in edges:
        degree[a] = degree.get(a, 0) + 1
        degree[b] = degree.get(b, 0) + 1
    max_degree = max(degree.values()) or 1
    option = _base(meta.get("title") or "", meta.get("subtitle") or "")
    option["tooltip"] = {"trigger": "item", "confine": True}
    option["series"] = [{
        "type": "graph",
        "layout": "circular",
        "circular": {"rotateLabel": True},
        "roam": True,
        "symbolSize": 26,
        "label": {"show": True, "fontSize": 10, "color": "#1f2430"},
        "lineStyle": {"color": "#c3c9d4", "curveness": 0.12, "width": 1.2},
        "emphasis": {"focus": "adjacency", "lineStyle": {"width": 3}},
        "data": [{
            "name": n,
            "symbolSize": 18 + 26 * (degree.get(n, 0) / max_degree),
            "itemStyle": {"color": _color(i)},
            "value": degree.get(n, 0),
        } for i, n in enumerate(nodes)],
        "links": [{"source": a, "target": b, "value": int(w),
                   "lineStyle": {"width": 1 + 2.4 * w / max(1, max(w for _e, w in edges))}}
                  for (a, b), w in edges],
    }]
    return option


def _word_pairs(freq_rows, limit=120):
    pairs = []
    for item in freq_rows or []:
        try:
            word, weight = str(item[0]).strip(), float(item[1])
        except (TypeError, IndexError, ValueError):
            continue
        if word:
            pairs.append((word, max(weight, 0.1)))
    pairs.sort(key=lambda p: p[1], reverse=True)
    return pairs[:limit]


def _spec_wordcloud(profile, frame, freq_rows, meta):
    pairs = _word_pairs(freq_rows, 120)
    if len(pairs) < 3:
        return _spec_wordbar(profile, frame, freq_rows, meta)
    # 紧凑词云：网格 4px、字号区间大、全部横排，减少中间空隙
    option = _base(meta.get("title") or "", meta.get("subtitle") or "")
    option["tooltip"] = {"show": True, "formatter": "{b}：{c}", "confine": True}
    option["series"] = [{
        "type": "wordCloud",
        "shape": "circle",
        "left": 14, "right": 14, "top": 64, "bottom": 14,
        "sizeRange": [12, 92],
        "rotationRange": [0, 0],
        "rotationStep": 0,
        "gridSize": 4,
        "drawOutOfBound": False,
        "shrinkToFit": True,
        "layoutAnimation": True,
        "textStyle": {
            "fontFamily": "Microsoft YaHei, PingFang SC, sans-serif",
            "fontWeight": 600,
        },
        "emphasis": {"textStyle": {"textShadowBlur": 8, "textShadowColor": "rgba(0,0,0,.25)"}},
        "data": [{"name": w, "value": round(v, 2),
                  "textStyle": {"color": _color(i)}}
                 for i, (w, v) in enumerate(pairs)],
    }]
    return option


def _spec_wordbar(profile, frame, freq_rows, meta):
    pairs = _word_pairs(freq_rows, 20)
    if not pairs:
        return _spec_bar(profile, frame, meta)
    labels = [w for w, _v in pairs][::-1]
    values = [round(v, 2) for _w, v in pairs][::-1]
    option = _base(meta.get("title") or "", meta.get("subtitle") or "")
    option["xAxis"] = _value_axis("出现次数")
    option["yAxis"] = _axis("", category=labels)
    option["series"] = [{
        "type": "bar", "data": [{"value": v, "itemStyle": {"color": _color(i)}}
                                for i, v in enumerate(values)],
        "barMaxWidth": 22,
        "label": {"show": True, "position": "right", "fontSize": 10},
    }]
    option["tooltip"] = {"trigger": "axis", "axisPointer": {"type": "shadow"}, "confine": True}
    return option


def _spec_sentiment(profile, frame, texts, meta):
    counts = charts.sentiment_counts(texts)
    labels = ["正面", "中性", "负面"]
    values = [counts["positive"], counts["neutral"], counts["negative"]]
    if not sum(values):
        return _spec_bar(profile, frame, meta)
    option = _base(meta.get("title") or "", meta.get("subtitle") or "")
    option["xAxis"] = _axis("情感", category=labels)
    option["yAxis"] = _value_axis("文本条数")
    colors = ["#22a06b", "#9e9e9e", "#e57373"]
    option["series"] = [{
        "type": "bar", "barMaxWidth": 64,
        "data": [{"value": v, "itemStyle": {"color": c, "borderRadius": [6, 6, 0, 0]},
                  "label": {"show": True, "position": "top", "fontSize": 11,
                            "formatter": f"{v}（{v / max(1, sum(values)) * 100:.1f}%）"}}
                 for v, c in zip(values, colors)],
    }]
    option["tooltip"] = {"trigger": "axis", "axisPointer": {"type": "shadow"}, "confine": True}
    return option


def _spec_parallel(profile, frame, meta):
    nums, mat = _numeric_table(profile, frame, max_rows=80)
    if mat is None:
        return _spec_bar(profile, frame, meta)
    mat = mat.dropna()
    if mat.empty:
        return _spec_bar(profile, frame, meta)
    if len(mat) > 60:
        mat = mat.sample(n=60, random_state=0)
    cat = charts._pick_cat(profile)
    rows = []
    line_style = []
    if charts._frame_has(frame, cat):
        cats = frame.loc[mat.index, cat].astype(str)
        uniq = list(dict.fromkeys(cats))[:6]
        for i, name in enumerate(uniq):
            for ridx in mat.index[(cats == name).to_numpy()]:
                rows.append([round(float(v), 4) for v in mat.loc[ridx].tolist()])
                line_style.append({"color": _color(i), "opacity": 0.45})
        option = _base(meta.get("title") or "", meta.get("subtitle") or "", legend=True)
        option["legend"] = {"top": 46, "data": [str(u) for u in uniq]}
    else:
        for ridx in mat.index:
            rows.append([round(float(v), 4) for v in mat.loc[ridx].tolist()])
            line_style.append({"color": _color(0), "opacity": 0.28})
        option = _base(meta.get("title") or "", meta.get("subtitle") or "")
    mean = [round(float(v), 4) for v in mat.mean().tolist()]
    rows.append(mean)
    line_style.append({"color": "#222222", "width": 3, "opacity": 1})
    option["parallelAxis"] = [
        {"dim": i, "name": str(name), "nameTextStyle": {"fontSize": 10}}
        for i, name in enumerate(nums)
    ]
    option["parallel"] = {"left": 60, "right": 50, "top": 96, "bottom": 46}
    option["series"] = [{
        "type": "parallel", "data": rows,
        "lineStyle": {"width": 1.3},
        "emphasis": {"lineStyle": {"width": 3}},
        "itemStyle": {"color": _color(0)},
    }]
    return option


def _plotly_parallel(profile, frame, meta):
    nums, mat = _numeric_table(profile, frame, max_rows=80)
    if mat is None:
        return None
    mat = mat.dropna()
    if mat.empty:
        return None
    if len(mat) > 60:
        mat = mat.sample(n=60, random_state=0)
    cat = charts._pick_cat(profile)
    color = [0] * len(mat)
    if charts._frame_has(frame, cat):
        cats = frame.loc[mat.index, cat].astype(str)
        uniq = {name: i for i, name in enumerate(list(dict.fromkeys(cats))[:6])}
        color = [uniq.get(v, 0) for v in cats]
    dims = [{"label": str(name), "values": [round(float(v), 4) for v in mat[name]]}
            for name in nums]
    return {"data": [{
        "type": "parcoords", "dimensions": dims,
        "line": {"color": color, "colorscale": "Viridis"},
    }], "layout": {"title": {"text": meta.get("title") or ""},
                   "margin": {"l": 60, "r": 40, "t": 60, "b": 40}}}


def _spec_pca(profile, frame, meta):
    data = _pca_data(profile, frame)
    if not data:
        return _spec_scatter(profile, frame, meta)
    cats, coords = data
    option = _base(meta.get("title") or "", meta.get("subtitle") or "",
                   legend=bool(cats))
    option["xAxis"] = _value_axis("主成分 1")
    option["yAxis"] = _value_axis("主成分 2")
    option["tooltip"] = {"trigger": "item", "confine": True}
    series = []
    if cats:
        for i, name in enumerate(list(dict.fromkeys(cats))):
            pts = [coords[j] for j, c in enumerate(cats) if c == name]
            series.append({
                "name": str(name), "type": "scatter", "symbolSize": 10,
                "data": [[round(x, 4), round(y, 4)] for x, y in pts],
                "itemStyle": {"color": _color(i), "opacity": 0.82},
            })
    else:
        series.append({
            "type": "scatter", "symbolSize": 10,
            "data": [[round(x, 4), round(y, 4)] for x, y in coords],
            "itemStyle": {"color": _color(0), "opacity": 0.82},
        })
    option["series"] = series
    return option


def _pca_data(profile, frame):
    import numpy as np

    nums, mat = _numeric_table(profile, frame, max_rows=800)
    if mat is None:
        return None
    mat = mat.dropna()
    if len(mat) < 3:
        return None
    values = mat.to_numpy(dtype=float)
    mins = np.nanmin(values, axis=0)
    maxs = np.nanmax(values, axis=0)
    span = np.where((maxs - mins) == 0, 1.0, maxs - mins)
    norm = (values - mins) / span
    norm = norm - np.nanmean(norm, axis=0)
    try:
        u, s, _vt = np.linalg.svd(norm, full_matrices=False)
        coords = (u[:, :2] * s[:2]).tolist()
    except np.linalg.LinAlgError:
        return None
    cat = charts._pick_cat(profile)
    cats = None
    if charts._frame_has(frame, cat):
        cats = frame.loc[mat.index, cat].astype(str).tolist()
    return (cats, coords)


def _spec_radar(profile, frame, meta):
    import pandas as pd

    nums = [c for c in charts._numeric_cols(profile) if charts._frame_has(frame, c)][:6]
    if len(nums) < 2:
        return _spec_bar(profile, frame, meta)
    cat = charts._pick_cat(profile)
    df = frame.copy()
    for col in nums:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    if charts._frame_has(frame, cat):
        grouped = df.groupby(cat, observed=True)[nums].mean().dropna().head(5)
    else:
        grouped = pd.DataFrame([df[nums].mean().tolist()], columns=nums, index=["整体"])
    if grouped.empty:
        return _spec_bar(profile, frame, meta)
    import numpy as np

    values = np.array(grouped.to_numpy(dtype=float))
    mins = values.min(axis=0)
    maxs = values.max(axis=0)
    span = np.where((maxs - mins) == 0, 1.0, maxs - mins)
    norm = (values - mins) / span
    option = _base(meta.get("title") or "", meta.get("subtitle") or "", legend=True)
    option["radar"] = {
        "center": ["50%", "55%"],
        "radius": "62%",
        "indicator": [{"name": str(n), "max": 1} for n in nums],
        "axisName": {"fontSize": 10, "color": "#5b6472"},
        "splitLine": {"lineStyle": {"color": "#e3e8f0"}},
        "splitArea": {"areaStyle": {"color": ["rgba(255,255,255,0)", "rgba(241,245,250,.55)"]}},
        "axisLine": {"lineStyle": {"color": "#d7dbe3"}},
    }
    option["series"] = [{
        "type": "radar", "symbolSize": 5,
        "data": [{
            "name": str(idx),
            "value": [round(float(v), 3) for v in norm[i]],
            "lineStyle": {"color": _color(i), "width": 2},
            "itemStyle": {"color": _color(i)},
            "areaStyle": {"color": _color(i), "opacity": 0.15},
        } for i, idx in enumerate(grouped.index)],
    }]
    option["tooltip"] = {"trigger": "item", "confine": True}
    return option


def _plotly_radar(profile, frame, meta):
    import pandas as pd

    nums = [c for c in charts._numeric_cols(profile) if charts._frame_has(frame, c)][:6]
    if len(nums) < 2:
        return None
    cat = charts._pick_cat(profile)
    df = frame.copy()
    for col in nums:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    if charts._frame_has(frame, cat):
        grouped = df.groupby(cat, observed=True)[nums].mean().dropna().head(5)
    else:
        grouped = pd.DataFrame([df[nums].mean().tolist()], columns=nums, index=["整体"])
    if grouped.empty:
        return None
    traces = [{
        "type": "scatterpolar", "mode": "lines+markers", "name": str(_idx),
        "r": [round(float(v), 3) for v in row] + [round(float(row[0]), 3)],
        "theta": [str(n) for n in nums] + [str(nums[0])],
        "fill": "toself", "opacity": 0.6,
        "line": {"color": _color(i)},
    } for i, (_idx, row) in enumerate(zip(grouped.index, grouped.to_numpy(dtype=float)))]
    return {"data": traces, "layout": {
        "title": {"text": meta.get("title") or ""},
        "polar": {"radialaxis": {"visible": True, "range": [0, "auto"]}},
        "margin": {"l": 50, "r": 50, "t": 70, "b": 40},
    }}


def _spec_cluster(profile, frame, meta):
    data = _cluster_data(profile, frame)
    if not data:
        return _spec_scatter(profile, frame, meta)
    labels, xs, ys, sizes, xcol, ycol = data
    option = _base(meta.get("title") or "", meta.get("subtitle") or "")
    option["xAxis"] = _value_axis(f"{xcol} 平均")
    option["yAxis"] = _value_axis(f"{ycol} 平均")
    option["tooltip"] = {"trigger": "item", "confine": True,
                         "formatter": "{b}<br/>{c}"}
    max_size = max(sizes) or 1
    option["series"] = [{
        "type": "scatter",
        "data": [{
            "name": label, "value": [round(x, 4), round(y, 4)],
            "symbolSize": 24 + 56 * (size / max_size),
            "itemStyle": {"color": _color(i), "opacity": 0.72},
            "label": {"show": True, "position": "inside", "fontSize": 9,
                      "formatter": "{b}"},
        } for i, (label, x, y, size) in enumerate(zip(labels, xs, ys, sizes))],
    }]
    return option


def _cluster_data(profile, frame):
    import pandas as pd

    nums = [c for c in charts._numeric_cols(profile) if charts._frame_has(frame, c)]
    if len(nums) < 2:
        return None
    cat = charts._pick_cat(profile)
    df = frame.copy()
    for col in nums[:2]:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    xcol, ycol = nums[0], nums[1]
    if charts._frame_has(frame, cat):
        grouped = df.dropna(subset=[xcol, ycol]).groupby(cat, observed=True)[[xcol, ycol]]
        agg = grouped.mean()
        counts = grouped.size()
        if agg.empty:
            return None
        return ([str(i) for i in agg.index],
                [float(v) for v in agg[xcol].tolist()],
                [float(v) for v in agg[ycol].tolist()],
                [int(v) for v in counts.tolist()], xcol, ycol)
    return (["全部数据"], [float(df[xcol].mean())], [float(df[ycol].mean())],
            [int(len(df))], xcol, ycol)


def _plotly_cluster(profile, frame, meta):
    data = _cluster_data(profile, frame)
    if not data:
        return None
    labels, xs, ys, sizes, xcol, ycol = data
    max_size = max(sizes) or 1
    return {"data": [{
        "type": "scatter", "mode": "markers+text", "text": labels,
        "textposition": "middle center", "textfont": {"size": 9},
        "x": [round(float(v), 4) for v in xs],
        "y": [round(float(v), 4) for v in ys],
        "marker": {"size": [18 + 46 * s / max_size for s in sizes],
                   "color": [_color(i) for i in range(len(xs))], "opacity": 0.72},
        "hovertext": [f"{l}（{s} 条）" for l, s in zip(labels, sizes)],
    }], "layout": {"title": {"text": meta.get("title") or ""},
                   "xaxis": {"title": {"text": f"{xcol} 平均"}},
                   "yaxis": {"title": {"text": f"{ycol} 平均"}},
                   "margin": {"l": 60, "r": 24, "t": 56, "b": 52}}}


def _plotly_pca(profile, frame, meta):
    data = _pca_data(profile, frame)
    if not data:
        return None
    cats, coords = data
    traces = []
    if cats:
        for i, name in enumerate(list(dict.fromkeys(cats))):
            pts = [coords[j] for j, c in enumerate(cats) if c == name]
            traces.append({"type": "scatter", "mode": "markers", "name": str(name),
                           "x": [round(p[0], 4) for p in pts],
                           "y": [round(p[1], 4) for p in pts],
                           "marker": {"size": 8, "color": _color(i)}})
    else:
        traces.append({"type": "scatter", "mode": "markers",
                       "x": [round(p[0], 4) for p in coords],
                       "y": [round(p[1], 4) for p in coords],
                       "marker": {"size": 8, "color": _color(0)}})
    return {"data": traces, "layout": {"title": {"text": meta.get("title") or ""},
                                       "xaxis": {"title": {"text": "主成分 1"}},
                                       "yaxis": {"title": {"text": "主成分 2"}},
                                       "margin": {"l": 60, "r": 24, "t": 56, "b": 52}}}


# ----------------------------------------------------------------------
# 入口
# ----------------------------------------------------------------------
def build_spec(kind: str, profile: dict, frame, freq_rows=None, texts=None,
               title: str = "", subtitle: str = "", highlight=None,
               drill=None) -> dict:
    """构造网页图表规格；失败时回退到柱状图并记录 note。

    ``drill`` 形如 ``{"province": "四川", "adcode": "510000"}``，只有
    ``regionmap`` 会用到它；传了就把省级地图换成该省的城市级地图。
    """
    meta = {"title": title, "subtitle": subtitle, "highlight": highlight,
            "drill": drill or None}
    frame = frame if frame is not None else None
    freq_rows = freq_rows or []
    texts = texts or []
    echarts = None
    plotly = None
    note = ""
    try:
        if kind in ("line", "hierarchy"):
            echarts = (_spec_line if kind == "line" else _spec_hierarchy)(profile, frame, meta)
        elif kind == "step":
            echarts = _spec_step(profile, frame, meta)
        elif kind == "area":
            echarts = _spec_area(profile, frame, meta)
        elif kind in ("bar", "wordbar"):
            echarts = (_spec_bar if kind == "bar" else
                       (lambda p, f, m: _spec_wordbar(p, f, freq_rows, m)))(profile, frame, meta)
        elif kind == "stacked":
            echarts = _spec_stack(profile, frame, meta)
        elif kind in ("pie", "donut"):
            echarts = _spec_pie(profile, frame, meta, donut=(kind == "donut"))
        elif kind == "treemap":
            echarts = _spec_treemap(profile, frame, meta)
        elif kind == "tier":
            echarts = _spec_tier(profile, frame, meta)
        elif kind == "regionmap":
            echarts = _spec_regionmap(profile, frame, meta)
        elif kind == "timeheat":
            echarts = _spec_timeheat(profile, frame, meta)
        elif kind == "scatter":
            echarts = _spec_scatter(profile, frame, meta)
            plotly = _plotly_scatter(profile, frame, meta)
        elif kind == "corr":
            echarts = _spec_corr(profile, frame, meta)
            plotly = _plotly_corr(profile, frame, meta)
        elif kind in ("network", "conet"):
            echarts = _spec_graph(profile, frame, freq_rows, texts, meta)
        elif kind == "wordcloud":
            echarts = _spec_wordcloud(profile, frame, freq_rows, meta)
        elif kind == "sentiment":
            echarts = _spec_sentiment(profile, frame, texts, meta)
        elif kind == "parallel":
            echarts = _spec_parallel(profile, frame, meta)
            plotly = _plotly_parallel(profile, frame, meta)
        elif kind == "pca":
            echarts = _spec_pca(profile, frame, meta)
            plotly = _plotly_pca(profile, frame, meta)
        elif kind == "radar":
            echarts = _spec_radar(profile, frame, meta)
            plotly = _plotly_radar(profile, frame, meta)
        elif kind == "cluster":
            echarts = _spec_cluster(profile, frame, meta)
            plotly = _plotly_cluster(profile, frame, meta)
        else:
            echarts = _spec_bar(profile, frame, meta)
    except Exception as exc:  # 网页端要能降级，不能因为一个图挂掉整页
        note = f"该图生成失败，已回退到柱状图：{exc}"
        try:
            echarts = _spec_bar(profile, frame, meta)
        except Exception:
            echarts = _base(title, subtitle)
            echarts["series"] = []
    if echarts is None:
        note = note or "没有足够的数据绘制该图"
        echarts = _base(title, subtitle)
        echarts["series"] = []
        echarts["graphic"] = [{"type": "text", "left": "center", "top": "middle",
                               "style": {"text": note, "fontSize": 13,
                                         "fill": "#8a94a6"}}]
    if note and "_note" not in echarts:
        echarts["_note"] = note
    return {
        "kind": kind,
        "kind_name": charts.KIND_NAMES.get(kind, kind),
        "engine": "echarts",
        "echarts": echarts,
        "plotly": plotly,
        "note": echarts.get("_note") or "",
        "meta": {"xlabel": echarts.get("_xlabel", ""),
                 "ylabel": echarts.get("_ylabel", "")},
    }


def chart_options() -> list[dict]:
    """给页面下拉框用的图表清单（按分组）。"""
    groups = []
    for group, kind_names in charts.KIND_GROUPS.items():
        kinds = [{"kind": k, "name": charts.KIND_NAMES[k]} for k in kind_names
                 if k in charts.KIND_NAMES]
        groups.append({"group": charts.GROUP_NAMES.get(group, group), "kinds": kinds})
    return groups
