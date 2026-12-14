# -*- coding: utf-8 -*-
"""答题卡版式引擎：生成题目在 A4 纸上的精确坐标（单位：毫米）。

生成脚本与识别脚本共用本模块，保证「印出来的位置」与「识别时的位置」完全一致。
"""

import re

PAPER_W, PAPER_H = 210.0, 297.0

# 8 点定位标记：四角大方块 + 四边中点小方块
# 顺序：左上、右上、右下、左下、上边中、下边中、左边中、右边中
# 边中点特意放在【内容区域之外】的四周边缘空白处，不会挡住题干。
# 上下边中点水平居中（y=15 页眉顶部，y=282 页脚底部）；
# 左右边中点放在靠近页脚的位置（y=275），内容区底部 CONTENT_BOTTOM=273 之后。
MARKERS = [
    (15.0,          15.0,              10.0),   # 左上
    (PAPER_W - 15.0, 15.0,            10.0),   # 右上
    (PAPER_W - 15.0, PAPER_H - 15.0,  10.0),   # 右下
    (15.0,          PAPER_H - 15.0,  10.0),   # 左下
    (PAPER_W / 2.0, 15.0,             6.0),    # 上边中点（页眉顶部空区）
    (PAPER_W / 2.0, PAPER_H - 15.0,   6.0),    # 下边中点（页脚底部空区）
    (15.0,          275.0,            6.0),    # 左边中点（内容区下方）
    (PAPER_W - 15.0, 275.0,           6.0),    # 右边中点（内容区下方）
]

MARGIN_X = 12.0
CONTENT_BOTTOM = 273.0

BUBBLE_D = 4.6          # 涂圈直径
BUBBLE_R = BUBBLE_D / 2.0
BUBBLE_PITCH = 5.6      # 相邻选项圆心间距
ROW_GAP = 1.4           # 题目行基础间距
MAX_EXTRA_GAP = 3.0     # 页面留白时，最多把行距再拉开多少（让版面不显得挤在上半页）

# 双栏（带题干）
TEXT_COLUMNS_2 = [(12.0, 90.0), (108.0, 90.0)]
# 单栏（题干更宽）
TEXT_COLUMNS_1 = [(12.0, 186.0)]
NUM_COLUMNS = [(12.0, 45.5), (59.5, 45.5), (107.0, 45.5), (154.5, 45.5)]

TEXT_FONT_MM = 2.82     # 8pt
LINE_MM = 3.55

# 学号涂圈：纵排设计，放在 A4 右上角，6 位横向并排，每位 10 个圆圈纵向排列
# 几何：r=1.4mm, 纵向 pitch=2.8mm, 位宽≈3.0mm, 位间 gap=1.6mm
# 总宽 = 6*3.0 + 5*1.6 = 26mm，右边缘对齐 x=198mm，起始 x=172mm
ID_COL = dict(
    r=1.4,          # 圆圈半径
    pitch_y=2.8,    # 纵向圆心间距（每位内 10 个圈上下排列）
    d=3.0,          # 每位宽度（水平方向，圆心到圆心）
    gap_x=1.6,      # 位之间的水平间距
    digits_x=172.0, # 6 位整体起始 x（右上角区域）
    digits_y=48.0,  # 6 位整体起始 y（页眉区）
    label="学号",
)
PAGE_MARK = dict(count=8, r=1.7, pitch=4.0, x=146.0, y=283.5)

MAX_OPTIONS = 7

# 页眉几何：自上而下紧凑排布，题目区起点由页眉内容（图例行数、填写栏行数）动态决定
HEADER_GEOM = dict(
    band_top=21.5,
    title=24.5,
    rule=31.4,
    instruction=33.6,
    legend_top=38.6,
    legend_step=4.8,
    info_gap=2.6,
    info_h=7.4,
    info_row_gap=1.8,
    band_pad=2.0,
    id_label_gap=1.8,
    id_dy=4.9,
    col_gap=3.6,
    col_h=3.4,
    content_gap=2.8,
)

