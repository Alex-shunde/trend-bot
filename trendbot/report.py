# -*- coding: utf-8 -*-
"""快照对比 + Excel/CSV 报表生成。"""

import csv
import json
import os
from datetime import date

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

FONT = "微软雅黑"
NAVY = "1F3864"
ALT = "F2F5FA"
GREY = "D0D7E5"
GREEN = "E2EFDA"
AMBER = "FFF2CC"
RED = "FCE4E4"

_thin = Side(style="thin", color=GREY)
BORDER = Border(left=_thin, right=_thin, top=_thin, bottom=_thin)


# ------------------------------------------------------------------ 快照

def load_latest(snapshot_dir):
    """取最近一份快照（不含今天），用于算环比。"""
    if not os.path.isdir(snapshot_dir):
        return None
    files = sorted(f for f in os.listdir(snapshot_dir) if f.endswith(".json"))
    if not files:
        return None
    with open(os.path.join(snapshot_dir, files[-1]), encoding="utf-8") as fh:
        return json.load(fh)


def save_snapshot(snapshot_dir, payload):
    os.makedirs(snapshot_dir, exist_ok=True)
    path = os.path.join(snapshot_dir, f"{date.today().isoformat()}.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    return path


def diff_etsy(prev, region, top20):
    """返回 {关键词: 上期排名}，没上榜的不出现在字典里。"""
    if not prev:
        return {}
    reg = (prev.get("etsy") or {}).get(region) or {}
    return {kw: i + 1 for i, kw in enumerate(reg.get("top20") or [])}


def diff_tiktok(prev, country, hashtag):
    if not prev:
        return None
    for row in prev.get("tiktok") or []:
        if row.get("country") == country and row.get("hashtag") == hashtag:
            return row.get("video_views")
    return None


def diff_shop(prev, product_id):
    if not prev:
        return None
    for row in prev.get("tiktok_shop") or []:
        if row.get("product_id") == product_id:
            return row.get("sold")
    return None


# ------------------------------------------------------------------ 样式

def _title(ws, text, subtitle, ncols):
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=ncols)
    c = ws.cell(row=1, column=1, value=text)
    c.font = Font(name=FONT, size=14, bold=True, color="FFFFFF")
    c.fill = PatternFill("solid", fgColor=NAVY)
    c.alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 30

    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=ncols)
    c = ws.cell(row=2, column=1, value=subtitle)
    c.font = Font(name=FONT, size=9, color="595959", italic=True)
    c.alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[2].height = 18


def _header(ws, headers):
    for i, h in enumerate(headers, start=1):
        c = ws.cell(row=3, column=i, value=h)
        c.font = Font(name=FONT, size=10, bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor=NAVY)
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        c.border = BORDER
    ws.row_dimensions[3].height = 26


def _rows(ws, rows, widths, center=()):
    for r, vals in enumerate(rows, start=4):
        for c, val in enumerate(vals, start=1):
            cell = ws.cell(row=r, column=c, value=val)
            cell.font = Font(name=FONT, size=10)
            cell.border = BORDER
            cell.alignment = Alignment(
                horizontal="center" if c in center else "left",
                vertical="center", wrap_text=True)
            if (r - 4) % 2 == 1:
                cell.fill = PatternFill("solid", fgColor=ALT)
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = ws.cell(row=4, column=3)
    last = max(3, 3 + len(rows))
    ws.auto_filter.ref = f"A3:{get_column_letter(len(widths))}{last}"
    ws.sheet_view.showGridLines = False


def _paint(ws, col, row_start, row_end, rule):
    """按规则给某列上色。rule: 值 -> 'ok'|'warn'|'bad'|None"""
    for r in range(row_start, row_end + 1):
        cell = ws.cell(row=r, column=col)
        v = cell.value
        tag = rule(v)
        if tag == "ok":
            cell.fill = PatternFill("solid", fgColor=GREEN)
        elif tag == "warn":
            cell.fill = PatternFill("solid", fgColor=AMBER)
        elif tag == "bad":
            cell.fill = PatternFill("solid", fgColor=RED)


# ------------------------------------------------------------------ 报表

