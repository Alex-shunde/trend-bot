# -*- coding: utf-8 -*-
"""Amazon 美区榜单：畅销榜（Best Sellers）+ 新品榜（New Releases）。

为什么这两个榜对选品有用：
  · Best Sellers = 现存需求规模。排名靠前的价位带、评分、评论数量级，
    直接决定你进场要打到什么水平。
  · New Releases = 最近上架且卖得最快的商品。它是「市场正在投票」的硬信号，
    比任何趋势报告的预测都更接近真金白银。

两个榜交叉看，能判断一个细分类目是「已经很大」还是「刚刚起来」。

数据来自页面服务端渲染的 gridItemRoot 结构，不需要登录、不需要 API。
Amazon 不提供搜索词数据，所以这里只产出榜单与商品事实，不伪造关键词。
"""

import re
import time

from .net import SourceError, get, polite_sleep, rotate_ua

BOARD_URL = "https://www.amazon.com/gp/{kind}/{node}"
# 数字节点必须带父类目 slug，否则 404：/gp/bestsellers/home-garden/1063306
PARENT_SLUG = "home-garden"


def board_url(kind, node):
    if re.fullmatch(r"\d+", str(node)):
        return BOARD_URL.format(kind=kind, node="%s/%s" % (PARENT_SLUG, node))
    return BOARD_URL.format(kind=kind, node=node)

DEFAULT_CATEGORIES = [
    {"key": "home", "name": "家居厨房总榜", "node": "home-garden"},
    {"key": "furniture", "name": "家具", "node": "1063306"},
    {"key": "decor", "name": "家居装饰", "node": "1063278"},
    {"key": "bedding", "name": "床品", "node": "1063252"},
    {"key": "kitchen", "name": "厨房餐厅", "node": "284507"},
    {"key": "storage", "name": "收纳整理", "node": "3610841"},
]

KIND_NAME = {"bestsellers": "畅销榜", "new-releases": "新品榜"}


def _strip(text):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text or "")).strip()


def _price(chunk):
    """Amazon 把价格拆成 whole / fraction 两个 span，只取数字会丢小数点。"""
    whole = re.search(r'a-price-whole">\s*([\d,]+)', chunk)
    frac = re.search(r'a-price-fraction">\s*(\d{2})', chunk)
    if whole:
        w = whole.group(1).replace(",", "").rstrip(".")
        return "$%s%s" % (w, ("." + frac.group(1)) if frac else "")
    off = re.search(r'class="a-offscreen"[^>]*>\s*(\$[\d,.]+)', chunk)
    if off:
        return off.group(1)
    return ""


def parse(html, top=30):
    chunks = html.split('id="gridItemRoot"')[1:]
    if not chunks:
        raise SourceError(
            "页面里没有 gridItemRoot（可能是验证码页或结构改版，收到 %d 字符）" % len(html))
    items = []
    for ch in chunks:
        ch = ch[:6000]
        rank = re.search(r'class="zg-bdg-text"[^>]*>\s*#\s*(\d+)', ch)
        if not rank:
            continue
        asin = re.search(r"/(?:dp|gp/product)/([A-Z0-9]{10})", ch)
        title = ""
        tm = re.search(r'class="[^"]*line-clamp[^"]*"[^>]*>([^<]{6,300})<', ch)
        if tm:
            title = _strip(tm.group(1))
        if not title:
            im = re.search(r'<img[^>]+alt="([^"]{6,300})"', ch)
            if im:
                title = _strip(im.group(1))
        if not title:
            continue
        rating = ""
        rm = re.search(r"([\d.]+) out of 5 stars", ch)
        if rm:
            rating = rm.group(1)
        reviews = ""
        vm = re.search(r'class="a-size-small"[^>]*>\s*([\d,]{2,})\s*<', ch)
        if vm:
            reviews = vm.group(1)
        items.append({
            "rank": int(rank.group(1)),
            "title": title[:180],
            "price": _price(ch),
            "rating": rating,
            "reviews": reviews,
            "asin": asin.group(1) if asin else "",
            "url": ("https://www.amazon.com/dp/" + asin.group(1)) if asin else "",
        })
        if len(items) >= top:
            break
    items.sort(key=lambda x: x["rank"])
    if not items:
        raise SourceError("gridItemRoot 有 %d 个块，但没解析出商品（结构可能变了）" % len(chunks))
    return items


def collect(session, categories=None, kinds=("bestsellers", "new-releases"), top=30):
    """返回 (charts, news, log)。单个榜失败不影响其它榜。"""
    categories = categories or DEFAULT_CATEGORIES
    charts, news, errors = [], [], []
    seen_sig = {}
    started = time.time()

    for cat in categories:
        if not cat.get("enabled", True):
            continue
        for kind in kinds:
            url = board_url(kind, cat["node"])
            label = "%s · %s" % (KIND_NAME.get(kind, kind), cat["name"])
            # 两个坑：①验证码页返回的是 200 + 3~4KB 内容，HTTP 层重试看不出来，
            # ②同一个出口 IP 短时间内反复抓会被降级。所以按「解析成不成功」再试一次，
            # 换 UA 并等 4 秒——2026-12-07 一天连跑三次时，正是这一步救了 2 个掉队的榜。
            items, last_err = None, None
            for attempt in range(2):
                try:
                    resp = get(session, url, timeout=30)
                    items = parse(resp.text, top)
                    break
                except Exception as exc:  # noqa: BLE001
                    last_err = exc
                    if attempt == 0:
                        rotate_ua(session)
                        time.sleep(4.0)
            if items is None:
                errors.append("%s：%s" % (label, (str(last_err) or type(last_err).__name__)[:90]))
                continue
            # Amazon 会把废弃节点重定向到父类目，这时拿到的就是总榜。
            # 用总榜前 10 个 ASIN 做指纹，重复的直接丢弃，不假装抓到了子类目。
            sig = tuple(i["asin"] for i in items[:10] if i.get("asin"))
            if kind in seen_sig and sig and sig == seen_sig[kind] and cat["key"] != "home":
                errors.append("%s：与总榜内容相同（节点可能已废弃）" % label)
                continue
            if cat["key"] == "home":
                seen_sig[kind] = sig

            charts.append({
                "key": "%s_%s" % (kind, cat["key"]),
                "name": label,
                "platform": "amazon",
                "status": "ok",
                "url": url,
                "fetchedAt": time.strftime("%Y-%m-%d %H:%M"),
                "items": items,
            })
            if items:
                first = items[0]
                news.append({
                    "title": "%s 第 1 名：%s" % (label, first["title"][:40]),
                    "source": "Amazon 榜单",
                    "category": "选品机会",
                    "summary": ("%s 第 1 名是 %s，价格 %s，评分 %s（%s 条评价）。"
                                "榜单抓取时间 %s。" % (
                                    label, first["title"], first["price"] or "未标价",
                                    first["rating"] or "无评分", first["reviews"] or "0",
                                    time.strftime("%Y-%m-%d %H:%M"))),
                    "link": first["url"] or url,
                    "importance": "一般",
                    "verified": "已核实 · Amazon %s %s" % (
                        label, time.strftime("%Y-%m-%d")),
                })
            polite_sleep()

    ok = len(charts)
    total = len(charts) * top
    note = "" if not errors else "；".join(errors[:4]) + ("…" if len(errors) > 4 else "")
    log = {
        "source": "Amazon 榜单",
        "status": "成功" if ok else "失败",
        "strategy": "SSR HTML",
        "count": total,
        "seconds": round(time.time() - started, 1),
        "note": note or ("%d 个榜 × 前 %d 名" % (ok, top)),
    }
    return charts, news, log
