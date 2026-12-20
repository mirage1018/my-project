"""声明式 GUI 规格（spec）→ 实时渲染 / 反向生成 Python 代码。

额外需求的实现方式
------------------
界面不再"写死"在 ui_main.py 里，而是可以被描述成一份 JSON（spec）：

    {"title": "...", "appearance": "System", "theme": "blue",
     "window": {"width": 1040, "height": 900},
     "blocks": [
        {"type": "frame", "key": "f_input", "grid": {"row": 0, "column": 0, "sticky": "ew"},
         "children": [
            {"type": "label", "key": "lbl_input", "text": "输入文件:",
             "pack": {"side": "left", "padx": 10, "pady": 10}},
            {"type": "entry", "key": "e_file", "width": 400,
             "var": {"name": "file_path", "type": "string"}}
         ]}
     ]}

围绕这份 spec 提供四件事：

1. ``spec_from_window(root, app=None)`` —— **反向输出**：扫描任意 customtkinter 窗口，
   把控件树还原成 spec（含布局、字体、颜色、变量名、事件名）；
2. ``to_code(spec)`` —— 把 spec 编译成可直接运行的 Python 源码（美化结果可落盘复用）；
3. ``render_spec(master, spec)`` —— 把 spec 渲染成真实控件（gui_designer.py 的实时预览）；
4. ``validate_spec`` / ``load_spec`` / ``save_spec`` —— 校验与存取。

因此开发人员既可以"改 JSON/在设计器里拖控件 → 导出代码"，也可以"把现有界面截成 spec
→ 改完再导回代码"，美化工作不必逐行手写。
"""
from __future__ import annotations

import copy
import json
import os
import re

#: 支持的控件类型（与 customtkinter 一一对应）
WIDGET_TYPES = (
    "frame", "label", "entry", "button", "checkbox", "optionmenu",
    "textbox", "switch", "slider", "progressbar", "segmented", "spacer",
)

APPEARANCES = ("System", "Dark", "Light")
THEMES = ("blue", "green", "dark-blue")

DEFAULT_SPEC: dict = {
    "title": "本地文本处理工具 Beta",
    "appearance": "System",
    "theme": "blue",
    "window": {"width": 1040, "height": 900, "resizable": False, "bg": None},
    "blocks": [],
}

_HEX_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
_NAME_RE = re.compile(r"^(?:[a-zA-Z]+[0-9]{0,3}|[a-zA-Z]+(?:[ _][a-zA-Z0-9]+)*)$")
_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

#: 允许出现在 spec 里、会直接透传给控件的参数
PROP_KEYS = {
    "text", "width", "height", "font", "fg_color", "hover_color", "text_color",
    "border_color", "border_width", "corner_radius", "placeholder_text",
    "values", "state", "justify", "anchor", "wraplength", "padx", "pady",
    "bg_color", "progress_color", "button_color", "button_hover_color",
    "dropdown_fg_color", "dropdown_hover_color", "dropdown_text_color",
    "orientation", "dynamic_resizing", "number_of_steps", "from_", "to",
}

_PROTECTED = {"type", "key", "props", "grid", "pack", "children", "var", "comment"}


# ----------------------------------------------------------------------
# 基础工具
# ----------------------------------------------------------------------
def blank_spec() -> dict:
    """空界面：只有一个根容器。"""
    spec = copy.deepcopy(DEFAULT_SPEC)
    spec["blocks"] = []
    return spec


