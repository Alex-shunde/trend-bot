# -*- coding: utf-8 -*-
"""Etsy 热搜词采集。

主路径：eRank 每月发布的《Top Keywords on Etsy》报告页。
  优点：纯静态 HTML、无 Cloudflare、结构稳定、还附带「谁从第 51 名冲到第 8 名」。
  缺点：月更，不是实时；本质是第三方对 Etsy 搜索量的估算。

备用路径：Etsy Open API v3（需免费申请 key）。
  它给的是「在售 listing 数」，可以当竞争强度的代理指标，不是搜索量。
  抓取失败时打开它，至少每周还有可比的数据。

为什么不去抓 etsy.com 搜索结果页：实测返回 403 + JS 挑战页，
在 GitHub Actions 的机房 IP 上基本过不去，属于写了也不会跑的东西。
"""

import re
import time

from bs4 import BeautifulSoup

from .net import SourceError, get, polite_sleep

ERANK_BASE = "https://help.erank.com/blog/"

MONTHS = ["january", "february", "march", "april", "may", "june",
          "july", "august", "september", "october", "november", "december"]

# 常青页（标题里带 Now / Latest Updates）：永远指向 eRank 最新一期，不用猜月份，
# 是首选入口。实测 us 的常青页比按月拼出来的 slug 还新（2026-11-03 vs 2026-09）。
EVERGREEN = {
    "us": ["top-keywords-on-etsy"],
    "uk": ["the-uks-top-etsy-keywords-latest-updates"],
    "au": ["australias-top-etsy-keywords-latest-updates"],
    "ca": ["trend-report/canadas-top-etsy-keywords-latest-updates"],
}

# 按月拼的 slug 作兜底（常青页改版或未发布时还能命中历史月份）
SLUG_CANDIDATES = {
    "us": ["top-keywords-on-etsy-{month}-{year}"],
    "uk": ["top-keywords-on-etsy-uk-{month}-{year}",
           "uk-top-keywords-on-etsy-{month}-{year}"],
    "au": ["australias-top-etsy-keywords-{month}-{year}"],
    "ca": ["canadas-top-etsy-keywords-{month}-{year}"],
}

TOP20_HEADING = re.compile(r"top\s*20\s*popular\s*search\s*terms", re.I)
# 注意 \s*：真实页面里序数词是上标，get_text 会得到 "9\nth"，必须容忍中间空白
CLIMBER_PATTERN = re.compile(
    r"(?:Ranking\s*)?(\d{1,3})\s*(?:st|nd|rd|th)\s*:\s*[“\"']([^”\"']{2,60})[”\"'],?"
    r"\s*up\s*from\s*#?(\d{1,3})",
    re.I,
)
DATE_PATTERN = re.compile(
    r"(\d{1,2})\s+(January|February|March|April|May|June|July|August|"
    r"September|October|November|December)\s+(\d{4})", re.I)


def _slug_variants(region):
    now = time.gmtime()
    year, month = now.tm_year, now.tm_mon
    variants = list(EVERGREEN.get(region, EVERGREEN["us"]))
    # 最近 4 个月的 slug 都试一遍（报告通常在次月初发布）
    for back in range(4):
        m = month - back
        y = year
        while m <= 0:
            m += 12
            y -= 1
        for tpl in SLUG_CANDIDATES.get(region, SLUG_CANDIDATES["us"]):
            try:
                slug = tpl.format(month=MONTHS[m - 1], year=y)
            except KeyError:
                continue
            if slug not in variants:
                variants.append(slug)
    return variants


