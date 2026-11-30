# -*- coding: utf-8 -*-
"""跨境资讯采集：雨果网 / 亿邦动力 / AMZ123 / Amazon 官方卖家公告。

工作台「跨境资讯」要的是行业新闻，不是榜单摘要。所以这里只读这四个常用来源的
列表页，产出工作台资讯条目（字段与 workbench.py 完全一致）：
  { title, source, date, category, summary, link, importance, verified }

口径：
- 每条都带列表页上真实存在的 URL 与时间；列表页没给时间就用抓取日，并在
  verified 里写清楚是「列表页日期缺失」。
- 抓不到就返回失败日志，写清原因（HTTP 码 / 需登录 / 解析不到条目），不编内容。
- Amazon 卖家中心公告需要卖家账号登录（sellercentral.amazon.com/news 匿名
  访问只有登录墙），因此改抓 Amazon 官方公开的卖家公告页
  sell.amazon.com/blog/announcements（sitemap 里有 lastmod）。卖家中心的直达
  链接仍然留在工作台「常用来源」那一行。

四个源里只有亿邦动力带反爬：首次请求返回一段 JS 设 Cookie C3VK，带上它重试
就正常。AMZ123 快讯是服务端渲染的，条目带标题 / 正文 / 相对时间 / 详情链接。
"""

import json
import re
import time
from datetime import datetime, timedelta

from bs4 import BeautifulSoup

from .net import SourceError, get, polite_sleep

SITE_CIFNEWS = "https://www.cifnews.com/"
SITE_EBRUN = "https://www.ebrun.com/label/6"
SITE_AMZ123 = "https://www.amz123.com/kx"
SITE_AMAZON_SITEMAP = "https://sell.amazon.com/blog/sitemap-%s.xml"

TODAY = lambda: time.strftime("%Y-%m-%d")  # noqa: E731

# 分类口径：工作台资讯的四个分类里，选品机会是榜单/选品信号，媒体资讯基本归到
# 前三个。只看标题判（摘要里「平台站稳脚跟」这类描述会误判），判不出来归「行业趋势」。
RULES = (
    ("物流关税", ("运费", "运价", "关税", "清关", "报关", "港口", "航运", "海运", "空运",
                  "物流", "仓储", "附加费", "舱位", "尾程", "头程", "船公司", "运河")),
    ("平台政策", ("亚马逊", "amazon", "平台规则", "平台政策", "新规", "政策", "合规",
                  "审核", "封号", "下架", "侵权", "listing", "fba", "佣金", "费率",
                  "账号", "卖家中心", "公告", "资质", "认证", "商标", "专利", "警告",
                  "禁售", "抽查", "TRO")),
)


def _text(node):
    return re.sub(r"\s+", " ", node.get_text(" ", strip=True) if node else "").strip()


def guess_category(title, summary=""):
    """按标题判分类，判不出来归「行业趋势」。摘要只在标题完全无信号时兜底。"""
    blob = _text_str(title).lower()
    for name, words in RULES:
        if any(w.lower() in blob for w in words):
            return name
    return "行业趋势"


def _item(title, source, date, summary, link, verified, importance=None):
    title = _text_str(title)
    if not title:
        return None
    return {
        "title": title[:120],
        "source": source,
        "date": date or TODAY(),
        "category": guess_category(title, summary),
        "summary": _text_str(summary)[:260],
        "link": link or "",
        "importance": importance or ("重要" if guess_category(title, summary) != "行业趋势" else "一般"),
        "verified": verified,
    }


