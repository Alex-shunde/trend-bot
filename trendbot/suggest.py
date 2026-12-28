# -*- coding: utf-8 -*-
"""搜索意图词采集：Amazon / eBay / Bing 搜索建议 + Google Trends 相关查询（免费公开入口）。

为什么单独做这一层：
  · 下拉词是用户在搜索框里**亲手敲进去**的词，比榜单、比帖子都更靠前——
    它是需求还没被商品满足时的原始表达。
  · 三个接口都免登录、免 API key、返回 JSON，本机和 GitHub Actions 都能跑。
  · 同一个词同时出现在多个平台的下拉里，说明这不是某个站点的偶然，而是跨平台需求。

这里只做「采回来 + 归一化 + 跨平台计数」，不做任何销量/规模的推断。
"""

import json
import re
import time
from datetime import datetime, timezone
from urllib.parse import quote_plus

PROVIDERS = (
    {"key": "amazon", "label": "Amazon 搜索框", "next_word": True, "letter_suffix": False},
    {"key": "ebay", "label": "eBay 搜索框", "next_word": False, "letter_suffix": True},
    {"key": "bing", "label": "Bing 搜索框", "next_word": False, "letter_suffix": True},
)
# 字母后缀补全：搜 seed + "s" / "w" / "d"，能拿到 "home decor styles"
# "home decor wall art" 这类按首字母分组的真实长尾。实测 eBay / Bing 都支持。
DEFAULT_LETTERS = "swd"

AMAZON_URL = ("https://completion.amazon.com/api/2017/suggestions"
              "?mid=ATVPDKIKX0DER&alias=aps&prefix={prefix}")
EBAY_URL = "https://autosug.ebay.com/autosug?kwd={prefix}&sId=0&fmt=json"
BING_URL = "https://api.bing.com/osjson.aspx?query={prefix}"
GOOGLE_TRENDS_URL = "https://trends.google.com/trends/api/autocomplete/{prefix}?hl=en-US&tz=360"


def _clean_term(value):
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    text = text.strip("\"'.,;:!?")
    return text


def parse_amazon(text):
    """Amazon completion 返回 {"suggestions":[{"value": "..."}]}。"""
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return []
    out = []
    for item in data.get("suggestions") or []:
        if isinstance(item, dict):
            out.append(item.get("value"))
        elif isinstance(item, str):
            out.append(item)
    return [term for term in (_clean_term(x) for x in out) if term]


def parse_ebay(text):
    """eBay autosug 返回 /**/vjo...._do({...}) 包装的回调文本。"""
    if not text:
        return []
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return []
    try:
        data = json.loads(text[start:end + 1])
    except ValueError:
        return []
    suggestions = ((data.get("res") or {}).get("sug")) or []
    return [term for term in (_clean_term(x) for x in suggestions) if term]


def parse_bing(text):
    """Bing osjson 返回 ["seed", ["suggestion", ...], ...]。"""
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return []
    if not isinstance(data, list) or len(data) < 2 or not isinstance(data[1], list):
        return []
    return [term for term in (_clean_term(x) for x in data[1]) if term]


def _google_trends_default(text):
    """Decode the public autocomplete payload after removing Google's anti-XSSI prefix."""
    if not text:
        return {}
    body = str(text).lstrip()
    if body.startswith(")]}'"):
        body = body[4:].lstrip(" \\t\\r\\n,")
    try:
        data = json.loads(body)
    except (TypeError, ValueError):
        return {}
    return data.get("default") or {}


def parse_google_trends(text):
    """Return related search queries only; topics are kept in a separate field."""
    default = _google_trends_default(text)
    values = []
    for item in (default.get("queries") or []):
        if isinstance(item, dict):
            values.append(item.get("query") or item.get("name"))
    return [term for term in (_clean_term(x) for x in values) if term]


def parse_google_trends_topics(text):
    """Return Google Trends topic/entity suggestions separately from search queries."""
    default = _google_trends_default(text)
    values = []
    for item in (default.get("topics") or []):
        if isinstance(item, dict):
            values.append(item.get("title"))
    return [term for term in (_clean_term(x) for x in values) if term]


def _url_for(provider_key, prefix):
    encoded = quote_plus(prefix)
    if provider_key == "amazon":
        return AMAZON_URL.format(prefix=encoded)
    if provider_key == "ebay":
        return EBAY_URL.format(prefix=encoded)
    if provider_key == "google_trends":
        return GOOGLE_TRENDS_URL.format(prefix=encoded)
    return BING_URL.format(prefix=encoded)


PARSERS = {"amazon": parse_amazon, "ebay": parse_ebay, "bing": parse_bing,
           "google_trends": parse_google_trends}


def _fetch_terms(session, provider_key, prefix, timeout=10, attempts=2):
    """返回 (terms, error)。失败不抛异常，交给上层统计。

    Bing 从 GitHub Actions 的 Azure 出口偶尔回 HTTP 204（空体，不是错误码），
    单次请求就报废太亏，所以 204/5xx/解析失败时再试一次，200 且解析出词直接返回。
    """
    url = _url_for(provider_key, prefix)
    last = "未请求"
    for attempt in range(max(1, attempts)):
        try:
            response = session.get(url, timeout=timeout,
                                   headers={"accept": "application/json,text/javascript,*/*"})
        except Exception as exc:  # requests 的各层异常统一折算成文本
            last = "{}: {}".format(type(exc).__name__, str(exc)[:120])
            time.sleep(0.8)
            continue
        status = getattr(response, "status_code", 200)
        if status == 200:
            try:
                body = response.text
            except Exception as exc:
                last = "读取响应失败: {}".format(exc)
                body = ""
            if body:
                terms = PARSERS[provider_key](body)
                if terms:
                    return terms, ""
                last = "返回体无法解析（{} 字节）".format(len(body))
            else:
                last = "HTTP 200 但响应为空"
        else:
            last = "HTTP {}".format(status)
        if status not in (200, 204, 429, 500, 502, 503):
            break  # 4xx 明确不可重试，直接返回
        time.sleep(1.2)
    return [], last


