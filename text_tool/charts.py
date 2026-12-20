"""可视化：判断数据类型 → 自动选一种最合适的图 → 渲染成 PNG。

覆盖六类数据、共 23 种图表（每次只输出一张，符合"只允许呈现一种"的要求）：

============ ==========================================================
数据类型      代表图表
============ ==========================================================
时间数据      折线图 ``line``、阶梯图 ``step``、时间热图 ``timeheat``、
              堆叠面积图 ``area``、层级折线 ``hierarchy``
比例数据      评分分布 ``tier``、柱状图 ``bar``、饼图 ``pie``、
              环形图 ``donut``、堆叠柱状图 ``stacked``、矩形树图 ``treemap``
关系数据      散点图 ``scatter``、相关热图 ``corr``、网络图 ``network``
地理区划      行政区划地图 ``regionmap``
文本数据      词云 ``wordcloud``、词频条形图 ``wordbar``、
              情感分布 ``sentiment``、共现网络 ``conet``
复杂数据      平行坐标 ``parallel``、降维散点 ``pca``、雷达图 ``radar``、
              聚合气泡图 ``cluster``
============ ==========================================================

``tier``（评分分布）是给"打分/评分"类数据准备的：先按分数段统计每个档次有多少条，
再让用户在界面上点某一档看代表作品（见 ``tier_table`` / ``tier_rows``）。

选择顺序：用户显式指定 > 本地模型建议（且与数据兼容）> 内置规则。
词云的词表同样可以来自模型（见 plugins/local_model_plugin.py 的
suggest_wordcloud），模型不可用时自动退回词频 Top N。
"""
from __future__ import annotations

import json
import math
import os
import re

# ----------------------------------------------------------------------
# 图表类型清单
# ----------------------------------------------------------------------
#: 按「数据类型」分组的代表图表，界面/文档可以据此分组展示
KIND_GROUPS = {
    "time": ("line", "step", "timeheat", "area", "hierarchy"),
    "ratio": ("tier", "bar", "pie", "donut", "stacked", "treemap"),
    "relation": ("scatter", "corr", "network"),
    "geo": ("regionmap",),
    "text": ("wordcloud", "wordbar", "sentiment", "conet"),
    "complex": ("parallel", "pca", "radar", "cluster"),
}

GROUP_NAMES = {
    "time": "时间数据",
    "ratio": "比例数据",
    "relation": "关系数据",
    "geo": "地理区划数据",
    "text": "文本数据",
    "complex": "复杂数据",
}

KIND_NAMES = {
    "line": "折线图",
    "step": "阶梯图",
    "timeheat": "时间热图",
    "area": "堆叠面积图",
    "hierarchy": "层级折线",
    "tier": "评分分布",
    "bar": "柱状图",
    "pie": "饼图",
    "donut": "环形图",
    "stacked": "堆叠柱状图",
    "treemap": "矩形树图",
    "scatter": "散点图",
    "corr": "相关热图",
    "network": "网络图",
    "wordcloud": "词云",
    "wordbar": "词频条形图",
    "sentiment": "情感分布",
    "conet": "共现网络",
    "parallel": "平行坐标",
    "pca": "降维散点",
    "radar": "雷达图",
    "cluster": "聚合气泡图",
    "regionmap": "行政区划地图",
}

#: 实际可渲染的图表类型（不含 auto / none）
CHART_KINDS = tuple(KIND_NAMES)

#: CLI / 界面可选的完整取值
KINDS = ("auto",) + CHART_KINDS + ("none",)

#: 常见中文字体路径（Windows 优先微软雅黑，缺失时退回黑体/宋体）
_FONT_CANDIDATES = (
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\msyhbd.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
    r"C:\Windows\Fonts\simsun.ttc",
    "/System/Library/Fonts/PingFang.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
)

#: 行号/主键类列不适合当指标（否则折线图会画成一条直线）
_ID_LIKE = re.compile(
    r"^(id|编号|序号|index|no|no\.|row|行号|主键)$"
    r"|(^|[\s_\-])(id|code|编号|序号|adcode)([\s_\-]|$)",
    re.IGNORECASE,
)

#: 情感分析用的简易词表（离线可用，不依赖任何模型）
_POSITIVE = (
    "提升", "提高", "增长", "改善", "优化", "优势", "成功", "突破", "创新", "领先",
    "高效", "便利", "方便", "优秀", "强大", "稳定", "可靠", "满意", "期待", "潜力",
    "爆发", "亮眼", "好评", "推荐", "喜欢", "受益", "进步", "繁荣", "活力", "希望",
)
_NEGATIVE = (
    "下降", "降低", "减少", "失败", "问题", "风险", "缺陷", "不足", "困难", "挑战",
    "担忧", "焦虑", "失业", "争议", "泄露", "攻击", "崩溃", "错误", "漏洞", "昂贵",
    "拥堵", "污染", "损失", "浪费", "不满", "下滑", "危机", "威胁", "质疑", "批评",
)

#: 分词用的停用词（与离线引擎保持一致的思路，避免「的了着过」这类碎片）
_STOP_CHARS = set("的了着过是在和与及或就也都而很更最把被从对向于其这那有为以之")

#: 评分/打分列的名字特征：命中就认为这份数据可以「按分数段统计」
_SCORE_HINTS = re.compile(
    r"(评分|分数|得分|星级|打分|好评|评价分|rating|score|rate|grade|stars?)",
    re.IGNORECASE,
)

#: 默认分数段（0-10 分制，覆盖豆瓣 / IMDb / 课程评分这类数据）
DEFAULT_TIERS = (
    ("6 分以下", None, 6.0),
    ("6.0-6.9", 6.0, 7.0),
    ("7.0-7.9", 7.0, 8.0),
    ("8.0-8.4", 8.0, 8.5),
    ("8.5-8.9", 8.5, 9.0),
    ("9.0-9.4", 9.0, 9.5),
    ("9.5 以上", 9.5, None),
)

#: 分数段（百分制）：数据里的评分超过 10 分时自动改用这一套
PERCENT_TIERS = (
    ("60 分以下", None, 60.0),
    ("60-69", 60.0, 70.0),
    ("70-79", 70.0, 80.0),
    ("80-84", 80.0, 85.0),
    ("85-89", 85.0, 90.0),
    ("90-94", 90.0, 95.0),
    ("95 分以上", 95.0, None),
)


def _tier_bounds(frame, column=None):
    """按数据的实际取值范围选一套分数段：0-10 分制 or 百分制。"""
    if _frame_has(frame, column):
        try:
            import pandas as pd

            s = pd.to_numeric(frame[column], errors="coerce").dropna()
            if len(s) and float(s.max()) > 10.5:
                return PERCENT_TIERS
        except Exception:
            pass
    return DEFAULT_TIERS


#: 明细里优先展示的列（有就显示，没有自动跳过）
_DETAIL_HINTS = (
    "名称", "标题", "片名", "电影", "作品", "书名", "name", "title",
    "评分", "分数", "评价人数", "votes", "类型", "导演", "作者", "上映日期", "年份",
)


def find_cjk_font() -> str | None:
    """返回一个可用的中文字体文件路径，找不到时返回 None。"""
    for path in _FONT_CANDIDATES:
        if os.path.exists(path):
            return path
    return None


# ----------------------------------------------------------------------
# 小工具
# ----------------------------------------------------------------------
def _first(seq, default=None):
    return seq[0] if seq else default


def _cols(profile: dict, key: str) -> list[str]:
    return [str(c) for c in (profile.get(key) or [])]


def _numeric_cols(profile: dict) -> list[str]:
    """数值列：剔除 id/编号/序号 这类主键列，以及时间轴列（年份不算指标）。"""
    nums = _cols(profile, "numeric_cols")
    times = set(_time_cols(profile))
    useful = [c for c in nums if c not in times and not _ID_LIKE.match(c.strip())]
    if useful:
        return useful
    return [c for c in nums if c not in times]


def _pick_numeric(profile: dict):
    """挑一个真正有意义的数值列：跳过 id/编号/序号 这类主键列。"""
    cols = _numeric_cols(profile)
    return cols[0] if cols else None


def _time_cols(profile: dict) -> list[str]:
    """时间轴候选：日期列 + 整数年份列（loader 统一放在 time_cols）。"""
    cols = _cols(profile, "time_cols")
    return cols or _cols(profile, "datetime_cols")


def _pick_time(profile: dict):
    return _first(_time_cols(profile))


def _time_kind(profile: dict, column) -> str:
    """某时间列是日期还是整数年份。"""
    return str((profile.get("time_kind") or {}).get(str(column)) or "date")


def _time_keys(frame, column, profile: dict | None = None):
    """把时间列转成绘图用的键：日期→date，年份→int。"""
    import pandas as pd

    profile = profile or {}
    series = frame[column]
    if _time_kind(profile, column) == "year":
        years = pd.to_numeric(series, errors="coerce")
        return years.round().astype("Int64"), "年份"
    parsed = pd.to_datetime(series, errors="coerce", format="mixed")
    return parsed.dt.date, str(column)


#: 地名/分组列的名字特征（国家、城市、省份…）
_PLACE_HINT = re.compile(
    r"(国家|country|nation|地区|城市|city|省份|province|州|县|市|region|指标|indicator)",
    re.IGNORECASE,
)

#: 城市/区县这类「下级行政区」列：多到画不下时先按省汇总
_CITY_HINT = re.compile(r"(城市|city|地市|地区|县|区|州|镇|乡)", re.IGNORECASE)

#: 世界银行类数据里的「汇总行」（世界、高收入国家、各洲合计…），多国对比时要剔掉
_AGGREGATE_HINT = re.compile(
    r"(世界|全球|收入|经合组织|联盟|地区|区域|IBRD|IDA|阿拉伯|南亚|东亚|亚太|"
    r"欧洲|北美|拉美|加勒比|撒哈拉|小岛屿|重债|人口红利|人口紅利|Euro|World|income|OECD|"
    r"region|Asia|Europe|Africa|America)",
    re.IGNORECASE,
)


def _pick_group(profile: dict, exclude=()) -> str | None:
    """挑一个适合分组的文字列：优先地名/国家，其次其他分组列。"""
    cols = [c for c in _cols(profile, "group_cols")
            if c not in exclude and not _ID_LIKE.match(c.strip())]
    if not cols:
        return None
    place = [c for c in cols if _PLACE_HINT.search(c)]
    return _first(place) or _first(cols)


def _place_column(profile: dict) -> str | None:
    """地名列：能对上内置城市→省份映射的那一列。"""
    mapping = _load_city_map()
    for col in _cols(profile, "group_cols"):
        if _ID_LIKE.match(col.strip()):
            continue
        if _PLACE_HINT.search(col) or _card_of(profile, col) > 30:
            return col
    return _pick_group(profile) if mapping else None


def _card_of(profile: dict, col) -> int:
    try:
        return int((profile.get("cardinalities") or {}).get(str(col)) or 0)
    except (TypeError, ValueError):
        return 0


def _pick_cat(profile: dict):
    return _first(_cols(profile, "category_cols"))


def _has_text(profile: dict) -> bool:
    return bool(profile.get("text_col")) or float(profile.get("avg_text_len") or 0) > 0


def _card(profile: dict) -> int:
    """主类别列的取值个数（用于判断是否适合饼图/树图）。"""
    cat = _pick_cat(profile)
    cards = profile.get("cardinalities") or {}
    try:
        return int(cards.get(cat) or 0)
    except (TypeError, ValueError):
        return 0


def _frame_has(frame, col) -> bool:
    return bool(col) and frame is not None and col in getattr(frame, "columns", [])


# ----------------------------------------------------------------------
# 评分分段（tier）：先看"各分数段有多少条"，再点某一档看代表作品
# ----------------------------------------------------------------------
def score_column(profile: dict, frame=None):
    """找出可以做分数段统计的列：列名像评分且是数值列；找不到返回 None。"""
    profile = profile or {}
    nums = _numeric_cols(profile)
    for col in nums:
        if _SCORE_HINTS.search(str(col)):
            return col
    if frame is not None and nums:
        # 没有明显的名字特征时，退而求其次：取值落在 0-10 之间的数值列
        try:
            import pandas as pd

            for col in nums:
                s = pd.to_numeric(frame[col], errors="coerce").dropna()
                if len(s) >= 20 and s.min() >= 0 and s.max() <= 10:
                    return col
        except Exception:
            return None
    return None


