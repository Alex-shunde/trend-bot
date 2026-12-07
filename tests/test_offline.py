# -*- coding: utf-8 -*-
"""离线自测：不联网，用 fixtures 跑通「解析 -> 环比 -> 出报表」全流程。

在仓库根目录执行：python tests/test_offline.py
"""

import json
import os
import shutil
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from openpyxl import load_workbook  # noqa: E402

from trendbot import (amazon, etsy, exploding, newscn, nrf, pinterest, report,  # noqa: E402
                      rising, tiktok, tiktokshop, workbench)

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


def test_amazon_parser():
    html = """
    <div id="gridItemRoot" class="x">
      <span class="zg-bdg-text">#1</span>
      <a href="/dp/B0TEST0001/ref=x"><img alt="Test Tumbler 40 oz" src="https://x/a.jpg"></a>
      <span class="a-price"><span class="a-price-whole">29<span class="a-price-decimal">.</span></span>
        <span class="a-price-fraction">37</span></span>
      <i class="a-icon-star"><span>4.7 out of 5 stars</span></i>
      <span class="a-size-small">1,234</span>
    </div>
    <div id="gridItemRoot" class="x">
      <span class="zg-bdg-text">#2</span>
      <a href="/dp/B0TEST0002/ref=x"><img alt="Second Item" src="https://x/b.jpg"></a>
      <span class="a-price"><span class="a-price-whole">449</span>
        <span class="a-price-fraction">00</span></span>
      <span class="a-size-small">56</span>
    </div>
    """
    items = amazon.parse(html, 10)
    assert len(items) == 2, items
    assert items[0]["rank"] == 1 and items[0]["price"] == "$29.37", items[0]
    assert items[0]["rating"] == "4.7" and items[0]["reviews"] == "1,234"
    assert items[0]["asin"] == "B0TEST0001"
    assert items[1]["price"] == "$449.00", items[1]
    # 数字节点必须带父类目 slug，否则 404
    assert amazon.board_url("bestsellers", "1063306") == \
        "https://www.amazon.com/gp/bestsellers/home-garden/1063306"
    assert amazon.board_url("new-releases", "home-garden") == \
        "https://www.amazon.com/gp/new-releases/home-garden"
    print(f"  [ok] Amazon 解析：{len(items)} 条，价格 {items[0]['price']} / {items[1]['price']}，"
          f"数值节点自动补父类目")


def test_exploding_parser():
    def hist(values):
        return [{"time": 1700000000 + i * 2592000, "value": v} for i, v in enumerate(values)]

    payload = {"trends": [
        {"keyword": "Magnetic Shelf", "path": "magnetic-shelf",
         "briefDescription": "A shelf that attaches with magnets.",
         "keywordDataGlobal": {"vol": 9900},
         "dateLastUpdated": {"keywordDataGlobal": 1794824732},
         "searchHistory": hist([10, 10, 10, 10, 10, 10, 20, 20, 20, 30, 30, 30, 30])},
        {"keyword": "Some SaaS tool", "path": "saas",
         "briefDescription": "A software platform for teams.",
         "keywordDataGlobal": {"vol": 5000},
         "searchHistory": hist([10] * 13)},
        {"keyword": "Twin floor bed", "path": "twin-floor-bed",
         "briefDescription": "A low bed frame.",
         "keywordDataGlobal": {"vol": 8100},
         "searchHistory": hist([40, 40, 40, 40, 40, 40, 40, 40, 40, 80, 80, 80, 80])},
    ]}
    rows = exploding.parse(payload, 10)
    # 软件类被剔除
    assert [r["keyword"] for r in rows] == ["Magnetic Shelf", "Twin floor bed"], rows
    top = rows[0]
    assert top["growth_12m"] == 200, top          # 10 → 30
    assert top["recent_6m"] == 50, top
    assert top["volume"] == 9900 and top["type"] == "长尾"
    assert top["competition"] == "", top          # 没有竞争度数据就不编
    assert "12 个月 +200%" in top["note"]
    assert rows[1]["growth_12m"] == 100, rows[1]  # 40 → 80
    print(f"  [ok] Exploding Topics 解析：{len(rows)} 条，软件词已剔除，"
          f"12 个月增长 {top['growth_12m']}%，月搜 {top['volume']}")