# 头选项行几何
HO_GEOM = dict(
    row_h=5.8,          # 每行高（标签+圆圈+文字）
    row_gap=0.4,        # 头选项各行之间的间距
    bubble_r=1.9,
    bubble_gap=3.0,     # 圆圈与圆圈之间的间距（圆心距）
    text_gap=1.4,       # 圆圈后文字起点距圆圈右沿的距离
    font_mm=2.47,       # 头选项标签与选项文字的字号
    label_gap=2.0,      # 标签后到第一个圆圈的间距
    label_end_pad=0.8,
)

# 分组头几何
GROUP_H = 8.2           # 分组头（组名 + 组指导语）的高度估算
GROUP_GAP = 2.0         # 分组头与下一题的间距
GROUP_NAME_H = 3.8      # 组名高
GROUP_INSTR_STEP = 3.4  # 组指导语每行间距

FOOTER_Y = 277.0

# 填写栏默认宽度（毫米，含标签）
INFO_DEFAULT_W = {
    "姓名": 26.0, "学号": 30.0, "性别": 18.0, "班级": 20.0,
    "年龄": 12.0, "成绩排名": 26.0, "排名": 18.0, "专业": 22.0,
    "年级": 14.0, "日期": 26.0, "电话": 30.0, "备注": 44.0,
}
INFO_MIN_W = 12.0


def _is_wide(ch):
    code = ord(ch)
    if 0x4E00 <= code <= 0x9FFF or 0x3000 <= code <= 0x303F or 0xFF00 <= code <= 0xFF60:
        return True
    return ch in "，。？！、；：（）《》"


def wrap_lines(text, width_mm, font_mm=TEXT_FONT_MM):
    """按毫米宽度估算换行位置（中文按全角、西文按半角）。"""
    lines, cur, cur_w = [], "", 0.0
    for ch in text:
        w = font_mm if _is_wide(ch) else font_mm * 0.55
        if cur and cur_w + w > width_mm:
            lines.append(cur)
            cur, cur_w = "", 0.0
        cur += ch
        cur_w += w
    if cur:
        lines.append(cur)
    return lines or [""]


def text_width_mm(text, font_mm):
    return sum(font_mm if _is_wide(ch) else font_mm * 0.55 for ch in text)


def parse_info_fields(value):
    """解析 @填写栏：空格或逗号分隔，可写「学号:32」指定宽度。"""
    out = []
    for token in re.split(r"[\s,，;；、]+", str(value or "").strip()):
        if not token:
            continue
        label, width = token, ""
        for mark in (":", "："):
            if mark in token:
                label, _, width = token.partition(mark)
                break
        label = label.strip()
        if not label:
            continue
        try:
            w = float(width) if width else INFO_DEFAULT_W.get(label, 24.0)
        except ValueError:
            w = INFO_DEFAULT_W.get(label, 24.0)
        out.append(dict(label=label, w=max(INFO_MIN_W, w)))
    return out


def parse_head_options(value):
    """解析 @头选项：例如「性别:男/女 年级:初一/初二/初三」。"""
    out = []
    for token in re.split(r"[\s,，;；、]+", str(value or "").strip()):
        if not token:
            continue
        if ":" not in token and "：" not in token:
            continue
        label, _, opts_str = token.replace("：", ":").partition(":")
        opts = [o.strip() for o in re.split(r"[/／\\|]+", opts_str) if o.strip()]
        if not opts:
            continue
        out.append(dict(label=label.strip(), options=opts))
    return out


def _layout_info_rows(fields):
    """把填写栏按每行 186mm 宽度折行。"""
    if not fields:
        return []
    x0, x1 = MARGIN_X, PAPER_W - MARGIN_X
    gap = 5.0
    rows, cur, x = [], [], x0
    for f in fields:
        w = f["w"]
        if cur and x + w > x1:
            rows.append(cur)
            cur, x = [], x0
        if x + w > x1:
            w = x1 - x0
        label_w = min(w - 10.0, text_width_mm(f["label"], 2.47) + 1.4)
        label_w = max(6.0, label_w)
        item = dict(label=f["label"], x=x, w=w, label_w=label_w)
        cur.append(item)
        x += w + gap
    if cur:
        rows.append(cur)
    return rows