def _text_str(value):
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _norm_date(raw):
    """把各种时间写法归一到 YYYY-MM-DD；认不出返回空串。"""
    raw = _text_str(raw)
    m = re.match(r"(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})", raw)
    if m:
        return "%04d-%02d-%02d" % (int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = re.match(r"(\d{1,2})[-/月](\d{1,2})", raw)
    if m:
        year = datetime.now().year
        return "%04d-%02d-%02d" % (year, int(m.group(1)), int(m.group(2)))
    return ""


# ---------------------------------------------------------------- 雨果网
def parse_cifnews(html, limit=8):
    """雨果网首页：div.cif-article 卡片，标题/链接在 a[data-fetch-title]，
    时间在 span[data-cifnews-time]（'2026-11-29 17:43:00.0'）。"""
    soup = BeautifulSoup(html, "html.parser")
    rows, seen = [], set()
    for card in soup.select("div.cif-article"):
        link_node = card.select_one("a.cif-article__tit") or card.select_one(
            "a[data-fetch-title][href*='/article/']")
        if not link_node:
            continue
        title = link_node.get("data-fetch-title") or _text(link_node)
        href = link_node.get("href") or ""
        if not href.startswith("http"):
            href = "https://www.cifnews.com" + href
        key = _text_str(title)[:40]
        if not title or key in seen:
            continue
        seen.add(key)
        time_node = card.select_one("[data-cifnews-time]")
        raw_date = time_node.get("data-cifnews-time") if time_node else ""
        date = _norm_date(raw_date) or _norm_date(_text(time_node) if time_node else "")
        summary = _text(card.select_one(".cif-article__desc"))
        author = _text(card.select_one("a.name"))
        rows.append(_item(
            title, "雨果网", date, summary, href,
            "已核实 · cifnews.com 列表页%s" % ((" " + raw_date[:10]) if raw_date else "（日期未标注）"),
        ))
        rows[-1]["author"] = author
    return rows[:limit]


# ---------------------------------------------------------------- 亿邦动力
def parse_ebrun(html, limit=8):
    """亿邦动力「跨境电商」频道页：section.news-item 卡片，
    标题在 h3.title>a[title]，摘要在 p.desc，footer 末尾是 'YYYY-MM-DD HH:MM:SS'。"""
    soup = BeautifulSoup(html, "html.parser")
    rows, seen = [], set()
    for card in soup.select("section.news-item"):
        title_node = card.select_one("h3.title a") or card.select_one("h3 a")
        if not title_node:
            continue
        title = title_node.get("title") or _text(title_node)
        url = title_node.get("href") or ""
        key = _text_str(title)[:40]
        if not title or key in seen:
            continue
        seen.add(key)
        desc = _text(card.select_one("p.desc"))
        foot = _text(card.select_one("div.foot"))
        m = re.search(r"(\d{4}-\d{2}-\d{2})(?:\s+\d{2}:\d{2})?", foot)
        date = m.group(1) if m else _norm_date(url.replace("/", "-"))
        rows.append(_item(
            title, "亿邦动力", date, desc, url,
            "已核实 · ebrun.com 跨境电商频道%s" % ((" " + date) if date else "（日期未标注）"),
        ))
        if len(rows) >= limit:
            break
    if rows:
        return rows
    return _parse_ebrun_jsonld(soup, limit)


def _parse_ebrun_jsonld(soup, limit):
    """兜底：频道页的 JSON-LD（@graph → ItemList）。摘要取不到就留空，不编。"""
    pairs = []
    for tag in soup.find_all("script", attrs={"type": "application/ld+json"}):
        try:
            payload = json.loads(tag.string or tag.get_text() or "{}")
        except ValueError:
            continue
        queue = payload if isinstance(payload, list) else [payload]
        while queue:
            block = queue.pop(0)
            if isinstance(block, list):
                queue.extend(block)
                continue
            if not isinstance(block, dict):
                continue
            queue.extend(block.get("@graph") or [])
            if block.get("@type") == "ItemList":
                for cell in block.get("itemListElement") or []:
                    item = cell.get("item") or {}
                    if item.get("headline") and item.get("url"):
                        pairs.append((item["headline"], item["url"]))
    if not pairs:
        raise SourceError("频道页里既没有 news-item 卡片，也没有 JSON-LD 文章列表")
    rows = []
    for title, url in pairs[:limit]:
        date = _norm_date(url.replace("/", "-"))
        rows.append(_item(
            title, "亿邦动力", date, "", url,
            "已核实 · ebrun.com 跨境电商频道%s" % ((" " + date) if date else ""),
        ))
    return rows


# ---------------------------------------------------------------- AMZ123
def parse_amz123(html, limit=8):
    """AMZ123「跨境快讯」：条目 .kx-item，日期分组 .zb-header-date + 今天/昨日。"""
    soup = BeautifulSoup(html, "html.parser")
    rows, seen = [], set()
    cur_date = ""
    for node in soup.select(".zb-header-date, .kx-item"):
        classes = node.get("class") or []
        if "zb-header-date" in classes:
            cur_date = _amz123_group_date(node)
            continue
        title_node = node.select_one("a.kx-item-title")
        if not title_node:
            continue
        title = _text(title_node)
        href = title_node.get("href") or ""
        if href.startswith("/"):
            href = "https://www.amz123.com" + href
        key = title[:40]
        if not title or key in seen:
            continue
        seen.add(key)
        time_text = _text(node.select_one(".kx-item-time"))
        desc = _text(node.select_one(".kx-item-description"))
        desc = re.sub(r"^AMZ123获悉[，,]\s*", "", desc)
        rows.append(_item(
            title, "AMZ123", cur_date or TODAY(), desc, href,
            "已核实 · amz123.com 跨境快讯%s" % ((" " + time_text) if time_text else ""),
        ))
        if len(rows) >= limit:
            break
    return rows


def _amz123_group_date(node):
    """分组标题里有「28 日」+「昨日/今天」；只按日号猜，跨月靠外部兜底。"""
    text = _text(node.parent.parent if node.parent else node)
    m = re.search(r"(\d{1,2})\s*月\s*(\d{1,2})\s*日", text)
    suffix = "昨日" if "昨" in text else ("今天" if "今天" in text else "")
    today = datetime.now()
    if suffix == "昨日":
        return (today - timedelta(days=1)).strftime("%Y-%m-%d")
    if suffix == "今天":
        return today.strftime("%Y-%m-%d")
    if not m:
        return today.strftime("%Y-%m-%d")
    month, day = int(m.group(1)), int(m.group(2))
    year = today.year if month <= today.month else today.year - 1
    return "%04d-%02d-%02d" % (year, month, day)


# ---------------------------------------------------------------- Amazon 官方公告
def parse_amazon_sitemap(xml, months=2, now=None):
    """从 sell.amazon.com 的月度 sitemap 里挑出 /blog/announcements/ 的条目。"""
    urls = re.findall(r"<loc>([^<]+)</loc>\s*<lastmod>([^<]+)</lastmod>", xml)
    out = []
    for url, lastmod in urls:
        if "/blog/announcements/" not in url:
            continue
        out.append((url, lastmod[:10]))
    out.sort(key=lambda x: x[1], reverse=True)
    return out


def parse_amazon_page(html):
    """公告详情页：<h1> 标题 + meta description 摘要。"""
    soup = BeautifulSoup(html, "html.parser")
    h1 = soup.find("h1")
    title = _text(h1)
    if not title:
        t = soup.find("title")
        title = _text(t).split(" - Sell on Amazon")[0] if t else ""
    desc = ""
    meta = soup.find("meta", attrs={"name": "description"})
    if meta:
        desc = meta.get("content") or ""
    return title, desc


# ---------------------------------------------------------------- 采集入口
def _log(name, status, count, started, note, strategy="静态页面解析"):
    return {"source": name, "status": status, "strategy": strategy, "count": count,
            "seconds": round(time.time() - started, 1), "note": note[:180]}


def _html(resp):
    """雨果网/亿邦动力的响应头不带 charset，requests 会按 ISO-8859-1 解成乱码。
    这里用实际字节猜一次编码（两家都是 UTF-8，但猜错时也不至于全篇乱码）。"""
    if not resp.encoding or resp.encoding.lower() in ("iso-8859-1", "ascii"):
        resp.encoding = resp.apparent_encoding or "utf-8"
    return resp.text


def _cifnews(session, limit):
    started = time.time()
    try:
        html = _html(get(session, SITE_CIFNEWS, timeout=25))
        rows = parse_cifnews(html, limit)
        if not rows:
            raise SourceError("列表页没解析到资讯条目")
        return rows, _log("雨果网", "成功", len(rows), started, "首页头条/最新 %d 条" % len(rows))
    except Exception as exc:  # noqa: BLE001
        return [], _log("雨果网", "失败", 0, started, str(exc) or type(exc).__name__)


def _ebrun(session, limit):
    started = time.time()
    try:
        resp = get(session, SITE_EBRUN, timeout=25)
        text = _html(resp)
        # 反爬：首次返回一段设 Cookie 的 JS，带上它再请求一次
        m = re.search(r'cookie="C3VK=([^;"]+)', text)
        if m:
            session.cookies.set("C3VK", m.group(1), domain="www.ebrun.com")
            polite_sleep(1.0, 1.6)
            text = _html(get(session, SITE_EBRUN, timeout=25))
        rows = parse_ebrun(text, limit)
        return rows, _log("亿邦动力", "成功", len(rows), started,
                          "跨境电商频道 %d 条%s" % (len(rows), "（已过 Cookie 校验）" if m else ""))
    except Exception as exc:  # noqa: BLE001
        return [], _log("亿邦动力", "失败", 0, started, str(exc) or type(exc).__name__)


def _amz123(session, limit):
    started = time.time()
    try:
        html = _html(get(session, SITE_AMZ123, timeout=30))
        rows = parse_amz123(html, limit)
        if not rows:
            raise SourceError("快讯页没解析到条目")
        return rows, _log("AMZ123", "成功", len(rows), started, "跨境快讯 %d 条" % len(rows))
    except Exception as exc:  # noqa: BLE001
        return [], _log("AMZ123", "失败", 0, started, str(exc) or type(exc).__name__)


def _amazon(session, limit):
    """Amazon 卖家中心公告需登录，改用官方公开的卖家公告页（sitemap + 详情页）。"""
    started = time.time()
    try:
        now = datetime.now()
        months = [(now.replace(day=1) - timedelta(days=31 * i)).strftime("%Y%m") for i in range(2)]
        picked = []
        for month in months:
            try:
                xml = get(session, SITE_AMAZON_SITEMAP % month, timeout=20).text
            except SourceError:
                continue
            picked.extend(parse_amazon_sitemap(xml))
            if len(picked) >= limit:
                break
        picked.sort(key=lambda x: x[1], reverse=True)
        rows = []
        for url, date in picked[:limit]:
            polite_sleep(0.8, 1.4)
            title, desc = parse_amazon_page(get(session, url, timeout=25).text)
            item = _item(title, "Amazon 卖家公告", date, desc, url,
                         "已核实 · sell.amazon.com 官方公告 %s" % date)
            if item:
                rows.append(item)
        if not rows:
            raise SourceError("最近两个月 sitemap 里没有公告条目")
        return rows, _log("Amazon 卖家公告", "成功", len(rows), started,
                          "官方公告 %d 条（卖家中心需登录，改抓公开公告页）" % len(rows))
    except Exception as exc:  # noqa: BLE001
        return [], _log("Amazon 卖家公告", "失败", 0, started, str(exc) or type(exc).__name__)


def collect(session, limit=8, sources=None):
    """依次跑四个源，单个源失败不影响其它源。返回 (资讯条目, 运行日志列表)。"""
    picked = [s.strip().lower() for s in (sources or []) if s.strip()]
    plan = [("cifnews", _cifnews), ("ebrun", _ebrun), ("amz123", _amz123), ("amazon", _amazon)]
    rows, logs, seen = [], [], set()
    for key, fn in plan:
        if picked and key not in picked:
            continue
        items, log = fn(session, limit)
        kept = 0
        for item in items:
            k = _norm_title(item["title"])
            if k in seen:          # 同一件事被多家转载时只留先出现的那条
                continue
            seen.add(k)
            rows.append(item)
            kept += 1
        if kept != len(items):
            log["note"] = (log.get("note") or "") + "；跨源去重 %d 条" % (len(items) - kept)
            log["count"] = kept
        logs.append(log)
    rows.sort(key=lambda r: (r.get("date") or ""), reverse=True)
    return rows, logs


def _norm_title(title):
    """跨源去重用的标题指纹：去掉标点与空格，取前 24 个字符。"""
    return re.sub(r"[\W_]+", "", _text_str(title).lower())[:24]