def test_nrf_parser():
    html = """<html><body><h2>Winter Holiday Data and Trends</h2>
    <p>NRF predicts retail sales in November and December will grow 4.2% over 2025,
    equating to total spending of $1.013 trillion</p>
    <p>An estimated 182.7 million consumers plan to shop during the Thanksgiving weekend this year</p>
    <p>47% of holiday shoppers say they would like to receive gift cards this holiday season
    followed by clothing (44%), books and other media (25%) and personal care or beauty items (24%)</p>
    <p>56% of holiday shoppers say the state of the economy will affect their holiday spending plans this year</p>
    <p>43% of holiday shoppers plan to start before November</p>
    <a href="/research-insights/holiday-data-and-trends/winter-holidays/faq">Winter Holiday FAQs and definitions</a>
    </body></html>"""
    parsed = nrf.parse(html)
    keys = {f["key"] for f in parsed["facts"]}
    assert keys == {"forecast", "shoppers", "gifts", "economy", "early"}, keys
    forecast = [f for f in parsed["facts"] if f["key"] == "forecast"][0]
    assert forecast["growth"] == 4.2 and forecast["trillion"] == 1.013, forecast
    gifts = [f for f in parsed["facts"] if f["key"] == "gifts"][0]
    assert gifts["rows"][0] == ("礼品卡", 47) and gifts["rows"][3] == ("个护美妆", 24), gifts
    assert parsed["insights"] and "faq" in parsed["insights"][0]["url"]
    print(f"  [ok] NRF 解析：{len(parsed['facts'])} 组数字 "
          f"(增长 {forecast['growth']}% / {forecast['trillion']} 万亿)，"
          f"{len(parsed['insights'])} 条洞察链接")


def test_pinterest_parser():
    html = """<html><body>
    <h2>Gimme Gummy: New Pinterest Predicts Trend for 2026</h2>
    <p>What people are searching for: jelly blush +130% gummy bears aesthetic +50%</p>
    <h2>Neo Deco: New Pinterest Predicts Trend for 2026</h2>
    </body></html>"""
    parsed = pinterest.parse(html)
    assert parsed["names"] == ["Gimme Gummy", "Neo Deco"], parsed["names"]
    terms = {t["term"]: t["growth"] for t in parsed["terms"]}
    assert terms.get("jelly blush") == 130, terms
    assert terms.get("gummy bears aesthetic") == 50, terms

    snap = pinterest.load_snapshot()
    assert snap and len(snap["trends"]) == 21, (snap or {}).get("trends")
    names = [t["name"] for t in snap["trends"]]
    assert "FunHaus" in names and "Afrohemian Decor" in names and "Poetcore" in names
    rows, news = pinterest._build(snap, False, snap["source_url"])
    assert len(rows) >= 21 + 15, len(rows)      # 21 条趋势 + 至少 15 个搜索词
    assert news and "Neo Deco" in news[0]["summary"] or "FunHaus" in news[0]["summary"]
    print(f"  [ok] Pinterest：实时解析 {len(parsed['names'])} 条趋势 / "
          f"快照 {len(snap['trends'])} 条 → {len(rows)} 条关键词")


def test_rising_without_key():
    os.environ.pop("RISINGTRENDS_API_KEY", None)
    rows, news, log = rising.collect(None, api_key=None)
    assert rows == [] and news == []
    assert log["status"] == "跳过" and "RISINGTRENDS_API_KEY" in log["note"]
    print("  [ok] Rising Trends 无 Key 时标记「跳过」，不报错也不中断")


def test_newscn_parsers():
    """跨境资讯四个源的解析（雨果网 / 亿邦动力 / AMZ123 / Amazon 官方公告）。"""
    cif = newscn.parse_cifnews(
        open(os.path.join(FIXTURES, "cifnews_sample.html"), encoding="utf-8").read(), 5)
    assert len(cif) == 2, cif
    assert cif[0]["source"] == "雨果网" and cif[0]["date"] == "2026-11-29", cif[0]
    assert cif[0]["link"] == "https://www.cifnews.com/article/190403", cif[0]
    assert cif[1]["category"] == "物流关税", cif[1]        # 标题含「燃油附加费」，先归物流

    ebr = newscn.parse_ebrun(
        open(os.path.join(FIXTURES, "ebrun_sample.html"), encoding="utf-8").read(), 5)
    assert len(ebr) == 2, ebr
    assert ebr[0]["date"] == "2026-11-30", ebr[0]
    assert "SHEIN" in ebr[0]["title"] and ebr[0]["summary"].startswith("SHEIN上市"), ebr[0]

    amz = newscn.parse_amz123(
        open(os.path.join(FIXTURES, "amz123_sample.html"), encoding="utf-8").read(), 5)
    assert len(amz) == 2, amz
    assert amz[0]["source"] == "AMZ123" and amz[0]["link"] == "https://www.amz123.com/kx/6tT8LgZB"
    assert amz[0]["category"] == "物流关税", amz[0]
    assert not amz[0]["summary"].startswith("AMZ123获悉"), amz[0]   # 前缀被洗掉
    # 分组标题写的是「11 月 30 日」，与跑测试的当天无关；只比月日，避免跨年时年份推算不同
    assert amz[0]["date"].endswith("-11-30"), amz[0]

    sm = newscn.parse_amazon_sitemap(
        open(os.path.join(FIXTURES, "amazon_sitemap_sample.xml"), encoding="utf-8").read())
    assert len(sm) == 1 and sm[0][1] == "2026-11-20", sm       # 只留 announcements
    title, desc = newscn.parse_amazon_page(
        open(os.path.join(FIXTURES, "amazon_announcement_sample.html"), encoding="utf-8").read())
    assert "Holiday Shopping Season" in title and desc, (title, desc)

    print(f"  [ok] 跨境资讯解析：雨果网 {len(cif)} / 亿邦 {len(ebr)} / "
          f"AMZ123 {len(amz)} / Amazon 公告 {len(sm)} 条，分类与日期都对")