def _layout_head_options_rows(options):
    """把头选项排成「每个头选项一整行」，圆圈后带选项文字。如果选项太多一行放不下，
    自动折行（同一头选项占多行）。

    返回结构: [
      [  # 第一个头选项（可能跨多行）
        {label, x, y, label_x, label_y, bubbles:[{x,y,r,opt,text_x,text_w}], row_type, sub_row},
        ...
      ],
      ...
    ]
    但为了兼容下游，我们返回扁平化列表: [item, item, ...]，每个 item 是一行。
    """
    if not options:
        return []

    geom = HO_GEOM
    x0, x1 = MARGIN_X, PAPER_W - MARGIN_X
    available = x1 - x0

    flat_rows = []   # 每个元素 = 一行
    for opt in options:
        label_w = max(6.0, text_width_mm(opt["label"], geom["font_mm"]) + geom["label_end_pad"])
        # 每个选项的宽度 = 圆圈直径 + 间隔 + 文字宽度
        # 但我们用圆心间距 bubble_gap，圆圈直径 2*bubble_r
        # 总宽 = (n-1)*bubble_gap + 2*bubble_r（圆圈本身）+ 所有文字宽度 + (n-1)*text_gap（圈与文字间）+ n*gap_between_opts
        # 简化计算：每个选项块宽 = 2*bubble_r + text_gap + text_width
        opt_blocks = []
        for i, txt in enumerate(opt["options"]):
            tw = text_width_mm(txt, geom["font_mm"])
            block_w = 2 * geom["bubble_r"] + geom["text_gap"] + tw
            opt_blocks.append(dict(text=txt, tw=tw, block_w=_round(block_w)))

        # 标签后起始位置
        bx0_base = x0 + label_w + geom["label_gap"]

        # 尝试把选项折行（同一头选项内可能跨多行）
        sub_rows = []
        cur_sub = []
        cur_x = bx0_base
        max_sub_row_w = available - label_w - geom["label_gap"]

        for blk in opt_blocks:
            if cur_sub and (cur_x + blk["block_w"] > bx0_base + max_sub_row_w):
                sub_rows.append(cur_sub)
                cur_sub = []
                cur_x = bx0_base
            cur_sub.append(blk)
            cur_x += blk["block_w"] + geom["bubble_gap"] - 2 * geom["bubble_r"]  # 圈间有 gap

        if cur_sub:
            sub_rows.append(cur_sub)

        # 为每个子行生成 item
        for sub_idx, sub in enumerate(sub_rows):
            # 计算每个子行的总宽，用于对齐
            item = dict(
                label=opt["label"],
                opts=opt["options"],
                label_w=_round(label_w),
                is_label_row=(sub_idx == 0),   # 只有第一子行显示标签
                sub_row=sub_idx,
                sub_total=len(sub_rows),
                x=x0,
                label_x=_round(x0),
            )
            bx0 = bx0_base
            bubbles = []
            for blk in sub:
                cx = bx0 + geom["bubble_r"]
                bubbles.append(dict(
                    opt=blk["text"],
                    x=_round(cx),
                    y=0,   # y 稍后由 build_header 统一设置
                    r=geom["bubble_r"],
                    text_x=_round(cx + geom["bubble_r"] + geom["text_gap"]),
                    text_w=_round(blk["tw"]),
                ))
                bx0 += blk["block_w"] + geom["bubble_gap"] - 2 * geom["bubble_r"]
            item["bubbles"] = bubbles
            flat_rows.append(item)

    return flat_rows