def parse_report(html):
    """从报告页 HTML 里解析出 Top20、上升榜、报告月份。"""
    soup = BeautifulSoup(html, "html.parser")

    title = ""
    h1 = soup.find("h1")
    if h1:
        title = h1.get_text(" ", strip=True)

    # 去掉导航/页脚干扰，只在正文里找
    for tag in soup(["script", "style", "nav", "footer", "header"]):
        tag.decompose()

    top20 = []
    heading = None
    for h in soup.find_all(re.compile("^h[2-4]$")):
        if TOP20_HEADING.search(h.get_text()):
            heading = h
            break

    if heading:
        ol = heading.find_next("ol")
        if ol:
            for li in ol.find_all("li", recursive=False):
                kw = _clean_keyword(li.get_text(" ", strip=True))
                if kw:
                    top20.append(kw)

    if not top20:
        # 兜底：直接对正文做「1. xxx」编号列表匹配
        text = soup.get_text("\n", strip=True)
        block = TOP20_HEADING.split(text)
        if len(block) > 1:
            for line in block[1].split("\n")[:40]:
                m = re.match(r"^\s*(\d{1,2})\.\s*(.+)$", line)
                if m:
                    top20.append(_clean_keyword(m.group(2)))
                if len(top20) >= 20:
                    break

    top20 = [k for k in top20 if k][:20]
    if len(top20) < 5:
        raise SourceError("报告页里没解析出 Top20（页面结构可能变了）")

    text = soup.get_text("\n", strip=True)
    flat = re.sub(r"\s+", " ", text)  # 上标会被拆成 "9\nth"，先压平再匹配
    climbers = []
    seen = set()
    for rank, kw, prev in CLIMBER_PATTERN.findall(flat):
        kw = _clean_keyword(kw)
        if not kw or kw in seen:
            continue
        seen.add(kw)
        climbers.append({"rank": int(rank), "keyword": kw, "prev_rank": int(prev)})
    climbers.sort(key=lambda c: c["rank"])

    m = DATE_PATTERN.search(text)
    report_date = f"{m.group(1)} {m.group(2)} {m.group(3)}" if m else ""
    if not report_date:
        meta = soup.find("meta", property="article:published_time")
        if meta:
            report_date = (meta.get("content") or "")[:10]

    return {
        "title": title,
        "report_date": report_date,
        "top20": top20,
        "climbers": climbers,
    }


def _clean_keyword(raw):
    kw = raw.strip().strip(".,;:")
    kw = re.sub(r"^#\d+\s*", "", kw)
    return kw.strip().lower()


def collect_region(session, region):
    """遍历候选 slug，返回 (解析结果, 来源URL, 日志行)。"""
    started = time.time()
    last_err = ""
    for slug in _slug_variants(region):
        url = ERANK_BASE + slug + "/"
        try:
            resp = get(session, url, retries=2)
        except SourceError as err:
            last_err = str(err)
            continue
        try:
            parsed = parse_report(resp.text)
        except SourceError as err:
            last_err = f"{url} -> {err}"
            continue
        parsed["region"] = region
        parsed["url"] = url
        polite_sleep()
        return parsed, url, {
            "source": f"eRank 月度报告 ({region.upper()})",
            "status": "成功",
            "strategy": "静态页面解析",
            "count": len(parsed["top20"]),
            "seconds": round(time.time() - started, 1),
            "note": f"报告日期 {parsed['report_date'] or '未识别'}",
        }

    return None, "", {
        "source": f"eRank 月度报告 ({region.upper()})",
        "status": "失败",
        "strategy": "静态页面解析",
        "count": 0,
        "seconds": round(time.time() - started, 1),
        "note": last_err or "所有候选 URL 均未命中",
    }


def collect(session, regions):
    results, logs = [], []
    for region in regions:
        parsed, url, log = collect_region(session, region)
        logs.append(log)
        if parsed:
            results.append(parsed)
        polite_sleep()
    return results, logs


# ---------------------------------------------------------------- Open API

def fetch_open_api(session, keywords, api_key, limit=1):
    """Etsy 官方 API：取每个词的在售 listing 数，作为竞争强度代理。

    免费申请：https://developers.etsy.com/  拿到 keystring 后
    在仓库设置里加 secret ETSY_API_KEY 即可启用。
    """
    if not api_key:
        return {}, {"source": "Etsy Open API", "status": "跳过",
                    "strategy": "官方API", "count": 0, "seconds": 0,
                    "note": "未配置 ETSY_API_KEY"}
    started = time.time()
    out = {}
    for kw in keywords:
        try:
            resp = get(
                session,
                "https://openapi.etsy.com/v3/application/listings/active",
                params={"keywords": kw, "limit": limit},
                headers={"x-api-key": api_key, "accept": "application/json"},
                retries=2,
            )
            out[kw] = resp.json().get("count")
        except SourceError:
            out[kw] = None
        polite_sleep(0.6, 1.4)
    ok = sum(1 for v in out.values() if v is not None)
    return out, {"source": "Etsy Open API", "status": "成功" if ok else "失败",
                 "strategy": "官方API", "count": ok,
                 "seconds": round(time.time() - started, 1),
                 "note": f"{ok}/{len(keywords)} 个关键词取到数"}