def collect_google_trends(session, keyword, timeout=10):
    """One keyless Google Trends autocomplete request; failure never blocks the task."""
    prefix = _clean_term(keyword)
    provider = {"key": "google_trends", "label": "Google Trends 相关查询",
                "status": "失败", "count": 0, "error": "", "prefix": prefix, "depth": "related"}
    if not prefix:
        provider["error"] = "keyword is required"
        return [], provider
    try:
        response = session.get(_url_for("google_trends", prefix), timeout=timeout,
                               headers={"accept": "application/json,text/plain,*/*"})
        response.raise_for_status()
        body = getattr(response, "text", "")
        terms = parse_google_trends(body)
        topics = parse_google_trends_topics(body)
        provider["status"] = "成功" if (terms or topics) else "无结果"
        provider["count"] = len(terms)
        provider["topic_count"] = len(topics)
        provider["topics"] = topics
        if not terms and not topics:
            provider["error"] = "Google Trends autocomplete returned no related queries or topics"
        return terms, provider
    except Exception as exc:
        provider["error"] = "{}: {}".format(type(exc).__name__, str(exc)[:120])
        return [], provider


def collect(session, keyword, expand=True, timeout=10, max_sub_expansions=2,
            letters=DEFAULT_LETTERS):
    """采集一个关键词的下拉词。

    expand=True 时追加三类补全（每个平台各自尝试，失败只记录不中断）：
      · next_word  ：keyword + 空格，让 Amazon 补下一个词
      · long_tail  ：把 Amazon base 里靠前的词再补一次下一个词
      · letter     ：keyword + 字母（eBay / Bing），按首字母分组的长尾
    单次调用最多 12 个请求，实测 12~15 秒。
    """
    keyword = _clean_term(keyword)
    if not keyword:
        raise ValueError("keyword is required")
    started = time.time()
    seed_key = keyword.casefold()
    provider_stats = []
    terms = {}

    def record(pool, providers, depth):
        for rank, term in enumerate(pool, start=1):
            if not term:
                continue
            key = term.casefold()
            entry = terms.setdefault(key, {
                "term": term, "providers": [], "best_rank": rank, "depths": [],
                "rank_best_by_provider": {},
            })
            if providers not in entry["providers"]:
                entry["providers"].append(providers)
            entry["best_rank"] = min(entry["best_rank"], rank)
            previous = entry["rank_best_by_provider"].get(providers)
            if previous is None or rank < previous:
                entry["rank_best_by_provider"][providers] = rank
            if depth not in entry["depths"]:
                entry["depths"].append(depth)

    def probe(provider, prefix, depth, interval=0.4):
        time.sleep(interval)  # 免费接口，给一点间隔，别把人打成限流
        pool, error = _fetch_terms(session, provider["key"], prefix, timeout=timeout)
        if pool:
            record(pool, provider["key"], depth)
        provider_stats.append({
            "key": provider["key"], "label": provider["label"],
            "status": "成功" if pool else "失败", "count": len(pool),
            "error": error, "prefix": prefix, "depth": depth,
        })
        return pool

    for provider in PROVIDERS:
        base_pool = probe(provider, keyword, "base", interval=0)
        if not base_pool or not expand:
            continue
        if provider["next_word"]:
            probe(provider, keyword + " ", "next_word")
            for seed in [t for t in base_pool if t.casefold() != seed_key][:max_sub_expansions]:
                probe(provider, seed + " ", "long_tail")
        if provider["letter_suffix"] and letters:
            for letter in letters:
                probe(provider, "{} {}".format(keyword, letter), "letter", interval=0.3)

    rows = []
    for key, entry in terms.items():
        if key == seed_key:
            continue  # 种子词本身不算发现
        item = {
            "term": entry["term"],
            "keyword": entry["term"],
            "providers": entry["providers"],
            "provider_count": len(entry["providers"]),
            "best_rank": entry["best_rank"],
            "depths": entry["depths"],
            "contains_keyword": keyword.casefold() in key,
        }
        rows.append(item)
    rows.sort(key=lambda x: (-x["provider_count"], x["best_rank"], x["term"].casefold()))
    for idx, item in enumerate(rows, start=1):
        item["rank"] = idx
    generated_at = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    return {
        "schema_version": "1.0",
        "keyword": keyword,
        "generated_at": generated_at,
        "count": len(rows),
        "cross_platform_count": sum(1 for item in rows if item["provider_count"] >= 2),
        "cross_source_count": sum(1 for item in rows if item["provider_count"] >= 2),
        "providers": provider_stats,
        "terms": rows,
        "seconds": round(time.time() - started, 1),
        "method": ("Amazon completion / eBay autosug / Bing osjson 搜索建议 + Google Trends 公开 autocomplete 相关查询；"
                   "逐来源保留原始排名，跨来源同词按出现来源数排序。下拉词只反映搜索意图，"
                   "不代表实际销量或搜索量级。"),
    }