def tier_table(frame, profile: dict | None = None, column=None, tiers=None) -> list[dict]:
    """按分数段统计条数：``[{"label","low","high","count","share"}]``。"""
    profile = profile or {}
    column = column or score_column(profile, frame)
    if not _frame_has(frame, column):
        return []
    import pandas as pd

    values = pd.to_numeric(frame[column], errors="coerce")
    total = int(values.notna().sum())
    if not total:
        return []
    bounds = tiers or _tier_bounds(frame, column)
    rows = []
    for label, low, high in bounds:
        mask = values.notna()
        if low is not None:
            mask &= values >= low
        if high is not None:
            mask &= values < high
        count = int(mask.sum())
        rows.append({
            "label": label, "low": low, "high": high,
            "count": count, "share": (count / total if total else 0.0),
            "column": column,
        })
    return rows


def tier_record(frame, label: str, profile: dict | None = None, column=None,
                tiers=None, limit: int = 10):
    """取某一分数段的代表作品（按知名度优先：评价人数 → 评分）。"""
    profile = profile or {}
    column = column or score_column(profile, frame)
    if not _frame_has(frame, column) or frame is None:
        return None
    import pandas as pd

    bounds = tiers or _tier_bounds(frame, column)
    target = None
    for name, low, high in bounds:
        if name == label:
            target = (low, high)
            break
    if target is None:
        return None
    values = pd.to_numeric(frame[column], errors="coerce")
    mask = values.notna()
    low, high = target
    if low is not None:
        mask &= values >= low
    if high is not None:
        mask &= values < high
    subset = frame[mask].copy()
    if subset.empty:
        return subset

    subset["__score__"] = pd.to_numeric(subset[column], errors="coerce")
    sort_cols = ["__score__"]
    for hint in ("评价人数", "votes", "评论数", "热度"):
        col = next((c for c in subset.columns if hint in str(c)), None)
        if col is not None:
            subset["__hot__"] = pd.to_numeric(subset[col], errors="coerce") \
                if not str(col).endswith("%") else 0
            sort_cols = ["__hot__", "__score__"]
            break
    subset = subset.sort_values(sort_cols, ascending=False).head(max(1, int(limit)))
    drop = [c for c in ("__score__", "__hot__") if c in subset.columns]
    return subset.drop(columns=drop).reset_index(drop=True)


def detail_columns(frame, max_cols: int = 8) -> list[str]:
    """从数据里挑出适合展示在"作品详情"里的列（名称/评分/类型/导演…）。"""
    if frame is None:
        return []
    cols = [str(c) for c in getattr(frame, "columns", [])]
    picked = []
    for hint in _DETAIL_HINTS:
        for col in cols:
            if hint.lower() in col.lower() and col not in picked:
                picked.append(col)
    if not picked:
        picked = cols[:max_cols]
    return picked[:max_cols]


def data_type(profile: dict) -> str:
    """判断这批数据属于哪一类（时间/比例/关系/文本/复杂）。"""
    profile = profile or {}
    nums = _numeric_cols(profile)
    if _pick_time(profile) and (nums or int(profile.get("rows") or 0)):
        return "time"
    if len(profile.get("region_cols") or []) >= 2 and not _pick_time(profile):
        return "geo"
    if len(nums) >= 4:
        return "complex"
    if len(nums) >= 2:
        return "relation"
    if nums or _pick_cat(profile):
        return "ratio"
    return "text"


def data_type_name(profile: dict) -> str:
    return GROUP_NAMES.get(data_type(profile), "未知")


# ----------------------------------------------------------------------
# 选图规则
# ----------------------------------------------------------------------
def rule_choice(profile: dict) -> dict:
    """纯规则选图：不依赖任何模型，保证离线可用。

    返回 ``{"kind": ..., "reason": ...}``。
    """
    profile = profile or {}
    dtype = data_type(profile)
    rows = int(profile.get("rows") or 0)
    nums = _numeric_cols(profile)
    num = _first(nums)
    time_col = _pick_time(profile)
    cat_col = _pick_cat(profile)

    score_col = score_column(profile)
    if score_col and rows >= 30:
        return {
            "kind": "tier",
            "reason": (f"检测到评分列「{score_col}」，先按分数段统计各档次的数量分布，"
                       f"再点某一档查看代表作品"),
        }

    region_cols = _cols(profile, "region_cols")
    if len(region_cols) >= 2:
        levels = profile.get("region_levels") or {}
        level_text = " / ".join(region_cols)
        if _pick_time(profile) and nums:
            return {
                "kind": "hierarchy",
                "reason": (f"检测到行政区划层级「{level_text}」和年份列，"
                           f"按省份逐年汇总画层级折线，能同时看各地区走势与上下级差异"),
            }
        target = levels.get("province") or region_cols[0]
        return {
            "kind": "regionmap",
            "reason": (f"检测到行政区划层级「{level_text}」，用中国省级地图按「{target}」"
                       f"着色，地区差异比柱状图直观得多"),
        }

    if dtype == "time":
        group = _pick_group(profile, exclude=set(_time_cols(profile)))
        card = _card_of(profile, group) if group else 0
        if group and card >= 2:
            if _CITY_HINT.search(group) and card > 12:
                return {
                    "kind": "hierarchy",
                    "reason": (f"检测到时间列「{time_col}」和城市列「{group}」，"
                               f"先把城市按省份汇总再画折线，避免几百条线糊成一团"),
                }
            shown = min(card, 8)
            return {
                "kind": "line",
                "reason": (f"时间列「{time_col}」按「{group}」分组后画出 {shown} 条折线，"
                           f"每条线一种颜色并带图例，方便比较不同分组之间的差异"),
            }
        if len(nums) >= 2:
            return {
                "kind": "area",
                "reason": (f"检测到时间列「{time_col}」与 {len(nums)} 个数值列，"
                           f"堆叠面积图能同时看趋势与各分量的占比"),
            }
        return {
            "kind": "line",
            "reason": f"检测到时间列「{time_col}」，用折线图看随时间的变化趋势",
        }
    if dtype == "complex":
        return {
            "kind": "parallel",
            "reason": f"{len(nums)} 个数值维度属于高维数据，平行坐标能一屏比较差异",
        }
    if dtype == "relation":
        if len(nums) >= 3 and rows >= 30:
            return {
                "kind": "corr",
                "reason": f"{len(nums)} 个数值列、{rows} 条记录，相关热图能快速看出变量关联",
            }
        return {
            "kind": "scatter",
            "reason": f"检测到数值列「{nums[0]}」「{nums[1]}」，散点图适合看两变量的关联",
        }
    if dtype == "ratio":
        if len(nums) >= 2:
            return {
                "kind": "stacked",
                "reason": "一个类别列配多个数值列，堆叠柱状图能同时比较总量与结构",
            }
        if cat_col and num:
            return {
                "kind": "bar",
                "reason": f"检测到类别列「{cat_col}」与数值列「{num}」，适合用柱状图做对比",
            }
        if cat_col:
            return {
                "kind": "bar",
                "reason": f"检测到类别列「{cat_col}」，按出现次数画柱状图",
            }
        if num:
            return {
                "kind": "line" if rows >= 15 else "bar",
                "reason": (f"{rows} 行单指标数据按顺序排列，"
                           f"{'折线图更能体现走势与波动' if rows >= 15 else '柱状图便于逐项对比'}"),
            }
    if cat_col and not nums:
        return {"kind": "bar", "reason": f"检测到类别列「{cat_col}」，按出现次数画柱状图"}
    if _has_text(profile):
        return {
            "kind": "wordcloud",
            "reason": "数据以长文本为主，没有可对比的数值/时间维度，用词云呈现关键词",
        }
    return {"kind": "bar", "reason": "没有明显的时间/文本特征，默认用柱状图展示数据量"}


def kind_allowed(kind: str, profile: dict) -> bool:
    """判断某种图是否与数据相容（避免模型给出不合理的图）。"""
    profile = profile or {}
    nums = _numeric_cols(profile)
    has_time = bool(_pick_time(profile))
    has_cat = bool(_pick_cat(profile))
    has_text = _has_text(profile)
    if kind in ("line", "step"):
        return bool(nums or has_time)
    if kind == "timeheat":
        return bool(has_time and _time_kind(profile, _pick_time(profile)) == "date")
    if kind == "regionmap":
        return len(profile.get("region_cols") or []) >= 2
    if kind == "hierarchy":
        return bool(has_time and nums and _place_column(profile))
    if kind == "area":
        return bool(nums or has_time)
    if kind == "bar":
        return bool(nums or has_cat)
    if kind == "tier":
        return bool(score_column(profile))
    if kind in ("pie", "donut", "treemap"):
        return bool(has_cat or nums)
    if kind == "stacked":
        return len(nums) >= 2 or bool(has_cat and nums)
    if kind == "scatter":
        return len(nums) >= 2
    if kind == "corr":
        return len(nums) >= 2
    if kind == "network":
        return bool(has_text or has_cat)
    if kind in ("wordcloud", "wordbar", "sentiment", "conet"):
        return has_text
    if kind in ("parallel", "pca", "radar", "cluster"):
        return len(nums) >= 2
    return False


def alternatives(profile: dict) -> list[str]:
    """当前数据可选的图表类型（按 KIND_GROUPS 顺序），给界面/AI 用。"""
    out = []
    for kinds in KIND_GROUPS.values():
        for kind in kinds:
            if kind_allowed(kind, profile) and kind not in out:
                out.append(kind)
    return out


def _group_of(kind: str) -> str:
    """返回某种图所属的数据类型分组（time/ratio/relation/text/complex）。"""
    for group, kinds in KIND_GROUPS.items():
        if kind in kinds:
            return group
    return ""


def _same_group(a: str, b: str) -> bool:
    """两种图是否面向同一类数据（同一组内可以互换，跨组则要考虑是否合理）。"""
    ga, gb = _group_of(a), _group_of(b)
    return bool(ga) and ga == gb


def _strong_signal(profile: dict) -> bool:
    """数据里有"时间/类别 + 数值"这种硬结构信号时，以规则为准更稳妥。"""
    has_num = bool(_numeric_cols(profile))
    return bool((profile.get("datetime_cols") and has_num) or
                (profile.get("category_cols") and has_num))


def choose_chart(profile: dict, prefer: str = "auto", ai_hint: dict | None = None) -> dict:
    """综合「用户指定 / 模型建议 / 内置规则」选出唯一图表类型。

    ``prefer`` 为 ``auto`` 时不强制；``ai_hint`` 是模型返回的
    ``{"kind": ..., "reason": ...}``，只有与数据相容时才采纳。
    如果数据本身有很强的时间/类别结构（例如"日期 + 评分"），模型建议只在与规则
    同属一类数据时才被采纳（例如规则选堆叠面积图、模型选折线图都可以），
    避免把一张该画趋势的表画成词云。
    """
    profile = profile or {}
    rule = rule_choice(profile)

    kind = str(prefer or "").strip().lower()
    if kind in CHART_KINDS and kind_allowed(kind, profile):
        return {
            "kind": kind,
            "reason": f"用户指定使用{KIND_NAMES[kind]}",
            "source": "user",
            "rule_kind": rule["kind"],
        }

    if isinstance(ai_hint, dict):
        hinted = str(ai_hint.get("kind") or "").strip().lower()
        ai_ok = (hinted in CHART_KINDS and kind_allowed(hinted, profile)
                 and (not _strong_signal(profile)
                      or _same_group(hinted, rule["kind"])))
        if ai_ok:
            reason = str(ai_hint.get("reason") or "").strip() or "本地模型根据数据内容给出的建议"
            return {"kind": hinted, "reason": reason, "source": "ai",
                    "rule_kind": rule["kind"]}

    return {"kind": rule["kind"], "reason": rule["reason"], "source": "rule",
            "rule_kind": rule["kind"]}