def default_spec() -> dict:
    """当前产品的默认界面 spec（与 ui_main.py 的布局一致，可作为定制起点）。"""
    return {
        "title": "本地文本处理工具 Beta",
        "appearance": "System",
        "theme": "blue",
        "window": {"width": 1040, "height": 900, "resizable": False, "bg": None},
        "blocks": [
            {
                "type": "frame", "key": "f_input",
                "grid": {"row": 0, "column": 0, "padx": 20, "pady": [20, 10], "sticky": "ew"},
                "children": [
                    {"type": "label", "key": "lbl_input", "text": "输入文件:",
                     "props": {"font": ["微软雅黑", 14]},
                     "pack": {"side": "left", "padx": 10, "pady": 10}},
                    {"type": "entry", "key": "e_file", "width": 400,
                     "props": {"placeholder_text": "请选择要处理的 CSV / TXT / XLSX / JSON 文件..."},
                     "var": {"name": "file_path", "type": "string"},
                     "pack": {"side": "left", "padx": 5, "pady": 10}},
                    {"type": "button", "key": "btn_browse", "text": "浏览...", "width": 80,
                     "command": "select_file",
                     "pack": {"side": "left", "padx": 10, "pady": 10}},
                ],
            },
            {
                "type": "frame", "key": "f_settings",
                "grid": {"row": 1, "column": 0, "padx": 20, "pady": 10, "sticky": "ew"},
                "children": [
                    {"type": "label", "key": "lbl_algo", "text": "相似度算法:",
                     "props": {"font": ["微软雅黑", 14]},
                     "grid": {"row": 0, "column": 0, "padx": 15, "pady": 12, "sticky": "w"}},
                    {"type": "optionmenu", "key": "opt_algo", "width": 170,
                     "var": {"name": "algo_var", "type": "string", "value": "jaccard"},
                     "props": {"values": ["jaccard", "cosine", "levenshtein"]},
                     "grid": {"row": 0, "column": 1, "padx": 5, "pady": 12, "sticky": "w"}},
                ],
            },
            {
                "type": "frame", "key": "f_log",
                "grid": {"row": 4, "column": 0, "padx": 20, "pady": [10, 20], "sticky": "nsew"},
                "children": [
                    {"type": "textbox", "key": "log_text",
                     "props": {"font": ["Consolas", 13], "wrap": "word",
                               "fg_color": ["#f0f0f0", "#1e1e1e"]},
                     "pack": {"fill": "both", "expand": True, "padx": 10, "pady": 10}},
                ],
            },
        ],
    }


# ----------------------------------------------------------------------
# 归一化与校验
# ----------------------------------------------------------------------
def _merge_props(block: dict) -> dict:
    """把写在 block 顶层的控件参数收进 props，保持 spec 宽松好写。"""
    block = dict(block)
    props = dict(block.get("props") or {})
    for key in list(block.keys()):
        if key in _PROTECTED or key == "props":
            continue
        if key in PROP_KEYS or key in ("command", "variable", "textvariable"):
            props[key] = block.pop(key)
    block["props"] = props
    return block


def _as_pad(value, default=0):
    if isinstance(value, (list, tuple)):
        if len(value) == 1:
            return (int(value[0]), int(default))
        return (int(value[0]), int(value[1]))
    if value is None:
        return default
    return int(value)


def _norm_geometry(geo: dict) -> dict:
    out = dict(geo)
    for key in ("row", "column", "rowspan", "columnspan"):
        if key in out and out[key] is not None:
            out[key] = int(out[key])
    for key in ("padx", "pady", "ipadx", "ipady"):
        if key in out:
            out[key] = _as_pad(out[key], 0)
    return out


def normalize_spec(spec: dict) -> dict:
    """补全默认值、统一类型、生成缺失的 key。返回新对象，不修改入参。"""
    spec = copy.deepcopy(spec or {})
    out = {
        "title": str(spec.get("title") or DEFAULT_SPEC["title"]),
        "appearance": spec.get("appearance") or "System",
        "theme": spec.get("theme") or "blue",
        "window": {"width": 1040, "height": 900, "resizable": False, "bg": None},
        "blocks": [],
    }
    win = spec.get("window") or {}
    for key, default in (("width", 1040), ("height", 900)):
        try:
            out["window"][key] = max(320, int(win.get(key, default)))
        except (TypeError, ValueError):
            out["window"][key] = default
    out["window"]["resizable"] = bool(win.get("resizable", False))
    out["window"]["bg"] = win.get("bg")

    counter = [0]

    def walk(blocks):
        result = []
        for raw in blocks or []:
            if not isinstance(raw, dict):
                continue
            block = _merge_props(raw)
            wtype = block.get("type")
            if wtype not in WIDGET_TYPES:
                wtype = "label"
                block.setdefault("props", {})["text"] = str(block.get("text") or "未知控件")
            block["type"] = wtype
            counter[0] += 1
            key = str(block.get("key") or f"{wtype}_{counter[0]}")
            if not _KEY_RE.match(key):
                key = re.sub(r"\W", "_", key) or f"w_{counter[0]}"
            block["key"] = key
            props = dict(block.get("props") or {})
            if wtype == "label" and "text" not in props:
                props["text"] = ""
            if wtype == "button" and "text" not in props:
                props["text"] = "按钮"
            if wtype == "checkbox" and "text" not in props:
                props["text"] = "选项"
            block["props"] = props
            block["grid"] = _norm_geometry(block["grid"]) if block.get("grid") else None
            block["pack"] = _norm_geometry(block["pack"]) if block.get("pack") else None
            var = block.get("var")
            if isinstance(var, str):
                var = {"name": var, "type": "string"}
            block["var"] = var or None
            if wtype == "frame":
                block["children"] = walk(block.get("children"))
            else:
                block.pop("children", None)
            result.append(block)
        return result

    out["blocks"] = walk(spec.get("blocks"))
    return out


