# -*- coding: utf-8 -*-
"""YouTube 社媒升温词：免 Key 抓「按发布时间排序」的搜索结果，对比「本周内」近 3 天 vs 前 4 天。

思路借鉴 last30days（mvanhorn/last30days-skill）的 keyless YouTube 通道 +
「近期 vs 前期」窗口对比，但不引入它的引擎依赖，只抓工作台需要的结构化数据：
  - 每个查询词抓 YouTube 搜索页「本周」筛选（sp=EgIIAw%3D%3D），解析 ytInitialData 里的 videoRenderer；
    实测该筛选拿到的都是 7 天内的新视频（默认排序/上传时间排序混着几个月前的旧视频）；
  - 取标题、发布时间（相对时间 → 天数）、播放量、频道；
  - 只保留 7 天内的视频；近 3 天为「现在」，第 3-7 天为「之前」；
  - 从标题抽 1~3 词词组，统计出现在多少个视频标题里，按 现在/之前 的 lift 找升温词。

结果写到 latest_rising_radar.json 的 social 字段（与 Amazon 升温榜同文件，工作台只多读一个字段）。
不估算销量、不估算搜索量，只回答「最近 YouTube 上哪个产品词被提得更多了」。
"""

from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timezone
from urllib.parse import urlencode

from . import rising_radar

SCHEMA_VERSION = "1.0"
SOURCE = "youtube"
WINDOW_DAYS = 7           # 只扫描最近 7 天上传的视频（YouTube「本周」筛选）
RECENT_DAYS = 3           # 「现在」窗口：最近 3 天
PREV_DAYS = 7             # 「之前」窗口：第 3~7 天
KEYWORD_MIN_NOW = 3       # 近 3 天至少出现在 3 个视频标题里
KEYWORD_MIN_LIFT = 1.6    # (now+1)/(prev+1) 至少 1.6 倍
KEYWORD_MIN_DELTA = 2     # 绝对增量至少 2
KEYWORD_LIMIT = 40
VIDEO_LIMIT = 24
PAGE_TIMEOUT = 25
QUERY_DELAY = 0.6

DEFAULT_QUERIES = [
    "amazon home decor finds",
    "amazon home finds",
    "amazon home must haves",
    "amazon kitchen gadgets",
    "amazon kitchen finds",
    "amazon bedroom decor",
    "amazon bathroom decor",
    "amazon wall decor",
    "amazon furniture finds",
    "amazon new arrivals home",
    "amazon home upgrades",
    "home decor trends",
    "home decor on a budget",
    "cozy living room ideas",
    "small apartment organization",
    "home organization ideas",
    "amazon organizing hacks",
    "amazon cleaning gadgets",
    "small space hacks",
    "tiktok made me buy it home",
    "viral amazon products",
    "amazon gift ideas home",
    "ikea hacks home",
    "target home finds",
    "walmart home finds",
]

# 平台/泛化词不进升温词：它们常年挂在标题里，属于查询词本身而不是产品信号
EXTRA_STOPWORDS = set("""
amazon tiktok shorts short video videos ideas idea diy trend trends viral find finds haul
review reviews must haves haves product products thing things stuff makeover decor
decorating decoration decorations home house room rooms apartment aesthetic style design
interior inspo inspiration modern cozy living bedroom kitchen bathroom organization
organizing top easy cheap budget best new vs ft feat featuring official
actually really literally honestly finally probably basically definitely absolutely instantly
tried tested testing using used found find looking looks look want wants wanted need
needs needed love loves loved favorite favourites favorite amazing insane genius perfect
stop starts start keep keeps getting gets got went going come comes came take takes
didnt doesnt dont wont cant isnt arent wasnt werent im ive id ill youre youve theyre
everyday daily simple simply ultimate complete full guide tips tip tricks trick hacks walmart target ikea costco
hack ways way list watch watching video videos shorts short reel reels viral trending
buy buys buying bought purchase purchases worth affordable expensive price prices cost costs deal deals sale sales
shop shopping store stores everyone everybody everything anything something wish sooner like unlike
before after during while until since glowing glow elevate elevated upgrade upgrades reset hosting
essentials beautiful pretty cute gorgeous stunning collection collections
don won doesn isn aren wasn weren couldn shouldn wouldn
""".split())

