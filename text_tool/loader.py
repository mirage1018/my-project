"""多格式数据读取与「数据画像」。

需求：能处理 .csv / .txt / .md 之外的更多数据（.xlsx / .xls / .json / .jsonl / .tsv），
并且能根据数据本身的结构（时间列、类别列、数值列、长文本列）自动判断后续该怎么分析、
该画哪种图。本模块只负责「读进来 + 认列 + 画像」，不含任何绘图代码（见 charts.py）。
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field

import pandas as pd

#: 支持的扩展名（txt/md 按空行分段，其余按表格解析）
SUPPORTED_EXTS = {
    ".csv": "csv",
    ".tsv": "tsv",
    ".txt": "txt",
    ".text": "txt",
    ".md": "txt",
    ".markdown": "txt",
    ".json": "json",
    ".jsonl": "jsonl",
    ".xlsx": "excel",
    ".xls": "excel",
}

#: 文本列名提示词：命中越靠前优先级越高
TEXT_COL_HINTS = (
    "text", "content", "body", "comment", "review", "message", "description",
    "sentence", "paragraph", "article", "abstract", "title",
    "正文", "文本", "内容", "评论", "描述", "简介", "摘要", "句子", "段落", "标题", "留言",
)

_ENCODINGS = ("utf-8-sig", "utf-8", "gbk", "gb18030", "latin-1")

#: 年份列名（2019 / 2019年），宽表（World Bank 那种一行一国、一年一列）据此转长表
#: 年份列名：1960、1960年、1960.0（Excel 会把表头读成浮点）
_YEAR_NAME = re.compile(r"^\s*((19|20)\d{2})(?:\.0+)?\s*年?\s*$")

#: 行政层级列名：地区类数据靠它识别「省 → 地市 → 县区」结构
_REGION_COLUMNS = (
    ("province", ("省", "省份", "省/直辖市", "省级", "自治区", "province", "state")),
    ("city", ("地", "地市", "地级市", "城市", "市", "city", "prefecture")),
    ("county", ("县", "县/区", "县区", "区", "县级市", "旗", "county", "district")),
)

#: 编号 / 代码类列：不应当成指标或分组维度
_ID_NAME = re.compile(r"^(id|code|编号|序号|index|no\.?|row|行号|主键|adcode|区划代码)$", re.IGNORECASE)


def _is_numberish(value) -> bool:
    """判断单元格能否当数字看（用于表头行/数据行识别）。"""
    if value is None:
        return False
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return not pd.isna(value)
        except TypeError:
            return True
    text = str(value).strip().replace(",", "").replace("，", "")
    if not text:
        return False
    try:
        float(text.rstrip("%"))
        return True
    except ValueError:
        return False


def _is_year_like(series: pd.Series) -> bool:
    """数值列是否像「年份」：整数、集中在 1900–2100、不是 id 那种连续编号。"""
    try:
        values = pd.to_numeric(series, errors="coerce").dropna()
    except Exception:
        return False
    if len(values) < 3:
        return False
    if float(values.min()) < 1900 or float(values.max()) > 2100:
        return False
    uniq = values.nunique()
    if uniq < 3 or uniq > 200:
        return False
    # 编号列通常从 1 开始连续，年份很少从 1900 以下开始
    return True


@dataclass
class Dataset:
    """一次读取的结果：原始表格 + 待分析文本 + 数据画像。"""

    frame: pd.DataFrame
    texts: list[str]
    text_col: str | None
    path: str = ""
    kind: str = ""
    sheet: str | int | None = None
    extra_columns: dict[str, list] = field(default_factory=dict)

    @property
    def rows(self) -> int:
        return len(self.texts)

    def meta(self) -> dict:
        return {
            "path": self.path,
            "kind": self.kind,
            "sheet": self.sheet,
            "rows": self.rows,
            "columns": list(self.frame.columns),
            "text_col": self.text_col,
        }


# ----------------------------------------------------------------------
# 读取
# ----------------------------------------------------------------------
def read_dataset(path, text_col: str | None = None, sheet=None, limit: int | None = None) -> Dataset:
    """读取任意支持的输入文件，返回 Dataset。

    - text_col 为空时按列名提示 + 平均长度自动挑一列；表格没有合适文本列时，
      把每行的所有字符串列拼成一段文本（这样纯数值表也能做词频/图表）。
    - limit 仅对表格生效，用于快速预览。
    """
    path = os.path.abspath(str(path))
    if not os.path.exists(path):
        raise FileNotFoundError(f"找不到输入文件：{path}")
    ext = os.path.splitext(path)[1].lower()
    kind = SUPPORTED_EXTS.get(ext)
    if not kind:
        raise ValueError(
            f"不支持的文件类型：{ext or '无扩展名'}。"
            f"支持：{', '.join(sorted(SUPPORTED_EXTS))}"
        )

    if kind == "txt":
        frame = _read_text_file(path)
        text_col = "text"
        sheet = None
    elif kind in ("csv", "tsv"):
        frame = _read_table(path, sep="\t" if kind == "tsv" else None)
    elif kind == "excel":
        frame, sheet = _read_excel(path, sheet)
    elif kind == "json":
        frame = _read_json(path)
    else:  # jsonl
        frame = _read_jsonl(path)

    if kind != "txt":
        frame = _prepare_frame(frame)

    if limit and len(frame) > int(limit):
        frame = frame.head(int(limit)).copy()

    if text_col and text_col not in frame.columns:
        raise ValueError(f"找不到列 '{text_col}'，现有列：{list(frame.columns)}")
    text_col = text_col or detect_text_column(frame)
    texts = dataframe_to_texts(frame, text_col)
    return Dataset(frame=frame, texts=texts, text_col=text_col, path=path,
                   kind=kind, sheet=sheet)


def _read_text_file(path) -> pd.DataFrame:
    content = _read_text(path)
    chunks = [c.strip() for c in re.split(r"\n\s*\n", content) if c.strip()]
    if not chunks and content.strip():
        chunks = [content.strip()]
    return pd.DataFrame({"text": chunks})


def _read_text(path) -> str:
    last = None
    for enc in _ENCODINGS:
        try:
            with open(path, "r", encoding=enc) as f:
                return f.read()
        except (UnicodeDecodeError, LookupError) as e:
            last = e
    raise last  # type: ignore[misc]


def _read_table(path, sep=None) -> pd.DataFrame:
    last = None
    for enc in _ENCODINGS:
        try:
            if sep is None:
                sep = _sniff_sep(path, enc)
            df = pd.read_csv(path, sep=sep, encoding=enc, low_memory=False)
            return df
        except (UnicodeDecodeError, LookupError) as e:
            last = e
            sep = None
        except pd.errors.ParserError:
            raise
    raise last  # type: ignore[misc]


def _sniff_sep(path, encoding) -> str:
    """只看表头行判断分隔符，避免为识别分隔符把大文件读两遍。"""
    with open(path, "r", encoding=encoding, errors="replace") as f:
        head = f.readline()
    counts = {";": head.count(";"), "\t": head.count("\t"), "|": head.count("|"), ",": head.count(",")}
    best = max(counts, key=counts.get)
    return best if counts[best] > 0 else ","


def _read_excel(path, sheet=None):
    """读取 Excel；sheet 为 None 时取第一个工作表并记录其名字。

    有些统计表（World Bank 那种）前面几行是标题/来源说明，真正的表头在第 3 行，
    直接 ``pd.read_excel`` 会把「Data Source」当列名。这里先读原始网格，探出表头行。
    """
    xls = pd.ExcelFile(path, engine="openpyxl" if path.lower().endswith("x") else None)
    name = sheet if sheet is not None else (xls.sheet_names[0] if xls.sheet_names else 0)
    raw = pd.read_excel(xls, sheet_name=name, header=None)
    return _promote_header(raw), name


def _promote_header(raw: pd.DataFrame) -> pd.DataFrame:
    """从原始网格里找出真正的表头行，返回带列名的 DataFrame。

    统计表常见的「标题 + 来源 + 空行 + 真表头」结构里，表头行是第一个非空单元格
    接近满行的行；World Bank 这种表头只有前几列是文字（后面直接是 1960…2018），
    所以不要求「大半是文字」，只看谁的行宽最接近整张表。
    """
    if raw is None or raw.empty:
        return raw
    width = int(raw.shape[1])
    counts = [int(raw.iloc[i].notna().sum()) for i in range(min(15, len(raw)))]
    if not counts:
        return raw
    peak = max(counts)
    if peak < 3:
        header_idx = 0
    else:
        threshold = max(3, int(peak * 0.9))
        header_idx = next((i for i, c in enumerate(counts) if c >= threshold), 0)
        # 表头标称上应该有文字；整行都是数字多半是数据行，退回第 0 行
        cells = [c for c in raw.iloc[header_idx].tolist()
                 if c is not None and str(c).strip() not in ("", "nan", "NaT")]
        if sum(1 for c in cells if not _is_numberish(c)) < 2:
            header_idx = 0

    names = []
    used = {}
    for j, cell in enumerate(raw.iloc[header_idx].tolist()):
        text = "" if cell is None else str(cell).strip()
        if text in ("", "nan", "NaT"):
            text = f"列{j + 1}"
        if text in used:
            used[text] += 1
            text = f"{text}_{used[text]}"
        else:
            used[text] = 0
        names.append(text)
    body = raw.iloc[header_idx + 1:].copy()
    body.columns = names
    return _coerce_numeric(body.reset_index(drop=True))


def _coerce_numeric(df: pd.DataFrame) -> pd.DataFrame:
    """把看起来是数字的 object 列转成数值（Excel 原始网格读出来都是 object）。"""
    if df is None or df.empty:
        return df
    for col in list(df.columns):
        series = df[col]
        if series.dtype != object or _ID_NAME.match(str(col).strip()):
            continue
        valid = series.notna().sum()
        if not valid:
            continue
        converted = pd.to_numeric(series, errors="coerce")
        if converted.notna().sum() / valid >= 0.95:
            df[col] = converted
    return df


def _prepare_frame(frame: pd.DataFrame) -> pd.DataFrame:
    """表格通用清理：丢掉完全空的行列，宽表按年份转成长表。"""
    if frame is None or frame.empty:
        return frame
    frame = frame.dropna(axis=0, how="all").dropna(axis=1, how="all")
    frame.columns = [str(c).strip() or f"列{i + 1}" for i, c in enumerate(frame.columns)]
    frame = _drop_duplicate_columns(frame)
    frame = _melt_year_columns(frame)
    return frame.reset_index(drop=True)


def _drop_duplicate_columns(frame: pd.DataFrame) -> pd.DataFrame:
    """重复列名会让 pandas 取列时返回 DataFrame，这里统一改成唯一名。"""
    seen = {}
    names = []
    for col in frame.columns:
        if col in seen:
            seen[col] += 1
            names.append(f"{col}_{seen[col]}")
        else:
            seen[col] = 0
            names.append(col)
    frame.columns = names
    return frame


def _melt_year_columns(frame: pd.DataFrame) -> pd.DataFrame:
    """宽表转长表：一行一国、一年一列的 GDP 表 → 「年份 / 数值」两列。

    只有出现 ≥3 个年份列时才转，避免误伤普通宽表；转换后仍然保留所有标识列
    （国家、指标名等），后续选图逻辑就能识别「时间 + 数值 + 分组」结构。
    """
    if frame is None or frame.empty:
        return frame
    year_cols = [c for c in frame.columns if _YEAR_NAME.match(str(c))]
    if len(year_cols) < 3:
        return frame
    id_cols = [c for c in frame.columns if c not in year_cols]
    long = frame.melt(id_vars=id_cols, value_vars=year_cols,
                      var_name="年份", value_name="数值")
    long["年份"] = pd.to_numeric(
        long["年份"].astype(str).str.replace("年", "", regex=False), errors="coerce")
    long["数值"] = pd.to_numeric(long["数值"], errors="coerce")
    long = long.dropna(subset=["年份", "数值"]).copy()
    if long.empty:
        return frame
    long["年份"] = long["年份"].astype(int)
    order = [c for c in long.columns if c not in ("年份", "数值")] + ["年份", "数值"]
    return long[order]


def _read_json(path) -> pd.DataFrame:
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, list):
        if data and isinstance(data[0], dict):
            return pd.json_normalize(data)
        return pd.DataFrame({"text": [str(x) for x in data]})
    if isinstance(data, dict):
        # {"col": [values...]} 形式，或 {"data": [...]} 包裹
        for key in ("data", "records", "items", "rows"):
            if isinstance(data.get(key), list):
                return pd.json_normalize(data[key])
        try:
            return pd.DataFrame(data)
        except Exception:
            return pd.DataFrame({"text": [json.dumps(data, ensure_ascii=False)]})
    return pd.DataFrame({"text": [str(data)]})


def _read_jsonl(path) -> pd.DataFrame:
    rows = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                rows.append({"text": line})
    if not rows:
        return pd.DataFrame({"text": []})
    if isinstance(rows[0], dict):
        return pd.json_normalize(rows)
    return pd.DataFrame({"text": [str(r) for r in rows]})


# ----------------------------------------------------------------------
# 列识别
# ----------------------------------------------------------------------
def detect_text_column(frame: pd.DataFrame) -> str | None:
    """挑一列作为「待分析文本」。

    评分 = 列名提示词命中（强）+ 平均字符长度（弱）；全都不像文本时返回 None，
    由 dataframe_to_texts 退化为「整行拼接」。
    """
    if frame is None or frame.empty:
        return None
    best, best_score = None, 0.0
    for col in frame.columns:
        series = frame[col]
        if not (pd.api.types.is_object_dtype(series) or pd.api.types.is_string_dtype(series)):
            continue
        sample = series.dropna().astype(str)
        if sample.empty:
            continue
        avg_len = sample.str.len().mean()
        name = str(col).strip().lower()
        hint = 0.0
        for i, word in enumerate(TEXT_COL_HINTS):
            if name == word:
                hint = 40.0 - i * 0.2
                break
            if word in name:
                hint = max(hint, 24.0 - i * 0.2)
        score = hint + min(avg_len, 200.0) / 5.0
        if score > best_score:
            best, best_score = col, score
    # 纯短标签列（例如「类别」列平均长度 3）不应被当成正文
    if best is not None and best_score < 6.0:
        return None
    return best


def dataframe_to_texts(frame: pd.DataFrame, text_col: str | None) -> list[str]:
    """把表格转成待分析文本列表。

    有指定文本列就用该列；否则把每行的字符串列按「列名: 值」拼起来，
    保证纯数值表 / 纯类别表也能产出可读的文本与词频。
    """
    if frame is None or frame.empty:
        return []
    if text_col and text_col in frame.columns:
        return frame[text_col].fillna("").astype(str).map(str.strip).tolist()

    str_cols = [c for c in frame.columns
                if pd.api.types.is_object_dtype(frame[c]) or pd.api.types.is_string_dtype(frame[c])]
    if not str_cols:
        # 全是数值/时间：转成「列名=值」的文本行，词频仍然有意义
        return [" ".join(f"{c}={_fmt(v)}" for c, v in row.items())
                for row in frame.fillna("").to_dict("records")]
    if len(str_cols) == 1:
        return frame[str_cols[0]].fillna("").astype(str).map(str.strip).tolist()
    return [" ".join(f"{c}: {_fmt(row[c])}" for c in str_cols if _fmt(row[c]))
            for row in frame.to_dict("records")]


def _fmt(value) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    return str(value).strip()


# ----------------------------------------------------------------------
# 数据画像
# ----------------------------------------------------------------------
def _parse_datetime(series: pd.Series) -> pd.Series | None:
    """尝试把一列解析成时间；成功且信息量足够时返回 datetime 列。

    注意排除「短数字字符串」列：pandas 会把 "1"、"2"（地区代码/编号）解析成
    1970 年附近的纳秒时间戳，那会把 id 列误认成时间轴。
    """
    if pd.api.types.is_datetime64_any_dtype(series):
        return series
    if pd.api.types.is_numeric_dtype(series) and not pd.api.types.is_bool_dtype(series):
        return None
    if _ID_NAME.match(str(getattr(series, "name", "") or "").strip()):
        return None
    raw = series.dropna().astype(str).str.strip()
    if raw.empty or raw.str.len().mean() > 32:
        return None
    short_numeric = sum(1 for v in raw if _is_numberish(v) and len(v) <= 6)
    if short_numeric / len(raw) >= 0.9:
        return None
    try:
        parsed = pd.to_datetime(series, errors="coerce", format="mixed")
    except (ValueError, TypeError):
        try:
            parsed = pd.to_datetime(series, errors="coerce")
        except Exception:
            return None
    ok = parsed.notna().mean()
    if ok < 0.8 or parsed.dropna().nunique() < 2:
        return None
    return parsed


def _region_role(name: str) -> str | None:
    """列名对应的行政层级：province / city / county，认不出返回 None。"""
    text = str(name).strip().lower()
    for role, hints in _REGION_COLUMNS:
        for hint in hints:
            if text == hint.lower():
                return role
    return None


def profile_frame(frame: pd.DataFrame, text_col: str | None = None,
                  max_category: int = 30) -> dict:
    """生成数据画像：行数、各类型的列、基数、文本长度等，供 charts.choose_chart 使用。

    除了传统的「数值 / 时间 / 类别」列，还额外识别：

    * ``time_cols``：日期列 + 整数年份列（如 1998、2016，Excel 里常是 int）；
    * ``group_cols``：适合分组的多行文字列（国家、城市、指标名），基数可到 500；
    * ``region_cols``：省 / 地市 / 县区这类行政层级列，用于行政区划图。
    """
    profile = {
        "rows": 0, "cols": 0, "columns": [],
        "text_col": text_col, "numeric_cols": [], "datetime_cols": [],
        "time_cols": [], "time_kind": {}, "group_cols": [], "region_cols": [],
        "category_cols": [], "cardinalities": {}, "avg_text_len": 0.0,
        "numeric_ranges": {},
    }
    if frame is None or frame.empty:
        return profile

    profile["rows"] = int(len(frame))
    profile["cols"] = int(len(frame.columns))
    profile["columns"] = [str(c) for c in frame.columns]
    profile["cardinalities"] = {str(c): int(frame[c].nunique(dropna=True)) for c in frame.columns}

    for col in frame.columns:
        series = frame[col]
        name = str(col)
        if col == text_col:
            continue
        if pd.api.types.is_numeric_dtype(series) and not pd.api.types.is_bool_dtype(series):
            # 只有一小撮数字的列（脚注、备注残值）不该参与选图
            if float(series.notna().mean()) < 0.4:
                continue
            profile["numeric_cols"].append(name)
            try:
                profile["numeric_ranges"][name] = (
                    float(series.min(skipna=True)), float(series.max(skipna=True)))
            except (TypeError, ValueError):
                pass
            if _YEAR_NAME.match(name) or _is_year_like(series):
                profile["time_cols"].append(name)
                profile["time_kind"][name] = "year"
            continue
        if pd.api.types.is_datetime64_any_dtype(series) or _parse_datetime(series) is not None:
            profile["datetime_cols"].append(name)
            profile["time_cols"].append(name)
            profile["time_kind"][name] = "date"
            continue
        if pd.api.types.is_object_dtype(series) or pd.api.types.is_string_dtype(series):
            sample = series.dropna().astype(str)
            if sample.empty:
                continue
            uniq = int(sample.nunique())
            avg_len = float(sample.str.len().mean())
            # 类别列：取值不多且每个取值很短（"北京"、"2024-Q1" 之类）
            if 2 <= uniq <= max_category and avg_len <= 24:
                profile["category_cols"].append(name)
            # 分组列：国家/城市这类取值多但每个都短，画多线/分层时要用
            if 2 <= uniq <= 500 and avg_len <= 40:
                profile["group_cols"].append(name)

    # 行政层级：省 / 地市 / 县区（地区类数据的关键结构）
    region_cols = []
    seen_roles = set()
    for col in frame.columns:
        role = _region_role(str(col))
        if role and role not in seen_roles:
            seen_roles.add(role)
            region_cols.append((role, str(col)))
    if len(region_cols) >= 2:
        order = {"province": 0, "city": 1, "county": 2}
        region_cols.sort(key=lambda item: order[item[0]])
        profile["region_cols"] = [col for _role, col in region_cols]
        profile["region_levels"] = {role: col for role, col in region_cols}

    if text_col and text_col in frame.columns:
        lens = frame[text_col].fillna("").astype(str).str.len()
        profile["avg_text_len"] = float(lens.mean()) if len(lens) else 0.0
    return profile


def dataset_profile(ds: Dataset) -> dict:
    """Dataset → 画像（补上文本列统计）。"""
    profile = profile_frame(ds.frame, ds.text_col)
    profile["path"] = ds.path
    profile["kind"] = ds.kind
    profile["text_col"] = ds.text_col
    profile["rows"] = ds.rows
    return profile


def describe_profile(profile: dict) -> str:
    """把画像压成一行中文说明，用于日志与 AI 提示词。"""
    if not profile or profile.get("rows") in (None, 0):
        return "空数据"
    bits = [f"{profile['rows']} 行"]
    if profile.get("numeric_cols"):
        bits.append("数值列：" + "、".join(profile["numeric_cols"][:4]))
    if profile.get("datetime_cols"):
        bits.append("时间列：" + "、".join(profile["datetime_cols"][:2]))
    if profile.get("category_cols"):
        bits.append("类别列：" + "、".join(profile["category_cols"][:3]))
    if profile.get("text_col"):
        bits.append(f"文本列：{profile['text_col']}（平均 {profile.get('avg_text_len', 0):.0f} 字符）")
    return "；".join(bits)