def _is_color(value) -> bool:
    """customtkinter 接受 hex、transparent、Tk 颜色名，以及 (浅色, 深色) 二元组。"""
    if isinstance(value, (list, tuple)):
        return len(value) in (1, 2) and all(_is_color(v) for v in value)
    if not isinstance(value, str):
        return False
    text = value.strip()
    if not text:
        return False
    if text == "transparent" or _HEX_RE.match(text):
        return True
    # Tk 颜色名：gray10 / gray86 / white / steelblue 之类
    return bool(_NAME_RE.match(text))


def validate_spec(spec: dict) -> list[str]:
    """返回错误信息列表；空列表表示校验通过。"""
    errors: list[str] = []
    if not isinstance(spec, dict):
        return ["spec 必须是 JSON 对象"]
    norm = normalize_spec(spec)

    if norm["appearance"] not in APPEARANCES:
        errors.append(f"appearance 必须是 {APPEARANCES} 之一，当前为 {norm['appearance']!r}")
    if norm["theme"] not in THEMES:
        errors.append(f"theme 必须是 {THEMES} 之一，当前为 {norm['theme']!r}")

    seen: set[str] = set()

    def walk(blocks, path):
        for block in blocks:
            where = f"{path}/{block['key']}"
            if block["key"] in seen:
                errors.append(f"控件 key 重复：{block['key']}（位置 {where}）")
            seen.add(block["key"])
            if block["grid"] and block["pack"]:
                errors.append(f"{where}: grid 与 pack 不能同时设置")
            if not block["grid"] and not block["pack"] and block is not norm["blocks"][0]:
                errors.append(f"{where}: 缺少 grid 或 pack 布局信息")
            for prop in ("fg_color", "text_color", "hover_color", "border_color"):
                value = block["props"].get(prop)
                if value is not None and not _is_color(value):
                    errors.append(f"{where}: {prop} 不是合法颜色：{value!r}")
            if block["type"] == "optionmenu" and not block["props"].get("values"):
                errors.append(f"{where}: optionmenu 需要 values 列表")
            if block["type"] == "frame":
                walk(block.get("children") or [], where)
            var = block.get("var")
            if var:
                if not _KEY_RE.match(str(var.get("name") or "")):
                    errors.append(f"{where}: 变量名不合法：{var.get('name')!r}")
                if (var.get("type") or "string") not in ("string", "bool", "int", "double"):
                    errors.append(f"{where}: 变量类型必须是 string/bool/int/double")
    walk(norm["blocks"], "")
    return errors


# ----------------------------------------------------------------------
# 存取
# ----------------------------------------------------------------------
def load_spec(path: str) -> dict:
    with open(path, "r", encoding="utf-8-sig") as f:
        return normalize_spec(json.load(f))


def save_spec(spec: dict, path: str) -> str:
    spec = normalize_spec(spec)
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(spec, f, ensure_ascii=False, indent=2)
    return path


# ----------------------------------------------------------------------
# 渲染（设计器实时预览 / 也可直接拿来搭界面）
# ----------------------------------------------------------------------
def _ctor_map():
    import customtkinter as ctk

    return {
        "frame": ctk.CTkFrame,
        "label": ctk.CTkLabel,
        "entry": ctk.CTkEntry,
        "button": ctk.CTkButton,
        "checkbox": ctk.CTkCheckBox,
        "optionmenu": ctk.CTkOptionMenu,
        "textbox": ctk.CTkTextbox,
        "switch": ctk.CTkSwitch,
        "slider": ctk.CTkSlider,
        "progressbar": ctk.CTkProgressBar,
        "segmented": ctk.CTkSegmentedButton,
        "spacer": None,
    }


