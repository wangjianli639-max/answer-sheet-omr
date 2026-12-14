# -*- coding: utf-8 -*-
"""诊断 PDF 页数与尺寸，并打印 layout 概况。用法: python check_pdf.py [xxx.pdf]"""
import json, os, sys
try:
    import pymupdf as fitz
except ImportError:
    import fitz

pdf_path = sys.argv[1] if len(sys.argv) > 1 else os.path.join("examples", "sample.pdf")
doc = fitz.open(pdf_path)
print(f"PDF 共 {len(doc)} 页")
for i in range(len(doc)):
    page = doc[i]
    w, h = page.rect.width, page.rect.height
    aspect = h / w
    print(f"  第{i+1}页: {w:.0f}x{h:.0f} pt ({w/72:.1f}x{h/72:.1f} inch), aspect={aspect:.2f} (A4应为{297/210:.2f})")
doc.close()

lp = "layout.json"
if os.path.exists(lp):
    with open(lp, encoding='utf-8') as f:
        layout = json.load(f)
    m = layout['meta']
    print(f'\nlayout: pages_per_copy={m["pages_per_copy"]}, total_questions={m["total_questions"]}')
    print(f"  pages: {len(layout['pages'])} 张")
    for p in layout['pages']:
        print(f'  第{p["page"]}页: {len(p["questions"])}题')