_STOPWORDS = set(rising_radar.STOPWORDS) | EXTRA_STOPWORDS
_TOKEN_RE = re.compile(r"[^a-z0-9]+")
# YouTube 搜索页给的是缩写：'3d ago' / '2w ago' / '4mo ago' / '9h ago' / '2y ago'
_AGE_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(seconds?|secs?|minutes?|mins?|hours?|hrs?|days?|weeks?|wks?|"
    r"months?|mos?|mo|years?|yrs?|s|m|h|d|w|y)\s+ago", re.I)
_VIEW_RE = re.compile(r"([\d.,]+)\s*([kmb]?)\s*views?", re.I)

_AGE_FACTOR = {
    "second": 1.0 / 86400, "minute": 1.0 / 1440, "hour": 1.0 / 24,
    "day": 1.0, "week": 7.0, "month": 30.0, "year": 365.0,
}


def _now_utc():
    return datetime.now(timezone.utc)


def _age_unit_key(raw):
    unit = str(raw or "").lower()
    if unit.startswith("s"):
        return "second"
    if unit in ("mo", "mos", "month", "months"):
        return "month"
    if unit.startswith("m"):
        return "minute"
    if unit.startswith("h"):
        return "hour"
    if unit.startswith("d"):
        return "day"
    if unit.startswith("w"):
        return "week"
    if unit.startswith("y"):
        return "year"
    return ""


def parse_age_days(label):
    """把 YouTube 的相对发布时间换成天数：'3 days ago' / '4mo ago' / '9h ago' / '2w ago'。"""
    m = _AGE_RE.search(str(label or ""))
    if not m:
        return None
    key = _age_unit_key(m.group(2))
    try:
        return float(m.group(1)) * _AGE_FACTOR[key]
    except (KeyError, ValueError):
        return None


def parse_views(text):
    """'1.2M views' / '12K views' / '1,234 views' / 'No views' → int。"""
    raw = str(text or "").strip()
    if not raw:
        return None
    if re.search(r"\bno views?\b", raw, re.I):
        return 0
    m = _VIEW_RE.search(raw)
    if not m:
        return None
    try:
        num = float(m.group(1).replace(",", ""))
    except ValueError:
        return None
    unit = m.group(2).lower()
    mult = {"": 1, "k": 1000, "m": 1000000, "b": 1000000000}[unit]
    return int(round(num * mult))


def _text_of(value):
    if isinstance(value, dict):
        if value.get("simpleText"):
            return str(value["simpleText"])
        runs = value.get("runs")
        if isinstance(runs, list):
            return "".join(str(r.get("text") or "") for r in runs if isinstance(r, dict))
        return ""
    return str(value or "")


def _walk_video_renderers(node):
    if isinstance(node, dict):
        renderer = node.get("videoRenderer")
        if isinstance(renderer, dict):
            yield renderer
        for child in node.values():
            yield from _walk_video_renderers(child)
    elif isinstance(node, list):
        for child in node:
            yield from _walk_video_renderers(child)


def extract_videos(page_html):
    """解析 YouTube 搜索页 HTML，返回 [{id,title,age_label,age_days,views,channel}]。"""
    page = str(page_html or "")
    marker = re.search(r"ytInitialData\s*=\s*", page)
    if not marker:
        return []
    brace = page.find("{", marker.end())
    if brace < 0:
        return []
    try:
        payload, _ = json.JSONDecoder().raw_decode(page[brace:])
    except ValueError:
        return []
    out, seen = [], set()
    for video in _walk_video_renderers(payload):
        vid = str(video.get("videoId") or "").strip()
        title = _text_of(video.get("title")).strip()
        if not vid or not title or vid in seen:
            continue
        seen.add(vid)
        age_label = _text_of(video.get("publishedTimeText")).strip()
        owner = video.get("ownerText") or video.get("longBylineText") or {}
        channel = ""
        if isinstance(owner, dict) and owner.get("runs"):
            channel = str(owner["runs"][0].get("text") or "")
        out.append({
            "id": vid,
            "title": title,
            "age_label": age_label,
            "age_days": parse_age_days(age_label),
            "views": parse_views(_text_of(video.get("viewCountText"))),
            "channel": channel,
        })
    return out


