# -*- coding: utf-8 -*-
"""离线自测：不联网，用 fixtures 跑通「解析 -> 环比 -> 出报表」全流程。

在仓库根目录执行：python tests/test_offline.py
"""

import json
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from openpyxl import load_workbook  # noqa: E402

from trendbot import etsy, report, tiktok, tiktokshop  # noqa: E402

FIXTURES = os.path.join(ROOT, "tests", "fixtures")


def _norm(text):
    return "".join(ch for ch in str(text).lower() if ch.isalnum())


def test_etsy_parser():
    html = open(os.path.join(FIXTURES, "erank_sample.html"), encoding="utf-8").read()
    parsed = etsy.parse_report(html)

    assert len(parsed["top20"]) == 20, parsed["top20"]
    assert parsed["top20"][0] == "shirt"
    assert parsed["top20"][17] == "personalized gift"
    assert len(parsed["climbers"]) == 8, parsed["climbers"]
    climber = [c for c in parsed["climbers"] if c["keyword"] == "home decor"][0]
    assert climber == {"rank": 11, "keyword": "home decor", "prev_rank": 101}, climber
    assert "2026" in parsed["report_date"], parsed["report_date"]
    print(f"  [ok] Etsy 解析：Top20={len(parsed['top20'])} 上升词={len(parsed['climbers'])} "
          f"日期={parsed['report_date']}")


def test_tiktok_parser():
    payload = json.load(open(os.path.join(FIXTURES, "tiktok_sample.json"), encoding="utf-8"))
    rows = tiktok.parse_payload(payload, "US")
    assert len(rows) == 6, rows
    assert rows[0]["hashtag"] == "fyp"
    assert rows[1]["hashtag"] == "christmas"
    assert rows[1]["video_views"] == 41200000000
    assert rows[0]["country"] == "US"
    print(f"  [ok] TikTok 解析：{len(rows)} 条，首条 {rows[0]['hashtag']}")


def test_manual_csv():
    path = os.path.join(ROOT, "data", "tiktok_manual.example.csv")
    rows, log = tiktok.load_manual(path)
    assert len(rows) == 5, rows
    assert rows[0]["hashtag"] == "christmas"
    assert rows[0]["video_views"] == 41200000000
    assert rows[0]["country"] == "US"
    assert log["status"] == "成功" and "CSV" in log["strategy"]

    nothing, no_log = tiktok.load_manual(os.path.join(ROOT, "data", "not_here.csv"))
    assert nothing == [] and no_log is None
    print(f"  [ok] 人工兜底 CSV：{len(rows)} 条，文件缺失时不报错")


def test_tiktokshop_parser():
    html = open(os.path.join(FIXTURES, "tiktokshop_sample.html"), encoding="utf-8").read()
    rows = tiktokshop.parse(html, "us")
    assert len(rows) == 3, rows
    # 按销量降序，排名自动生成
    assert rows[0]["sold"] == 2340450
    assert rows[0]["rank"] == 1
    assert rows[2]["rank"] == 3
    assert rows[0]["shop"] == "Toplux Nutrition"
    assert rows[0]["score"] == 4.6
    assert rows[0]["reviews"] == 185755
    assert rows[0]["price"] == "14.97"
    assert rows[0]["url"].endswith("1729448464509734958")
    print(f"  [ok] TikTok 官方榜解析：{len(rows)} 条，头部 {rows[0]['sold']:,} 件 "
          f"（{rows[0]['shop']}）")