def _build_header(cfg, items):
    """根据图例、填写栏、头选项数量计算页眉各元素位置，并返回题目区起点。"""
    g = HEADER_GEOM
    show_title = bool(cfg.get("show_title", True)) and str(cfg.get("title", "")).strip()

    # 全局图例（只在所有题目选项数都一致时才显示页眉图例）
    all_ns = {int(it["n"]) for it in items}
    legends = []
    if len(all_ns) == 1:
        n = list(all_ns)[0]
        leg_text = ""
        if cfg.get("legends"):
            leg_text = str(cfg["legends"].get(n, "") or "").strip()
        if not leg_text and cfg.get("legend"):
            leg_text = str(cfg["legend"]).strip()
        if leg_text:
            legends.append((n, leg_text))
    # 注意：如果有多个选项数，页眉不显示全局图例，各分组自己显示

    if not show_title:
        title_y = g["instruction"] - 4.0
    else:
        title_y = g["title"]

    legend_lines = []
    y = g["legend_top"]
    for n, text in legends:
        legend_lines.append(dict(y=y, text=text))
        y += g["legend_step"]

    # 填写栏
    info_rows = _layout_info_rows(cfg.get("info_fields") or [])
    if info_rows:
        info_top = y + g["info_gap"]
        for r, row in enumerate(info_rows):
            row_y = info_top + r * (g["info_h"] + g["info_row_gap"])
            for f in row:
                f["y"] = _round(row_y)
                f["h"] = g["info_h"]
                f["line_x"] = _round(f["x"] + f["label_w"] + 1.2)
                f["line_w"] = _round(f["w"] - f["label_w"] - 1.2)
                f["line_y"] = _round(row_y + g["info_h"] - 1.0)
        info_end = (info_top + len(info_rows) * g["info_h"]
                    + (len(info_rows) - 1) * g["info_row_gap"])
    else:
        info_end = y if legend_lines else (g["instruction"] + 3.4)

    # 头选项（每行一组，圆圈后带选项文字）
    ho_items = _layout_head_options_rows(cfg.get("head_options") or [])
    if ho_items:
        ho_top = info_end + g["info_gap"]
        ho_row_h = HO_GEOM["row_h"]
        ho_row_gap = HO_GEOM["row_gap"]
        for r, item in enumerate(ho_items):
            row_y = ho_top + r * (ho_row_h + ho_row_gap)
            item["y"] = _round(row_y)
            item["label_y"] = _round(row_y + 2.0)
            for b in item["bubbles"]:
                b["y"] = _round(row_y + 2.8)
        ho_end = ho_top + len(ho_items) * (ho_row_h + ho_row_gap) - ho_row_gap
    else:
        ho_end = info_end

    band_bottom = ho_end + g["band_pad"]
    # 学号涂圈现在固定在右上角（ID_COL 常量），不再影响左侧页眉/题目区布局
    col_y = band_bottom + g["col_gap"] + 0.5
    content_top = col_y + g["col_h"] + g["content_gap"]

    header = dict(
        title=_round(title_y) if show_title else None,
        rule=_round(g["rule"]), instruction=_round(g["instruction"]),
        legend=(legend_lines[0]["y"] if legend_lines else None),
        legends=legend_lines,
        id_label=None,   # 学号涂圈现在固定右上角，header 里不再有横排的 id_label
        column=_round(col_y),
        band_top=g["band_top"], band_bottom=_round(band_bottom),
        id_y=None,       # 学号涂圈现在固定右上角，header 里不再有横排的 id_y
    )
    fields = [f for row in info_rows for f in row]
    return header, fields, ho_items, _round(content_top)