def build(etsy_results, tiktok_rows, shop_rows, watch_rows, logs, prev, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    today = date.today().isoformat()
    wb = Workbook()

    # ---- Etsy Top20
    ws = wb.active
    ws.title = "Etsy_Top20"
    _title(ws, "Etsy 热搜词 Top 20",
           f"数据源：eRank 月度报告 ｜ 生成日期 {today} ｜ 排名变化为与上次快照对比",
           8)
    _header(ws, ["地区", "排名", "关键词", "上期排名", "变化", "状态", "报告日期", "来源 URL"])
    rows = []
    for parsed in etsy_results:
        region = parsed["region"]
        prev_rank = diff_etsy(prev, region, parsed["top20"])
        for idx, kw in enumerate(parsed["top20"], start=1):
            pr = prev_rank.get(kw)
            if pr is None:
                delta, status = "—", "新上榜" if prev_rank else "—"
            else:
                d = pr - idx
                delta = f"{d:+d}" if d else "持平"
                status = "上升" if d > 0 else ("下降" if d < 0 else "持平")
            rows.append([region.upper(), idx, kw, pr or "—", delta, status,
                         parsed.get("report_date") or "—", parsed.get("url") or "—"])
    _rows(ws, rows, [8, 7, 30, 10, 9, 10, 16, 52], center=(1, 2, 4, 5, 6, 7))
    if rows:
        _paint(ws, 6, 4, 3 + len(rows),
               lambda v: "ok" if v == "上升" else ("bad" if v == "下降" else "warn"))

    # ---- Etsy 上升榜
    ws = wb.create_sheet("Etsy_上升榜")
    _title(ws, "Etsy 上升最快的词", "eRank 报告里「从第 N 名冲进 Top 20」的词，是最直接的选品信号", 6)
    _header(ws, ["地区", "当前排名", "关键词", "上期排名", "上升位次", "备注"])
    rows = []
    for parsed in etsy_results:
        for c in parsed.get("climbers") or []:
            rows.append([parsed["region"].upper(), c["rank"], c["keyword"],
                         c["prev_rank"], c["prev_rank"] - c["rank"],
                         "涨幅异常，注意核实基数" if c["prev_rank"] - c["rank"] > 40 else ""])
    _rows(ws, rows, [8, 10, 34, 10, 10, 34], center=(1, 2, 4, 5))

    # ---- TikTok 热榜
    ws = wb.create_sheet("TikTok_热榜")
    _title(ws, "TikTok 热门话题榜",
           f"数据源：TikTok Creative Center ｜ 生成日期 {today} ｜ 播放量变化为与上次快照对比", 7)
    _header(ws, ["国家", "排名", "话题", "播放量", "视频数", "上周播放量", "变化"])
    rows = []
    for r in tiktok_rows:
        pv = diff_tiktok(prev, r["country"], r["hashtag"])
        if pv and r.get("video_views"):
            pct = (r["video_views"] - pv) / pv * 100
            delta = f"{pct:+.1f}%"
        else:
            delta = "—"
        rows.append([r["country"], r["rank"], r["hashtag"],
                     r.get("video_views"), r.get("publish_cnt"), pv or "—", delta])
    _rows(ws, rows, [8, 7, 30, 16, 12, 16, 11], center=(1, 2, 4, 5, 6, 7))

    # ---- TikTok Shop 官方热销榜
    ws = wb.create_sheet("TikTok官方热销")
    _title(ws, "TikTok Shop 官方热销榜（近 30 天）",
           "数据源：shop.tiktok.com 官方榜单，服务端渲染直接抓取，无需浏览器", 10)
    _header(ws, ["地区", "排名", "商品", "店铺", "30 天销量", "上周销量", "变化", "评分", "评价数", "链接"])
    rows = []
    for r in shop_rows:
        prev_sold = diff_shop(prev, r["product_id"])
        if prev_sold and r.get("sold"):
            delta = f"{(r['sold'] - prev_sold) / prev_sold * 100:+.1f}%"
        else:
            delta = "—"
        rows.append([r["region"], r["rank"], r["title"], r.get("shop") or "—",
                     r.get("sold"), prev_sold or "—", delta,
                     r.get("score") or "—", r.get("reviews") or "—", r.get("url")])
    _rows(ws, rows, [7, 6, 46, 20, 12, 12, 10, 7, 10, 48],
          center=(1, 2, 5, 6, 7, 8, 9))

    # ---- 我的关键词
    ws = wb.create_sheet("我的关键词")
    _title(ws, "自选关键词追踪",
           "在 config.yaml 的 watch.keywords 里维护。官方热销命中 = 标题里同时包含这些词的商品数", 8)
    _header(ws, ["关键词", "Etsy 榜", "Etsy 排名", "TikTok 话题榜", "话题排名",
                 "官方热销命中", "Etsy 在售数", "判断"])
    rows = []
    for w in watch_rows:
        notes = []
        if w["etsy_rank"]:
            notes.append("Etsy 已上榜")
        if w["tiktok_rank"]:
            notes.append("TikTok 话题已上榜")
        if w.get("shop_hits"):
            notes.append(f"官方榜有 {w['shop_hits']} 款在卖")
        if not w["etsy_rank"] and w.get("prev_etsy_rank"):
            notes.append(f"Etsy 掉榜（上周第 {w['prev_etsy_rank']}）")
        if not w["tiktok_rank"] and w.get("prev_tiktok_rank"):
            notes.append(f"TikTok 话题掉榜（上周第 {w['prev_tiktok_rank']}）")
        if w.get("etsy_listings") and w["etsy_listings"] > 200000:
            notes.append("竞争激烈")
        rows.append([w["keyword"], "是" if w["etsy_rank"] else "否", w["etsy_rank"] or "—",
                     "是" if w["tiktok_rank"] else "否", w["tiktok_rank"] or "—",
                     w.get("shop_hits") or 0, w.get("etsy_listings") or "—",
                     "；".join(notes) or "未上榜，继续观察"])
    _rows(ws, rows, [28, 10, 10, 12, 10, 12, 12, 32], center=(2, 3, 4, 5, 6, 7))

    # ---- 运行日志
    ws = wb.create_sheet("运行日志")
    _title(ws, "运行日志", "每次抓取的成败都记在这里。连续两周「失败」的行，说明那个源的结构变了，需要修", 6)
    _header(ws, ["数据源", "状态", "策略", "条数", "耗时(秒)", "备注"])
    rows = [[l["source"], l["status"], l["strategy"], l["count"],
             l["seconds"], l.get("note") or ""] for l in logs]
    _rows(ws, rows, [34, 9, 16, 8, 10, 62], center=(2, 4, 5))
    if rows:
        _paint(ws, 2, 4, 3 + len(rows),
               lambda v: "ok" if v == "成功" else ("warn" if v == "跳过" else "bad"))

    xlsx_path = os.path.join(out_dir, "trend_report.xlsx")
    wb.save(xlsx_path)

    csv_paths = _write_csv(etsy_results, tiktok_rows, shop_rows, watch_rows, logs, out_dir)
    return xlsx_path, csv_paths


def _write_csv(etsy_results, tiktok_rows, shop_rows, watch_rows, logs, out_dir):
    csv_dir = os.path.join(out_dir, "csv")
    os.makedirs(csv_dir, exist_ok=True)
    paths = []

    def dump(name, header, rows):
        path = os.path.join(csv_dir, name)
        # utf-8-sig：Windows 上用 Excel 直接双击打开不乱码
        with open(path, "w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(header)
            writer.writerows(rows)
        paths.append(path)

    etsy_rows = [[p["region"].upper(), i + 1, kw, p.get("report_date"), p.get("url")]
                 for p in etsy_results for i, kw in enumerate(p["top20"])]
    dump("etsy_top20.csv", ["地区", "排名", "关键词", "报告日期", "来源"], etsy_rows)

    dump("tiktok_hot.csv",
         ["国家", "排名", "话题", "播放量", "视频数"],
         [[r["country"], r["rank"], r["hashtag"], r.get("video_views"),
           r.get("publish_cnt")] for r in tiktok_rows])

    dump("tiktok_shop.csv",
         ["地区", "排名", "商品", "店铺", "30天销量", "评分", "评价数", "链接"],
         [[r["region"], r["rank"], r["title"], r.get("shop"), r.get("sold"),
           r.get("score"), r.get("reviews"), r.get("url")] for r in shop_rows])

    dump("watch_keywords.csv",
         ["关键词", "Etsy排名", "TikTok话题排名", "官方榜命中", "Etsy在售数"],
         [[w["keyword"], w["etsy_rank"] or "", w["tiktok_rank"] or "",
           w.get("shop_hits") or 0,
           w.get("etsy_listings") or ""] for w in watch_rows])

    dump("run_log.csv", ["数据源", "状态", "策略", "条数", "耗时(秒)", "备注"],
         [[l["source"], l["status"], l["strategy"], l["count"], l["seconds"],
           l.get("note") or ""] for l in logs])
    return paths