def _make_var(kind, value=None):
    import tkinter as tk

    if kind == "bool":
        return tk.BooleanVar(value=bool(value))
    if kind == "int":
        return tk.IntVar(value=int(value or 0))
    if kind == "double":
        return tk.DoubleVar(value=float(value or 0))
    return tk.StringVar(value="" if value is None else str(value))


def _apply_geometry(widget, block):
    if block.get("grid"):
        geo = dict(block["grid"])
        for key in ("padx", "pady"):
            if isinstance(geo.get(key), (list, tuple)):
                geo[key] = tuple(geo[key])
        widget.grid(**geo)
    elif block.get("pack"):
        geo = dict(block["pack"])
        for key in ("padx", "pady"):
            if isinstance(geo.get(key), (list, tuple)):
                geo[key] = tuple(geo[key])
        widget.pack(**geo)


def render_spec(master, spec: dict, variables: dict | None = None,
                commands: dict | None = None, container_factory=None) -> dict:
    """把 spec 渲染进 ``master``，返回 ``{"widgets": {key: widget}, "vars": {...}}``。

    ``container_factory(parent)`` 可以替换"新建一个空容器"的行为（设计器用它做预览区）。
    """
    import customtkinter as ctk

    spec = normalize_spec(spec)
    ctk.set_appearance_mode(spec["appearance"])
    ctk.set_default_color_theme(spec["theme"])

    variables = variables if variables is not None else {}
    commands = commands or {}
    ctors = _ctor_map()
    widgets: dict = {}

    def create(block, parent):
        key = block["key"]
        var = block.get("var")
        if var and var["name"] not in variables:
            variables[var["name"]] = _make_var(var.get("type"), var.get("value"))

        if block["type"] == "spacer":
            widget = ctk.CTkFrame(parent, fg_color="transparent")
            widget.configure(width=int(block["props"].get("width", 10)),
                             height=int(block["props"].get("height", 10)))
            widget.grid_propagate(False)
            widgets[key] = widget
            _apply_geometry(widget, block)
            return widget

        kwargs = dict(block.get("props") or {})
        if isinstance(kwargs.get("font"), (list, tuple)):
            kwargs["font"] = tuple(kwargs["font"])
        if var:
            if block["type"] in ("entry", "label"):
                kwargs["textvariable"] = variables[var["name"]]
            else:
                kwargs["variable"] = variables[var["name"]]
        cmd = kwargs.pop("command", None)
        if cmd:
            kwargs["command"] = commands.get(cmd, lambda *_: None)

        cls = ctors[block["type"]]
        if block["type"] == "frame" and "fg_color" not in kwargs:
            # 扫描回来的透明容器不会带 fg_color；不补默认值会渲染成主题蓝，
            # 和真实界面差得很远。生成的代码里也是按 transparent 处理的。
            kwargs["fg_color"] = "transparent"
        widget = cls(parent, **kwargs) if cls else ctk.CTkFrame(parent)
        widgets[key] = widget
        _apply_geometry(widget, block)

        if block["type"] == "frame":
            for child in block.get("children") or []:
                create(child, widget)
        if block["type"] == "textbox":
            widget.configure(state="disabled")
        return widget

    for block in spec["blocks"]:
        parent = container_factory(master) if container_factory else master
        create(block, parent)
    return {"widgets": widgets, "vars": variables}


def clear_children(widget) -> None:
    """清空容器里的子控件（设计器刷新预览用）。"""
    for child in list(widget.winfo_children()):
        try:
            child.destroy()
        except Exception:
            pass


# ----------------------------------------------------------------------
# 反向输出：从窗口/控件树还原 spec
# ----------------------------------------------------------------------
_TYPE_BY_CLASS = {
    "CTkFrame": "frame", "CTkLabel": "label", "CTkEntry": "entry",
    "CTkButton": "button", "CTkCheckBox": "checkbox", "CTkOptionMenu": "optionmenu",
    "CTkTextbox": "textbox", "CTkSwitch": "switch", "CTkSlider": "slider",
    "CTkProgressBar": "progressbar", "CTkSegmentedButton": "segmented",
    "Frame": "frame", "Label": "label", "Entry": "entry", "Button": "button",
    "Checkbutton": "checkbox", "Text": "textbox", "Canvas": "label",
}