def parse_questionnaire(text, cfg=None):
    """解析题目文本，支持分组。

    指令行:
      @标题 / @说明 / @页眉 / @头选项 / @填写栏 / @编号 / @选项数 / @图例 / @图例N

    分组（任意 @组名 都表示新分组开始，直到下一个 @组名）:
      @组名 = 第一部分 示例分组A
      @组说明 = （该组的指导语，显示在组内第一题前）
      @选项数 = 5           ← 该组内默认选项数
      @图例5 = 1xxx 2xxx... ← 该组图例（按选项数匹配）

    题目行:
      题干 |5     ← 可单独指定选项数（覆盖组设置）
    """
    cfg = dict(cfg or {})
    cfg.setdefault("title", "")
    cfg.setdefault("instruction",
                   "请用黑色或蓝色签字笔，把所选选项的圆圈完全涂满。每题只涂一个；漏涂或多涂将无法计分。")
    cfg.setdefault("options", 5)
    cfg.setdefault("mode", "text")
    cfg.setdefault("copies", 1)
    cfg.setdefault("start_id", 1)
    cfg.setdefault("digits", 4)
    cfg.setdefault("legend", "")
    cfg.setdefault("legends", {})
    cfg.setdefault("info_fields", [])
    cfg.setdefault("id_enabled", True)
    cfg.setdefault("id_note", "被试编号（已预先印制，无需涂写）")
    cfg.setdefault("head_options", [])
    cfg.setdefault("header_pages", "all")
    cfg.setdefault("show_title", True)

    # 分组状态
    groups = []                  # [{"name":..., "instruction":..., "options":5, "legends":{5:"..."}, "start_idx":0, "end_idx":0}]
    cur_group = dict(name="", instruction="", options=int(cfg["options"]), legends={})
    item_count = 0               # 已解析的题目数（0-based）

    key_map = {
        "标题": "title", "说明": "instruction", "选项数": "options",
        "模式": "mode", "份数": "copies", "起始编号": "start_id",
        "编号位数": "digits", "图例": "legend", "编号": "id_enabled",
        "编号说明": "id_note", "填写栏": "info_fields", "填空": "info_fields",
        "信息栏": "info_fields", "头选项": "head_options",
        "页眉": "header_pages", "显示标题": "show_title",
        "组名": "__group_name", "分组": "__group_name",
        "组说明": "__group_instr", "组指导语": "__group_instr",
        "组选项数": "__group_options",
    }

    items = []
    for raw in text.splitlines():
        line = raw.strip().lstrip("\ufeff")
        if not line or line.startswith("//") or line.startswith("#"):
            continue
        if line.startswith("@"):
            k, _, v = line[1:].partition("=")
            k, v = k.strip(), v.strip()
            key = key_map.get(k, k)

            # 分组相关
            if key == "__group_name":
                # 保存上一组
                if item_count > 0:
                    cur_group["end_idx"] = item_count
                    groups.append(dict(cur_group))
                cur_group = dict(name=v, instruction="", options=int(cfg["options"]), legends={})
                cur_group["start_idx"] = item_count
                continue
            elif key == "__group_instr":
                cur_group["instruction"] = v
                continue
            elif key == "__group_options":
                try:
                    cur_group["options"] = max(2, min(MAX_OPTIONS, int(v)))
                except ValueError:
                    pass
                continue
            elif key.startswith("图例") and key[2:].strip().isdigit():
                n = int(key[2:].strip())
                cur_group["legends"][n] = v
                # 同时写进全局 legends（兼容无分组的全局图例显示）
                cfg.setdefault("legends", {})[n] = v
                continue

            # 全局设置（@选项数 同时更新当前分组）
            if key in ("options", "copies", "start_id", "digits"):
                try:
                    v = int(v)
                    if key == "options":
                        cur_group["options"] = max(2, min(MAX_OPTIONS, v))
                except ValueError:
                    continue
            elif key == "id_enabled":
                v = v in ("开", "on", "1", "true", "True")
            elif key == "show_title":
                v = v not in ("关", "off", "0", "false", "False", "无")
            elif key == "mode":
                v = "number" if v in ("题号", "number", "仅题号") else "text"
            elif key == "header_pages":
                v = "first" if v in ("首页", "仅首页", "first", "one") else "all"
            elif key == "info_fields":
                v = parse_info_fields(v)
            elif key == "head_options":
                v = parse_head_options(v)
            cfg[key] = v
            continue

        # 题目行
        n = cur_group["options"]
        multi = False
        if "|" in line:
            head, _, spec = line.rpartition("|")
            spec = spec.strip()
            if spec.endswith("*"):
                multi = True
                spec = spec[:-1].strip()
            if spec.isdigit():
                n = int(spec)
                line = head.strip()
        if not line:
            continue

        # 决定该题属于哪个组
        items.append(dict(
            text=line,
            n=max(2, min(MAX_OPTIONS, n)),
            multi=multi,
            group_name=cur_group.get("name", ""),
            group_instruction=cur_group.get("instruction", ""),
            group_legends=dict(cur_group.get("legends", {})),
            is_group_start=(item_count == cur_group.get("start_idx", 0)),
        ))
        item_count += 1

    # 保存最后一组
    if item_count > 0:
        cur_group["end_idx"] = item_count
        cur_group["start_idx"] = cur_group.get("start_idx", 0)
        # 如果用户没写任何 @组名，整个问卷作为一组
        if not groups and cur_group.get("name", ""):
            groups.append(cur_group)
        elif cur_group.get("name", "") or not groups:
            groups.append(cur_group)

    if not items:
        raise ValueError("没有解析到任何题目，请检查题目文件。")
    cfg["options"] = max(2, min(MAX_OPTIONS, int(cfg["options"])))
    cfg["groups"] = groups
    return cfg, items


