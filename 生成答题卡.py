# -*- coding: utf-8 -*-
"""把题目文本排成可打印的 A4 答题卡（HTML），并输出识别用的 layout.json。

用法：python 生成答题卡.py [题目文件名]
"""

import html
import json
import os
import sys

import omr_layout as L

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_SRC = os.path.join(HERE, "题目.txt")
LAYOUT_PATH = os.path.join(HERE, "layout.json")
HTML_PATH = os.path.join(HERE, "答题卡.html")


def esc(s):
    return html.escape(str(s), quote=True)


def bubble_html(cx, cy, r, text, filled=False, small=False):
    cls = "b filled" if filled else "b"
    size = 2 * r
    fs = "4.6pt" if not small else "4.2pt"
    color = "#fff" if filled else "#8f8f8f"
    return ('<div class="%s" style="left:%.2fmm;top:%.2fmm;width:%.2fmm;height:%.2fmm">'
            '<i style="font-size:%s;color:%s">%s</i></div>'
            % (cls, cx - r, cy - r, size, size, fs, color, esc(text)))


def _group_header_html(gh, item_legends, max_group_n, col_bx, bubble_pitch, bubble_r,
                       col_gap_top, footer_y):
    """生成一个分组头的HTML。包含：组名（粗体）+ 组指导语 + 该组图例 + 该组选项列号。"""
    out = []
    y = gh["y"]
    col_x = gh["col_x"]
    col_w = gh["col_w"]

    # 组名（粗体色带）
    if gh.get("group_name"):
        out.append('<div class="groupband" style="left:%.2fmm;top:%.2fmm;width:%.2fmm"></div>'
                   % (col_x, y - 0.5, col_w))
        out.append('<div class="gname" style="left:%.2fmm;top:%.2fmm;width:%.2fmm">%s</div>'
                   % (col_x + 1.2, y, col_w - 2.4, esc(gh["group_name"])))
        y += 4.2

    # 组指导语
    instr = gh.get("group_instruction") or ""
    if instr:
        # 估算需要的行数：按 2.47pt (7pt字号)，每mm 2.47/2.47*1 ≈ 1字符宽（中文）
        # 实际用 text_width_mm 估算换行
        font_mm = 2.47
        lines = L.wrap_lines(instr, col_w - 1.2, font_mm)
        line_h = 2.9
        top_y = y + 0.3
        for i, line_text in enumerate(lines):
            out.append('<div class="ginstr" style="left:%.2fmm;top:%.2fmm;width:%.2fmm">%s</div>'
                       % (col_x + 0.6, top_y + i * line_h, col_w - 1.2, esc(line_text)))
        y = top_y + len(lines) * line_h + 0.8

    # 该组图例文字
    leg_text = ""
    for n, t in (item_legends or {}).items():
        leg_text = str(t).strip()
        break
    if leg_text:
        out.append('<div class="glegend" style="left:%.2fmm;top:%.2fmm;width:%.2fmm">%s</div>'
                   % (col_x + 0.6, y, col_w - 1.2, esc(leg_text)))
        y += 3.2

    # 该组选项列号（1,2,...,max_group_n）
    # 选项列号在 bubble 区域上方
    colno_top = y + 0.3
    col_bx_item = col_bx if col_bx else (col_x + col_w - 20)
    for i in range(max_group_n):
        cx = col_bx_item + i * bubble_pitch + bubble_r
        out.append('<div class="gcolno" style="left:%.2fmm;top:%.2fmm">%d</div>'
                   % (cx, colno_top, i + 1))
    out.append('<div class="gcolline" style="left:%.2fmm;top:%.2fmm;width:%.2fmm"></div>'
               % (col_x, colno_top + 1.6, col_w))

    return "\n".join(out)