def _font_to_list(font) -> list:
    """把 CTkFont / tuple / 字符串统一成 ["family", size, "weight"] 形式。"""
    if font is None:
        return []
    if isinstance(font, (list, tuple)):
        out = []
        for i, v in enumerate(font):
            s = str(v)
            if i == 1 and s.lstrip("+-").isdigit():
                out.append(int(s))
            else:
                out.append(s)
        return out
    if isinstance(font, str):
        return [font]
    try:
        family = font.cget("family")
        size = int(str(font.cget("size")).lstrip("+"))
        weight = font.cget("weight")
        parts = [str(family), size]
        if weight and str(weight) != "normal":
            parts.append(str(weight))
        return parts
    except Exception:
        return []


def _color_out(value):
    if isinstance(value, (list, tuple)):
        return list(value)
    return value


def _command_name(widget):
    try:
        cmd = widget.cget("command")
    except Exception:
        return None
    if callable(cmd):
        name = getattr(cmd, "__name__", "")
        if name and not name.startswith("<"):
            return name
    return None


def _variable_name(widget, app=None) -> str | None:
    for attr in ("textvariable", "variable"):
        try:
            var = widget.cget(attr)
        except Exception:
            continue
        if var is None or isinstance(var, str):
            continue
        if app is not None:
            for name, value in vars(app).items():
                if value is var:
                    return name
        try:
            return str(var).split("!")[0].replace("PY_VAR", "var_")
        except Exception:
            return None
    return None


def _scan_widget(widget, app=None) -> dict | None:
    wtype = _TYPE_BY_CLASS.get(type(widget).__name__)
    if wtype is None:
        return None
    # CustomTkinter 会在内部创建一些不参与布局的辅助控件；没有 grid/pack
    # 布局的控件导出后无法复原，跳过它们，避免 spec 校验报「缺少布局」。
    # grid_remove/pack_forget 之后 winfo_manager() 为空，但几何信息仍保留，
    # 因此用 grid_info/pack_info 兜底，让隐藏的面板也能导出。
    manager = ""
    try:
        manager = widget.winfo_manager()
        if manager not in ("grid", "pack"):
            if widget.grid_info():
                manager = "grid"
            elif widget.pack_info():
                manager = "pack"
            else:
                return None
    except Exception:
        return None
    block: dict = {"type": wtype, "props": {}}
    props = block["props"]

    try:
        text = widget.cget("text")
        if text and wtype in ("label", "button", "checkbox", "switch"):
            props["text"] = str(text)
    except Exception:
        pass
    try:
        font = widget.cget("font")
        font_list = _font_to_list(font)
        if font_list:
            props["font"] = font_list
    except Exception:
        pass
    try:
        width = widget.cget("width")
        height = widget.cget("height")
        if wtype in ("entry", "button", "optionmenu", "textbox", "label", "progressbar", "slider"):
            # 0 表示"按内容自适应"，写进 spec 反而会把它压成 0 宽。
            if int(width) > 0:
                props["width"] = int(width)
        if wtype in ("button", "textbox", "progressbar", "slider"):
            if int(height) > 0:
                props["height"] = int(height)
        if wtype == "frame":
            # 只记录显式指定过的尺寸：CTkFrame 默认 200×200，写进 spec 会把
            # 容器撑成大方块，2px 的分隔线也会变成一块蓝板。
            want_w = getattr(widget, "_desired_width", None)
            want_h = getattr(widget, "_desired_height", None)
            if want_w and int(want_w) != 200:
                props["width"] = int(want_w)
            if want_h and int(want_h) != 200:
                props["height"] = int(want_h)
    except Exception:
        pass
    for prop in ("fg_color", "text_color", "hover_color", "border_color",
                 "corner_radius", "border_width", "placeholder_text", "values",
                 "state", "wrap", "orientation"):
        try:
            value = widget.cget(prop)
        except Exception:
            continue
        if value is None or value == "":
            continue
        if prop in ("fg_color", "text_color", "hover_color", "border_color"):
            value = _color_out(value)
            if value == "transparent":
                continue
        if prop == "values":
            value = list(value)
        if prop in ("corner_radius", "border_width"):
            value = int(value)
            if prop == "border_width" and value == 0:
                continue
            if prop == "corner_radius" and value in (0, 6):
                continue
        if prop == "state" and value == "normal":
            continue
        if prop == "wrap" and value == "word":
            continue
        props[prop] = value
    if not props:
        block.pop("props")

    cmd = _command_name(widget)
    if cmd:
        block["command"] = cmd
    var_name = _variable_name(widget, app)
    if var_name:
        var_type = "string"
        try:
            value = widget.get()
            if isinstance(value, bool):
                var_type = "bool"
            block["var"] = {"name": var_name, "type": var_type, "value": value}
        except Exception:
            block["var"] = {"name": var_name, "type": "string"}

    if manager == "grid":
        info = {k: v for k, v in widget.grid_info().items() if v not in ("", None)}
        info.pop("in", None)
        for key in ("rowspan", "columnspan", "ipadx", "ipady"):
            if info.get(key) in (1, 0):
                info.pop(key, None)
        block["grid"] = _norm_geometry(info)
    elif manager == "pack":
        info = {k: v for k, v in widget.pack_info().items() if v not in ("", None)}
        info.pop("in", None)
        if info.get("expand") in (0, False):
            info.pop("expand", None)
        block["pack"] = _norm_geometry(info)

    if wtype == "frame":
        children = []
        for child in widget.winfo_children():
            scanned = _scan_widget(child, app)
            if scanned:
                children.append(scanned)
        block["children"] = children
    return block