def _balance_rows(page_cols, ncols, content_top, bottom):
    """把同一页的题目按高度均匀分到各栏。"""
    rows = [q for col in page_cols for q in col]
    if ncols <= 1 or len(rows) <= 1:
        return page_cols
    rows.sort(key=lambda q: q["index"])
    total = sum(q["h"] + ROW_GAP for q in rows)
    target = total / ncols
    out, acc = [[]], 0.0
    for q in rows:
        if len(out) < ncols and out[-1] and acc + q["h"] + ROW_GAP > target:
            out.append([])
            acc = 0.0
        out[-1].append(q)
        acc += q["h"] + ROW_GAP
    cap = bottom - content_top + 0.5
    for col in out:
        used = sum(q["h"] for q in col) + ROW_GAP * max(0, len(col) - 1)
        if used > cap:
            return page_cols
    return out


def _group_header_h(group_name, group_instr, text_w, font_mm=TEXT_FONT_MM):
    """估算分组头高度。"""
    h = 0.0
    if group_name:
        h += GROUP_NAME_H
    if group_instr:
        lines = wrap_lines(group_instr, text_w, font_mm)
        h += len(lines) * GROUP_INSTR_STEP + 1.2
    if h > 0:
        h += GROUP_GAP + 0.5
    return _round(h)


def _try_layout(cfg, items, cols_spec, content_top, mode):
    """按给定栏数布局，返回 pages（含 questions + group_headers，坐标已正确）和 cols。"""
    if mode == "text":
        cols = [dict(x=x, w=w) for x, w in cols_spec]
    else:
        cols = [dict(x=x, w=w) for x, w in NUM_COLUMNS]

    all_ns = {int(it["n"]) for it in items}
    max_n = max(all_ns)
    block_w = (max_n - 1) * BUBBLE_PITCH + BUBBLE_D

    if mode == "text":
        for c in cols:
            c["bx"] = c["x"] + c["w"] - block_w
        text_w = cols[0]["bx"] - (cols[0]["x"] + 7.2) - 1.5
    else:
        text_w = 0.0
        for c in cols:
            c["bx"] = c["x"] + c["w"] - block_w

    # 预计算每行的 gh_h / q_h（不改原 items，单独记一份）
    rows_data = []
    prev_group = None
    for idx, it in enumerate(items):
        cur_group = it.get("group_name", "")
        gh_h = 0.0
        if cur_group and cur_group != prev_group:
            gh_h = _group_header_h(
                it.get("group_name", ""),
                it.get("group_instruction", ""),
                text_w,
            )
            prev_group = cur_group
        if mode == "number":
            q_h = 6.8
        else:
            lines = wrap_lines(it["text"], text_w)
            q_h = max(6.6, len(lines) * LINE_MM + 2.0)
        rows_data.append(dict(gh_h=_round(gh_h), q_h=_round(q_h), it=it, idx=idx))

    # 分页 + 分列
    pages = []
    col_i = 0
    y = content_top
    cur_rows = []

    def _commit_page():
        nonlocal cur_rows, col_i, y
        pages.append(_build_page(
            page_idx=len(pages) + 1, rows=cur_rows, cols=cols,
            content_top=content_top,
        ))
        cur_rows = []
        col_i = 0
        y = content_top

    for r in rows_data:
        total_need = r["gh_h"] + r["q_h"] + ROW_GAP
        if y + total_need > CONTENT_BOTTOM and cur_rows:
            if col_i + 1 >= len(cols):
                _commit_page()
            else:
                col_i += 1
                y = content_top
        r["col_i"] = col_i
        cur_rows.append(r)
        y += total_need

    if cur_rows:
        _commit_page()

    return pages, cols


