# -*- coding: utf-8 -*-
"""答题卡识别：手机照片 → Excel 汇总。

用法：
    python 识别.py                       # 读取「图片」文件夹，输出到「输出」
    python 识别.py --input 照片 --out 结果
"""

import argparse
import csv
import glob
import json
import math
import os
import re
import sys
import traceback

import cv2
import numpy as np
from PIL import Image, ImageOps

try:                     # PyMuPDF 新版模块名；旧版只有 fitz
    import pymupdf as fitz
except ImportError:
    import fitz

HERE = os.path.dirname(os.path.abspath(__file__))
DPI_REF = 300
MM2PX = DPI_REF / 25.4

IMG_EXT = (".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff", ".webp")
PDF_EXT = (".pdf",)


class SheetError(Exception):
    pass


# ---------------------------------------------------------------- 图像读取

def load_image(path):
    try:
        im = Image.open(path)
        im = ImageOps.exif_transpose(im)
        if im.mode != "RGB":
            im = im.convert("RGB")
        arr = np.array(im)
    except Exception as e:
        raise SheetError("图片无法打开：%s" % e)
    bgr = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
    return bgr


def order_quad(pts):
    """按绕中心的极角排序，并从左上角开始，得到 左上/右上/右下/左下。"""
    pts = np.array(pts, dtype=np.float32)
    c = pts.mean(axis=0)
    ang = np.arctan2(pts[:, 1] - c[1], pts[:, 0] - c[0])
    p = pts[np.argsort(ang)]
    start = int(np.argmin(p[:, 0] + p[:, 1]))
    p = np.roll(p, -start, axis=0)
    v1 = p[1] - p[0]
    v2 = p[2] - p[0]
    if v1[0] * v2[1] - v1[1] * v2[0] < 0:
        p = p[[0, 3, 2, 1]]
    return p


def quad_is_rect_like(pts, lo=55.0, hi=125.0):
    """四个内角都要接近直角，防止把页面中间的深色块误当成角标。"""
    for i in range(4):
        a, b, c = pts[(i - 1) % 4], pts[i], pts[(i + 1) % 4]
        v1 = a - b
        v2 = c - b
        n1, n2 = np.linalg.norm(v1), np.linalg.norm(v2)
        if n1 < 1e-6 or n2 < 1e-6:
            return False
        cosang = float(np.dot(v1, v2) / (n1 * n2))
        ang = math.degrees(math.acos(max(-1.0, min(1.0, cosang))))
        if not (lo <= ang <= hi):
            return False
    return True