def spec_from_window(window, app=None, title: str | None = None) -> dict:
    """反向输出：把一个真实窗口扫成 spec，之后可改 JSON 再导回代码。"""
    spec = blank_spec()
    spec["title"] = str(title or window.title() or "界面")
    try:
        import customtkinter as ctk

        scale = ctk.ScalingTracker.get_window_scaling(window) or 1.0
    except Exception:
        scale = 1.0
    try:
        # winfo_* 是物理像素，spec 里存逻辑像素
        width = window.winfo_width()
        height = window.winfo_height()
        if width > 1 and height > 1:
            spec["window"]["width"] = int(round(width / scale))
            spec["window"]["height"] = int(round(height / scale))
    except Exception:
        pass
    try:
        spec["window"]["resizable"] = bool(window.resizable()[0])
    except Exception:
        pass
    import customtkinter as ctk

    try:
        spec["appearance"] = str(ctk.get_appearance_mode())
    except Exception:
        pass

    blocks = []
    for child in window.winfo_children():
        scanned = _scan_widget(child, app)
        if scanned:
            blocks.append(scanned)
    spec["blocks"] = blocks
    return normalize_spec(spec)


# ----------------------------------------------------------------------
# 生成代码
# ----------------------------------------------------------------------
_PY_TYPE = {"string": "tk.StringVar", "bool": "tk.BooleanVar",
            "int": "tk.IntVar", "double": "tk.DoubleVar"}

_FACTORY = {
    "frame": "ctk.CTkFrame", "label": "ctk.CTkLabel", "entry": "ctk.CTkEntry",
    "button": "ctk.CTkButton", "checkbox": "ctk.CTkCheckBox",
    "optionmenu": "ctk.CTkOptionMenu", "textbox": "ctk.CTkTextbox",
    "switch": "ctk.CTkSwitch", "slider": "ctk.CTkSlider",
    "progressbar": "ctk.CTkProgressBar", "segmented": "ctk.CTkSegmentedButton",
}


def _lit(value) -> str:
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_lit(v) for v in value) + "]"
    if isinstance(value, bool):
        return "True" if value else "False"
    if value is None:
        return "None"
    return repr(value)


def _lit_for(key, value) -> str:
    """字面量输出：font / padx / pady 用元组，customtkinter 与 tkinter 只认这个。"""
    if key in ("font", "padx", "pady") and isinstance(value, (list, tuple)):
        return "(" + ", ".join(_lit(v) for v in value) + ")"
    return _lit(value)


def _kwargs_code(kwargs: dict) -> str:
    parts = [f"{k}={_lit_for(k, v)}" for k, v in kwargs.items() if v is not None]
    return (", " + ", ".join(parts)) if parts else ""