def _build_page(page_idx, rows, cols, content_top):
    """按列布局 + 分组头 + 涂圈位置，产出一个完整页面。"""
    by_col = {}
    for r in rows:
        by_col.setdefault(r["col_i"], []).append(r)

    questions = []
    gh_list = []

    for ci in sorted(by_col.keys()):
        col_rows = by_col[ci]
        x, w = cols[ci]["x"], cols[ci]["w"]
        bx = cols[ci]["bx"]
        y = content_top

        for r in col_rows:
            gh_h = r["gh_h"]
            it = r["it"]
            q_h = r["q_h"]

            if gh_h > 0:
                gh_list.append(dict(
                    group_name=it.get("group_name", ""),
                    group_instruction=it.get("group_instruction", ""),
                    group_legends=it.get("group_legends", {}),
                    col_x=_round(x),
                    col_w=_round(w),
                    y=_round(y),
                    h=_round(gh_h),
                ))
                y += gh_h

            cy = y + q_h / 2.0
            n = it["n"]
            q = dict(
                index=r["idx"] + 1,
                text=it["text"],
                multi=bool(it.get("multi")),
                n=n,
                h=_round(q_h),
                x=_round(x),
                y=_round(y),
                w=_round(w),
                group_name=it.get("group_name", ""),
                group_instruction=it.get("group_instruction", ""),
                group_legends=it.get("group_legends", {}),
                is_group_start=gh_h > 0,
                bubbles=[dict(
                    opt=i + 1,
                    x=_round(bx + i * BUBBLE_PITCH + BUBBLE_R),
                    y=_round(cy),
                    r=BUBBLE_R,
                ) for i in range(n)],
            )
            questions.append(q)
            y += q_h + ROW_GAP

    return dict(page=page_idx, questions=questions, group_headers=gh_list)