def chart_match_scores(profile: dict) -> list[dict]:
    """给每种图表打一个「数据匹配度」分数（0-100），供界面让用户自由选图。

    返回按分数从高到低排列的列表，每项包含：
    ``kind / name / group / group_name / allowed / score / percent / reason / recommended``。
    与数据不相容的图表 ``allowed=False``、``score=0``，界面可置灰不可选。
    """
    profile = profile or {}
    allowed = set(alternatives(profile))
    rule = rule_choice(profile)
    rule_kind = rule["kind"]
    dtype = data_type(profile)
    rows = int(profile.get("rows") or 0)
    nums = _numeric_cols(profile)
    n_num = len(nums)
    time_col = _pick_time(profile)
    date_time = bool(time_col and _time_kind(profile, time_col) == "date")
    has_time = bool(time_col)
    cat_col = _pick_cat(profile)
    has_cat = bool(cat_col)
    has_text = _has_text(profile)
    score_col = score_column(profile)
    region_cols = _cols(profile, "region_cols")
    n_region = len(region_cols)
    has_place = bool(_place_column(profile))

    raw: dict[str, tuple[int, str]] = {}

    def put(kind: str, score: int, reason: str) -> None:
        raw[kind] = (int(score), reason)

    if has_time:
        put("line", 92, f"检测到时间列「{time_col}」，适合看随时间变化的趋势")
        put("step", 78, "阶梯图适合展示按时间跳变的数值")
        put("timeheat", 84 if date_time else 58, "时间热图适合按日期与分组看密度变化")
        put("area", 88 if n_num >= 2 else 72,
            "时间 + 多个数值列，堆叠面积图能同时看趋势与占比" if n_num >= 2
            else "可用面积图展示时间趋势")
        put("hierarchy", 88 if (has_place or n_region >= 2) else 62,
            "时间 + 地区层级，层级折线可同时看上下级走势")
    else:
        put("line", 64 if n_num else 38, "缺少明确时间列，按顺序展示数值变化的匹配度一般")
        put("step", 50 if n_num else 30, "阶梯图缺少时间维度，匹配度较低")
        put("timeheat", 30, "缺少日期类型的时间列，不适合时间热图")
        put("area", 66 if n_num >= 2 else 52, "面积图缺少时间列，主要用于展示构成")
        put("hierarchy", 45, "缺少时间列或地区层级，不适合层级折线")

    put("tier", (98 if rows >= 30 else 86) if score_col else 30,
        f"检测到评分列「{score_col}」，可按分数段统计" if score_col
        else "没有识别到评分/打分列")

    if has_cat:
        put("bar", 90, f"检测到类别列「{cat_col}」，适合按类别对比数量/数值")
        put("pie", 86 if rows <= 12 else (74 if rows <= 30 else 60),
            "类别 + 数值适合展示占比" + ("（当前记录数较少，饼图效果最佳）" if rows <= 12
                                       else "（记录较多，饼图可能较拥挤）"))
        put("donut", 84 if rows <= 12 else (72 if rows <= 30 else 58),
            "环形图适合展示各类别的占比结构")
        put("treemap", 82, "矩形树图适合按类别占比展示层级结构")
        put("stacked", 86 if n_num >= 2 else 66,
            "类别 + 多个数值列，堆叠柱状图可同时比较总量与结构" if n_num >= 2
            else "可用堆叠柱展示各类别构成")
    else:
        put("bar", 80 if n_num else 40, f"检测到数值列「{nums[0]}」，可用柱状图逐项对比" if n_num
            else "缺少类别列或数值列")
        put("pie", 64 if n_num else 35, "仅有数值列，饼图只能按行顺序展示占比")
        put("donut", 62 if n_num else 35, "仅有数值列，环形图只能按行顺序展示占比")
        put("treemap", 66 if n_num else 35, "仅有数值列，可用矩形树图展示各项占比")
        put("stacked", 72 if n_num >= 2 else 48,
            "多个数值列可按行堆叠展示构成" if n_num >= 2 else "缺少足够的数值列")

    put("scatter", 88 if n_num >= 2 else 36,
        f"检测到数值列「{nums[0]}」「{nums[1]}」，散点图适合看两变量关系" if n_num >= 2
        else "散点图需要至少两个数值列")
    put("corr", 90 if n_num >= 3 else (78 if n_num >= 2 else 34),
        f"{n_num} 个数值列，相关热图能快速看出变量间关联" if n_num >= 2
        else "相关热图需要至少两个数值列")
    put("network", 82 if has_text else (66 if has_cat else 38),
        "文本数据可做词共现网络" if has_text
        else ("类别数据可构建关系网络" if has_cat else "网络图需要文本或类别列"))
    put("wordcloud", 90 if has_text else 32,
        "数据以长文本为主，词云适合呈现高频关键词" if has_text
        else "没有识别到长文本列")
    put("wordbar", 93 if has_text else 32,
        "文本数据可统计词频并对比最高频的词" if has_text
        else "没有识别到长文本列")
    put("sentiment", 86 if has_text else 32,
        "文本数据可分析情感倾向分布" if has_text
        else "没有识别到长文本列")
    put("conet", 82 if has_text else 32,
        "文本数据可分析词语共现关系" if has_text
        else "没有识别到长文本列")
    put("parallel", 86 if n_num >= 3 else (64 if n_num >= 2 else 32),
        f"{n_num} 个数值维度，平行坐标可一屏比较差异" if n_num >= 2
        else "平行坐标需要多个数值列")
    put("pca", 84 if n_num >= 3 else (66 if n_num >= 2 else 32),
        f"{n_num} 个数值维度，降维散点可观察样本分布" if n_num >= 2
        else "降维散点需要多个数值列")
    put("radar", 82 if n_num >= 3 else (64 if n_num >= 2 else 32),
        f"{n_num} 个数值维度，雷达图适合多维对比" if n_num >= 2
        else "雷达图需要多个数值列")
    put("cluster", 84 if n_num >= 3 else (66 if n_num >= 2 else 32),
        f"{n_num} 个数值维度，聚类气泡可发现样本分组" if n_num >= 2
        else "聚类气泡需要多个数值列")
    put("regionmap", 97 if n_region >= 2 else 30,
        f"检测到行政区划层级「{' / '.join(region_cols)}」，地图适合看地区差异"
        if n_region >= 2 else "没有检测到省份/城市等地区列")

    entries: list[dict] = []
    for kind in CHART_KINDS:
        score, reason = raw.get(kind, (35, ""))
        if kind not in allowed:
            score = 0
            reason = "当前数据缺少绘制该图所需的列或结构，不匹配"
        else:
            if kind == rule_kind:
                score = max(score, 96)
                reason = reason or rule["reason"]
            else:
                score = min(94, max(5, score + (2 if _same_group(kind, rule_kind) else 0)))
            score = int(max(0, min(100, score)))
        entries.append({
            "kind": kind,
            "name": KIND_NAMES.get(kind, kind),
            "group": _group_of(kind),
            "group_name": GROUP_NAMES.get(_group_of(kind), "其它"),
            "allowed": kind in allowed,
            "score": score,
            "percent": score,
            "reason": reason,
            "recommended": bool(kind == rule_kind and kind in allowed),
        })
    entries.sort(key=lambda item: (-item["score"], CHART_KINDS.index(item["kind"])))
    return entries


# ----------------------------------------------------------------------
# 行政区划 / 层级聚合（地图、层级折线共用）
# ----------------------------------------------------------------------
_DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
_JSON_CACHE: dict[str, dict] = {}

#: 地图上省名的位置微调（河北的几何中心正好落在北京，往南挪一点避免压字）
_LABEL_SHIFT = {"河北": (-1.2, -1.5)}


def _load_json(name: str) -> dict:
    """读取随包内置的 JSON（省级边界、城市→省份映射），失败时返回空字典。"""
    if name not in _JSON_CACHE:
        path = os.path.join(_DATA_DIR, name)
        try:
            with open(path, "r", encoding="utf-8") as f:
                _JSON_CACHE[name] = json.load(f)
        except (OSError, ValueError):
            _JSON_CACHE[name] = {}
    return _JSON_CACHE[name]


def _load_geo() -> dict:
    return _load_json("china_provinces.json")


def _load_city_map() -> dict:
    return _load_json("city_province.json")


def _norm_prov(name) -> str:
    """「广西壮族自治区」→「广西」，「北京市」→「北京」，便于和边界数据对齐。"""
    text = str(name or "").strip().split("|")[0]
    for suffix in ("特别行政区", "维吾尔自治区", "壮族自治区", "回族自治区",
                   "自治区", "省", "市"):
        if text.endswith(suffix) and len(text) > len(suffix):
            return text[: -len(suffix)]
    return text


def _norm_city(name) -> str:
    text = str(name or "").strip().split("|")[0]
    return re.sub(r"(自治州|地区|市|盟|县|区)$", "", text)


_CITY_TO_PROV: dict[str, str] | None = None


def _city_to_prov() -> dict[str, str]:
    """规范化之后的城市名 → 省份名。"""
    global _CITY_TO_PROV
    if _CITY_TO_PROV is None:
        _CITY_TO_PROV = {}
        for city, prov in _load_city_map().items():
            _CITY_TO_PROV.setdefault(_norm_city(city), _norm_prov(prov))
    return _CITY_TO_PROV


def region_values(frame, profile: dict):
    """行政区划图的数据：有数值列取省级均值，否则数各省下辖多少个区县。"""
    import pandas as pd

    profile = profile or {}
    levels = profile.get("region_levels") or {}
    prov_col = levels.get("province")
    if not _frame_has(frame, prov_col):
        return {}, ""
    num = _pick_numeric(profile)
    if _frame_has(frame, num):
        values = pd.to_numeric(frame[num], errors="coerce")
        df = pd.DataFrame({"p": frame[prov_col].astype(str), "v": values}).dropna()
        grouped = df.groupby("p", observed=True)["v"].mean()
        label = f"{num} 平均值"
    else:
        grouped = frame[prov_col].astype(str).value_counts()
        label = "记录数（下辖区县数量）"
    return {_norm_prov(k): float(v) for k, v in grouped.items()}, label


# ----------------------------------------------------------------------
# 市级下钻
# ----------------------------------------------------------------------
_CITY_INDEX: list | None = None


def city_index() -> list[dict]:
    """内置的省级→市级边界清单（adcode / 省名 / 城市数）。"""
    global _CITY_INDEX
    if _CITY_INDEX is None:
        data = _load_json(os.path.join("cities", "index.json"))
        _CITY_INDEX = data if isinstance(data, list) else []
    return _CITY_INDEX


def province_adcode(province_name) -> str:
    """省份简称 / 全称 → 国标 adcode；找不到返回空串。"""
    target = _norm_prov(province_name)
    for item in city_index():
        if _norm_prov(item.get("name")) == target:
            return str(item.get("adcode") or "")
    return ""


def load_city_geo(adcode) -> dict:
    """读取某省的城市级 GeoJSON（离线内置）；没有时返回空字典。"""
    code = re.sub(r"\D", "", str(adcode or ""))
    if not code:
        return {}
    return _load_json(os.path.join("cities", f"{code}.json"))


def city_values(frame, profile: dict, province):
    """某省下辖城市的数据：有数值列取城市均值，否则数各区县记录数。"""
    import pandas as pd

    profile = profile or {}
    levels = profile.get("region_levels") or {}
    city_col = levels.get("city")
    prov_col = levels.get("province")
    if not (_frame_has(frame, city_col) and _frame_has(frame, prov_col)):
        return {}, ""
    target = _norm_prov(province)
    sub = frame[frame[prov_col].map(_norm_prov) == target]
    if sub.empty:
        return {}, ""
    num = _pick_numeric(profile)
    if _frame_has(frame, num):
        values = pd.to_numeric(sub[num], errors="coerce")
        df = pd.DataFrame({"c": sub[city_col].astype(str), "v": values}).dropna()
        grouped = df.groupby("c", observed=True)["v"].mean()
        label = f"{num} 平均值"
    else:
        grouped = sub[city_col].astype(str).value_counts()
        label = "记录数（下辖区县数量）"
    return {_norm_city(k): float(v) for k, v in grouped.items()}, label


def _trim_mean(values):
    """去掉最大值和最小值后求平均；城市太少时直接用平均。"""
    vals = sorted(float(v) for v in values)
    if not vals:
        return float("nan")
    if len(vals) >= 4:
        vals = vals[1:-1]
    return sum(vals) / len(vals)


def hierarchy_series(frame, profile: dict, max_highlight: int = 8):
    """城市级指标 → 按省份逐年汇总，返回层级折线数据。

    同一省份同一年有多个城市时，去掉一个最高值、一个最低值再平均，
    避免个别城市把整条线拉歪；再额外给出全国均值作为参照线。
    """
    import pandas as pd

    profile = profile or {}
    time_col = _pick_time(profile)
    num = _pick_numeric(profile)
    place = _place_column(profile)
    if not (_frame_has(frame, time_col) and _frame_has(frame, num) and _frame_has(frame, place)):
        return None
    keys, xlabel = _time_keys(frame, time_col, profile)
    df = pd.DataFrame({
        "t": keys,
        "v": pd.to_numeric(frame[num], errors="coerce"),
        "p": frame[place].astype(str),
    }).dropna(subset=["t", "v"])
    if df.empty:
        return None
    df["prov"] = df["p"].map(lambda x: _city_to_prov().get(_norm_city(x)))
    known = df.dropna(subset=["prov"])
    if known.empty:
        return None
    by_prov = (known.groupby(["prov", "t"], observed=True)["v"]
               .apply(_trim_mean).unstack(0).sort_index())
    national = known.groupby("t", observed=True)["v"].apply(_trim_mean).sort_index()
    if by_prov.empty:
        return None
    rank = by_prov.mean().sort_values(ascending=False)
    ordered = [c for c in rank.index if c in by_prov.columns]
    return {
        "labels": [str(i) for i in by_prov.index],
        "series": {c: [float(v) for v in by_prov[c].values] for c in ordered},
        "rank": ordered,
        "highlight": ordered[:max_highlight],
        "national": [float(v) for v in national.reindex(by_prov.index).values],
        "xlabel": xlabel,
        "ylabel": f"{num} 省级汇总",
        "place": str(place),
        "value_name": str(num),
    }