def sheet_html(layout, page, page_no, copy_no, total_copies, total_pages):
    m = layout["meta"]
    hd = m["header"]
    show_title = m.get("show_title", True) and bool(m.get("title"))
    header_pages = m.get("header_pages", "all")
    is_first_page = (page_no == 1)
    show_header = (header_pages == "all") or is_first_page
    digits = layout["id"]["digits"]
    sid = L.format_id(copy_no, digits) if layout["id"]["enabled"] else ""
    out = ['<div class="sheet">']

    # 四角定位方块
    for mk in layout["markers"]:
        s = mk["size"]
        out.append('<div class="mk" style="left:%.2fmm;top:%.2fmm;width:%.2fmm;height:%.2fmm"></div>'
                   % (mk["x"] - s / 2, mk["y"] - s / 2, s, s))

    # ========== 页眉（仅首页） ==========
    if show_header:
        out.append('<div class="band" style="top:%.2fmm;height:%.2fmm"></div>'
                   % (hd["band_top"], hd["band_bottom"] - hd["band_top"]))
        if show_title:
            out.append('<div class="bar" style="top:%.2fmm"></div>' % hd["title"])
            out.append('<div class="title" style="top:%.2fmm">%s</div>' % (hd["title"], esc(m["title"])))
        if m["instruction"]:
            out.append('<div class="instr" style="top:%.2fmm">%s</div>'
                       % (hd["instruction"], esc(m["instruction"])))

        # 全局图例（仅当所有题目选项数一致时才显示）
        for line in hd.get("legends", []):
            out.append('<div class="legend" style="top:%.2fmm">%s</div>'
                       % (line["y"], esc(line["text"])))

        # 自定义填写栏（学号 / 班级 …）
        for f in layout.get("info_fields", []):
            out.append('<div class="flabel" style="left:%.2fmm;top:%.2fmm">%s：</div>'
                       % (f["x"], f["y"] + 2.4, esc(f["label"])))
            out.append('<div class="fline" style="left:%.2fmm;top:%.2fmm;width:%.2fmm"></div>'
                       % (f["line_x"], f["line_y"], f["line_w"]))

        # 头选项（每行一组，圆圈 + 文字）
        for ho in layout.get("head_options", []):
            # 标签（只有第一子行显示）
            if ho.get("is_label_row", True):
                out.append('<div class="holabel" style="left:%.2fmm;top:%.2fmm">%s：</div>'
                           % (ho["label_x"], ho["label_y"], esc(ho["label"])))
            # 圆圈
            for b in ho.get("bubbles", []):
                out.append('<div class="hb" style="left:%.2fmm;top:%.2fmm;width:%.2fmm;height:%.2fmm">'
                           '<i>%s</i></div>'
                           % (b["x"] - b["r"], b["y"] - b["r"], b["r"] * 2, b["r"] * 2, esc(b["opt"])))
                # 选项文字（圆圈后）
                out.append('<div class="hoopt" style="left:%.2fmm;top:%.2fmm;width:%.2fmm">%s</div>'
                           % (b.get("text_x", b["x"] + b["r"] + 1.5),
                              b["y"] - 1.2,
                              b.get("text_w", 10),
                              esc(b["opt"])))

        # 学号涂圈区（纵排，右上角，只在第 1 页渲染）
        if layout["id"]["enabled"] and page_no == layout["id"].get("page", 1):
            id_info = layout["id"]
            # 学号标签（右上角，在涂圈上方）
            first_col = id_info["cells"][0]
            label_cx = first_col[0]["x"] - 1.0
            label_y = first_col[0]["y"] - 4.2
            out.append('<div class="idlabel" style="left:%.2fmm;top:%.2fmm">%s</div>'
                       % (label_cx, label_y, esc(id_info.get("label", "学号"))))
            # 每位数字的列号标注（在圆圈下方）
            for di, cells in enumerate(id_info["cells"]):
                col_cx = cells[0]["x"]
                col_bottom_y = cells[-1]["y"] + cells[-1]["r"] + 1.2
                out.append('<div class="gcolno" style="left:%.2fmm;top:%.2fmm">%d</div>'
                           % (col_cx, col_bottom_y, di + 1))
            # 涂圈（实心显示预编号，被试自行涂写不需要预填，但保留 filled 逻辑兼容）
            for d, cells in enumerate(id_info["cells"]):
                for cell in cells:
                    filled = False   # 学号涂圈留空，让被试自己涂
                    out.append(bubble_html(cell["x"], cell["y"], cell["r"], cell["value"], filled, True))

    # ========== 分组头 ==========
    # 预计算每列 bubble 区起点
    col_bxs = {}
    for col in layout["columns"]:
        col_bxs[col["x"]] = col["bx"]

    for gh in page.get("group_headers", []):
        col_bx = col_bxs.get(gh["col_x"], gh["col_x"] + gh["col_w"] - 22)
        gh_q = [q for q in page["questions"]
                if q.get("group_name") == gh["group_name"]
                and abs(q["y"] - gh["y"]) > 10]
        group_n_vals = [q["n"] for q in gh_q] or [5]
        g_n = max(group_n_vals)
        g_legends = gh.get("group_legends") or {}
        out.append(_group_header_html(
            gh, g_legends, g_n, col_bx, L.BUBBLE_PITCH, L.BUBBLE_R, 0, m["footer_y"]))

    # ========== 题目 ==========
    for q in page["questions"]:
        badge = min(6.2, q["h"])
        top = q["y"] + (q["h"] - badge) / 2.0
        out.append('<div class="qn" style="left:%.2fmm;top:%.2fmm;width:6.0mm;height:%.2fmm">%d</div>'
                   % (q["x"], top, badge, q["index"]))
        if layout["mode"] == "text":
            out.append('<div class="qt" style="left:%.2fmm;top:%.2fmm;width:%.2fmm;height:%.2fmm">%s</div>'
                       % (q["x"] + 7.2, q["y"] + 0.6, layout["text_width"], q["h"] - 1.0,
                          esc(q["text"]).replace("|", "｜")))
        # 涂点底衬（该组只显示 q["n"] 个圈）
        q_bubbles = q["bubbles"][:q["n"]]
        first, last = q_bubbles[0], q_bubbles[-1]
        out.append('<div class="bp" style="left:%.2fmm;top:%.2fmm;width:%.2fmm;height:%.2fmm"></div>'
                   % (first["x"] - first["r"] - 1.2, first["y"] - first["r"] - 0.9,
                      last["x"] + last["r"] + 1.2 - (first["x"] - first["r"] - 1.2),
                      2 * first["r"] + 1.8))
        for b in q_bubbles:
            out.append(bubble_html(b["x"], b["y"], b["r"], b["opt"]))

    # ========== 页脚 ==========
    out.append('<div class="hline" style="top:%.2fmm"></div>' % (m["footer_y"] - 1.8))
    out.append('<div class="foot" style="top:%.2fmm">第 %d 页 / 共 %d 页</div>'
               % (m["footer_y"], page["page"], total_pages))
    for i, slot in enumerate(page["page_marker"]):
        filled = (i + 1) == page["page"]
        out.append(bubble_html(slot["x"], slot["y"], slot["r"], "", filled, True))

    out.append("</div>")
    return "\n".join(out)