def test_full_report():
    work = tempfile.mkdtemp(prefix="trendbot_")
    try:
        html = open(os.path.join(FIXTURES, "erank_sample.html"), encoding="utf-8").read()
        parsed = etsy.parse_report(html)
        parsed["region"] = "us"
        parsed["url"] = "https://help.erank.com/blog/top-keywords-on-etsy-august-2026/"

        payload = json.load(open(os.path.join(FIXTURES, "tiktok_sample.json"), encoding="utf-8"))
        tk_rows = tiktok.parse_payload(payload, "US")

        shop_html = open(os.path.join(FIXTURES, "tiktokshop_sample.html"), encoding="utf-8").read()
        shop_rows = tiktokshop.parse(shop_html, "us")

        watch = ["christmas pajamas", "sticker printer", "personalized gift"]
        tk_map = {_norm(r["hashtag"]): r["rank"] for r in tk_rows}
        etsy_map = {_norm(k): i + 1 for i, k in enumerate(parsed["top20"])}
        watch_rows = []
        for w in watch:
            tokens = w.lower().split()
            hits = sum(1 for r in shop_rows
                       if all(t in r["title"].lower() for t in tokens))
            watch_rows.append({
                "keyword": w,
                "etsy_rank": etsy_map.get(_norm(w)),
                "tiktok_rank": tk_map.get(_norm(w)),
                "etsy_listings": None,
                "shop_hits": hits,
            })

        logs = [
            {"source": "eRank 月度报告 (US)", "status": "成功", "strategy": "静态页面解析",
             "count": 20, "seconds": 1.2, "note": "报告日期 3 September 2026"},
            {"source": "TikTok Creative Center (US)", "status": "失败", "strategy": "策略A+B",
             "count": 0, "seconds": 12.0, "note": "code=40101 no permission"},
        ]

        # 第一周：无历史
        xlsx, csvs = report.build([parsed], tk_rows, shop_rows, watch_rows, logs,
                                  None, os.path.join(work, "w1"))
        assert os.path.exists(xlsx)

        wb = load_workbook(xlsx)
        assert wb.sheetnames == ["Etsy_Top20", "Etsy_上升榜", "TikTok_热榜",
                                 "TikTok官方热销", "我的关键词", "运行日志"], wb.sheetnames
        assert wb["Etsy_Top20"].max_row == 23          # 3 行表头 + 20 条
        assert wb["Etsy_上升榜"].max_row == 11         # 3 + 8
        assert wb["TikTok_热榜"].max_row == 9          # 3 + 6
        assert wb["TikTok官方热销"].max_row == 6       # 3 + 3
        assert wb["我的关键词"].max_row == 6           # 3 + 3
        assert len(csvs) == 5 and all(os.path.exists(p) for p in csvs)
        print(f"  [ok] 首次出报表：{os.path.basename(xlsx)}，6 个 Sheet，{len(csvs)} 个 CSV")

        # 关键词命中检查
        ws = wb["我的关键词"]
        got = {ws.cell(r, 1).value: (ws.cell(r, 2).value, ws.cell(r, 4).value, ws.cell(r, 6).value)
               for r in range(4, 7)}
        assert got["christmas pajamas"] == ("否", "是", 1), got
        assert got["personalized gift"] == ("是", "否", 0), got
        assert got["sticker printer"] == ("否", "否", 1), got
        print("  [ok] 关键词跨源匹配正确（christmas pajamas 命中话题榜+官方榜，"
              "personalized gift 只命中 Etsy）")

        # 第二周：用上一周快照验证环比与掉榜
        prev = {
            "date": "2026-11-21",
            "etsy": {"us": {"top20": ["sticker printer"] + parsed["top20"][:19],
                            "climbers": []}},
            "tiktok": [{"country": "US", "hashtag": "christmas",
                        "video_views": 30000000000}],
        }
        from run import build_watch_rows  # noqa: E402  延迟导入，避免测试初期就依赖 yaml

        watch_rows2 = build_watch_rows(watch, [parsed], tk_rows, {}, prev, shop_rows)
        xlsx2, _ = report.build([parsed], tk_rows, shop_rows, watch_rows2, logs, prev,
                                os.path.join(work, "w2"))
        wb2 = load_workbook(xlsx2)

        ws2 = wb2["Etsy_Top20"]
        # shirt：上期第 2 → 本周第 1
        assert ws2.cell(4, 3).value == "shirt"
        assert ws2.cell(4, 4).value == 2, ws2.cell(4, 4).value
        assert ws2.cell(4, 5).value == "+1", ws2.cell(4, 5).value
        assert ws2.cell(4, 6).value == "上升", ws2.cell(4, 6).value
        # spiderman：上期不在榜 → 新上榜
        assert ws2.cell(23, 3).value == "spiderman"
        assert ws2.cell(23, 6).value == "新上榜", ws2.cell(23, 6).value

        ws3 = wb2["TikTok_热榜"]
        ch = [r for r in range(4, 10) if ws3.cell(r, 3).value == "christmas"][0]
        assert ws3.cell(ch, 6).value == 30000000000
        assert ws3.cell(ch, 7).value == "+37.3%", ws3.cell(ch, 7).value

        # sticker printer：上周在 Etsy 榜上，本周消失 → 必须报「掉榜」
        ws4 = wb2["我的关键词"]
        sp = [r for r in range(4, 7) if ws4.cell(r, 1).value == "sticker printer"][0]
        assert "掉榜" in str(ws4.cell(sp, 8).value), ws4.cell(sp, 8).value
        assert "上周第 1" in str(ws4.cell(sp, 8).value)
        print("  [ok] 环比与掉榜正确（shirt 第2→第1、spiderman 新上榜、"
              "sticker printer 掉榜、christmas 播放量 +37.3%）")
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    print("离线自测开始")
    test_etsy_parser()
    test_tiktok_parser()
    test_tiktokshop_parser()
    test_manual_csv()
    test_full_report()
    print("全部通过")