def search_url(query):
    # sp=EgIIAw==：YouTube「本周」筛选（urlencode 会编码成 EgIIAw%3D%3D）；gl/hl 偏美国英语区
    return "https://www.youtube.com/results?" + urlencode(
        {"search_query": query, "sp": "EgIIAw==", "hl": "en", "gl": "US"})


def _http_get(url, timeout=PAGE_TIMEOUT):
    import requests  # 延迟导入：单元测试解析逻辑时不需要联网依赖

    resp = requests.get(url, timeout=timeout, headers={
        "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"),
        "Accept-Language": "en-US,en;q=0.9",
    })
    resp.raise_for_status()
    return resp.text


def _grams(title):
    """按停用词/数字/短词切段，只在段内拼 1~3 词词组，避免跨过被删词拼出假词组。"""
    tokens = _TOKEN_RE.sub(" ", str(title or "").lower()).split()
    segments, cur = [], []
    for word in tokens:
        if len(word) <= 1 or any(ch.isdigit() for ch in word) or word in _STOPWORDS:
            if cur:
                segments.append(cur)
                cur = []
        else:
            cur.append(word)
    if cur:
        segments.append(cur)
    out = set()
    for seg in segments:
        for size in (1, 2, 3):
            for idx in range(len(seg) - size + 1):
                gram = seg[idx:idx + size]
                if size == 1 and len(gram[0]) < 5:
                    continue
                out.add(" ".join(gram))
    return out


def _video_row(video, query):
    return {
        "title": video.get("title") or "",
        "url": "https://www.youtube.com/watch?v=" + str(video.get("id") or ""),
        "published": video.get("age_label") or "",
        "age_days": video.get("age_days"),
        "views": video.get("views"),
        "channel": video.get("channel") or "",
        "query": query,
    }


def rising_keywords(videos):
    """输入带 age_days 的视频列表，输出 [{term, now, prev, delta, lift, queries, examples}]。"""
    now_docs, prev_docs = [], []
    for video in videos or []:
        age = video.get("age_days")
        if age is None:
            continue
        if age <= RECENT_DAYS:
            bucket = now_docs
        elif age <= PREV_DAYS:
            bucket = prev_docs
        else:
            continue
        bucket.append(video)

    def count(docs):
        counts = {}
        for video in docs:
            for gram in _grams(video.get("title")):
                counts[gram] = counts.get(gram, 0) + 1
        return counts

    now_counts, prev_counts = count(now_docs), count(prev_docs)
    queries, examples, now_views = {}, {}, {}
    for video in now_docs:
        for gram in _grams(video.get("title")):
            q = str(video.get("query") or "")
            if q and q not in queries.setdefault(gram, []):
                queries[gram].append(q)
            examples.setdefault(gram, [])
            if len(examples[gram]) < 2:
                examples[gram].append(str(video.get("title") or "")[:96])
            now_views[gram] = now_views.get(gram, 0) + int(video.get("views") or 0)

    rows = []
    for gram, now in now_counts.items():
        prev = prev_counts.get(gram, 0)
        delta = now - prev
        lift = round((now + 1) / float(prev + 1), 2)
        if now < KEYWORD_MIN_NOW or lift < KEYWORD_MIN_LIFT or delta < KEYWORD_MIN_DELTA:
            continue
        rows.append({
            "term": gram,
            "now": now,
            "prev": prev,
            "delta": delta,
            "lift": lift,
            "queries": queries.get(gram, []),
            "examples": examples.get(gram, []),
            "views": now_views.get(gram, 0),
        })
    # 长词组已经覆盖的单词不再单列（如有了 'last minute' 就不再列 'minute'）
    count_by_term = {r["term"]: r["now"] for r in rows}
    kept = []
    for row in rows:
        term = row["term"]
        covered = False
        for other, other_count in count_by_term.items():
            if other == term or other_count != row["now"]:
                continue
            # term 是 other 的连续子词组（单词或短词组）且次数相同 → 只保留更长的那个
            if (" " + term + " ") in (" " + other + " "):
                covered = True
                break
        if covered:
            continue
        kept.append(row)
    kept.sort(key=lambda x: (-x["delta"], -x["lift"], -x["now"], x["term"]))
    return kept[:KEYWORD_LIMIT]