CSS = """
@page { size: A4 portrait; margin: 0; }
* { box-sizing: border-box; }
body {
  margin: 0; background: #e9ecef; font-family: "Microsoft YaHei", "PingFang SC", "Noto Sans SC", sans-serif;
  -webkit-print-color-adjust: exact; print-color-adjust: exact;
}
.toolbar {
  position: sticky; top: 0; z-index: 10; background: #1f2937; color: #fff;
  padding: 12px 20px; display: flex; gap: 16px; align-items: center; flex-wrap: wrap;
  box-shadow: 0 2px 10px rgba(0,0,0,.25);
}
.toolbar h1 { font-size: 16px; margin: 0; font-weight: 600; }
.toolbar .info { font-size: 12px; color: #cbd5e1; }
.toolbar button {
  background: #2563eb; color: #fff; border: 0; border-radius: 6px;
  padding: 9px 18px; font-size: 14px; cursor: pointer;
}
.toolbar button:hover { background: #1d4ed8; }
.tips { font-size: 12px; color: #e5e7eb; line-height: 1.7; max-width: 760px; }
.sheet {
  position: relative; width: 210mm; height: 297mm; background: #fff; overflow: hidden;
  margin: 14px auto; box-shadow: 0 2px 12px rgba(0,0,0,.18);
}
.mk { position: absolute; background: #000; }

/* ========== 页眉 ========== */
.band { display: none; }   /* 去掉页眉底色带 */
.bar { display: none; }    /* 去掉页眉左侧蓝竖条 */
.title { position: absolute; left: 13.5mm; width: 133mm; font-size: 14.5pt; font-weight: 700;
  color: #16324f; line-height: 6.0mm; white-space: nowrap; overflow: hidden; }
.instr { position: absolute; left: 13.5mm; width: 181mm; font-size: 7pt; color: #333;
  line-height: 3.4mm; }
.legend { position: absolute; left: 13.5mm; width: 181mm; font-size: 7pt; color: #333;
  line-height: 3.4mm; white-space: nowrap; overflow: hidden; }

/* 填写栏 */
.flabel { position: absolute; font-size: 6.6pt; color: #333; line-height: 3.2mm; }
.fline { position: absolute; height: 0.25mm; background: #555; }

/* 头选项（新版：圆圈+文字） */
.holabel { position: absolute; font-size: 7pt; font-weight: 600; color: #333; line-height: 3mm; }
.hoopt { position: absolute; font-size: 6.8pt; color: #333; line-height: 3mm; white-space: nowrap; }
.hb { position: absolute; border: 0.24mm solid #333; border-radius: 50%; background: #fff;
  display: flex; align-items: center; justify-content: center; }
.hb i { font-style: normal; font-size: 5pt; color: transparent; line-height: 1; }

/* 编号区 */
.idstrip { display: none; }  /* 去掉编号区底色框 */
.idlabel { position: absolute; left: 12mm; font-size: 6.4pt; color: #555; }

/* ========== 分组头 ========== */
.groupband { display: none; }  /* 去掉分组头底色带 */
.gname { position: absolute; font-size: 8pt; font-weight: 700; color: #333; line-height: 4.0mm; }
.ginstr { position: absolute; font-size: 7pt; color: #333; line-height: 2.9mm; }
.glegend { position: absolute; font-size: 6.8pt; color: #333; line-height: 3.0mm; }
.gcolno { position: absolute; width: 6mm; margin-left: -3mm; text-align: center;
  font-size: 6.4pt; color: #333; font-weight: 600; line-height: 2.4mm; }
.gcolline { display: none; }  /* 去掉分组列号下划线 */

/* ========== 题目 ========== */
.qn { position: absolute; display: flex; align-items: center; justify-content: center;
  font-size: 7.2pt; font-weight: 600; color: #333; line-height: 1;
  border: 0.2mm solid #999; border-radius: 1.0mm; }   /* 只保留细边框，无底 */
.qt { position: absolute; font-size: 8pt; color: #111; line-height: 3.55mm; overflow: hidden;
  word-break: break-all; }
.bp { display: none; }  /* 去掉涂圈区浅蓝底 */
.b { position: absolute; border: 0.24mm solid #333; border-radius: 50%; background: #fff;
  display: flex; align-items: center; justify-content: center; }
.b i { font-style: normal; font-family: Arial, sans-serif; line-height: 1; }
.b.filled { background: #111; border-color: #111; }

/* 页脚 */
.hline { position: absolute; left: 12mm; width: 186mm; height: 0.2mm; background: #aaa; }
.foot { position: absolute; left: 24mm; font-size: 6.4pt; color: #555; }

@media print {
  html, body { background: #fff; margin: 0; }
  .toolbar { display: none !important; }
  #pages > .sheet { page-break-after: always; break-after: page; margin: 0 !important;
    box-shadow: none !important; }
  #pages > .sheet:last-child { page-break-after: auto; break-after: auto; }
  * { -webkit-print-color-adjust: exact; print-color-adjust: exact; }
}
"""