def group_line_series(frame, profile: dict, max_series: int = 8):
    """多国家/多分组的时间序列：每个分组一条线，取数值最高的前 N 组。"""
    import pandas as pd

    profile = profile or {}
    time_col = _pick_time(profile)
    num = _pick_numeric(profile)
    group = _pick_group(profile, exclude=set(_time_cols(profile)))
    if not (_frame_has(frame, time_col) and _frame_has(frame, num) and _frame_has(frame, group)):
        return None
    keys, xlabel = _time_keys(frame, time_col, profile)
    df = pd.DataFrame({
        "t": keys,
        "v": pd.to_numeric(frame[num], errors="coerce"),
        "g": frame[group].astype(str),
    }).dropna(subset=["t", "v", "g"])
    if df.empty:
        return None
    pivot = df.groupby(["t", "g"], observed=True)["v"].mean().unstack(1).sort_index()
    if pivot.shape[1] <= 1:
        return None
    order = list(pivot.mean().sort_values(ascending=False).index)
    if len(order) > max_series:
        # 世界银行表里混着「世界 / 高收入国家 / 各洲合计」这类汇总行，
        # 多国对比时优先画具体国家，汇总行只在前者不够时补位。
        concrete = [c for c in order if not _AGGREGATE_HINT.search(str(c))]
        order = concrete or order
    order = order[:max_series]
    pivot = pivot[order].dropna(how="all")
    return {
        "labels": [str(i) for i in pivot.index],
        "series": {str(c): [float(v) for v in pivot[c].fillna(0).values] for c in pivot.columns},
        "xlabel": xlabel,
        "ylabel": f"{num}",
        "group": str(group),
        "group_label": ("国家/地区" if re.search(r"(country|nation|国家)", str(group), re.I)
                        else str(group)),
    }


def _render_regionmap(plt, out_path, frame, profile, title, subtitle, palette):
    """中国省级行政区划地图：有数值按数值着色，没有数值按下辖区县数量着色。"""
    geo = _load_geo()
    features = geo.get("features") or []
    if not features:
        raise ValueError("缺少内置的中国省级边界数据")
    values, label = region_values(frame, profile)
    if not values:
        raise ValueError("没有可用的省份数据，无法绘制行政区划图")

    vals = list(values.values())
    vmin, vmax = min(vals), max(vals)
    if vmax <= vmin:
        vmax = vmin + 1.0
    cmap = plt.get_cmap(palette or "viridis")
    norm = plt.Normalize(vmin=vmin, vmax=vmax)

    fig, ax = plt.subplots(figsize=(10, 7.6))
    drawn = 0
    label_points = []
    for feature in features:
        props = feature.get("properties") or {}
        name = _norm_prov(props.get("name"))
        if not name:
            continue
        value = values.get(name)
        face = cmap(norm(value)) if value is not None else "#eef0f3"
        geom = feature.get("geometry") or {}
        kind = geom.get("type")
        coords = geom.get("coordinates") or []
        polygons = [coords] if kind == "Polygon" else coords
        best = None
        best_area = -1.0
        for polygon in polygons:
            if not polygon:
                continue
            ring = polygon[0] if isinstance(polygon[0][0], (list, tuple)) else polygon
            xs = [float(p[0]) for p in ring]
            ys = [float(p[1]) for p in ring]
            ax.fill(xs, ys, color=face, edgecolor="#ffffff", linewidth=0.7)
            drawn += 1
            area = (max(xs) - min(xs)) * (max(ys) - min(ys))
            if area > best_area:
                best_area = area
                best = (sum(xs) / len(xs), sum(ys) / len(ys))
        if best and best_area >= 2.5:
            dx, dy = _LABEL_SHIFT.get(name, (0.0, 0.0))
            label_points.append((name, best[0] + dx, best[1] + dy))
    if not drawn:
        raise ValueError("边界数据为空，无法绘制地图")

    # 省名直接标在图上（白描边保证深色底也看得清），比只看色块更容易读
    import matplotlib.patheffects as pe
    for name, cx, cy in label_points:
        ax.text(cx, cy, name, fontsize=5.6, ha="center", va="center",
                color="#1f2937",
                path_effects=[pe.withStroke(linewidth=1.6, foreground="#ffffff")])
    ax.text(0.01, 0.02, "※ 天津、上海、香港、澳门面积较小，未标注名称",
            transform=ax.transAxes, fontsize=6.5, color="#666666", va="bottom")

    sm = plt.cm.ScalarMappable(norm=norm, cmap=cmap)
    sm.set_array([])
    cbar = fig.colorbar(sm, ax=ax, fraction=0.026, pad=0.02)
    cbar.set_label(label)
    ax.set_xlim(73, 136)
    ax.set_ylim(3, 54)
    ax.set_aspect("equal")
    ax.axis("off")
    fig.tight_layout(rect=(0, 0.02 if subtitle else 0, 1, 0.94 if title else 1))
    return _finish(fig, out_path, title, subtitle)