def _geom_code(block, indent: str) -> str:
    if block.get("grid"):
        geo = dict(block["grid"])
        return f"{indent}.grid({_kwargs_code(geo).lstrip(', ')})"
    if block.get("pack"):
        geo = dict(block["pack"])
        return f"{indent}.pack({_kwargs_code(geo).lstrip(', ')})"
    return ""


def to_code(spec: dict, class_name: str = "GeneratedUI", app_module: str = "生成自 GUI 设计器") -> str:
    """把 spec 编译成可直接 ``python generated_ui.py`` 运行的源码。"""
    spec = normalize_spec(spec)
    geometry = "{}x{}".format(spec["window"]["width"], spec["window"]["height"])
    resizable = _lit(spec["window"]["resizable"])
    lines = [
        '"""由 gui_designer 生成的界面代码。',
        "",
        f"{app_module}",
        "直接运行本文件即可看到效果；把 _build 里的控件接上你自己的逻辑即可。",
        '"""',
        "import customtkinter as ctk",
        "import tkinter as tk",
        "",
        "",
        f"class {class_name}:",
        "    def __init__(self, root):",
        "        self.root = root",
        f"        root.title({_lit(spec['title'])})",
        f"        ctk.set_appearance_mode({_lit(spec['appearance'])})",
        f"        ctk.set_default_color_theme({_lit(spec['theme'])})",
        f"        root.geometry({_lit(geometry)})",
        f"        root.resizable({resizable}, {resizable})",
        "        self._build()",
        "",
        "    def _build(self):",
    ]

    cmds: list[str] = []
    vars_declared: set[str] = set()

    def emit(block, parent, depth):
        indent = "        " + "    " * depth
        key = block["key"]
        var = block.get("var")
        if var and var["name"] not in vars_declared:
            vars_declared.add(var["name"])
            lines.append(
                f"{indent}self.{var['name']} = {_PY_TYPE.get(var.get('type') or 'string', 'tk.StringVar')}"
                f"(value={_lit(var.get('value'))})"
            )
        props = dict(block.get("props") or {})
        if var:
            target = "textvariable" if block["type"] in ("entry", "label") else "variable"
            props[target] = f"__VAR__{var['name']}"
        cmd = props.pop("command", None)
        if cmd:
            props["command"] = f"__CMD__{cmd}"
            if cmd not in cmds:
                cmds.append(cmd)

        if block["type"] == "spacer":
            lines.append(f"{indent}self.{key} = ctk.CTkFrame({parent}, fg_color=\"transparent\")")
            geom = _geom_code(block, f"{indent}self.{key}")
            if geom:
                lines.append(geom)
            return

        factory = _FACTORY.get(block["type"], "ctk.CTkFrame")
        kwargs = {}
        for k, v in props.items():
            if isinstance(v, str) and v.startswith("__VAR__"):
                kwargs[k] = f"self.{v[7:]}"
            elif isinstance(v, str) and v.startswith("__CMD__"):
                kwargs[k] = f"self.{v[7:]}"
            else:
                kwargs[k] = v
        kw_parts = []
        for k, v in kwargs.items():
            if isinstance(v, str) and v.startswith("self.") and k in ("command", "variable", "textvariable"):
                kw_parts.append(f"{k}={v}")
            else:
                kw_parts.append(f"{k}={_lit_for(k, v)}")
        kw = (", " + ", ".join(kw_parts)) if kw_parts else ""
        lines.append(f"{indent}self.{key} = {factory}({parent}{kw})")
        geom = _geom_code(block, f"{indent}self.{key}")
        if geom:
            lines.append(geom)
        if block["type"] == "textbox":
            lines.append(f"{indent}self.{key}.configure(state=\"disabled\")")
        for child in block.get("children") or []:
            emit(child, f"self.{key}", depth)

    for block in spec["blocks"]:
        emit(block, "self.root", 0)

    for name in cmds:
        lines += [
            "",
            f"    def {name}(self, *args):",
            f"        \"\"\"TODO: 在这里实现「{name}」的逻辑。\"\"\"",
            "        pass",
        ]
    if spec["window"].get("resizable"):
        lines.append("")
    lines += [
        "",
        "",
        'if __name__ == "__main__":',
        "    root = ctk.CTk()",
        f"    {class_name}(root)",
        "    root.mainloop()",
        "",
    ]
    return "\n".join(lines)