JS = """
function doPrint(){ window.print(); }
"""


def build_html(layout):
    m = layout["meta"]
    pages = layout["pages"]
    total_pages = len(pages)
    copies = max(1, int(m["copies"]))
    start = int(m["start_id"])

    option_counts = sorted({q["n"] for p in pages for q in p["questions"]})
    info_n = len(m.get("info_fields") or [])
    ho_n = len(m.get("head_options") or [])

    parts = ['<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">',
             '<title>%s</title><style>%s</style></head><body>' % (esc(m["title"]), CSS)]
    parts.append('<div class="toolbar"><h1>%s</h1>' % esc(m["title"] or "答题卡"))
    parts.append('<span class="info">%d 题 · 选项数 %s · 每份 %d 页 · 共 %d 份</span>'
                 % (m["total_questions"], "/".join(str(n) for n in option_counts),
                    total_pages, copies))
    parts.append('<button onclick="doPrint()">打印全部答题卡</button>')
    parts.append('<span class="tips">打印设置：A4纸 / 缩放100% / 页边距"无" / 勾选"背景图形"。'
                 '流程：改"题目.txt"→重新生成→打印→被试涂写→照片放入"图片"文件夹→双击"运行识别.bat"。</span></div>')
    parts.append('<div id="pages">')
    for c in range(copies):
        sid_value = start + c
        for page_idx, p in enumerate(pages):
            parts.append(sheet_html(layout, p, page_idx + 1, sid_value, copies, total_pages))
    parts.append("</div><script>%s</script></body></html>" % JS)
    return "\n".join(parts)


def main():
    src = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_SRC
    if not os.path.exists(src):
        print("找不到题目文件：%s" % src)
        sys.exit(1)
    with open(src, "r", encoding="utf-8-sig") as f:
        text = f.read()

    cfg, items = L.parse_questionnaire(text)
    layout = L.build_layout(cfg, items)
    layout["meta"]["id_note"] = cfg.get("id_note", "")
    layout["meta"]["copies"] = int(cfg["copies"])

    with open(LAYOUT_PATH, "w", encoding="utf-8") as f:
        json.dump(layout, f, ensure_ascii=False, indent=1)
    with open(HTML_PATH, "w", encoding="utf-8") as f:
        f.write(build_html(layout))

    m = layout["meta"]
    print("题目：%d 道" % m["total_questions"])
    print("每份：%d 页，栏数：%d" % (m["pages_per_copy"], len(layout["columns"])))
    option_counts = sorted({q["n"] for p in layout["pages"] for q in p["questions"]})
    print("选项数：%s" % "/".join(str(n) for n in option_counts))
    print("分组数：%d" % len(m.get("groups", [])))
    for g in m.get("groups", []):
        print("  - %s（%d 点）" % (g["name"], g.get("options", 0)))
    print("已生成：%s" % HTML_PATH)
    print("已生成：%s" % LAYOUT_PATH)


if __name__ == "__main__":
    main()