def flat_light(gray):
    """用大尺度背景估计去掉阴影/光照渐变，让黑色方块在局部仍然最黑。"""
    h, w = gray.shape
    small = cv2.resize(gray, (max(8, w // 8), max(8, h // 8)), interpolation=cv2.INTER_AREA)
    k = cv2.getStructuringElement(cv2.MORPH_CLOSE, (11, 11))
    bg = cv2.morphologyEx(small, cv2.MORPH_CLOSE, k)
    bg = cv2.GaussianBlur(bg, (0, 0), 4)
    bg = cv2.resize(bg, (w, h), interpolation=cv2.INTER_LINEAR)
    norm = gray.astype(np.float32) / np.maximum(bg.astype(np.float32), 1.0) * 200.0
    return np.clip(norm, 0, 255).astype(np.uint8)


def _find_corner_marker(gray, corner, region=0.16):
    """在纸张四角的小区域里找黑色角标（返回 (cx, cy, area, size)）。

    只在紧贴纸边的一小块区域里找，避开标题文字；
    局部 Otsu + 闭运算，兼容被打成条纹/轻微压扁的角标。
    """
    h, w = gray.shape
    rw, rh = int(w * region), int(h * region)
    x0 = 0 if corner in ("tl", "bl") else w - rw
    y0 = 0 if corner in ("tl", "tr") else h - rh
    roi = gray[y0:y0 + rh, x0:x0 + rw]
    if roi.size == 0:
        return None
    _, bw = cv2.threshold(roi, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    bw = cv2.morphologyEx(bw, cv2.MORPH_CLOSE,
                          cv2.getStructuringElement(cv2.MORPH_RECT, (13, 13)))
    cnts, _ = cv2.findContours(bw, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    # 该角的顶点（用于算距离）；角标一定最贴近纸角，按距离优先选，避免选到标题文字
    px = 0.0 if corner in ("tl", "bl") else float(w)
    py = 0.0 if corner in ("tl", "tr") else float(h)
    best = None
    for c in cnts:
        a = cv2.contourArea(c)
        if a < 100:
            continue
        x, y, ww, hh = cv2.boundingRect(c)
        if ww < 8 or hh < 8:
            continue
        ar = ww / float(hh)
        if ar < 0.40 or ar > 3.0:
            continue
        if a / float(ww * hh) < 0.40:
            continue
        cx, cy = x0 + x + ww / 2.0, y0 + y + hh / 2.0
        dist = ((cx - px) ** 2 + (cy - py) ** 2) ** 0.5
        key = (round(dist / 8.0), -a)
        if best is None or key < best[0]:
            best = (key, (cx, cy, a, max(ww, hh)))
    return best[1] if best else None


def detect_markers(img, min_cands=6):
    """尽量多地检测黑色方块候选（可多可少），返回候选列表 [(cx, cy, area, size), ...]。

    不再强求恰好四角矩形，交给后面的 RANSAC 去选。
    """
    h, w = img.shape[:2]
    f = 1.0
    if max(h, w) > 1000:
        f = 1000.0 / max(h, w)
    small = cv2.resize(img, None, fx=f, fy=f, interpolation=cv2.INTER_AREA)
    g = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    g = cv2.GaussianBlur(g, (5, 5), 0)
    g = flat_light(g)
    _, bw = cv2.threshold(g, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    # 有些扫描件/打印件的黑色方块会呈现横向条带（缺墨、压缩伪影），
    # 先做闭运算把条带合并成实心块，否则会被下面的形状过滤掉。
    bw = cv2.morphologyEx(bw, cv2.MORPH_CLOSE,
                          cv2.getStructuringElement(cv2.MORPH_RECT, (7, 7)))
    cnts, _ = cv2.findContours(bw, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    area_img = small.shape[0] * small.shape[1]

    cands = []
    for c in cnts:
        a = cv2.contourArea(c)
        # 角标占纸面积 0.03% ~ 3% 都有可能（大方块远，小方块近）
        # 上限收紧到 1.2%：再大基本是大段文字被闭运算连成的块，不是角标
        if a < 0.0001 * area_img or a > 0.012 * area_img:
            continue
        x, y, ww, hh = cv2.boundingRect(c)
        if ww < 8 or hh < 8:
            continue
        ar = ww / float(hh)
        if ar < 0.55 or ar > 1.85:
            continue
        extent = a / float(ww * hh)
        if extent < 0.30:
            continue
        hull = cv2.convexHull(c)
        ha = cv2.contourArea(hull)
        if ha <= 0 or a / ha < 0.45:
            continue
        cands.append((x + ww / 2.0, y + hh / 2.0, a, max(ww, hh)))

    if len(cands) < 4:
        raise SheetError("只找到 %d 个候选角标，请把黑色方块拍全" % len(cands))

    # 按面积从大到小，前 20 个足够覆盖所有 marker
    cands.sort(key=lambda t: -t[2])
    cands = cands[:20]

    # ---- 角标优先：纸张四角附近必定有角标，单独在四角区域里找一次 ----
    # 扫描件可能整页旋转、黑块被打成条纹，通用检测容易漏掉，
    # 但角标一定靠近图像四角，按区域找最稳。
    corner_pts = []
    for corner in ("tl", "tr", "br", "bl"):
        p = _find_corner_marker(g, corner)
        if p is not None:
            corner_pts.append(p)
    if len(corner_pts) == 4:
        lim = 0.05 * max(small.shape[:2])
        def _too_close(c):
            return any((c[0] - p[0]) ** 2 + (c[1] - p[1]) ** 2 < lim * lim for p in corner_pts)
        cands = corner_pts + [c for c in cands if not _too_close(c)]

    # 归一化到原始分辨率
    if f != 1.0:
        cands = [(c[0] / f, c[1] / f, c[2], c[3] / f) for c in cands]

    return cands


def _match_markers(cands, layout_markers):
    """把检测到的候选点去匹配 layout 定义的 marker 位置。

    策略简化：top-4 面积候选排好序后**直接**跟 layout[:4]（四角）一一对应。
    这 4 对是最稳的角标（面积最大、最清晰），不再做二次就近匹配。
    如果 layout 有更多 marker（边中点），尝试让其他候选点就近匹配。
    """
    if len(cands) < 4:
        return []

    tgt = np.array([[m["x"] * MM2PX, m["y"] * MM2PX] for m in layout_markers], dtype=np.float64)
    img_pts = np.array([c[:2] for c in cands], dtype=np.float64)

    # ---- 阶段 1：top-4 → layout[:4] 固定 4 对（排好序） ----
    quad4 = img_pts[:4].astype(np.float32)
    ordered = order_quad(quad4)   # 左上/右上/右下/左下

    # 反查：ordered[i] 是从 quad4 哪个来的
    fixed_pairs = []
    for oi in range(4):
        best_k = 0
        best_d = float("inf")
        for k in range(4):
            d = float(np.linalg.norm(ordered[oi] - quad4[k]))
            if d < best_d:
                best_d = d
                best_k = k
        fixed_pairs.append((best_k, oi, img_pts[best_k], tgt[oi]))

    matches = list(fixed_pairs)

    # ---- 阶段 2：边中点候选（如果 layout 有 >4 个 marker） ----
    if len(layout_markers) > 4 and len(cands) > 4:
        H1, _ = cv2.findHomography(ordered, tgt[:4].astype(np.float32), 0)
        if H1 is not None:
            H1f = H1.astype(np.float64)
            ones = np.ones((img_pts.shape[0], 1), dtype=np.float64)
            src_hom = np.hstack([img_pts, ones]).T
            projected = (H1f @ src_hom).T
            projected = projected[:, :2] / np.maximum(projected[:, 2:3], 1e-9)

            used_cand = {p[0] for p in fixed_pairs}
            used_tgt = set(range(4))

            for ti in range(4, len(tgt)):
                best_ci = -1
                best_d = float("inf")
                for ci in range(len(projected)):
                    if ci in used_cand:
                        continue
                    d = float(np.linalg.norm(projected[ci] - tgt[ti]))
                    if d < best_d:
                        best_d = d
                        best_ci = ci
                if best_ci >= 0 and best_d < 200:  # 严格阈值
                    used_cand.add(best_ci)
                    used_tgt.add(ti)
                    matches.append((best_ci, ti, img_pts[best_ci], tgt[ti]))

    return matches


def fit_homography(cands, layout_markers, img=None):
    """从候选 marker 点里鲁棒拟合透视变换矩阵 H（RANSAC）。

    可选 img 参数用于精修：先用粗估 H 把 layout 角标投回原图，
    在附近小窗口内用轮廓矩心精修角点中心，再重新拟合。
    返回 (H, mask, matches)。
    """
    matches = _match_markers(cands, layout_markers)
    if len(matches) < 4:
        raise SheetError("匹配到的角标不足 4 个（只有 %d），请把黑色方块拍全" % len(matches))

    # 贴边（离图像边缘过近）的角标多半被裁掉了一半，用它的重心会把透视矩阵拉偏，
    # 因此只要能剩 4 个以上的点，就把贴边的点剔除掉。
    if img is not None:
        hh, ww = img.shape[:2]
        lim = 0.018 * min(hh, ww)
        kept = [m for m in matches
                if not (m[2][0] < lim or m[2][1] < lim
                        or m[2][0] > ww - lim or m[2][1] > hh - lim)]
        if len(kept) >= 4:
            matches = kept

    # 分离 4 角（marker 0-3）与边中点（marker 4+）。
    # 4 角是定位的基础，必须优先保证；边中点只做辅助，
    # 且要过滤掉误匹配的内容黑块（否则会把 H 拉偏）。
    corner_m = [m for m in matches if m[1] < 4]
    edge_m = [m for m in matches if m[1] >= 4]
    if len(corner_m) < 4:
        # 角不足 4 个：退回全部点，保持旧行为
        corner_m = list(matches)
        edge_m = []

    cs = np.array([[m[2]] for m in corner_m], dtype=np.float32)   # 4 角源点
    ct = np.array([[m[3]] for m in corner_m], dtype=np.float32)   # 4 角目标

    # ---- 1) 只用 4 角做基础拟合（角标最可靠，不受边中点误匹配影响）----
    H_base, _ = cv2.findHomography(cs, ct, 0)
    if H_base is None:
        raise SheetError("角标拟合失败")

    corner_src_final = cs.reshape(-1, 2)

    # ---- 2) 用基础 H 把 layout 角标投回原图，附近窗口精修角点中心 ----
    if img is not None and len(corner_m) == 4:
        H_inv = np.linalg.inv(H_base).astype(np.float64)
        tgt_hom = np.hstack([ct[:, 0, :].astype(np.float64), np.ones((4, 1))])
        proj = (H_inv @ tgt_hom.T).T
        proj_back = proj[:, :2] / np.maximum(proj[:, 2:3], 1e-9)

        sides = [np.linalg.norm(proj_back[i] - proj_back[j])
                 for i in range(4) for j in range(i + 1, 4)]
        # 取 4 条边长（最短的四个）估算，抗极端透视
        mean_side = float(np.mean(sorted(sides)[:4]))
        refine_radius = max(0.06 * mean_side, 12.0)

        refined = refine_markers(img, proj_back.astype(np.float32), radius=refine_radius)
        H_base_ref, _ = cv2.findHomography(refined.astype(np.float32), ct, 0)
        if H_base_ref is not None:
            H_base = H_base_ref
            corner_src_final = refined.astype(np.float32)

    # ---- 3) 边中点：只保留与基础 H 投影误差小的（真实匹配）----
    kept_edge = []
    for m in edge_m:
        p = np.array([m[2][0], m[2][1], 1.0], dtype=np.float64)
        q = H_base.astype(np.float64) @ p
        if abs(q[2]) < 1e-9:
            continue
        qx, qy = q[0] / q[2], q[1] / q[2]
        err = math.hypot(qx - m[3][0], qy - m[3][1])
        if err < 50.0:   # 约 4mm，超过即为内容黑块误匹配
            kept_edge.append(m)

    # ---- 4) 合格边中点 >= 2 时才参与最终 RANSAC，否则直接用 4 角 H ----
    if len(kept_edge) >= 2:
        src_all = np.vstack([corner_src_final.reshape(-1, 1, 2),
                             np.array([[m[2]] for m in kept_edge], dtype=np.float32)])
        dst_all = np.vstack([ct,
                             np.array([[m[3]] for m in kept_edge], dtype=np.float32)])
        H, mask = cv2.findHomography(src_all, dst_all, cv2.RANSAC, ransacReprojThreshold=12.0)
        if H is not None and (mask is None or int(mask.sum()) >= 4):
            all_m = list(corner_m) + list(kept_edge)
            if mask is None:
                mask = np.ones((len(all_m), 1), dtype=np.uint8)
            return H, mask, all_m
        # RANSAC 失败则回退到 4 角基础 H

    # ---- 最终：以 4 角基础 H 为准（角度精确、稳定）----
    inl = np.ones((len(corner_m), 1), dtype=np.uint8)
    return H_base, inl, list(corner_m)


def refine_markers(img, pts, radius=None):
    """在原始分辨率下重新计算每个角标中心，提高透视校正精度。"""
    h, w = img.shape[:2]
    out = []
    for p in pts:
        cx, cy = float(p[0]), float(p[1])
        r = int(radius) if radius else max(14, int(min(h, w) * 0.02))
        r = max(10, min(r, int(min(h, w) * 0.08)))
        x0, y0 = int(max(0, cx - r)), int(max(0, cy - r))
        x1, y1 = int(min(w, cx + r)), int(min(h, cy + r))
        roi = img[y0:y1, x0:x1]
        if roi.size == 0:
            out.append([cx, cy])
            continue
        g = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
        _, bw = cv2.threshold(g, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
        cnts, _ = cv2.findContours(bw, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if not cnts:
            out.append([cx, cy])
            continue
        c = max(cnts, key=cv2.contourArea)
        m = cv2.moments(c)
        if m["m00"] <= 0:
            out.append([cx, cy])
            continue
        out.append([x0 + m["m10"] / m["m00"], y0 + m["m01"] / m["m00"]])
    return np.array(out, dtype=np.float32)


def _marker_darkness(gray, layout):
    """8 个角标位置的平均「暗像素占比」（0~1，越大越黑）。

    不用平均灰度：有的扫描件角标被打成条纹，整块平均偏白，
    但暗像素占比仍明显高于白纸，更适合判断朝向/是否定位成功。
    """
    vals = []
    for mk in layout["markers"]:
        x, y = int(round(mk["x"] * MM2PX)), int(round(mk["y"] * MM2PX))
        rr = max(2, int(mk["size"] * 0.30 * MM2PX))
        patch = gray[max(0, y - rr):y + rr, max(0, x - rr):x + rr]
        if patch.size == 0:
            continue
        vals.append(float((patch < 128).mean()))
    return float(np.mean(vals)) if vals else 0.0


def warp_sheet(img, layout, cands=None, pts=None, page=None):
    """透视校正：把照片 warp 成标准 A4，返回 (warped_bgr, gray, H)。

    优先走多点 RANSAC 路线（传 cands），兼容旧的 4 点路线（传 pts）。
    扫描时纸张可能被放横/放倒，这里会枚举 4 种朝向自动摆正：
    先用角标黑度打分；若角标被打印成条纹导致打分不可靠，
    再看哪种朝向能识别出更多道题（传 page 时启用）。
    """
    pw, ph = layout["paper_mm"]
    cw, ch = int(round(pw * MM2PX)), int(round(ph * MM2PX))
    tgt4 = np.array([[mk["x"] * MM2PX, mk["y"] * MM2PX] for mk in layout["markers"][:4]],
                    dtype=np.float32)

    if cands is not None:
        H, mask, matches = fit_homography(cands, layout["markers"], img=img)
        # 用 H 反投影得到 4 个真实角标位置（顺序无关，后面统一排序）
        try:
            H_inv = np.linalg.inv(H.astype(np.float64))
            th = np.hstack([tgt4.astype(np.float64), np.ones((4, 1))])
            pr = (H_inv @ th.T).T
            src4 = pr[:, :2] / np.maximum(pr[:, 2:3], 1e-9)
            src4 = order_quad(src4.astype(np.float32))
        except Exception:
            pts_fb = [m[2] for m in matches if m[1] < 4]
            if len(pts_fb) == 4:
                src4 = order_quad(np.array(pts_fb, dtype=np.float32))
            else:
                src4 = None
        if src4 is None:
            M = H
    elif pts is not None:
        src4 = order_quad(np.asarray(pts, dtype=np.float32))
    else:
        raise SheetError("warp_sheet 需要 cands 或 pts 之一")

    if src4 is not None:
        # 枚举 4 种「图像四角 ↔ 版式四角」对应方式
        trials = []
        for s in range(4):
            src = np.roll(src4, -s, axis=0).astype(np.float32)
            if abs(cv2.contourArea(src.reshape(-1, 1, 2))) < 1.0:
                continue
            M_try = cv2.getPerspectiveTransform(src, tgt4)
            w_try = cv2.warpPerspective(img, M_try, (cw, ch), flags=cv2.INTER_LINEAR,
                                        borderMode=cv2.BORDER_CONSTANT, borderValue=(255, 255, 255))
            g_try = cv2.cvtColor(w_try, cv2.COLOR_BGR2GRAY)
            del w_try
            trials.append([_marker_darkness(g_try, layout), M_try, g_try])
        if not trials:
            raise SheetError("角标拟合失败")
        trials.sort(key=lambda t: -t[0])
        best = trials[0]

        # 角标本身不够黑（条纹角标/打印缺墨）时，角标打分不可靠，
        # 改用「哪种朝向能识别出更多道题」来定朝向
        if page is not None and len(trials) > 1 and trials[0][0] < 0.60:
            best_fill = -1
            for sc, M_try, g_try in trials:
                ans = read_answers(illumination_normalized(g_try), page)
                filled = sum(1 for v in ans.values() if v[0] is not None)
                if filled > best_fill:
                    best_fill, best = filled, [sc, M_try, g_try]
        M = best[1]
        del trials

    warped = cv2.warpPerspective(img, M, (cw, ch), flags=cv2.INTER_CUBIC,
                                borderMode=cv2.BORDER_CONSTANT, borderValue=(255, 255, 255))
    gray = cv2.cvtColor(warped, cv2.COLOR_BGR2GRAY)

    # 校验：warp 后 8 个角标位置应该整体偏黑（用暗像素占比，兼容条纹角标）
    score = _marker_darkness(gray, layout)
    if score < 0.15:
        raise SheetError("角标不清晰（黑度 %.2f），照片模糊或严重倾斜" % score)

    return warped, gray, M


# ---------------------------------------------------------------- 光照与取样

def illumination_normalized(gray):
    h, w = gray.shape
    small = cv2.resize(gray, (max(8, w // 8), max(8, h // 8)), interpolation=cv2.INTER_AREA)
    k = cv2.getStructuringElement(cv2.MORPH_RECT, (15, 15))
    bg_small = cv2.morphologyEx(small, cv2.MORPH_CLOSE, k)
    bg_small = cv2.GaussianBlur(bg_small, (0, 0), 6)
    bg = cv2.resize(bg_small, (w, h), interpolation=cv2.INTER_LINEAR)
    ink = bg.astype(np.float32) - gray.astype(np.float32)
    return np.clip(ink, 0, 255)


_MASK_CACHE = {}


def disk_mask(rr):
    rr = int(rr)
    if rr not in _MASK_CACHE:
        d = 2 * rr + 1
        m = np.zeros((d, d), dtype=np.uint8)
        cv2.circle(m, (rr, rr), rr, 1, -1)
        _MASK_CACHE[rr] = m
    return _MASK_CACHE[rr]


def sample(ink, x_mm, y_mm, r_mm, shrink=0.62):
    """采样圆圈内部的墨迹强度。

    只取圆内（不含印刷圆圈的黑边框）：用中位数而不是"最黑的 15%"。
    以前用大半径 + top15%，边框像素会占满 top15%，导致空白圈和涂黑圈
    的分数都是 230 左右、几乎分不开（浅涂就直接识别失败）。
    圈内中位数下：空白圈≈0~5，涂黑圈≈140~220，区分非常明显。
    """
    cx, cy = x_mm * MM2PX, y_mm * MM2PX
    rr = max(2, int(round(r_mm * MM2PX * shrink)))
    x0, y0 = int(round(cx)) - rr, int(round(cy)) - rr
    d = 2 * rr + 1
    h, w = ink.shape
    if x0 < 0 or y0 < 0 or x0 + d > w or y0 + d > h:
        return 0.0
    roi = ink[y0:y0 + d, x0:x0 + d]
    mask = disk_mask(rr)
    masked = roi[mask > 0]
    if masked.size == 0:
        return 0.0
    return float(np.median(masked))


def otsu(values):
    if not values:
        return 255.0
    v = np.clip(np.array(values), 0, 255).astype(np.uint8).reshape(-1, 1)
    t, _ = cv2.threshold(v, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    return float(t)


# ---------------------------------------------------------------- 识别

def read_page_marker(ink, page_layout):
    scores = [sample(ink, s["x"], s["y"], s["r"], 0.7) for s in page_layout["page_marker"]]
    order = int(np.argmax(scores))
    best = scores[order]
    second = sorted(scores)[-2] if len(scores) > 1 else 0
    if best >= 60 and best - second >= 22:
        return order + 1
    return None


def read_id(ink, layout):
    if not layout["id"]["enabled"] or not layout["id"]["cells"]:
        return None, []
    digits = []
    bad = 0
    for cells in layout["id"]["cells"]:
        scores = [sample(ink, c["x"], c["y"], c["r"]) for c in cells]
        row_med = float(np.median(scores))
        order = int(np.argmax(scores))
        best = scores[order]
        second = sorted(scores)[-2]
        gap = best - second
        is_filled = gap >= 25.0 and best >= 30.0
        if is_filled:
            digits.append(str(cells[order]["value"]))
        else:
            digits.append("?")
            bad += 1
    return "".join(digits), bad


def _px(cal, x, y):
    """按校准参数把版式坐标 (mm) 换算成这张扫描件上的真实坐标。"""
    if not cal:
        return x, y
    sx, ox, sy, oy = cal
    return sx * x + ox, sy * y + oy


def _box_dark(ink, x_mm, y_mm, half_mm):
    """快速取一小块区域的墨迹均值（用于校准搜索，不做精细采样）。"""
    M = MM2PX
    rr = max(2, int(half_mm * M))
    cx, cy = int(x_mm * M), int(y_mm * M)
    h, w = ink.shape
    x0, y0 = max(0, cx - rr), max(0, cy - rr)
    x1, y1 = min(w, cx + rr), min(h, cy + rr)
    if x1 <= x0 or y1 <= y0:
        return 0.0
    return float(ink[y0:y1, x0:x1].mean())


def _sample_px(img, x_px, y_px, r_px):
    """按像素坐标采样圆内中位数（用于缩小图上的快速搜索）。"""
    rr = max(2, int(round(r_px)))
    x0, y0 = int(round(x_px)) - rr, int(round(y_px)) - rr
    d = 2 * rr + 1
    h, w = img.shape
    if x0 < 0 or y0 < 0 or x0 + d > w or y0 + d > h:
        return 0.0
    roi = img[y0:y0 + d, x0:x0 + d]
    mask = disk_mask(rr)
    v = roi[mask > 0]
    return float(np.median(v)) if v.size else 0.0


def _calibrate_grid(ink, page):
    """用页面上的涂点自动校准这一页的坐标（比例 + 整体偏移）。

    不同班级的卷子打印/扫描的缩放和偏移不一致，若直接按版式坐标采样，
    整片题都会采到空白。这里在 1/4 缩小的墨迹图上搜索
    (比例, 水平偏移, 垂直偏移)，让「每题最黑的那个圈」整体最黑，
    也就是最贴合真实涂点。返回 (sx, ox, sy, oy)；没有明显改善则返回 None。
    """
    M = MM2PX
    qs = [q for q in page["questions"] if q.get("bubbles")]
    if len(qs) < 6:
        return None
    f = 0.22
    small = cv2.resize(ink, None, fx=f, fy=f, interpolation=cv2.INTER_AREA)
    probe = qs[::max(1, len(qs) // 8)]

    def _score(sy, dx, dy):
        s = 0.0
        for q in probe:
            best = 0.0
            for b in q["bubbles"][:3]:
                v = _sample_px(small, (b["x"] + dx) * M * f,
                               (sy * b["y"] + dy) * M * f, b["r"] * M * f * 0.62)
                if v > best:
                    best = v
            s += best
        return s

    base = _score(1.0, 0.0, 0.0)
    # 粗搜：收集若干候选（不同偏移/比例），再用完整题目复核，避免被局部最优骗到。
    # 搜索范围收窄：题目上方的 "1 2 3 4 5" 数字行也很黑（约在气泡上方 9mm），
    # 纵向放宽会被它吸引，所以 dy 限制在 ±5mm。
    cands = []
    for sy in np.arange(0.97, 1.0301, 0.015):
        for dx in np.arange(-7.0, 7.01, 2.0):
            for dy in np.arange(-5.0, 5.01, 1.0):
                cands.append((_score(sy, dx, dy), float(sy), float(dx), float(dy)))
    cands.sort(key=lambda t: -t[0])
    picked = []
    for c in cands:
        if all(abs(c[1] - p[1]) > 0.012 or abs(c[2] - p[2]) > 3.0 or abs(c[3] - p[3]) > 2.0
               for p in picked):
            picked.append(c)
        if len(picked) >= 6:
            break

    base_marks = _marks_total(ink, page, None)
    best = None
    for _, sy, dx, dy in picked:
        cal = (sy, dx, sy, dy)   # (sx, ox, sy, oy)：x 方向按同比例缩放
        m = _marks_total(ink, page, cal)
        if best is None or m > best[0]:
            best = (m, cal)
    if best is None or best[0] < base_marks * 1.15:
        return None   # 本来就对齐，不要乱动
    cal = best[1]
    if abs(cal[2] - 1.0) > 0.06 or abs(cal[1]) > 9.0 or abs(cal[3]) > 6.0:
        return None
    return cal


def _marks_total(ink, page, cal):
    """所有题「本行最黑那个圈」的分数之和——用来判断某种对齐方式是否更贴合涂点。"""
    total = 0.0
    for q in page["questions"]:
        best = 0.0
        for b in q["bubbles"]:
            bx, by = _px(cal, b["x"], b["y"])
            v = sample(ink, bx, by, b["r"])
            if v > best:
                best = v
        total += best
    return total


def _local_offsets(ink, page, cal=None):
    """逐行、逐列估计残余偏移（打印/扫描不是完全均匀的）。

    同一页里有的列整体偏右、有的行整体偏下，单一全局平移修不了。
    这里：
      1) 每道题在纵向 ±4mm 内找让本行涂点最黑的位置 → 行偏移 dy；
      2) 每一列在横向 ±3mm 内找让整列涂点最黑的位置 → 列偏移 dx。
    返回 {题号: (dx, dy)}。
    """
    offs = {}
    qs = [q for q in page["questions"] if q.get("bubbles")]
    if not qs:
        return offs

    def _scores(q, dx, dy):
        out = []
        for b in q["bubbles"]:
            bx, by = _px(cal, b["x"], b["y"])
            out.append(sample(ink, bx + dx, by + dy, b["r"]))
        return out

    # 1) 行偏移：先逐行粗估（±5mm），再沿页面纵向做稳健直线拟合。
    #    偏移通常随页面从上到下平滑变化，拟合能纠正个别被标题文字骗到的行。
    raw = []
    for q in qs:
        base = max(_scores(q, 0.0, 0.0))
        best = (base, 0.0)
        for dy in (-5.0, -4.0, -3.0, -2.0, -1.0, 1.0, 2.0, 3.0, 4.0, 5.0):
            s = max(_scores(q, 0.0, dy))
            if s > best[0] + 25.0:
                best = (s, dy)
        raw.append((q, float(q["bubbles"][0]["y"]), float(np.clip(best[1], -2.5, 2.5))))

    ys = np.array([r[1] for r in raw])
    ds = np.array([r[2] for r in raw])
    a, b = 0.0, float(np.median(ds))
    if len(ys) >= 6 and np.ptp(ds) > 0.1:
        A = np.vstack([ys, np.ones_like(ys)]).T
        coef, *_ = np.linalg.lstsq(A, ds, rcond=None)
        for _ in range(3):
            res = ds - A @ coef
            keep = np.abs(res - np.median(res)) < 2.0
            if keep.sum() < 6:
                break
            coef, *_ = np.linalg.lstsq(A[keep], ds[keep], rcond=None)
        a, b = float(coef[0]), float(coef[1])

    dy_map = {}
    for q, y, _ in raw:
        dy_map[q["index"]] = float(np.clip(a * y + b, -2.5, 2.5))

    # 2) 列分组 + 列偏移
    cols = []
    for q in sorted(qs, key=lambda q: q["bubbles"][0]["x"]):
        x0 = min(b["x"] for b in q["bubbles"]) - 2.0
        x1 = max(b["x"] for b in q["bubbles"]) + 2.0
        for c in cols:
            if not (x1 < c["x0"] or x0 > c["x1"]):
                c["x0"] = min(c["x0"], x0)
                c["x1"] = max(c["x1"], x1)
                c["qs"].append(q)
                break
        else:
            cols.append(dict(x0=x0, x1=x1, qs=[q]))

    for c in cols:
        base_sum = 0.0
        for q in c["qs"]:
            dy = dy_map.get(q["index"], 0.0)
            base_sum += max(_scores(q, 0.0, dy))
        best = (base_sum, 0.0)
        for dx in (-2.5, -1.5, -0.5, 0.5, 1.5, 2.5):
            s = 0.0
            for q in c["qs"]:
                dy = dy_map.get(q["index"], 0.0)
                s += max(_scores(q, dx, dy))
            if s > best[0] + 1e-9:
                best = (s, dx)
        if best[0] < base_sum * 1.15:
            best = (best[0], 0.0)   # 改善不明显就不平移
        for q in c["qs"]:
            offs[q["index"]] = (best[1], dy_map.get(q["index"], 0.0))
    return offs


def read_answers(ink, page, threshold=None, cal=None, offs=None):
    """返回 {题号: (值或None, 标记, 置信度, 候选)}

    threshold 参数已废弃（保留只是为了兼容旧调用方），
    现在完全依赖行内自适应阈值，对浅涂/整张偏黑的扫描件更鲁棒。
    cal: (sx, ox, sy, oy) 页面整体校准；offs: {题号: (dx, dy)} 逐行逐列微调。
    """
    result = {}
    for q in page["questions"]:
        dxq, dyq = (offs or {}).get(q["index"], (0.0, 0.0))
        # 圈内采样（不含印刷边框），涂黑≈140~220，空白≈0~5
        scores = []
        for b in q["bubbles"]:
            bx, by = _px(cal, b["x"], b["y"])
            scores.append(sample(ink, bx + dxq, by + dyq, b["r"]))

        opts = [b["opt"] for b in q["bubbles"]]
        row_med = float(np.median(scores))
        row_std = float(np.std(scores))
        order = np.argsort(scores)[::-1]
        best = scores[order[0]]
        second = scores[order[1]] if len(scores) > 1 else 0.0
        gap = best - second

        # 核心判断（圈内采样后）：涂黑圈≈140~220，空白圈≈0~5，
        # 因此用「最高分显著高于第二名」判定涂黑；阈值放宽到 25 以容纳浅涂。
        is_filled = gap >= 25.0 and best >= 30.0

        if not is_filled:
            # 有些题学生涂了又划掉/涂了两处，两个圈都很黑，gap 会接近 0。
            # 这种情况不能当成空白丢掉：只要明显有墨，就取最高分并标"多涂"。
            marked = [i for i, s in enumerate(scores) if s >= 30.0]
            if marked and q["multi"]:
                vals = [opts[i] for i in marked]
                result[q["index"]] = (";".join(str(v) for v in vals), "低置信", gap, scores)
            elif marked:
                result[q["index"]] = (opts[int(order[0])], "多涂", gap, scores)
            else:
                result[q["index"]] = (None, "未涂", gap, scores)
            continue

        picked = [int(order[0])]
        # 多涂检测：第二名也明显有墨
        if not q["multi"] and second >= 30.0 and gap < 70.0:
            result[q["index"]] = (opts[int(order[0])], "低置信", gap, scores)
        elif q["multi"]:
            multi_picked = [i for i, s in enumerate(scores) if s >= 30.0]
            if len(multi_picked) > 1:
                vals = [opts[i] for i in multi_picked]
                result[q["index"]] = (";".join(str(v) for v in vals), "", gap, scores)
            else:
                result[q["index"]] = (opts[picked[0]], "", gap, scores)
        else:
            flag = "" if gap >= 70 else "低置信"
            result[q["index"]] = (opts[picked[0]], flag, gap, scores)
    return result


def read_head_options(ink, layout, cal=None):
    """返回 {label: (value 或 None, 标记)}，识别页眉处的头选项涂圈。"""
    result = {}
    for ho in layout.get("head_options", []):
        bubbles = ho.get("bubbles", [])
        if not bubbles:
            result[ho["label"]] = (None, "缺涂")
            continue
        scores = []
        for b in bubbles:
            bx, by = _px(cal, b["x"], b["y"])
            scores.append(sample(ink, bx, by, b["r"]))
        order = np.argsort(scores)[::-1]
        best = scores[order[0]]
        second = scores[order[1]] if len(scores) > 1 else 0.0
        row_med = float(np.median(scores))
        gap = best - second
        is_filled = gap >= 25.0 and best >= 30.0
        if not is_filled:
            if best >= 30.0:
                result[ho["label"]] = (bubbles[int(order[0])]["opt"], "多涂")
            else:
                result[ho["label"]] = (None, "未涂")
        elif second >= 30.0 and gap < 70.0:
            result[ho["label"]] = (bubbles[int(order[0])]["opt"], "低置信")
        else:
            result[ho["label"]] = (bubbles[int(order[0])]["opt"], "" if gap >= 70 else "低置信")
    return result


# ---------------------------------------------------------------- 汇总

def process_image(path, layout):
    img = load_image(path)
    return _process_image_array(img, path, layout, forced_page_no=None)


def _process_image_array(img_rgb, path, layout, forced_page_no=None, tag=None):
    """与 process_image 相同，但直接接受 RGB numpy 图像，不需要页码标识。

    forced_page_no: 如果给定，就用它作为 layout 第几页的模板（跳过页码标识识别）。
                    如果不给（None），仍然尝试识别页码标识。
    """
    # img_rgb 应该是 PIL 风格的 RGB numpy (H, W, 3)
    # OpenCV 需要 BGR
    img = cv2.cvtColor(img_rgb, cv2.COLOR_RGB2BGR) if img_rgb.ndim == 3 else img_rgb
    cands = detect_markers(img)
    page_hint = None
    if forced_page_no is not None and 1 <= int(forced_page_no) <= len(layout["pages"]):
        page_hint = layout["pages"][int(forced_page_no) - 1]
    warped, gray, _ = warp_sheet(img, layout, cands=cands, page=page_hint)
    ink = illumination_normalized(gray)

    if forced_page_no is not None:
        page_no = int(forced_page_no)
        if page_no < 1 or page_no > len(layout["pages"]):
            raise SheetError("forced_page_no=%d 超出 layout 范围（共 %d 页）"
                             % (page_no, len(layout["pages"])))
        paged = layout["pages"][page_no - 1]
    else:
        page_no = None
        paged = None
        for attempt in (0, 1):
            if attempt == 1:
                ink = cv2.rotate(ink, cv2.ROTATE_180)
                warped = cv2.rotate(warped, cv2.ROTATE_180)
            pn = read_page_marker(ink, layout["pages"][0])
            if pn is not None and 1 <= pn <= len(layout["pages"]):
                page_no = pn
                paged = layout["pages"][pn - 1]
                break
        if page_no is None:
            raise SheetError("页码标识无法识别")

    # 整体校准（比例+整体偏移）之后，再做逐行/逐列微调
    cal = _calibrate_grid(ink, paged)
    # 校准后必须能"找到更多涂点"，否则说明校准算错了，退回原始坐标
    if cal is not None and _marks_total(ink, paged, cal) < _marks_total(ink, paged, None) * 1.05:
        cal = None
    offs = _local_offsets(ink, paged, cal)

    # 全局 Otsu 阈值已废弃（行内自适应更鲁棒），保留简单统计供调试
    all_scores = []
    for q in paged["questions"]:
        for b in q["bubbles"]:
            bx, by = _px(cal, b["x"], b["y"])
            all_scores.append(sample(ink, bx, by, b["r"], 0.62))

    answers = read_answers(ink, paged, cal=cal, offs=offs)
    # 学号只在 layout 指定的 page（通常第 1 页）识别一次
    id_page = layout["id"].get("page", 1)
    if forced_page_no is not None and forced_page_no == id_page:
        sid, id_bad = read_id(ink, layout)
    else:
        sid, id_bad = None, 0
    head_opts = read_head_options(ink, layout, cal=cal)
    return dict(path=path, page=page_no, sid=sid, id_bad=id_bad,
                answers=answers, head_opts=head_opts, warped=warped, ink=ink, cal=cal, offs=offs)


def imwrite_unicode(path, img, quality=82):
    ok, buf = cv2.imencode(os.path.splitext(path)[1] or ".jpg", img,
                           [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    if ok:
        with open(path, "wb") as f:
            f.write(buf.tobytes())


def draw_debug(img, page, answers, out_path, cal=None, offs=None):
    vis = img.copy()
    for q in page["questions"]:
        val, flag, margin, scores = answers.get(q["index"], (None, "未涂", 0, []))
        dxq, dyq = (offs or {}).get(q["index"], (0.0, 0.0))
        for b, s in zip(q["bubbles"], scores):
            color = (60, 180, 60)   # 绿圈 = 空圈/未选
            if val is not None and str(b["opt"]) in str(val).split(";"):
                color = (40, 40, 220)   # 红圈 = 已涂
            if flag == "多涂":
                color = (0, 0, 255)
            elif flag:
                color = (0, 160, 255)   # 橙圈 = 低置信
            bx, by = _px(cal, b["x"], b["y"])
            cv2.circle(vis, (int((bx + dxq) * MM2PX), int((by + dyq) * MM2PX)),
                       int(b["r"] * MM2PX * 0.62), color, 2)
    scale = 1200.0 / vis.shape[1]
    if scale < 1:
        vis = cv2.resize(vis, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    imwrite_unicode(out_path, vis)


def write_excel(records, layout, out_xlsx, review_csv):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    n_q = layout["meta"]["total_questions"]
    q_text = {}
    for p in layout["pages"]:
        for q in p["questions"]:
            q_text[q["index"]] = q["text"]

    by_id = {}
    for r in records:
        if r["status"] != "ok":
            continue
        sid = r["sid"] if r["sid"] and "?" not in r["sid"] else None
        if sid is not None:
            key = sid
        elif r.get("_copy_no"):
            # 没编号但知道这是第几份（PDF 自动按顺序分份）
            key = "第%d份" % r["_copy_no"]
        else:
            key = "文件:%s_p%d" % (os.path.basename(r["path"]), r.get("page") or 0)
        by_id.setdefault(key, {})[r["page"]] = r

    wb = Workbook()
    ws = wb.active
    ws.title = "答案"
    info_labels = layout["meta"].get("info_fields") or []
    head_opt_labels = layout["meta"].get("head_options") or []
    n_info = len(info_labels)
    n_head = len(head_opt_labels)
    # 只有启用了学号涂圈才加「识别学号」列，避免和手写填写栏的「学号」重名
    id_on = bool(layout.get("id", {}).get("enabled"))
    n_fixed = 2 if id_on else 1          # 序号（+ 识别学号）
    header = (["序号"] + (["学号"] if id_on else []) + list(info_labels)
              + list(head_opt_labels) + [str(i) for i in range(1, n_q + 1)] + ["需复核", "备注"])
    ws.append(header)
    bold = Font(bold=True)
    grey = PatternFill("solid", fgColor="E8E8E8")
    blue = PatternFill("solid", fgColor="EAF1F9")
    yellow = PatternFill("solid", fgColor="FFF2A8")
    for c in range(1, len(header) + 1):
        cell = ws.cell(row=1, column=c)
        cell.font = bold
        if n_fixed + 1 <= c <= n_fixed + n_info + n_head:
            cell.fill = blue
        else:
            cell.fill = grey
        cell.alignment = Alignment(horizontal="center")

    q_col0 = n_fixed + 1 + n_info + n_head  # 第 1 题的列号

    rows = []
    for key, pages in by_id.items():
        vals = {}
        head_vals = {}
        flags = 0
        sid_display = None
        for pno, r in pages.items():
            if sid_display is None:
                sid_display = r.get("sid")
            for qi, (val, flag, margin, scores) in r["answers"].items():
                vals[qi] = val
                if flag:
                    flags += 1
            for hk, (hv, hf) in (r.get("head_opts") or {}).items():
                if hk not in head_vals:
                    head_vals[hk] = hv
                elif head_vals[hk] != hv and hv is not None:
                    head_vals[hk] = hv
                if hf:
                    flags += 1
        rows.append((key, vals, head_vals, flags, sid_display))

    def sort_key(item):
        # 纯数字（学号）按数值排；「第N份」等按其中数字排，避免第10份排在第2份前
        k = item[0]
        if k.isdigit():
            return (0, int(k), k)
        m = re.search(r"(\d+)", k)
        if m:
            return (1, int(m.group(1)), k)
        return (2, 0, k)

    rows.sort(key=sort_key)
    total_pages = layout["meta"]["pages_per_copy"]
    for i, (key, vals, head_vals, flags, sid_display) in enumerate(rows, start=2):
        row_no = i - 1
        ws.cell(row=i, column=1, value=row_no)  # 序号
        if id_on:
            # 学号：显示识别到的学号（含 ?），没识别到则留空
            sid_cell = ws.cell(row=i, column=2, value=sid_display or "")
            if not sid_display or "?" in sid_display:
                sid_cell.fill = yellow
        # 填写栏（空着，手写的程序不认）
        # 头选项
        for j, label in enumerate(head_opt_labels):
            cell = ws.cell(row=i, column=n_fixed + n_info + j + 1)
            hv = head_vals.get(label)
            cell.value = hv if hv else ""
            if not hv:
                cell.fill = yellow
        for qi in range(1, n_q + 1):
            v = vals.get(qi)
            cell = ws.cell(row=i, column=q_col0 + qi - 1)
            if v is None:
                cell.value = ""
            else:
                cell.value = int(v) if str(v).isdigit() else str(v)
            if v is None:
                cell.fill = yellow
        flag_col = q_col0 + n_q
        ws.cell(row=i, column=flag_col, value=flags)
        if flags:
            ws.cell(row=i, column=flag_col).fill = yellow
        missing = [p for p in range(1, total_pages + 1) if p not in by_id[key]]
        if missing:
            ws.cell(row=i, column=flag_col + 1,
                    value="缺第 %s 页" % "、".join(str(p) for p in missing))

    ws.freeze_panes = ws.cell(row=2, column=q_col0).coordinate
    ws.column_dimensions["A"].width = 12
    for c in range(2, q_col0):
        ws.column_dimensions[ws.cell(row=1, column=c).column_letter].width = 14
    for c in range(q_col0, q_col0 + n_q):
        ws.column_dimensions[ws.cell(row=1, column=c).column_letter].width = 5

    # 复核清单
    ws2 = wb.create_sheet("复核清单")
    ws2.append(["编号", "页码", "题号", "题干", "问题", "识别值", "图片"])
    for c in range(1, 8):
        cell = ws2.cell(row=1, column=c)
        cell.font = bold
        cell.fill = grey
    n = 2
    for r in records:
        if r["status"] != "ok":
            continue
        for qi in sorted(r["answers"]):
            val, flag, margin, scores = r["answers"][qi]
            if flag:
                ws2.cell(row=n, column=1, value=r["sid"] or "")
                ws2.cell(row=n, column=2, value=r["page"])
                ws2.cell(row=n, column=3, value=qi)
                ws2.cell(row=n, column=4, value=q_text.get(qi, ""))
                ws2.cell(row=n, column=5, value=flag)
                ws2.cell(row=n, column=6, value=val if val is not None else "")
                ws2.cell(row=n, column=7, value=os.path.basename(r["path"]))
                n += 1
    ws2.column_dimensions["A"].width = 10
    ws2.column_dimensions["B"].width = 7
    ws2.column_dimensions["C"].width = 7
    ws2.column_dimensions["D"].width = 55
    ws2.column_dimensions["E"].width = 9
    ws2.column_dimensions["F"].width = 9
    ws2.column_dimensions["G"].width = 26
    ws2.freeze_panes = "A2"

    # 识别记录
    ws3 = wb.create_sheet("识别记录")
    ws3.append(["图片", "编号", "页码", "状态", "说明"])
    for c in range(1, 6):
        cell = ws3.cell(row=1, column=c)
        cell.font = bold
        cell.fill = grey
    for i, r in enumerate(records, start=2):
        ws3.cell(row=i, column=1, value=os.path.basename(r["path"]))
        ws3.cell(row=i, column=2, value=r["sid"] or "")
        ws3.cell(row=i, column=3, value=r["page"] or "")
        ws3.cell(row=i, column=4, value="成功" if r["status"] == "ok" else "失败")
        ws3.cell(row=i, column=5, value=r["msg"])
    ws3.column_dimensions["A"].width = 30
    ws3.column_dimensions["E"].width = 48

    wb.save(out_xlsx)

    with open(review_csv, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["图片", "编号", "页码", "题号", "题干", "问题", "识别值"])
        for r in records:
            if r["status"] != "ok":
                continue
            for qi in sorted(r["answers"]):
                val, flag, margin, scores = r["answers"][qi]
                if flag:
                    w.writerow([os.path.basename(r["path"]), r["sid"], r["page"], qi,
                                q_text.get(qi, ""), flag, val if val is not None else ""])


def _natkey(s):
    """自然排序：让「扫描 (2).pdf」排在「扫描 (10).pdf」前面，保证多 PDF 顺序不乱。"""
    base = os.path.basename(s)
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", base)]


def collect(path):
    if os.path.isdir(path):
        files = []
        for ext in IMG_EXT + PDF_EXT:
            files.extend(glob.glob(os.path.join(path, "*" + ext)))
            files.extend(glob.glob(os.path.join(path, "*" + ext.upper())))
        return sorted(set(files), key=_natkey)
    if "*" in path:
        return sorted(glob.glob(path), key=_natkey)
    return [path]


_PDF_DOCS = {}


def _open_pdf(path):
    doc = _PDF_DOCS.get(path)
    if doc is None:
        doc = fitz.open(path)
        _PDF_DOCS[path] = doc
    return doc


def pdf_page_count(path):
    return len(_open_pdf(path))


def render_pdf_page(path, page_idx, dpi=300):
    """只渲染 PDF 的某一页，避免把上百页一次性读进内存。"""
    doc = _open_pdf(path)
    page = doc[page_idx]
    zoom = dpi / 72.0
    pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
    pil_im = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    pil_im = ImageOps.exif_transpose(pil_im)
    return np.array(pil_im)


def close_pdfs():
    for doc in _PDF_DOCS.values():
        try:
            doc.close()
        except Exception:
            pass
    _PDF_DOCS.clear()


def main():
    ap = argparse.ArgumentParser(description="答题卡识别")
    ap.add_argument("--input", default=os.path.join(HERE, "图片"), help="图片文件夹")
    ap.add_argument("--layout", default=os.path.join(HERE, "layout.json"), help="版式文件")
    ap.add_argument("--out", default=os.path.join(HERE, "输出"), help="输出文件夹")
    ap.add_argument("--no-debug", action="store_true", help="不生成校对图")
    args = ap.parse_args()

    if not os.path.exists(args.layout):
        print("找不到 layout.json，请先运行「生成答题卡.py」")
        sys.exit(1)
    with open(args.layout, encoding="utf-8") as f:
        layout = json.load(f)

    files = collect(args.input)
    if not files:
        print("没有找到图片：%s" % args.input)
        sys.exit(1)
    os.makedirs(args.out, exist_ok=True)
    dbg_dir = os.path.join(args.out, "校对图")
    if not args.no_debug:
        os.makedirs(dbg_dir, exist_ok=True)

    records = []

    # 把所有文件展开成待识别的"任务列表"。PDF 每页算一个任务。
    # 这里只记录页码，不预先渲染图像——上百页的 PDF 全部读入会占用几十 GB 内存。
    tasks = []
    for path in files:
        ext = os.path.splitext(path)[1].lower()
        if ext in PDF_EXT:
            try:
                n = pdf_page_count(path)
                for pnum in range(1, n + 1):
                    tasks.append(dict(
                        kind="pdf_page",
                        path=path,
                        img=None,
                        pdf_page=pnum,
                        display_name="%s [p%d]" % (os.path.basename(path), pnum),
                    ))
                print("PDF %s → %d 页" % (os.path.basename(path), n), flush=True)
            except Exception as e:
                records.append(dict(path=path, status="fail", msg="PDF 打开失败：%s" % e, page=None, sid=None))
                print("PDF %s 打开失败：%s" % (os.path.basename(path), e))
        else:
            tasks.append(dict(
                kind="file",
                path=path,
                img=None,
                pdf_page=None,
                display_name=os.path.basename(path),
            ))

    # 处理所有任务
    # 处理所有任务
    print("待识别 %d 页，开始处理…（逐页渲染，内存占用恒定）" % len(tasks), flush=True)
    n_pages_per_copy = layout["meta"].get("pages_per_copy", 2)

    # 按 layout 的 pages_per_copy 分组：每 n_pages_per_copy 个连续页 = 1 份问卷
    # 例如 2 页/份：p1→份1页1, p2→份1页2, p3→份2页1, p4→份2页2
    global_idx = 0
    copy_sids = {}   # copy_no -> sid 映射：同一 copy 的后续页共享第 1 页识别到的 sid
    id_page = layout["id"].get("page", 1)
    for i, task in enumerate(tasks, start=1):
        try:
            global_idx += 1
            # 计算该页对应问卷的第几份第几页
            copy_no = (global_idx - 1) // n_pages_per_copy + 1
            copy_page_no = (global_idx - 1) % n_pages_per_copy + 1

            # 加载图像：PDF 只渲染当前这一页，处理完即释放，内存占用恒定
            if task["kind"] == "pdf_page":
                img = render_pdf_page(task["path"], task["pdf_page"] - 1, dpi=300)
            else:
                img = load_image(task["path"])

            # 把 numpy 图像传给 process_image——改造一下让它能直接接受图像数组
            r = _process_image_array(img, task["path"], layout,
                                      forced_page_no=copy_page_no,
                                      tag=task["display_name"])
            del img
            # 同一 copy 的 sid 共享：第 1 页读到 sid 后，后面的页也用这个 sid
            if r["sid"] and "?" not in r["sid"]:
                copy_sids[copy_no] = r["sid"]
            elif copy_no in copy_sids:
                r["sid"] = copy_sids[copy_no]
            r.update(status="ok", msg="", _copy_no=copy_no)
            if r["id_bad"]:
                r["msg"] = "编号有 %d 位未识别" % r["id_bad"]
            if not args.no_debug:
                page = layout["pages"][r["page"] - 1]
                draw_debug(r["warped"], page, r["answers"],
                           os.path.join(dbg_dir, os.path.splitext(os.path.basename(task["path"]))[0]
                                        + "_p%d_校对.jpg" % (task.get("pdf_page") or 0)),
                           cal=r.get("cal"), offs=r.get("offs"))
            # 校对图已生成，大图不再需要，及时释放（避免上千页累积占满内存）
            r.pop("warped", None)
            r.pop("ink", None)
            records.append(r)
            print("[%d/%d] %s → 编号 %s 第 %s 页（第 %d 份）"
                  % (i, len(tasks), task["display_name"], r["sid"], r["page"], copy_no), flush=True)
        except SheetError as e:
            records.append(dict(path=task["path"], status="fail", msg=str(e), page=None, sid=None))
            print("[%d/%d] %s → 失败：%s" % (i, len(tasks), task["display_name"], e))
        except Exception as e:
            records.append(dict(path=task["path"], status="fail", msg="程序异常：%s" % e, page=None, sid=None))
            print("[%d/%d] %s → 异常：%s" % (i, len(tasks), task["display_name"], e))
            traceback.print_exc()
    close_pdfs()

    # 重复页检查：按「第几份 + 第几页」判断，不能只看学号，
    # 因为学号涂圈关闭后所有记录 sid 都是 None，会互相误报重复。
    seen = {}
    for r in records:
        if r["status"] != "ok":
            continue
        key = (r.get("_copy_no"), r["page"])
        if key in seen:
            r["msg"] = (r["msg"] + "；" if r["msg"] else "") + "同一份同一页出现多次"
        else:
            seen[key] = r["path"]

    out_xlsx = os.path.join(args.out, "识别结果.xlsx")
    review_csv = os.path.join(args.out, "待复核.csv")
    write_excel(records, layout, out_xlsx, review_csv)

    ok = sum(1 for r in records if r["status"] == "ok")
    n_copy = len({r.get("_copy_no") for r in records if r["status"] == "ok"})
    n_pdf = sum(1 for p in files if os.path.splitext(p)[1].lower() in PDF_EXT)
    print("\n共 %d 个文件（%d 个 PDF），合计 %d 页 → %d 份问卷"
          % (len(files), n_pdf, len(tasks), n_copy))
    print("完成：成功 %d 张，失败 %d 张" % (ok, len(records) - ok))
    if len(tasks) % n_pages_per_copy != 0:
        print("提示：总页数不是每份页数(%d)的整数倍，可能有缺页，请核对校对图" % n_pages_per_copy)
    print("结果：%s" % out_xlsx)
    print("待复核：%s" % review_csv)
    if not args.no_debug:
        print("校对图：%s（可抽查涂点定位是否准确）" % dbg_dir)


if __name__ == "__main__":
    main()