def _render_hierarchy(plt, out_path, frame, profile, title, subtitle, palette):
    """层级折线：同色系不同深浅区分省份，其余省份淡灰作背景，全国均值虚线。"""
    data = hierarchy_series(frame, profile)
    if not data:
        # 城市名对不上省份时不要报错，退回普通折线仍能看整体走势
        return _render_line(plt, out_path, line_series(frame, profile),
                            title, subtitle, palette)
    labels = data["labels"]
    x = list(range(len(labels)))
    fig, ax = plt.subplots(figsize=(10, 5.8))
    colors = _palette_values(plt, palette, max(2, len(data["highlight"])))
    for name, values in data["series"].items():
        if name in data["highlight"]:
            idx = data["highlight"].index(name)
            ax.plot(x, values, color=colors[idx % len(colors)], linewidth=2.0,
                    label=name)
        else:
            ax.plot(x, values, color="#c3c9d4", linewidth=0.9, alpha=0.75)
    ax.plot(x, data["national"], color="#333333", linewidth=2.2, linestyle="--",
            label="全国均值")
    step_n = max(1, len(x) // 12)
    ax.set_xticks(x[::step_n])
    ax.set_xticklabels([labels[i] for i in x[::step_n]], rotation=30, ha="right")
    ax.set_xlabel(data.get("xlabel") or "")
    ax.set_ylabel(data.get("ylabel") or "")
    if data["highlight"]:
        note = (f"彩色 = {data.get('value_name') or '指标'} 最高的前 "
                f"{len(data['highlight'])} 个省份；灰色 = 其他省份")
        ax.text(0.01, 0.98, note, transform=ax.transAxes, fontsize=9,
                color="#555555", va="top")
    ax.legend(loc="center left", bbox_to_anchor=(1.005, 0.5), fontsize=8,
              frameon=False)
    _style_axes(ax)
    fig.tight_layout(rect=(0, 0.02 if subtitle else 0, 0.86, 0.93 if title else 1))
    return _finish(fig, out_path, title, subtitle)


def _render_multiline(plt, out_path, data, title, subtitle, palette):
    """多分组折线（多国家 GDP 等）：每条线一种颜色，图例放右侧。"""
    labels = data["labels"]
    x = list(range(len(labels)))
    fig, ax = plt.subplots(figsize=(10, 5.8))
    colors = _palette_values(plt, palette, max(2, len(data["series"])))
    for i, (name, values) in enumerate(data["series"].items()):
        ax.plot(x, values, color=colors[i % len(colors)], linewidth=2.0,
                marker="o" if len(x) <= 24 else None, markersize=3.5, label=name)
    step_n = max(1, len(x) // 12)
    ax.set_xticks(x[::step_n])
    ax.set_xticklabels([labels[i] for i in x[::step_n]], rotation=30, ha="right")
    ax.set_xlabel(data.get("xlabel") or "")
    ax.set_ylabel(data.get("ylabel") or "")
    ax.legend(loc="center left", bbox_to_anchor=(1.005, 0.5), fontsize=8,
              frameon=False, title=data.get("group_label") or data.get("group") or "")
    _style_axes(ax)
    fig.tight_layout(rect=(0, 0.02 if subtitle else 0, 0.82, 0.93 if title else 1))
    return _finish(fig, out_path, title, subtitle)


# ----------------------------------------------------------------------
# 数据准备
# ----------------------------------------------------------------------
def _time_series(frame, profile: dict):
    """按时间聚合：返回 (labels, values, xlabel, ylabel)；没有时间列时返回 None。"""
    import pandas as pd

    time_col = _pick_time(profile)
    if not _frame_has(frame, time_col):
        return None
    num = _pick_numeric(profile)
    if not _frame_has(frame, num):
        num = None
    keys, xlabel = _time_keys(frame, time_col, profile)
    tmp = pd.DataFrame({"t": keys})
    if num:
        tmp["v"] = pd.to_numeric(frame[num], errors="coerce")
        grouped = tmp.dropna().groupby("t", observed=True)["v"].mean()
        ylabel = f"{num} 平均"
    else:
        grouped = tmp.dropna().groupby("t", observed=True).size()
        ylabel = "记录数"
    grouped = grouped.sort_index()
    if _time_kind(profile, time_col) == "date" and len(grouped) > 40:
        # 日期太密就按月聚合，避免 x 轴挤成一团；整数年份不需要
        key = pd.to_datetime([str(i) for i in grouped.index]).to_period("M")
        grouped = grouped.groupby(key).mean()
    return ([str(i) for i in grouped.index],
            [float(v) for v in grouped.values],
            str(xlabel), ylabel)


def bar_series(frame, profile: dict, top: int = 12):
    """柱状图数据：优先「类别 + 数值」聚合，其次类别计数，最后数值列原样。"""
    import pandas as pd

    if frame is None or frame.empty:
        return {"labels": [], "values": [], "xlabel": "", "ylabel": ""}
    cat = _pick_cat(profile)
    num = _pick_numeric(profile)
    if cat and cat not in getattr(frame, "columns", []):
        cat = None
    if num and num not in getattr(frame, "columns", []):
        num = None

    if cat and num:
        grouped = (frame[[cat, num]].dropna()
                   .groupby(cat, observed=True)[num].mean()
                   .sort_values(ascending=False).head(top))
        return {
            "labels": [str(i) for i in grouped.index],
            "values": [float(v) for v in grouped.values],
            "xlabel": str(cat),
            "ylabel": f"{num} 平均",
        }
    if cat:
        counts = frame[cat].astype(str).value_counts().head(top)
        return {
            "labels": [str(i) for i in counts.index],
            "values": [int(v) for v in counts.values],
            "xlabel": str(cat),
            "ylabel": "出现次数",
        }
    if num:
        series = pd.to_numeric(frame[num], errors="coerce").dropna().head(top)
        return {
            "labels": [f"第 {i + 1} 条" for i in range(len(series))],
            "values": [float(v) for v in series.values],
            "xlabel": "记录",
            "ylabel": str(num),
        }
    lengths = frame.astype(str).agg(" ".join, axis=1).str.len()
    return {
        "labels": [f"第 {i + 1} 条" for i in range(len(lengths))],
        "values": [int(v) for v in lengths.values],
        "xlabel": "记录",
        "ylabel": "字符数",
    }


def line_series(frame, profile: dict):
    """折线图数据：有时间列按时间聚合，否则按行序取数值列 / 字符数。"""
    import pandas as pd

    if frame is None or frame.empty:
        return {"labels": [], "values": [], "xlabel": "", "ylabel": ""}
    timed = _time_series(frame, profile)
    if timed:
        labels, values, xlabel, ylabel = timed
        return {"labels": labels, "values": values, "xlabel": xlabel, "ylabel": ylabel}
    num = _pick_numeric(profile)
    if not _frame_has(frame, num):
        num = None
    if num:
        series = pd.to_numeric(frame[num], errors="coerce").fillna(0)
        return {
            "labels": [f"{i + 1}" for i in range(len(series))],
            "values": [float(v) for v in series.values],
            "xlabel": "序号",
            "ylabel": str(num),
        }
    lengths = frame.astype(str).agg(" ".join, axis=1).str.len()
    return {
        "labels": [f"{i + 1}" for i in range(len(lengths))],
        "values": [int(v) for v in lengths.values],
        "xlabel": "序号",
        "ylabel": "字符数",
    }


def multi_series(frame, profile: dict, max_series: int = 4):
    """多指标序列（堆叠面积图 / 堆叠柱状图共用）。

    有时间列时按时间对齐，否则按类别分组；返回
    ``{"labels": [...], "series": {name: [values]}, "xlabel": ..., "ylabel": ...}``。
    """
    import pandas as pd

    empty = {"labels": [], "series": {}, "xlabel": "", "ylabel": ""}
    if frame is None or frame.empty:
        return empty
    nums = [c for c in _numeric_cols(profile) if _frame_has(frame, c)][:max_series]
    if not nums:
        return empty
    time_col = _pick_time(profile)
    cat = _pick_cat(profile)
    df = frame.copy()
    if _frame_has(frame, time_col):
        keys, xlabel = _time_keys(frame, time_col, profile)
        df["_t"] = keys
        df = df.dropna(subset=["_t"]).sort_values("_t")
        for col in nums:
            df[col] = pd.to_numeric(df[col], errors="coerce")
        df["_k"] = df["_t"]
        grouped = df.groupby("_k", observed=True)[nums].mean()
        if _time_kind(profile, time_col) == "date" and len(grouped) > 40:
            key = pd.to_datetime([str(i) for i in grouped.index]).to_period("M")
            grouped = grouped.groupby(key).mean()
        return {
            "labels": [str(i) for i in grouped.index],
            "series": {c: [float(v) for v in grouped[c].values] for c in nums},
            "xlabel": str(xlabel),
            "ylabel": "数值",
        }
    if _frame_has(frame, cat):
        for col in nums:
            df[col] = pd.to_numeric(df[col], errors="coerce")
        grouped = df.groupby(cat, observed=True)[nums].mean()
        grouped = grouped.sort_values(nums[0], ascending=False).head(10)
        return {
            "labels": [str(i) for i in grouped.index],
            "series": {c: [float(v) for v in grouped[c].values] for c in nums},
            "xlabel": str(cat),
            "ylabel": "平均值",
        }
    # 没有时间也没有类别：按行序，最多 200 行
    df = df.head(200)
    for col in nums:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    return {
        "labels": [str(i + 1) for i in range(len(df))],
        "series": {c: [float(v) for v in df[c].fillna(0).values] for c in nums},
        "xlabel": "序号",
        "ylabel": "数值",
    }


def share_series(frame, profile: dict, top: int = 8):
    """占比类图（饼图/环形图/树图）数据：类别计数或类别均值，取前 N 项。"""
    series = bar_series(frame, profile, top=top)
    if not series["values"]:
        return series
    values = [max(float(v), 0.0) for v in series["values"]]
    if sum(values) <= 0:
        values = [1.0] * len(values)
    return {**series, "values": values}


def _simple_tokens(texts) -> list[list[str]]:
    """极简分词：英文按词、中文按 2 字滑窗，用于情感/共现等轻量统计。"""
    out = []
    for text in texts or []:
        text = str(text or "")
        tokens = [w.lower() for w in re.findall(r"[A-Za-z]{2,}", text)]
        for seg in re.findall(r"[\u4e00-\u9fa5]{2,}", text):
            for i in range(len(seg) - 1):
                gram = seg[i:i + 2]
                if not (set(gram) & _STOP_CHARS):
                    tokens.append(gram)
        out.append(tokens)
    return out


def sentiment_counts(texts) -> dict:
    """离线情感打分：返回 {positive, neutral, negative} 条数。"""
    counts = {"positive": 0, "neutral": 0, "negative": 0}
    for text in texts or []:
        text = str(text or "")
        pos = sum(text.count(w) for w in _POSITIVE)
        neg = sum(text.count(w) for w in _NEGATIVE)
        if pos > neg:
            counts["positive"] += 1
        elif neg > pos:
            counts["negative"] += 1
        else:
            counts["neutral"] += 1
    return counts


def _split_sentences(text) -> list[str]:
    """按中文/英文句末标点断句（粗粒度即可，共现统计不要求完美）。"""
    parts = re.split(r"[。！？!?；;\n\r]+", str(text or ""))
    return [p.strip() for p in parts if p.strip()]


def cooccurrence(texts, top_words, max_edges: int = 40) -> dict:
    """关键词共现：同一句里一起出现的词连边。

    中文没有空格，这里直接做「子串命中」判断，比先分词再匹配更稳——
    spaCy 抽出的多字词（如「人工智能」）不会因为分词粒度不同而漏掉。
    """
    words = [str(w) for w in (top_words or []) if str(w).strip()]
    keep = list(dict.fromkeys(words))
    pairs: dict[tuple[str, str], int] = {}
    for text in texts or []:
        for sentence in _split_sentences(text):
            present = [w for w in keep if w in sentence]
            for i in range(len(present)):
                for j in range(i + 1, len(present)):
                    a, b = sorted((present[i], present[j]))
                    pairs[(a, b)] = pairs.get((a, b), 0) + 1
    edges = sorted(pairs.items(), key=lambda kv: kv[1], reverse=True)[:max_edges]
    return {"nodes": keep, "edges": edges}


# ----------------------------------------------------------------------
# 渲染：公共部分
# ----------------------------------------------------------------------
def _pyplot():
    """返回配好中文字体的 matplotlib.pyplot 模块（Agg 后端，无需显示窗口）。"""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    font = find_cjk_font()
    if font:
        from matplotlib import font_manager

        try:
            font_manager.fontManager.addfont(font)
            name = font_manager.FontProperties(fname=font).get_name()
            plt.rcParams["font.sans-serif"] = [name, "SimHei", "Microsoft YaHei", "DejaVu Sans"]
        except Exception:
            plt.rcParams["font.sans-serif"] = ["SimHei", "Microsoft YaHei", "DejaVu Sans"]
    else:
        plt.rcParams["font.sans-serif"] = ["SimHei", "Microsoft YaHei", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    return plt


def _finish(fig, path, title, subtitle=""):
    """补标题、调边距并保存，返回输出路径。"""
    if title:
        fig.suptitle(title, fontsize=18, fontweight="bold")
    if subtitle:
        fig.text(0.5, 0.01, subtitle, ha="center", fontsize=10, color="#666666")
    fig.tight_layout(rect=(0, 0.02 if subtitle else 0, 1, 0.95 if title else 1))
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    fig.savefig(path, dpi=150, bbox_inches="tight")
    import matplotlib.pyplot as plt

    plt.close(fig)
    return path


def _fmt_num(v: float) -> str:
    """数值标签：整数直接显示，小数保留两位。"""
    try:
        if abs(float(v) - round(float(v))) < 1e-9:
            return str(int(round(float(v))))
        return f"{float(v):.2f}"
    except (TypeError, ValueError):
        return str(v)


def _palette_values(plt, palette: str, n: int):
    cmap = plt.get_cmap(palette or "viridis")
    if n <= 1:
        return [cmap(0.62)]
    return [cmap(0.25 + 0.65 * (i / (n - 1))) for i in range(n)]


# ----------------------------------------------------------------------
# 渲染：时间类
# ----------------------------------------------------------------------
def _style_axes(ax):
    ax.spines[["top", "right"]].set_visible(False)
    ax.grid(linestyle="--", alpha=0.35)
    ax.set_axisbelow(True)


def _render_bar(plt, out_path, series, title, subtitle, palette, horizontal=False):
    labels, values = series["labels"], series["values"]
    if not values:
        raise ValueError("没有可绘制的数据")
    fig, ax = plt.subplots(figsize=(10, 5.8))
    colors = _palette_values(plt, palette, len(values))
    if horizontal:
        bars = ax.barh([str(x) for x in labels][::-1], list(values)[::-1],
                       color=colors[::-1], edgecolor="white", linewidth=0.8)
        for bar, v in zip(bars, list(values)[::-1]):
            ax.annotate(_fmt_num(v), (bar.get_width(), bar.get_y() + bar.get_height() / 2),
                        ha="left", va="center", fontsize=9, color="#333333",
                        xytext=(4, 0), textcoords="offset points")
        ax.set_xlabel(series.get("ylabel") or "")
        ax.set_ylabel(series.get("xlabel") or "")
        ax.grid(axis="x", linestyle="--", alpha=0.35)
    else:
        bars = ax.bar([str(x) for x in labels], values, color=colors,
                      edgecolor="white", linewidth=0.8)
        for bar, v in zip(bars, values):
            ax.annotate(_fmt_num(v), (bar.get_x() + bar.get_width() / 2, bar.get_height()),
                        ha="center", va="bottom", fontsize=9, color="#333333")
        ax.set_xlabel(series.get("xlabel") or "")
        ax.set_ylabel(series.get("ylabel") or "")
        ax.grid(axis="y", linestyle="--", alpha=0.35)
        if len(labels) > 8:
            plt.setp(ax.get_xticklabels(), rotation=30, ha="right")
    ax.spines[["top", "right"]].set_visible(False)
    ax.set_axisbelow(True)
    return _finish(fig, out_path, title, subtitle)


def _tier_figure(plt, rows, title, subtitle, palette, highlight=None):
    """画"各分数段有多少条"的柱状图，``highlight`` 指定的那一档会高亮。"""
    labels = [str(r["label"]) for r in rows]
    values = [int(r["count"]) for r in rows]
    if not any(values):
        raise ValueError("评分列没有有效数字，无法分段统计")
    fig, ax = plt.subplots(figsize=(10, 5.8))
    colors = _palette_values(plt, palette, len(values))
    if highlight in labels:
        idx = labels.index(highlight)
        colors = ["#c9ccd3"] * len(values)
        colors[idx] = "#fd7e14"
    bars = ax.bar(labels, values, color=colors, edgecolor="white", linewidth=0.8)
    for bar, v, r in zip(bars, values, rows):
        ax.annotate(f"{v:,}\n{r['share'] * 100:.1f}%",
                    (bar.get_x() + bar.get_width() / 2, bar.get_height()),
                    ha="center", va="bottom", fontsize=9, color="#333333")
    ax.set_xlabel("分数段")
    ax.set_ylabel("数量（条）")
    ax.set_ylim(0, max(values) * 1.22 if max(values) else 1)
    ax.grid(axis="y", linestyle="--", alpha=0.35)
    ax.spines[["top", "right"]].set_visible(False)
    ax.set_axisbelow(True)
    if len(labels) > 8:
        plt.setp(ax.get_xticklabels(), rotation=25, ha="right")
    if highlight in labels:
        chosen = rows[labels.index(highlight)]
        ax.set_title(f"已选中：{highlight}（{chosen['count']:,} 条）",
                     fontsize=12, color="#e8590c")
    return fig, ax, bars


def _render_tierbar(plt, out_path, rows, title, subtitle, palette, highlight=None):
    fig, _ax, _bars = _tier_figure(plt, rows, title, subtitle, palette, highlight)
    return _finish(fig, out_path, title, subtitle)


def tier_figure(rows=None, *, profile=None, frame=None, highlight=None,
                palette: str = "viridis", title: str = ""):
    """给界面用的交互版本：返回 ``(fig, ax, bars, rows)``，可以直接嵌进 Tk 画布。

    点击某一根柱子即可拿到对应的分数段（见 ui_main.py 的 _on_chart_click）。
    """
    plt = _pyplot()
    rows = rows if rows is not None else tier_table(frame, profile)
    if not rows:
        raise ValueError("没有找到可用于分数段统计的评分列")
    fig, ax, bars = _tier_figure(
        plt, rows, title or "评分分布：各分数段数量", "", palette, highlight)
    return fig, ax, bars, rows


def _render_line(plt, out_path, series, title, subtitle, palette, step=False):
    labels, values = series["labels"], series["values"]
    if not values:
        raise ValueError("没有可绘制的数据")
    fig, ax = plt.subplots(figsize=(10, 5.8))
    x = list(range(len(values)))
    color = _palette_values(plt, palette, 2)[1]
    ax.plot(x, values, color=color, linewidth=2.6 if not step else 2.2,
            marker="o" if not step else None, markersize=5,
            drawstyle="steps-post" if step else "default")
    if not step:
        ax.fill_between(x, values, color=color, alpha=0.16)
    step_n = max(1, len(labels) // 12)
    ax.set_xticks(x[::step_n])
    ax.set_xticklabels([str(labels[i]) for i in x[::step_n]], rotation=30, ha="right")
    ax.set_xlabel(series.get("xlabel") or "")
    ax.set_ylabel(series.get("ylabel") or "")
    _style_axes(ax)
    return _finish(fig, out_path, title, subtitle)


def _render_timeheat(plt, out_path, frame, profile, title, subtitle, palette):
    """时间热图：横轴周次、纵轴星期，像 GitHub 贡献图那样看周期规律。"""
    import pandas as pd
    import numpy as np

    time_col = _pick_time(profile)
    if not _frame_has(frame, time_col):
        raise ValueError("没有时间列，无法绘制时间热图")
    num = _pick_numeric(profile)
    ts = pd.to_datetime(frame[time_col], errors="coerce", format="mixed").dropna()
    if ts.empty:
        raise ValueError("时间列无法解析")
    df = pd.DataFrame({"t": ts})
    if _frame_has(frame, num):
        df["v"] = pd.to_numeric(frame.loc[ts.index, num], errors="coerce")
        daily = df.dropna().groupby(df["t"].dt.date)["v"].mean()
        unit = f"{num} 平均"
    else:
        daily = df.groupby(df["t"].dt.date).size()
        unit = "记录数"
    daily.index = pd.to_datetime(list(daily.index))
    daily = daily.sort_index()
    start = daily.index.min().normalize()
    start = start - pd.Timedelta(days=int(start.weekday()))
    weeks = int(((daily.index.max() - start).days // 7) + 1)
    if weeks > 60:  # 时间跨度太长时只画最近 60 周，避免前半段被截掉
        start = daily.index.max().normalize() - pd.Timedelta(weeks=59)
        start = start - pd.Timedelta(days=int(start.weekday()))
        weeks = 60
    weeks = max(1, min(weeks, 60))
    grid = np.full((7, weeks), np.nan)
    for ts_day, value in daily.items():
        col = int((ts_day - start).days // 7)
        if 0 <= col < weeks:
            grid[int(ts_day.weekday()), col] = float(value)
    fig, ax = plt.subplots(figsize=(11, 4.4))
    cmap = plt.get_cmap(palette or "viridis").with_extremes(bad="#f2f2f2")
    im = ax.imshow(grid, aspect="auto", cmap=cmap)
    ax.set_yticks(range(7))
    ax.set_yticklabels(["周一", "周二", "周三", "周四", "周五", "周六", "周日"])
    ticks = list(range(0, weeks, max(1, weeks // 8)))
    ax.set_xticks(ticks)
    ax.set_xticklabels([(start + pd.Timedelta(weeks=int(t))).strftime("%m-%d") for t in ticks])
    ax.set_xlabel("周次（起始 {:%Y-%m-%d}）".format(start))
    cbar = fig.colorbar(im, ax=ax, fraction=0.025, pad=0.02)
    cbar.set_label(unit)
    fig.tight_layout(rect=(0, 0.02 if subtitle else 0, 1, 0.93 if title else 1))
    return _finish(fig, out_path, title, subtitle)


def _render_area(plt, out_path, frame, profile, title, subtitle, palette):
    """堆叠面积图：多指标随时间的分量变化。"""
    data = multi_series(frame, profile, max_series=4)
    if not data["series"]:
        raise ValueError("没有可绘制的数值列")
    fig, ax = plt.subplots(figsize=(10, 5.8))
    x = list(range(len(data["labels"])))
    colors = _palette_values(plt, palette, len(data["series"]))
    ax.stackplot(x, *data["series"].values(), labels=list(data["series"]),
                 colors=colors, alpha=0.85)
    step_n = max(1, len(x) // 12)
    ax.set_xticks(x[::step_n])
    ax.set_xticklabels([str(data["labels"][i]) for i in x[::step_n]], rotation=30, ha="right")
    ax.set_xlabel(data.get("xlabel") or "")
    ax.set_ylabel(data.get("ylabel") or "")
    ax.legend(loc="lower left", bbox_to_anchor=(0, 1.02), fontsize=9,
              frameon=False, ncol=min(4, len(data["series"])))
    _style_axes(ax)
    return _finish(fig, out_path, title, subtitle)


# ----------------------------------------------------------------------
# 渲染：比例类
# ----------------------------------------------------------------------
def _render_pie(plt, out_path, series, title, subtitle, palette, donut=False):
    labels, values = series["labels"], series["values"]
    if not values:
        raise ValueError("没有可绘制的数据")
    total = sum(values) or 1.0
    keep = [(l, v) for l, v in zip(labels, values) if v / total >= 0.015]
    if len(keep) > 8:
        keep = sorted(keep, key=lambda kv: kv[1], reverse=True)[:8]
    labels = [k[0] for k in keep]
    values = [k[1] for k in keep]
    fig, ax = plt.subplots(figsize=(8.6, 6.4))
    colors = _palette_values(plt, palette, len(values))
    wedges, _texts, autotexts = ax.pie(
        values, labels=labels, colors=colors,
        autopct=lambda pct: f"{pct:.1f}%" if pct >= 3 else "",
        startangle=90, counterclock=False,
        wedgeprops={"width": 0.42, "edgecolor": "white"} if donut else
        {"edgecolor": "white", "linewidth": 1.2},
        textprops={"fontsize": 11},
    )
    for t in autotexts:
        t.set_color("#222222")
        t.set_fontsize(10)
    if donut:
        ax.text(0, 0, f"合计\n{_fmt_num(total)}", ha="center", va="center", fontsize=13)
    ax.axis("equal")
    return _finish(fig, out_path, title, subtitle)


def _render_stacked(plt, out_path, frame, profile, title, subtitle, palette, horizontal=False):
    data = multi_series(frame, profile, max_series=5)
    if not data["series"]:
        raise ValueError("没有可绘制的数值列")
    labels = data["labels"]
    names = list(data["series"])
    fig, ax = plt.subplots(figsize=(10, 5.8))
    x = list(range(len(labels)))
    colors = _palette_values(plt, palette, len(names))
    if horizontal:
        left = [0.0] * len(labels)
        for name, color in zip(names, colors):
            vals = data["series"][name]
            ax.barh(x, vals, left=left, color=color, label=name, edgecolor="white")
            left = [a + float(b) for a, b in zip(left, vals)]
        ax.set_yticks(x)
        ax.set_yticklabels([str(v) for v in labels])
        ax.set_ylabel(data.get("xlabel") or "")
        ax.set_xlabel(data.get("ylabel") or "")
    else:
        bottom = [0.0] * len(labels)
        for name, color in zip(names, colors):
            vals = data["series"][name]
            ax.bar(x, vals, bottom=bottom, color=color, label=name, edgecolor="white")
            bottom = [a + float(b) for a, b in zip(bottom, vals)]
        ax.set_xticks(x)
        ax.set_xticklabels([str(v) for v in labels], rotation=30 if len(labels) > 8 else 0,
                           ha="right" if len(labels) > 8 else "center")
        ax.set_xlabel(data.get("xlabel") or "")
        ax.set_ylabel(data.get("ylabel") or "")
    ax.legend(loc="upper right", fontsize=9, frameon=False, ncol=min(3, len(names)))
    _style_axes(ax)
    return _finish(fig, out_path, title, subtitle)


def _treemap_rects(values, x, y, w, h):
    """二分切分的简易 treemap 布局：返回 [(x, y, w, h), ...]。"""
    if not values:
        return []
    if len(values) == 1:
        return [(x, y, w, h)]
    total = sum(values) or 1.0
    acc = 0.0
    idx = len(values)
    for i, v in enumerate(values):
        acc += v
        if acc >= total / 2 and i < len(values) - 1:
            idx = i + 1
            break
    left, right = values[:idx], values[idx:]
    frac = (sum(left) / total) if total else 0.5
    if w >= h:
        return (_treemap_rects(left, x, y, w * frac, h) +
                _treemap_rects(right, x + w * frac, y, w * (1 - frac), h))
    return (_treemap_rects(left, x, y, w, h * frac) +
            _treemap_rects(right, x, y + h * frac, w, h * (1 - frac)))


def _render_treemap(plt, out_path, series, title, subtitle, palette):
    labels, values = series["labels"], series["values"]
    if not values:
        raise ValueError("没有可绘制的数据")
    pairs = sorted(zip(labels, values), key=lambda kv: kv[1], reverse=True)[:10]
    if len(pairs) < len(labels):
        rest = sum(v for _l, v in zip(labels, values)) - sum(v for _l, v in pairs)
        if rest > 0:
            pairs.append(("其他", rest))
    labels = [str(p[0]) for p in pairs]
    values = [float(p[1]) for p in pairs]
    rects = _treemap_rects(values, 0.0, 0.0, 100.0, 62.0)
    fig, ax = plt.subplots(figsize=(10, 6.2))
    colors = _palette_values(plt, palette, len(values))
    for (x, y, w, h), label, value, color in zip(rects, labels, values, colors):
        ax.add_patch(plt.Rectangle((x, y), w, h, facecolor=color,
                                   edgecolor="white", linewidth=2))
        if w * h > 24:
            # 浅色块上用深色字，深色块上用白字，保证对比度
            r, g, b = color[0], color[1], color[2]
            lum = 0.2126 * r + 0.7152 * g + 0.0722 * b
            ax.text(x + w / 2, y + h / 2,
                    f"{label}\n{_fmt_num(value)}",
                    ha="center", va="center", fontsize=11,
                    color=("#1f2430" if lum > 0.6 else "white"),
                    fontweight="bold", clip_on=True)
    ax.set_xlim(0, 100)
    ax.set_ylim(0, 62)
    ax.axis("off")
    return _finish(fig, out_path, title, subtitle)


# ----------------------------------------------------------------------
# 渲染：关系类
# ----------------------------------------------------------------------
def _numeric_matrix(frame, profile, max_rows: int = 400):
    import pandas as pd

    nums = [c for c in _numeric_cols(profile) if _frame_has(frame, c)]
    if len(nums) < 2:
        return nums, None
    mat = frame[nums].apply(pd.to_numeric, errors="coerce")
    mat = mat.dropna(how="all").head(max_rows)
    return nums, mat


def _render_scatter(plt, out_path, frame, profile, title, subtitle, palette):
    nums, mat = _numeric_matrix(frame, profile)
    if mat is None:
        raise ValueError("至少需要两个数值列才能画散点图")
    mat = mat.dropna()
    if mat.empty:
        raise ValueError("数值列没有可用数据")
    xcol, ycol = nums[0], nums[1]
    fig, ax = plt.subplots(figsize=(9.6, 6.2))
    cat = _pick_cat(profile)
    if _frame_has(frame, cat):
        cats = frame.loc[mat.index, cat].astype(str)
        uniq = list(dict.fromkeys(cats))[:8]
        colors = _palette_values(plt, palette, len(uniq))
        for name, color in zip(uniq, colors):
            sub = mat[cats == name]
            ax.scatter(sub[xcol], sub[ycol], s=46, alpha=0.78, color=color,
                       edgecolor="white", linewidth=0.6, label=str(name))
        ax.legend(loc="best", fontsize=9, frameon=False)
    else:
        ax.scatter(mat[xcol], mat[ycol], s=46, alpha=0.78,
                   color=_palette_values(plt, palette, 2)[1], edgecolor="white", linewidth=0.6)
    ax.set_xlabel(str(xcol))
    ax.set_ylabel(str(ycol))
    _style_axes(ax)
    return _finish(fig, out_path, title, subtitle)


def _render_corr(plt, out_path, frame, profile, title, subtitle, palette):
    nums, mat = _numeric_matrix(frame, profile)
    if mat is None:
        raise ValueError("至少需要两个数值列才能画相关热图")
    corr = mat.dropna(how="all").corr(numeric_only=True)
    if corr.empty:
        raise ValueError("数值列没有可用数据")
    fig, ax = plt.subplots(figsize=(8.8, 6.6))
    im = ax.imshow(corr.values, cmap="RdBu_r", vmin=-1, vmax=1)
    ax.set_xticks(range(len(corr.columns)))
    ax.set_xticklabels(list(corr.columns), rotation=30, ha="right")
    ax.set_yticks(range(len(corr.index)))
    ax.set_yticklabels(list(corr.index))
    for i in range(len(corr.index)):
        for j in range(len(corr.columns)):
            value = corr.values[i, j]
            ax.text(j, i, f"{value:.2f}", ha="center", va="center",
                    fontsize=10, color="white" if abs(value) > 0.6 else "#333333")
    fig.colorbar(im, ax=ax, fraction=0.04, pad=0.03).set_label("相关系数")
    fig.tight_layout(rect=(0, 0.02 if subtitle else 0, 1, 0.93 if title else 1))
    return _finish(fig, out_path, title, subtitle)


def _draw_network(plt, out_path, nodes, edges, title, subtitle, palette):
    """环形布局的简易网络图（不依赖 networkx）。"""
    if not nodes:
        raise ValueError("没有可用的实体，无法绘制网络图")
    nodes = list(dict.fromkeys(nodes))[:20]
    n = len(nodes)
    pos = {}
    for i, name in enumerate(nodes):
        angle = 2 * math.pi * i / max(1, n) - math.pi / 2
        pos[name] = (math.cos(angle), math.sin(angle))
    weights = [w for (_a, _b), w in edges] or [1]
    max_w = max(weights) or 1
    degrees = {name: 0 for name in nodes}
    fig, ax = plt.subplots(figsize=(8.4, 7.2))
    color = _palette_values(plt, palette, 3)[1]
    for (a, b), weight in edges:
        if a not in pos or b not in pos:
            continue
        x1, y1 = pos[a]
        x2, y2 = pos[b]
        ax.plot([x1, x2], [y1, y2], color=color,
                alpha=min(0.85, 0.15 + 0.6 * weight / max_w),
                linewidth=0.8 + 3.0 * weight / max_w, zorder=1)
        degrees[a] += 1
        degrees[b] += 1
    top = max(degrees.values()) if degrees and max(degrees.values()) > 0 else 1
    for name in nodes:
        x, y = pos[name]
        size = 240 + 900 * (degrees.get(name, 0) / top)
        ax.scatter([x], [y], s=size, color=_palette_values(plt, palette, 2)[1],
                   edgecolor="white", linewidth=1.6, zorder=2)
        ax.text(x, y - 0.14, name, ha="center", va="top", fontsize=10)
    ax.set_xlim(-1.35, 1.35)
    ax.set_ylim(-1.35, 1.35)
    ax.axis("off")
    return _finish(fig, out_path, title, subtitle)


def _network_words(freq_rows, texts, profile, k: int = 12) -> list[str]:
    """网络图/共现图的节点：优先用分析阶段得到的词频表，其次离线关键词，最后类别列。"""
    words = [p[0] for p in _pairs_from_rows(freq_rows)][:k]
    if len(words) < 3 and texts:
        try:
            from plugins.offline_plugin import keyword_counter, pick_distinct_keywords

            words = pick_distinct_keywords(keyword_counter(texts), k=k)
        except Exception:
            words = []
    cat = _pick_cat(profile)
    if len(words) < 3 and cat:
        words = []
    return list(dict.fromkeys([str(w) for w in words if str(w).strip()]))[:k]


def _render_network(plt, out_path, frame, profile, texts, freq_rows,
                    title, subtitle, palette):
    """网络图：文本里高频词的共现关系；没有文本时退化为类别列的两两关系。"""
    words = _network_words(freq_rows, texts, profile)
    if len(words) >= 3:
        counts = cooccurrence(texts or [], words, max_edges=40)
        edges = [(pair, w) for pair, w in counts["edges"] if w >= 2]
        if not edges:
            edges = list(counts["edges"])[:20]
        if edges:
            return _draw_network(plt, out_path, words, edges, title, subtitle, palette)

    cat = _pick_cat(profile)
    if _frame_has(frame, cat):
        values = frame[cat].astype(str).value_counts().head(12)
        nodes = list(values.index)
        edges = []
        for i in range(len(nodes)):
            for j in range(i + 1, len(nodes)):
                edges.append(((nodes[i], nodes[j]), 1))
        return _draw_network(plt, out_path, nodes, edges, title, subtitle, palette)
    raise ValueError("没有可用于构建网络的数据")


# ----------------------------------------------------------------------
# 渲染：文本类
# ----------------------------------------------------------------------
def _pairs_from_rows(freq_rows):
    pairs = []
    for item in freq_rows or []:
        try:
            word, weight = item[0], item[1]
        except (TypeError, IndexError):
            continue
        word = str(word).strip()
        if not word:
            continue
        try:
            weight = float(weight)
        except (TypeError, ValueError):
            weight = 1.0
        pairs.append((word, max(weight, 0.1)))
    pairs.sort(key=lambda p: p[1], reverse=True)
    return pairs


def _render_wordcloud(plt, out_path, freq_rows, title, subtitle, palette):
    """用 wordcloud 库生成词云；词太少或库不可用时退回横向条形图。"""
    pairs = _pairs_from_rows(freq_rows)[:120]
    if len(pairs) < 3:
        return _word_fallback(plt, out_path, pairs, title, subtitle)

    font = find_cjk_font()
    try:
        from wordcloud import WordCloud

        wc = WordCloud(
            font_path=font,
            width=1600,
            height=900,
            background_color="white",
            colormap=palette,
            prefer_horizontal=1.0,      # 中文横排更好读，也避免字形被裁切
            relative_scaling=0.62,      # 词越大越常见，画面更满
            max_words=320,
            max_font_size=140,
            min_font_size=10,
            margin=3,                   # 保留一点点间距，避免字形互相压住
            collocations=False,
        ).generate_from_frequencies(dict(pairs))
    except Exception:
        return _word_fallback(plt, out_path, pairs, title, subtitle)

    fig, ax = plt.subplots(figsize=(10, 5.8))
    ax.imshow(wc, interpolation="bilinear")
    ax.axis("off")
    return _finish(fig, out_path, title, subtitle)


def _word_fallback(plt, out_path, pairs, title, subtitle):
    """没有 wordcloud 库（或词太少）时的替代：横向词频条形图。"""
    pairs = pairs[:20] or [("（无可用词）", 1)]
    words = [p[0] for p in pairs][::-1]
    weights = [p[1] for p in pairs][::-1]
    fig, ax = plt.subplots(figsize=(10, 5.8))
    ax.barh(words, weights, color="#4c72b0", edgecolor="white")
    ax.set_xlabel("权重")
    _style_axes(ax)
    ax.grid(axis="x", linestyle="--", alpha=0.35)
    return _finish(fig, out_path, title, subtitle)


def _render_wordbar(plt, out_path, freq_rows, title, subtitle, palette):
    """词频条形图：横向条形，比词云更适合看精确排名。"""
    pairs = _pairs_from_rows(freq_rows)[:20]
    if not pairs:
        raise ValueError("没有词频数据")
    words = [p[0] for p in pairs][::-1]
    weights = [p[1] for p in pairs][::-1]
    fig, ax = plt.subplots(figsize=(9.6, 6.2))
    colors = _palette_values(plt, palette, len(words))
    bars = ax.barh(words, weights, color=colors, edgecolor="white")
    for bar, v in zip(bars, weights):
        ax.annotate(_fmt_num(v), (bar.get_width(), bar.get_y() + bar.get_height() / 2),
                    ha="left", va="center", fontsize=9, xytext=(4, 0),
                    textcoords="offset points", color="#333333")
    ax.set_xlabel("出现次数")
    _style_axes(ax)
    ax.grid(axis="x", linestyle="--", alpha=0.35)
    return _finish(fig, out_path, title, subtitle)


def _render_sentiment(plt, out_path, texts, title, subtitle, palette):
    """情感分布：正/中/负三档的条数占比。"""
    counts = sentiment_counts(texts)
    labels = ["正面", "中性", "负面"]
    values = [counts["positive"], counts["neutral"], counts["negative"]]
    if sum(values) == 0:
        raise ValueError("没有可用于情感分析的文本")
    fig, ax = plt.subplots(figsize=(8.8, 5.6))
    colors = ["#4caf50", "#9e9e9e", "#e57373"]
    bars = ax.bar(labels, values, color=colors, edgecolor="white", width=0.55)
    total = sum(values)
    for bar, v in zip(bars, values):
        ax.annotate(f"{_fmt_num(v)}（{v / total * 100:.1f}%）",
                    (bar.get_x() + bar.get_width() / 2, bar.get_height()),
                    ha="center", va="bottom", fontsize=11)
    ax.set_ylabel("文本条数")
    ax.set_ylim(0, max(values) * 1.18)
    _style_axes(ax)
    ax.grid(axis="y", linestyle="--", alpha=0.35)
    return _finish(fig, out_path, title, subtitle)


def _render_conet(plt, out_path, freq_rows, texts, title, subtitle, palette):
    """共现网络：高频词在句子里共同出现就连边。"""
    words = [p[0] for p in _pairs_from_rows(freq_rows)[:15]]
    if len(words) < 3:
        raise ValueError("词太少，无法构建共现网络")
    counts = cooccurrence(texts or [], words, max_edges=40)
    edges = [(pair, w) for pair, w in counts["edges"] if w >= 2]
    if not edges:
        edges = [(pair, w) for pair, w in counts["edges"]][:20]
    if not edges:
        raise ValueError("这些词没有共现关系，无法构建共现网络")
    return _draw_network(plt, out_path, words, edges, title, subtitle, palette)


# ----------------------------------------------------------------------
# 渲染：复杂类
# ----------------------------------------------------------------------
def _normalize_matrix(mat):
    import numpy as np

    values = mat.to_numpy(dtype=float)
    mins = np.nanmin(values, axis=0)
    maxs = np.nanmax(values, axis=0)
    span = np.where((maxs - mins) == 0, 1.0, maxs - mins)
    return (values - mins) / span


def _render_parallel(plt, out_path, frame, profile, title, subtitle, palette):
    nums, mat = _numeric_matrix(frame, profile, max_rows=80)
    if mat is None:
        raise ValueError("至少需要两个数值列")
    mat = mat.dropna()
    if mat.empty:
        raise ValueError("数值列没有可用数据")
    if len(mat) > 60:  # 线太多会糊成一团，抽样即可看出分布形态
        mat = mat.sample(n=60, random_state=0)
    norm = _normalize_matrix(mat)
    fig, ax = plt.subplots(figsize=(10, 5.8))
    x = list(range(len(nums)))
    cat = _pick_cat(profile)
    if _frame_has(frame, cat):
        cats = frame.loc[mat.index, cat].astype(str)
        uniq = list(dict.fromkeys(cats))[:6]
        colors = _palette_values(plt, palette, len(uniq))
        for name, color in zip(uniq, colors):
            rows = norm[(cats == name).to_numpy()]
            for row in rows:
                ax.plot(x, row, color=color, alpha=0.35, linewidth=1.3)
            ax.plot([], [], color=color, label=str(name), linewidth=2.4)
        ax.legend(loc="upper right", fontsize=9, frameon=False)
    else:
        color = _palette_values(plt, palette, 2)[1]
        for row in norm:
            ax.plot(x, row, color=color, alpha=0.3, linewidth=1.3)
    # 均值折线：一眼看出整体走向（细分线太密时尤其有用）
    ax.plot(x, norm.mean(axis=0), color="#222222", linewidth=3.0,
            marker="o", label="均值", zorder=5)
    ax.legend(loc="upper right", fontsize=9, frameon=False)
    ax.set_xticks(x)
    ax.set_xticklabels([str(c) for c in nums], rotation=0)
    ax.set_ylabel("归一化取值（0-1）")
    ax.set_ylim(-0.05, 1.05)
    _style_axes(ax)
    return _finish(fig, out_path, title, subtitle)


def _render_pca(plt, out_path, frame, profile, title, subtitle, palette):
    """降维散点：用 SVD 把高维数值压到二维（不依赖 sklearn）。"""
    import numpy as np

    nums, mat = _numeric_matrix(frame, profile, max_rows=800)
    if mat is None:
        raise ValueError("至少需要两个数值列")
    mat = mat.dropna()
    if len(mat) < 3:
        raise ValueError("有效行数太少，无法降维")
    norm = _normalize_matrix(mat)
    norm = norm - np.nanmean(norm, axis=0)
    try:
        u, s, _vt = np.linalg.svd(norm, full_matrices=False)
        coords = u[:, :2] * s[:2]
    except np.linalg.LinAlgError:
        raise ValueError("矩阵分解失败，无法降维")
    fig, ax = plt.subplots(figsize=(9.4, 6.4))
    cat = _pick_cat(profile)
    if _frame_has(frame, cat):
        cats = frame.loc[mat.index, cat].astype(str)
        uniq = list(dict.fromkeys(cats))[:8]
        colors = _palette_values(plt, palette, len(uniq))
        for name, color in zip(uniq, colors):
            mask = (cats == name).to_numpy()
            ax.scatter(coords[mask, 0], coords[mask, 1], s=52, alpha=0.8,
                       color=color, edgecolor="white", linewidth=0.6, label=str(name))
        ax.legend(loc="best", fontsize=9, frameon=False)
    else:
        ax.scatter(coords[:, 0], coords[:, 1], s=52, alpha=0.8,
                   color=_palette_values(plt, palette, 2)[1], edgecolor="white", linewidth=0.6)
    ax.set_xlabel("主成分 1")
    ax.set_ylabel("主成分 2")
    _style_axes(ax)
    return _finish(fig, out_path, title, subtitle)


def _render_radar(plt, out_path, frame, profile, title, subtitle, palette):
    """雷达图：每个类别在各数值维度上的轮廓（维度最多取 6 个）。"""
    import numpy as np
    import pandas as pd

    nums = [c for c in _numeric_cols(profile) if _frame_has(frame, c)][:6]
    if len(nums) < 2:
        raise ValueError("至少需要两个数值列")
    cat = _pick_cat(profile)
    df = frame.copy()
    for col in nums:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    if _frame_has(frame, cat):
        grouped = df.groupby(cat, observed=True)[nums].mean().dropna()
        grouped = grouped.head(5)
        series = {str(i): grouped.loc[i].tolist() for i in grouped.index}
    else:
        series = {"整体": df[nums].mean().tolist()}
    if not series:
        raise ValueError("没有可绘制的数据")

    values = np.array(list(series.values()), dtype=float)
    mins = values.min(axis=0)
    maxs = values.max(axis=0)
    span = np.where((maxs - mins) == 0, 1.0, maxs - mins)
    norm = (values - mins) / span

    angles = np.linspace(0, 2 * np.pi, len(nums), endpoint=False).tolist()
    angles += angles[:1]
    fig, ax = plt.subplots(figsize=(7.4, 7.0), subplot_kw={"polar": True})
    colors = _palette_values(plt, palette, len(series))
    for (name, _row), norm_row, color in zip(series.items(), norm, colors):
        vals = norm_row.tolist() + [norm_row.tolist()[0]]
        ax.plot(angles, vals, color=color, linewidth=2, label=name)
        ax.fill(angles, vals, color=color, alpha=0.18)
    ax.set_xticks(angles[:-1])
    ax.set_xticklabels([str(c) for c in nums], fontsize=11)
    ax.set_ylim(0, 1)
    ax.set_yticks([0.25, 0.5, 0.75, 1.0])
    ax.set_yticklabels(["25%", "50%", "75%", "100%"], fontsize=8)
    ax.legend(loc="upper right", bbox_to_anchor=(1.25, 1.12), fontsize=9, frameon=False)
    return _finish(fig, out_path, title, subtitle)


def _render_cluster(plt, out_path, frame, profile, title, subtitle, palette):
    """聚合气泡图：类别 → 两个指标的均值，气泡大小 = 记录数。"""
    import pandas as pd

    nums = [c for c in _numeric_cols(profile) if _frame_has(frame, c)]
    if len(nums) < 2:
        raise ValueError("至少需要两个数值列")
    cat = _pick_cat(profile)
    df = frame.copy()
    for col in nums[:2]:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    xcol, ycol = nums[0], nums[1]
    if _frame_has(frame, cat):
        grouped = df.dropna(subset=[xcol, ycol]).groupby(cat, observed=True)[[xcol, ycol]]
        agg = grouped.mean()
        counts = grouped.size()
        labels = [str(i) for i in agg.index]
        xs = agg[xcol].tolist()
        ys = agg[ycol].tolist()
        sizes = counts.tolist()
    else:
        labels = ["全部数据"]
        xs = [float(df[xcol].mean())]
        ys = [float(df[ycol].mean())]
        sizes = [len(df)]
    if not xs:
        raise ValueError("没有可绘制的数据")
    max_size = max(sizes) or 1
    bubbles = [300 + 2200 * (s / max_size) for s in sizes]
    fig, ax = plt.subplots(figsize=(9.6, 6.2))
    colors = _palette_values(plt, palette, len(xs))
    ax.scatter(xs, ys, s=bubbles, color=colors, alpha=0.72,
               edgecolor="white", linewidth=1.6)
    ax.margins(x=0.18, y=0.18)
    for x, y, label, size in zip(xs, ys, labels, sizes):
        ax.annotate(f"{label}\n({size})", (x, y), ha="center", va="center",
                    fontsize=9, color="#222222")
    ax.set_xlabel(f"{xcol} 平均")
    ax.set_ylabel(f"{ycol} 平均")
    _style_axes(ax)
    return _finish(fig, out_path, title, subtitle)


# ----------------------------------------------------------------------
# 统一入口
# ----------------------------------------------------------------------
def render_chart(kind: str, out_path: str, *, profile=None, frame=None,
                 freq_rows=None, texts=None, title: str = "", subtitle: str = "",
                 palette: str = "viridis", highlight: str | None = None) -> str:
    """渲染单张图到 ``out_path``，返回路径。``kind`` 必须是 CHART_KINDS 之一。

    ``highlight`` 只对 ``tier``（评分分布）有效：把选中那一档标成橙色。
    """
    profile = profile or {}
    if kind not in CHART_KINDS:
        raise ValueError(f"不支持的图表类型：{kind}")
    all_title = title or f"{KIND_NAMES.get(kind, kind)}：数据可视化"
    plt = _pyplot()
    if kind == "tier":
        rows = tier_table(frame, profile)
        if not rows:
            raise ValueError("没有找到可用于分数段统计的评分列")
        return _render_tierbar(plt, out_path, rows, all_title, subtitle, palette,
                               highlight=highlight)
    if kind == "wordcloud":
        return _render_wordcloud(plt, out_path, freq_rows, all_title, subtitle, palette)
    if kind == "wordbar":
        return _render_wordbar(plt, out_path, freq_rows, all_title, subtitle, palette)
    if kind == "sentiment":
        return _render_sentiment(plt, out_path, texts, all_title, subtitle, palette)
    if kind == "conet":
        return _render_conet(plt, out_path, freq_rows, texts, all_title, subtitle, palette)
    if kind == "bar":
        return _render_bar(plt, out_path, bar_series(frame, profile),
                           all_title, subtitle, palette)
    if kind == "regionmap":
        return _render_regionmap(plt, out_path, frame, profile, all_title, subtitle, palette)
    if kind == "hierarchy":
        return _render_hierarchy(plt, out_path, frame, profile, all_title, subtitle, palette)
    if kind == "line":
        multi = group_line_series(frame, profile)
        if multi:
            return _render_multiline(plt, out_path, multi, all_title, subtitle, palette)
        return _render_line(plt, out_path, line_series(frame, profile),
                            all_title, subtitle, palette)
    if kind == "step":
        return _render_line(plt, out_path, line_series(frame, profile),
                            all_title, subtitle, palette, step=True)
    if kind == "timeheat":
        return _render_timeheat(plt, out_path, frame, profile, all_title, subtitle, palette)
    if kind == "area":
        return _render_area(plt, out_path, frame, profile, all_title, subtitle, palette)
    if kind == "pie":
        return _render_pie(plt, out_path, share_series(frame, profile),
                           all_title, subtitle, palette)
    if kind == "donut":
        return _render_pie(plt, out_path, share_series(frame, profile),
                           all_title, subtitle, palette, donut=True)
    if kind == "stacked":
        return _render_stacked(plt, out_path, frame, profile, all_title, subtitle, palette)
    if kind == "treemap":
        return _render_treemap(plt, out_path, share_series(frame, profile),
                               all_title, subtitle, palette)
    if kind == "scatter":
        return _render_scatter(plt, out_path, frame, profile, all_title, subtitle, palette)
    if kind == "corr":
        return _render_corr(plt, out_path, frame, profile, all_title, subtitle, palette)
    if kind == "network":
        return _render_network(plt, out_path, frame, profile, texts, freq_rows,
                               all_title, subtitle, palette)
    if kind == "parallel":
        return _render_parallel(plt, out_path, frame, profile, all_title, subtitle, palette)
    if kind == "pca":
        return _render_pca(plt, out_path, frame, profile, all_title, subtitle, palette)
    if kind == "radar":
        return _render_radar(plt, out_path, frame, profile, all_title, subtitle, palette)
    if kind == "cluster":
        return _render_cluster(plt, out_path, frame, profile, all_title, subtitle, palette)
    raise ValueError(f"不支持的图表类型：{kind}")


def build_chart(profile: dict, frame, freq_rows, outdir: str, *,
                prefer: str = "auto", ai_hint: dict | None = None,
                title: str = "", subtitle: str = "",
                palette: str = "viridis", texts=None,
                highlight: str | None = None) -> dict:
    """选图 + 渲染 + 写说明文件，返回 ``{kind, kind_name, reason, source, path, rule_kind}``。"""
    choice = choose_chart(profile, prefer=prefer, ai_hint=ai_hint)
    kind = choice["kind"]
    path = os.path.join(outdir, f"chart_{kind}.png")
    palette = (palette or "viridis").strip() or "viridis"
    try:
        render_chart(kind, path, profile=profile, frame=frame, freq_rows=freq_rows,
                     texts=texts, title=title, subtitle=subtitle, palette=palette,
                     highlight=highlight)
    except Exception:
        # 渲染失败时退到词云/柱状图的兜底实现，保证流程不中断
        fallback = "wordcloud" if kind != "wordcloud" else "bar"
        path = os.path.join(outdir, f"chart_{fallback}.png")
        render_chart(fallback, path, profile=profile, frame=frame,
                     freq_rows=freq_rows, texts=texts, title=title,
                     subtitle=subtitle, palette=palette)
        kind = fallback

    info = {
        "kind": kind,
        "kind_name": KIND_NAMES.get(kind, kind),
        "reason": choice["reason"],
        "source": choice["source"],
        "rule_kind": choice.get("rule_kind"),
        "data_type": data_type(profile),
        "data_type_name": data_type_name(profile),
        "options": alternatives(profile),
        "path": path,
        "palette": palette,
        "title": title,
        "subtitle": subtitle,
        "highlight": highlight,
    }
    if kind == "tier":
        info["tiers"] = tier_table(frame, profile)
        info["tier_column"] = score_column(profile, frame)
    info["note_path"] = _write_note(outdir, info)
    return info


def _write_note(outdir: str, info: dict) -> str:
    """把「为什么选这张图」写进 chart.md，便于答辩/复现。"""
    source = {"user": "用户指定", "ai": "本地模型建议", "rule": "内置规则"}.get(
        info.get("source"), str(info.get("source")))
    others = [KIND_NAMES.get(k, k) for k in (info.get("options") or [])
              if k != info.get("kind")]
    lines = [
        "# 可视化说明",
        "",
        f"- 数据类型：{info.get('data_type_name') or '-'}",
        f"- 图表类型：{info.get('kind_name')}（`{info.get('kind')}`）",
        f"- 选择来源：{source}",
        f"- 选择理由：{info.get('reason')}",
        f"- 图片文件：{os.path.basename(info.get('path') or '')}",
        f"- 配色：{info.get('palette')}",
    ]
    if info.get("kind") == "tier":
        tiers = info.get("tiers") or []
        lines += ["", "## 各分数段数量", ""]
        lines += [f"- {t['label']}：{t['count']} 条（{t['share'] * 100:.1f}%）" for t in tiers]
        lines += ["", "在图形界面右侧的输出栏里点某一根柱子，即可查看该档的代表作品。"]
    lines += [
        "",
        "## 是否合适？可以换图",
        "",
        "程序只输出这一张图；同一份数据不会同时生成多张图表。",
        "如果觉得这张图不能说明问题，可以换成同数据支持的其他类型：",
        "",
        ("、".join(others) if others else "（当前数据只支持这一种）"),
        "",
        "换图方式：",
        "",
        "- 命令行：`python main.py -i 数据文件 --chart <类型>`，例如 `--chart pie`；",
        "- 图形界面：处理完成后在「可视化类型」里改成别的图，点「换一种图」重新出图；",
        "- 全部类型：`python main.py --list-charts`。",
        "",
    ]
    path = os.path.join(outdir, "chart.md")
    os.makedirs(outdir, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    return path


def describe_kinds() -> str:
    """一行一个数据类型的图表清单，供 CLI ``--list-charts`` 使用。"""
    lines = []
    for key, kinds in KIND_GROUPS.items():
        names = "、".join(f"{KIND_NAMES[k]}({k})" for k in kinds)
        lines.append(f"{GROUP_NAMES[key]}：{names}")
    return "\n".join(lines)