def test_workbench_merge_and_rank():
    work = tempfile.mkdtemp(prefix="wb_")
    try:
        extra_kw = [
            {"keyword": "Magnetic Shelf", "source": "Exploding Topics", "site": "US",
             "type": "长尾", "competition": "", "volume": 9900, "note": "12 个月 +712%"},
            {"keyword": "magnetic shelf", "source": "Pinterest Predicts 2026", "site": "US",
             "type": "趋势词", "competition": "", "note": "重复词，应被合并"},
            {"keyword": "Neo Deco", "source": "Pinterest Predicts 2026", "site": "US",
             "type": "趋势词", "competition": "", "note": "居家分类"},
        ]
        extra_news = [
            {"title": "NRF 预测假日增长 4.2%", "source": "NRF", "category": "行业趋势",
             "summary": "总额 1.013 万亿", "link": "https://nrf.com/", "importance": "重要",
             "verified": "已核实 · nrf.com"},
            {"title": "NRF 预测假日增长 4.2%", "source": "NRF", "category": "行业趋势",
             "summary": "重复标题", "link": "https://nrf.com/", "importance": "一般"},
        ]
        charts = [{"key": "bestsellers_home", "name": "畅销榜 · 家居厨房总榜",
                   "platform": "amazon", "status": "ok", "url": "https://www.amazon.com/x",
                   "fetchedAt": "2026-11-28 17:00",
                   "items": [{"rank": 1, "title": "T", "price": "$29.37", "rating": "4.7",
                              "reviews": "1,234", "asin": "B0TEST0001",
                              "url": "https://www.amazon.com/dp/B0TEST0001"}]}]
        logs = [{"source": "Exploding Topics", "status": "成功", "strategy": "JSON API",
                 "count": 2, "seconds": 1.0, "note": ""}]

        paths, kw_n, news_n = workbench.export([], [], [], logs, work,
                                               extra_keywords=extra_kw,
                                               extra_news=extra_news, charts=charts)
        kws = json.load(open(os.path.join(work, "workbench", "latest_keywords.json"),
                             encoding="utf-8"))
        assert kw_n == 2 and len(kws) == 2, kws          # 大小写重复被合并
        assert kws[0]["competition"] == "", kws[0]
        rank = json.load(open(os.path.join(work, "workbench", "latest_rank.json"),
                              encoding="utf-8"))
        assert rank["boards"][0]["status"] == "ok" and rank["total"] == 1
        news = json.load(open(os.path.join(work, "workbench", "latest_news.json"),
                              encoding="utf-8"))
        assert len(news["items"]) == 1, news["items"]     # 同标题去重
        meta = json.load(open(os.path.join(work, "workbench", "latest_meta.json"),
                              encoding="utf-8"))
        assert meta["keywords_by_source"]["Exploding Topics"] == 1
        print(f"  [ok] 导出合并：关键词 {kw_n} 条（去重）、资讯 {news_n} 条、"
              f"榜单 {len(rank['boards'])} 个")
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    print("离线自测开始")
    test_etsy_parser()
    test_tiktok_parser()
    test_tiktokshop_parser()
    test_manual_csv()
    test_full_report()
    test_amazon_parser()
    test_exploding_parser()
    test_nrf_parser()
    test_pinterest_parser()
    test_rising_without_key()
    test_newscn_parsers()
    test_workbench_merge_and_rank()
    print("全部通过")