def _estimate_pages_for_cols(cfg, items, cols_spec, content_top, mode):
    """估算用给定 cols_spec 布局时的页数和每页题目数（快速估算）。"""
    all_ns = {int(it["n"]) for it in items}
    max_n = max(all_ns)
    block_w = (max_n - 1) * BUBBLE_PITCH + BUBBLE_D

    if mode == "text":
        cols = [dict(x=x, w=w) for x, w in cols_spec]
        for c in cols:
            c["bx"] = c["x"] + c["w"] - block_w
        text_w = cols[0]["bx"] - (cols[0]["x"] + 7.2) - 1.5
    else:
        text_w = 0.0
        cols = [dict(x=x, w=w) for x, w in NUM_COLUMNS]
        for c in cols:
            c["bx"] = c["x"] + c["w"] - block_w

    # 快速估算每页能放多少行
    rows_per_page_1col = (CONTENT_BOTTOM - content_top - 2 * ROW_GAP) / (8.5 + ROW_GAP)
    rows_per_page = int(rows_per_page_1col * len(cols))
    n_pages = max(1, (len(items) + rows_per_page - 1) // rows_per_page)
    return n_pages


def build_layout(cfg, items):
    """计算整份答题卡的分页与所有涂圈坐标。"""
    mode = "number" if cfg.get("mode") == "number" else "text"

    header, info_fields, head_options, content_top = _build_header(cfg, items)

    all_ns = {int(it["n"]) for it in items}
    max_n = max(all_ns)
    max_n = max(2, min(MAX_OPTIONS, max_n))

    # 尝试双栏，看页数是否合理。如果最后一页题目太少，改用单栏。
    if mode == "text":
        pages_2, cols_2 = _try_layout(cfg, items, TEXT_COLUMNS_2, content_top, mode)
        pages_1, cols_1 = _try_layout(cfg, items, TEXT_COLUMNS_1, content_top, mode)

        # 选择策略：
        # 1. 如果双栏最后一页只有 <= 3 题（且总题目 <= 某个阈值），改用单栏
        last_page_q_2 = len(pages_2[-1]["questions"]) if pages_2 else 0
        use_2col = True
        if len(items) <= 50 and last_page_q_2 <= 3:
            use_2col = False
        # 如果单栏页数和双栏一样，但单栏每栏题目更少（更舒展），也选单栏
        if len(pages_1) < len(pages_2):
            use_2col = False
        # 限制最多 4 页（PAGE_MARK 数量）
        if len(pages_2) > PAGE_MARK["count"]:
            use_2col = False

        pages = pages_2 if use_2col else pages_1
        cols = cols_2 if use_2col else cols_1
    else:
        pages, cols = _try_layout(cfg, items, NUM_COLUMNS, content_top, mode)

    # 计算实际 text_width
    if mode == "text":
        block_w = (max_n - 1) * BUBBLE_PITCH + BUBBLE_D
        text_w = cols[0]["bx"] - (cols[0]["x"] + 7.2) - 1.5
    else:
        text_w = 0.0

    # 学号涂圈（纵排，右上角，只在第 1 页）
    digits = int(cfg.get("digits", 4))
    id_cells = []
    id_page = 1   # 学号只在第 1 页
    if cfg.get("id_enabled", True):
        c = ID_COL
        for d in range(digits):
            # 第 d 位的起始 x（每位的中心列）
            col_cx = c["digits_x"] + d * (c["d"] + c["gap_x"])
            cells = []
            for k in range(10):
                # 每位内 10 个圆圈纵向排列：value=0 在最上方
                cy = c["digits_y"] + k * c["pitch_y"]
                cells.append(dict(
                    value=k,
                    x=_round(col_cx),
                    y=_round(cy),
                    r=c["r"],
                ))
            id_cells.append(cells)

    for p in pages:
        p["page_marker"] = [dict(x=_round(PAGE_MARK["x"] + i * PAGE_MARK["pitch"] + PAGE_MARK["r"]),
                                 y=PAGE_MARK["y"], r=PAGE_MARK["r"])
                            for i in range(PAGE_MARK["count"])]

    if len(pages) > PAGE_MARK["count"]:
        raise ValueError("页数超过 %d 页，请减少题目或改用「仅题号」模式。" % PAGE_MARK["count"])

    flat_ho = []
    for row in head_options:
        flat_ho.append(dict(label=row["label"], opts=row["opts"], y=row["y"],
                            label_x=row["label_x"], label_y=row["label_y"],
                            bubbles=row["bubbles"], is_label_row=row.get("is_label_row", True)))

    return dict(
        version=3,
        paper_mm=[PAPER_W, PAPER_H],
        dpi_ref=300,
        markers=[dict(x=x, y=y, size=s) for x, y, s in MARKERS],
        mode=mode,
        max_options=max_n,
        columns=cols,
        text_width=_round(text_w),
        info_fields=info_fields,
        head_options=flat_ho,
        id=dict(enabled=bool(cfg.get("id_enabled", True)), digits=digits, cells=id_cells,
                page=id_page, label=ID_COL["label"]),
        pages=pages,
        meta=dict(
            title=str(cfg.get("title", "") or "").strip(),
            show_title=bool(cfg.get("show_title", True)) and str(cfg.get("title", "") or "").strip(),
            header_pages=str(cfg.get("header_pages", "all")),
            instruction=cfg.get("instruction", ""),
            legend=cfg.get("legend", ""),
            legends=cfg.get("legends", {}),
            info_fields=[f["label"] for f in info_fields],
            head_options=[ho["label"] for ho in flat_ho],
            total_questions=len(items),
            pages_per_copy=len(pages),
            copies=int(cfg.get("copies", 1)),
            start_id=int(cfg.get("start_id", 1)),
            options=max_n,
            groups=cfg.get("groups", []),
            header=header,
            footer_y=FOOTER_Y,
        ),
    )


def _round(v, nd=2):
    return round(float(v), nd)


def format_id(value, digits):
    return ("%0" + str(digits) + "d") % int(value)