def build(videos, queries, errors=None, generated_at=None):
    in_window = [v for v in videos
                 if v.get("age_days") is not None and v["age_days"] <= WINDOW_DAYS]
    recent = [v for v in in_window if v["age_days"] <= RECENT_DAYS]
    prev = [v for v in in_window if RECENT_DAYS < v["age_days"] <= PREV_DAYS]
    recent_top = sorted(recent, key=lambda v: -(v.get("views") or 0))[:VIDEO_LIMIT]
    return {
        "schema_version": SCHEMA_VERSION,
        "source": SOURCE,
        "generated_at": generated_at or time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "window_days": WINDOW_DAYS,
        "recent_days": RECENT_DAYS,
        "prev_days": PREV_DAYS,
        "queries": list(queries or []),
        "stats": {
            "queries_total": len(queries or []),
            "queries_ok": len(set(v.get("query") for v in in_window if v.get("query"))),
            "videos_scanned": len(in_window),
            "recent": len(recent),
            "prev": len(prev),
            "keywords": 0,
        },
        "keywords": [],
        "videos": [_video_row(v, v.get("query") or "") for v in recent_top],
        "errors": list(errors or []),
    }


def collect(queries=None, fetcher=None, sleep=QUERY_DELAY, now=None):
    """抓取 + 计算，返回 social payload。单个查询失败只记 errors，不中断。"""
    queries = list(queries or DEFAULT_QUERIES)
    fetch = fetcher or _http_get
    errors, videos = [], []
    for idx, query in enumerate(queries):
        try:
            html = fetch(search_url(query))
            for video in extract_videos(html):
                video["query"] = query
                videos.append(video)
        except Exception as exc:  # noqa: BLE001
            errors.append("%s: %s" % (query, str(exc)[:150]))
        if sleep and idx < len(queries) - 1:
            time.sleep(sleep)
    payload = build(videos, queries, errors=errors)
    payload["keywords"] = rising_keywords(videos)
    payload["stats"]["keywords"] = len(payload["keywords"])
    return payload


def attach(target_dir, payload, config=None, fetcher=None, sleep=QUERY_DELAY):
    """抓一轮社媒升温词并写回 latest_rising_radar.json 的 social 字段。"""
    cfg = config if isinstance(config, dict) else {}
    if cfg.get("enabled") is False:
        return payload
    queries = cfg.get("queries") or DEFAULT_QUERIES
    payload["social"] = collect(queries, fetcher=fetcher, sleep=sleep)
    path = os.path.join(target_dir, "latest_rising_radar.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    return payload


def _main():
    import argparse

    parser = argparse.ArgumentParser(description="YouTube 社媒升温词（免 Key）")
    parser.add_argument("--update", default="", help="把结果合并写进该目录的 latest_rising_radar.json")
    parser.add_argument("--queries", default="", help="逗号分隔的自定义查询词")
    args = parser.parse_args()
    queries = [q.strip() for q in args.queries.split(",") if q.strip()] or DEFAULT_QUERIES
    data = collect(queries)
    if args.update:
        path = os.path.join(args.update, "latest_rising_radar.json")
        payload = {}
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as fh:
                payload = json.load(fh)
        payload["social"] = data
        os.makedirs(args.update, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
    print(json.dumps({
        "stats": data["stats"],
        "errors": data["errors"],
        "keywords": [{"term": k["term"], "now": k["now"], "prev": k["prev"],
                      "lift": k["lift"], "queries": k["queries"]} for k in data["keywords"]],
        "videos": [{"title": v["title"], "views": v["views"], "published": v["published"]}
                   for v in data["videos"][:5]],
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    _main()
