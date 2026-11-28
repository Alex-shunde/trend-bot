# -*- coding: utf-8 -*-
"""NRF（美国零售联合会）冬季假日数据。

为什么选这一页而不是新闻稿列表：
  https://nrf.com/research-insights/holiday-data-and-trends/winter-holidays
  是 NRF 自己维护的「假日数据总入口」，每年 10-11 月更新，预测值、消费者
   survey 结论、感恩节周末人流预估都汇总在这一页。抓一页等于抓完一组。

产出的是「结论 + 数字 + 日期」，不产出关键词。
假日季的品类偏好（礼品卡 47%、服装 44%、书 25%、美妆 24%）可以直接
反推圣诞季该备什么货，所以会单独成一条。

页面是 Next.js 渲染的服务端 HTML，正文在 <li> 与段落里，不需要浏览器。
"""

import re
import time

from .net import SourceError, get

PAGE = "https://nrf.com/research-insights/holiday-data-and-trends/winter-holidays"
BASE = "https://nrf.com"


def _text(html):
    body = re.sub(r"<script.*?</script>", " ", html, flags=re.S)
    body = re.sub(r"<style.*?</style>", " ", body, flags=re.S)
    body = re.sub(r"<[^>]+>", " ", body)
    body = body.replace("&#x27;", "'").replace("&amp;", "&").replace("&nbsp;", " ")
    return re.sub(r"\s+", " ", body)


def _fact_lines(html):
    """优先从 <li> 里取列表项，取不到再从正文按数字切。"""
    lines = []
    for raw in re.findall(r"<li[^>]*>(.*?)</li>", html, re.S):
        txt = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", raw)).strip()
        if 20 <= len(txt) <= 300 and re.search(r"\d", txt):
            lines.append(txt)
    return lines


def parse(html):
    if "Winter Holiday" not in html:
        raise SourceError("页面里没有 Winter Holiday 字样（可能改版或被拦，收到 %d 字符）" % len(html))

    text = _text(html)
    facts = []

    forecast = re.search(
        r"retail sales in November and December will grow ([\d.]+)% over (\d{4}),? "
        r"equating to total spending of \$([\d.]+) trillion", text)
    if forecast:
        facts.append({
            "key": "forecast",
            "growth": float(forecast.group(1)),
            "year": forecast.group(2),
            "trillion": float(forecast.group(3)),
        })

    shoppers = re.search(
        r"An estimated ([\d.]+) million consumers plan to shop during the "
        r"Thanksgiving weekend", text)
    if shoppers:
        facts.append({"key": "shoppers", "million": float(shoppers.group(1))})

    gifts = re.search(
        r"(\d+)% of holiday shoppers say they would like to receive gift cards this "
        r"holiday season followed by clothing \((\d+)%\), books and other media \((\d+)%\) "
        r"and personal care or beauty items \((\d+)%\)", text)
    if gifts:
        facts.append({"key": "gifts", "rows": [
            ("礼品卡", int(gifts.group(1))),
            ("服装", int(gifts.group(2))),
            ("书与影音", int(gifts.group(3))),
            ("个护美妆", int(gifts.group(4))),
        ]})

    economy = re.search(
        r"(\d+)% of holiday shoppers say the state of the economy will affect their "
        r"holiday spending plans this year", text)
    if economy:
        facts.append({"key": "economy", "pct": int(economy.group(1))})

    early = re.search(r"(\d+)% of holiday shoppers plan to start before November", text)
    if early:
        facts.append({"key": "early", "pct": int(early.group(1))})

    if not facts:
        raise SourceError("假日页结构变了：一条可核实的数字都没抽到")

    # 页面上列出的当期洞察（带日期），当作「本周新增了什么」的信号
    insights, seen = [], set()
    for href, label in re.findall(
            r'href="(/research-insights/holiday-data-and-trends/[^"#?]+)"[^>]*>(.*?)</a>',
            html, re.S):
        name = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", label)).strip()
        if len(name) < 12 or href in seen:
            continue
        seen.add(href)
        insights.append({"title": name[:100], "url": BASE + href})
        if len(insights) >= 4:
            break

    return {"facts": facts, "insights": insights, "text_len": len(text)}


def collect(session):
    started = time.time()
    try:
        resp = get(session, PAGE, timeout=30)
        data = parse(resp.text)
    except Exception as exc:  # noqa: BLE001
        return [], {
            "source": "NRF 假日调查",
            "status": "失败",
            "strategy": "SSR HTML",
            "count": 0,
            "seconds": round(time.time() - started, 1),
            "note": (str(exc) or type(exc).__name__)[:180],
        }

    today = time.strftime("%Y-%m-%d")
    stamp = "已核实 · nrf.com 假日数据页 %s" % today
    by_key = {f["key"]: f for f in data["facts"]}
    news = []

    if "forecast" in by_key:
        f = by_key["forecast"]
        title = "NRF 预测 %s 假日零售增长 %.1f%%，总额 %.3f 万亿美元" % (
            time.strftime("%Y"), f["growth"], f["trillion"])
        summary = ("NRF 年度假日预测：%s 年 11-12 月零售额同比增长 %.1f%%，"
                   "对应总支出 %.3f 万亿美元（不含汽车经销商、加油站、餐饮）。"
                   "这是备货节奏与备货量的基准，不是单品类预测。" % (
                       time.strftime("%Y"), f["growth"], f["trillion"]))
        if "shoppers" in by_key:
            summary += " 同期预计 %.1f 百万消费者在感恩节周末购物。" % by_key["shoppers"]["million"]
        news.append({
            "title": title, "source": "NRF", "category": "行业趋势",
            "summary": summary, "link": PAGE, "importance": "重要", "verified": stamp,
        })

    if "gifts" in by_key:
        rows = by_key["gifts"]["rows"]
        news.append({
            "title": "NRF 礼物品类偏好：%s 最受欢迎（%d%%）" % (rows[0][0], rows[0][1]),
            "source": "NRF", "category": "选品机会",
            "summary": ("假日季消费者最想收到的礼物：%s。"
                        "品类顺序可以直接反推圣诞季备货优先级。") % (
                            "、".join("%s %d%%" % (n, p) for n, p in rows)),
            "link": PAGE, "importance": "重要", "verified": stamp,
        })

    if "economy" in by_key:
        extra = ""
        if "early" in by_key:
            extra = " 另有 %d%% 的人计划 11 月前就开始买。" % by_key["early"]["pct"]
        news.append({
            "title": "%d%% 的假日消费者表示经济状况会影响支出计划" % by_key["economy"]["pct"],
            "source": "NRF", "category": "行业趋势",
            "summary": ("NRF 消费者调查：%d%% 的人说经济状况会影响今年假日支出，"
                        "意味着价格敏感度上升、促销依赖加重。%s"
                        "定价与套装策略要往「看起来更划算」的方向做。" % (
                            by_key["economy"]["pct"], extra)),
            "link": PAGE, "importance": "一般", "verified": stamp,
        })

    for item in data["insights"][:2]:
        news.append({
            "title": "NRF 洞察：%s" % item["title"],
            "source": "NRF", "category": "行业趋势",
            "summary": "NRF 假日数据页当期新增条目，点链接看全文。",
            "link": item["url"], "importance": "一般", "verified": stamp,
        })

    log = {
        "source": "NRF 假日调查",
        "status": "成功" if news else "失败",
        "strategy": "SSR HTML",
        "count": len(news),
        "seconds": round(time.time() - started, 1),
        "note": "抽到 %d 组数字" % len(data["facts"]) if news else "页面能打开但没抽到数字",
    }
    return news, log
