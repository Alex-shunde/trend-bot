# -*- coding: utf-8 -*-
"""One-off keyword discovery over publicly indexed social-platform pages.

This is a search-engine index adapter, not native platform search or scraping.
Only platform-host-verified URLs are emitted; each result remains an
unverified discovery lead until a researcher opens and checks the source.
"""
from __future__ import annotations

import os
import re
import json
import html
import hashlib
import time
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlencode, urlparse, urlunparse, parse_qsl, unquote

import requests

from trendbot.consumer_trends import clean_keyword_signals, persist_trend_payload, slugify

try:
    from trendbot import suggest as suggest_channel
except Exception:  # 独立运行脚本时 trendbot 不在 sys.path 也不应中断任务
    suggest_channel = None

DOMAINS = {
    "reddit": ["reddit.com"],
    "facebook": ["facebook.com"],
    "tiktok": ["tiktok.com"],
    "youtube": ["youtube.com", "youtu.be"],
    "instagram": ["instagram.com"],
    "pinterest": ["pinterest.com"],
}
# Reddit 免登录公开归档接口（Arctic Shift）。Reddit 官方 search.json 在 GitHub Actions
# 出口会被 403 拦截，所以 Reddit 主通道改为归档接口：按「版块 + 关键词 + 时间窗」检索真实帖文。
ARCHIVE_API = "https://arctic-shift.photon-reddit.com/api/posts/search"
ARCHIVE_SUBREDDITS = [
    "HomeDecorating", "interiordecorating", "InteriorDecorating", "DesignMyRoom",
    "malelivingspace", "femalelivingspace", "CozyPlaces", "AmateurRoomPorn",
]
PROMO_SUBREDDIT_HINTS = ("deals", "dealz", "coupon", "promo", "classified", "forsale", "shoppingdeals")
ARCHIVE_FIELDS = "id,title,selftext,created_utc,score,num_comments,subreddit,author,over_18,link_flair_text"
TRACKING_PARAMS = {
    "fbclid", "gclid", "ref", "ref_src", "utm_source", "utm_medium",
    "utm_campaign", "utm_term", "utm_content",
}
STOPWORDS = {
    "about", "after", "again", "also", "am", "an", "and", "are", "as", "at",
    "be", "because", "been", "before", "being", "best", "between", "but", "by",
    "can", "could", "decor", "did", "do", "does", "dont", "for", "from", "get",
    "d", "don", "doesn", "got", "had", "has", "have", "he", "her", "him", "his",
    "how", "i", "if", "im", "in", "into", "is", "isn", "it", "its", "ive", "just",
    "like", "ll", "m", "made", "make", "me", "more", "most", "my", "new", "no",
    "not", "now", "of", "on", "or", "our", "out", "over", "re", "really", "s",
    "she", "so", "some", "t", "than", "that",
    "the", "their", "them", "then", "there", "these", "they", "this", "those",
    "through", "to", "too", "up", "us", "ve", "very", "was", "wasn", "we",
    "were", "what", "when", "where", "which", "while", "with", "won", "would",
    "wouldn", "you", "your",
}


def clean(value: str | None) -> str:
    value = html.unescape(re.sub(r"<[^>]+>", " ", value or ""))
    return re.sub(r"\s+", " ", value).strip()


def normalize_url(value: str) -> str:
    """Normalize a URL for cross-platform deduplication."""
    try:
        parsed = urlparse((value or "").strip())
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return ""
        host = parsed.hostname.lower().rstrip(".").removeprefix("www.")
        path = parsed.path.rstrip("/") or "/"
        query = sorted(
            (key, val) for key, val in parse_qsl(parsed.query, keep_blank_values=True)
            if key.lower() not in TRACKING_PARAMS
        )
        return urlunparse(("https", host, path, "", urlencode(query), ""))
    except (TypeError, ValueError):
        return ""


def unwrap_search_url(value: str) -> str:
    """Extract the destination from Bing's common click-tracking URL formats."""
    try:
        current = (value or "").strip()
        for _ in range(3):
            parsed = urlparse(current)
            host = (parsed.hostname or "").lower().removeprefix("www.")
            if host == "duckduckgo.com":
                params = dict(parse_qsl(parsed.query, keep_blank_values=True))
                target = params.get("uddg") or params.get("url") or ""
                if target.startswith(("http://", "https://")):
                    current = unquote(target)
                    continue
                return current
            if host != "bing.com":
                return current
            params = dict(parse_qsl(parsed.query, keep_blank_values=True))
            target = params.get("url") or params.get("u") or params.get("r") or ""
            target = target.strip()
            for _ in range(3):
                decoded = unquote(target)
                if decoded == target:
                    break
                target = decoded
            if target.startswith("a1"):
                import base64
                token = target[2:]
                token += "=" * (-len(token) % 4)
                try:
                    decoded = base64.urlsafe_b64decode(token.encode("ascii")).decode("utf-8", "ignore").strip()
                    if decoded.startswith(("http://", "https://")):
                        target = decoded
                except (ValueError, UnicodeError):
                    pass
            if target.startswith(("http://", "https://")):
                current = target
                continue
            return current
        return current
    except (TypeError, ValueError):
        return value


def resolve_search_result_url(session: requests.Session, value: str) -> str:
    """Resolve Bing click redirects, but never follow arbitrary third-party URLs."""
    candidate = unwrap_search_url(value)
    try:
        parsed = urlparse(candidate)
        host = (parsed.hostname or "").lower().removeprefix("www.")
        if host not in ("bing.com", "duckduckgo.com"):
            return candidate
        response = session.get(candidate, timeout=12, allow_redirects=True)
        final_url = getattr(response, "url", "") or ""
        if final_url:
            return unwrap_search_url(final_url)
    except (requests.RequestException, TypeError, ValueError):
        pass
    return candidate

def belongs_to_platform(url: str, domains: list[str]) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower().rstrip(".")
        return any(host == domain or host.endswith("." + domain) for domain in domains)
    except ValueError:
        return False


def is_platform_content_url(platform: str, url: str) -> bool:
    """Reject storefront/search/category URLs; retain actual posts, pins, videos, and threads."""
    parsed = urlparse(url)
    host, path = (parsed.hostname or "").lower(), parsed.path.lower()
    if platform == "reddit":
        return "/comments/" in path
    if platform == "facebook":
        if "marketplace" in host or "/marketplace/" in path:
            return False
        return any(token in path for token in ("/posts/", "/permalink/", "/videos/", "/reel/", "/share/p/", "/photo/"))
    if platform == "tiktok":
        if host == "shop.tiktok.com" or host.endswith(".shop.tiktok.com"):
            return False
        return "/video/" in path or path.startswith("/t/")
    if platform == "youtube":
        return path == "/watch" or path.startswith("/shorts/")
    if platform == "instagram":
        return path.startswith("/p/") or path.startswith("/reel/") or path.startswith("/tv/")
    if platform == "pinterest":
        return path.startswith("/pin/")
    return False


def parse_published(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = parsedate_to_datetime(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone.utc)
        except (TypeError, ValueError, OverflowError):
            return None


def is_relevant(keyword: str, title: str, description: str) -> bool:
    """Conservative match: exact phrase or >= half of distinct query tokens."""
    text = (title + " " + description).casefold()
    phrase = " ".join(keyword.casefold().split())
    if phrase and re.search(r"(?<![a-z0-9])" + re.escape(phrase) + r"(?![a-z0-9])", text):
        return True
    terms = set(re.findall(r"[a-z0-9]+", phrase))
    if not terms:
        return False
    matched = sum(bool(re.search(r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])", text)) for term in terms)
    return matched / len(terms) >= 0.5


def extract_keyword_signals(items: list[dict], seed_keyword: str = "") -> list[dict]:
    """Extract de-noised product/need phrases from unique evidence records."""
    return clean_keyword_signals(items, seed_keyword=seed_keyword, limit=160)


class BingHtmlResultParser(HTMLParser):
    """Extract organic results from Bing's standard HTML result page."""
    def __init__(self):
        super().__init__()
        self.items = []
        self.current = None
        self.in_h2 = False
        self.in_p = False
        self.in_link = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = (attrs.get("class") or "").split()
        if tag == "li" and "b_algo" in classes:
            self.current = {"title": "", "link": "", "description": ""}
        elif self.current is not None:
            if tag == "h2":
                self.in_h2 = True
            elif tag == "a" and self.in_h2 and not self.current["link"]:
                self.current["link"] = attrs.get("href", "")
                self.in_link = True
            elif tag == "p" and not self.current["description"]:
                self.in_p = True

    def handle_data(self, data):
        if self.current is None:
            return
        if self.in_h2:
            self.current["title"] += data
        elif self.in_p:
            self.current["description"] += data

    def handle_endtag(self, tag):
        if tag == "h2":
            self.in_h2 = False
            self.in_link = False
        elif tag == "p":
            self.in_p = False
        elif tag == "li" and self.current is not None:
            self.items.append({key: clean(value) for key, value in self.current.items()})
            self.current = None


class DuckDuckGoHtmlResultParser(HTMLParser):
    """Extract organic search results from DuckDuckGo's HTML endpoint."""
    def __init__(self):
        super().__init__()
        self.items = []
        self.current = None
        self.capture = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = (attrs.get("class") or "").split()
        if tag == "a" and "result__a" in classes:
            self.current = {"title": "", "link": attrs.get("href", ""), "description": ""}
            self.capture = "title"
        elif tag in ("a", "td", "div") and any(x in classes for x in ("result__snippet", "result-snippet")) and self.current is not None:
            self.capture = "description"

    def handle_data(self, data):
        if self.current is not None and self.capture:
            self.current[self.capture] += data

    def handle_endtag(self, tag):
        if tag == "a" and self.capture == "title" and self.current is not None:
            self.capture = None
        elif self.capture == "description" and tag in ("a", "td", "div"):
            self.capture = None
            if self.current is not None:
                self.items.append({key: clean(value) for key, value in self.current.items()})
                self.current = None


def parse_google_results(response) -> list[dict]:
    """Extract Google organic links, including /url?q= redirect wrappers."""
    source = getattr(response, "text", "") or getattr(response, "content", b"").decode("utf-8", "replace")
    rows = []
    pattern = re.compile(r"""<a\b[^>]*href=["']([^"']+)["'][^>]*>\s*<h3[^>]*>(.*?)</h3>""", re.I | re.S)
    for raw_link, title_html in pattern.findall(source):
        link = html.unescape(raw_link)
        parsed = urlparse(link)
        if not parsed.scheme or not parsed.netloc or "google." in (parsed.hostname or ""):
            params = dict(parse_qsl(parsed.query, keep_blank_values=True))
            link = params.get("q") or params.get("url") or link
        link = unquote(link)
        title = clean(title_html)
        if title and link.startswith(("http://", "https://")):
            rows.append({"title": title, "link": link, "description": "", "published": ""})
    return rows





def parse_search_results(response) -> list[dict]:
    """Support Bing HTML (preferred) and RSS (legacy/test fixture)."""
    content = getattr(response, "content", b"") or b""
    try:
        root = ET.fromstring(content)
        if root.tag.lower().endswith("rss") or root.find(".//item") is not None:
            rows = []
            for node in root.findall(".//item"):
                rows.append({
                    "title": clean(node.findtext("title")),
                    "link": clean(node.findtext("link")),
                    "description": clean(node.findtext("description")),
                    "published": clean(node.findtext("pubDate")),
                })
            return rows
    except ET.ParseError:
        pass
    parser = BingHtmlResultParser()
    parser.feed(getattr(response, "text", "") or content.decode("utf-8", "replace"))
    return [{**row, "published": ""} for row in parser.items if row.get("title") and row.get("link")]


def parse_relative_youtube_age(value: str, now: datetime | None = None) -> datetime | None:
    """Return an explicitly approximate timestamp for labels such as '2 weeks ago'."""
    match = re.search(r"(\d+)\s*(seconds?|minutes?|hours?|days?|weeks?|months?|years?|s|m|h|d|w|mo|y)\s+ago", str(value or ""), re.I)
    if not match:
        return None
    amount, unit = int(match.group(1)), match.group(2).lower()
    unit = {"s":"second","m":"minute","h":"hour","d":"day","w":"week","mo":"month","y":"year"}.get(unit, unit.rstrip("s"))
    seconds = {"second":1,"minute":60,"hour":3600,"day":86400,"week":604800,"month":2592000,"year":31536000}.get(unit)
    if seconds is None:
        return None
    return (now or datetime.now(timezone.utc)) - timedelta(seconds=amount*seconds)


def parse_youtube_published_time(value: str, now: datetime | None = None) -> tuple[datetime | None, str]:
    """Return timestamp and precision; relative labels always remain estimates."""
    relative = parse_relative_youtube_age(value, now=now)
    if relative is not None:
        return relative, "relative_estimate"
    absolute = parse_published(value)
    if absolute is not None:
        return absolute, "exact"
    return None, "unknown"


def preserve_publication_precision(candidate: dict, record: dict) -> dict:
    """Carry source date precision metadata through the unified consumer record."""
    for key in ("published_date_precision", "published_label"):
        if candidate.get(key):
            record[key] = candidate[key]
    return record


def search_youtube_api(session: requests.Session, keyword: str, cutoff: datetime, rejected: dict) -> tuple[list[dict], dict]:
    """Optional YouTube Data API v3 adapter; publishedAt is returned by the platform."""
    api_key = os.getenv("YOUTUBE_API_KEY", "").strip()
    if not api_key:
        return [], {"candidate_count": 0, "errors": [], "request_samples": []}
    params = {"part":"snippet","type":"video","order":"date","maxResults":50,
              "q":keyword,"publishedAfter":cutoff.strftime("%Y-%m-%dT%H:%M:%SZ"),"key":api_key}
    url = "https://www.googleapis.com/youtube/v3/search?" + urlencode(params)
    rows = []
    try:
        response = session.get(url, timeout=30, headers={"Accept":"application/json"})
        response.raise_for_status()
        nodes = response.json().get("items", [])
        for item in nodes:
            snippet = item.get("snippet") or {}
            video_id = (item.get("id") or {}).get("videoId")
            title = clean(snippet.get("title") or "")
            description = clean(snippet.get("description") or "")
            published = snippet.get("publishedAt") or ""
            published_dt = parse_published(published)
            if not video_id or not title or not published_dt:
                rejected["invalid"] += 1
                continue
            if published_dt < cutoff:
                rejected["outside_period"] += 1
                continue
            if not is_relevant(keyword, title, description):
                rejected["irrelevant"] += 1
                continue
            link = "https://www.youtube.com/watch?v=" + video_id
            rows.append({"platform":"youtube","title":title,"url":link,
                         "canonical_url":normalize_url(link),"published_at":published,
                         "published_date_precision":"exact","published_label":published,
                         "source_provider":"youtube_data_api_v3","collection_mode":"native_api",
                         "raw_text":description})
        return rows, {"candidate_count":len(nodes),"errors":[],
                      "request_samples":[{"engine":"youtube_data_api_v3",
                                          "http_status":getattr(response,"status_code",200),
                                          "feed_titles":[x["title"][:120] for x in rows[:5]]}]}
    except (requests.RequestException, ValueError, TypeError) as exc:
        return [], {"candidate_count":0,"errors":["youtube_data_api_v3: "+str(exc)[:180]],
                    "request_samples":[]}


def search_youtube(session: requests.Session, keyword: str, cutoff: datetime, rejected: dict) -> tuple[list[dict], dict]:
    """Read public YouTube search-page video cards; no API key or login is used."""
    url = "https://www.youtube.com/results?" + urlencode({"search_query": keyword, "sp": "EgIIBA=="})
    rows, errors, samples = [], [], []
    try:
        response = session.get(url, timeout=30, headers={
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            "Accept-Language": "en-US,en;q=0.9",
        })
        response.raise_for_status()
        page = response.text or ""
        marker = re.search(r"ytInitialData\s*=\s*", page)
        if not marker:
            raise ValueError("YouTube search page did not expose ytInitialData")
        brace = page.find("{", marker.end())
        payload, _ = json.JSONDecoder().raw_decode(page[brace:])
        def walk(value):
            if isinstance(value, dict):
                renderer = value.get("videoRenderer")
                if isinstance(renderer, dict):
                    yield renderer
                for child in value.values():
                    yield from walk(child)
            elif isinstance(value, list):
                for child in value:
                    yield from walk(child)
        def text_value(value):
            if isinstance(value, dict):
                if value.get("simpleText"):
                    return value["simpleText"]
                return " ".join(x.get("text", "") for x in value.get("runs", []) if isinstance(x, dict))
            return str(value or "")
        now = datetime.now(timezone.utc)
        for video in walk(payload):
            video_id = video.get("videoId", "")
            title = clean(text_value(video.get("title")))
            description = clean(text_value(video.get("descriptionSnippet")))
            age = clean(text_value(video.get("publishedTimeText")))
            if not video_id or not title:
                continue
            if not is_relevant(keyword, title, description):
                rejected["irrelevant"] += 1
                continue
            published_dt, published_precision = parse_youtube_published_time(age, now=now)
            if published_dt and published_dt < cutoff:
                rejected["outside_period"] += 1
                continue
            # Convert recognized relative age labels to ISO UTC for trend windows.
            published_value = published_dt.isoformat(timespec="seconds").replace("+00:00", "Z") if published_dt else ""
            link = "https://www.youtube.com/watch?v=" + video_id
            canonical = normalize_url(link)
            if canonical:
                rows.append({"platform": "youtube", "title": title, "url": link,
                             "canonical_url": canonical, "published_at": published_value,
                             "published_label": age,
                             "published_date_precision": published_precision,
                             "source_provider": "youtube_public_search_page",
                             "collection_mode": "native_public_page",
                             "raw_text": description})
        samples = [row["title"][:160] for row in rows[:5]]
    except (requests.RequestException, ValueError, TypeError, KeyError) as exc:
        errors.append(str(exc)[:180])
    return rows, {"candidate_count": len(rows), "errors": errors, "rejected_samples": [],
                  "request_samples": [{"engine": "youtube_search_page", "request_url": url,
                                       "feed_titles": samples}]}


def is_promo_subreddit(name: str) -> bool:
    """推广/导购版块与个人主页（u_xxx）不算消费者需求证据。"""
    low = (name or "").lower()
    return low.startswith("u_") or any(hint in low for hint in PROMO_SUBREDDIT_HINTS)


def is_promo_text(title: str, body: str) -> bool:
    """挡掉明显的推广/引流帖（归档检索按版块抓取时需要本地过滤）。"""
    text = (title + " " + body).lower()
    if len(re.findall(r"#\w+", title)) >= 2:
        return True
    if re.search(r"up to \d+\s*%\s*off", text):
        return True
    return any(token in text for token in ("use code", "promo code", "discount code", "dm me", "link in bio"))


def is_strictly_relevant(keyword: str, title: str, body: str) -> bool:
    """归档兜底（无服务端关键词过滤）时用严格口径：整句命中，或关键词所有实词都在文本里。"""
    text = (title + " " + body).casefold()
    phrase = " ".join(keyword.casefold().split())
    if phrase and re.search(r"(?<![a-z0-9])" + re.escape(phrase) + r"(?![a-z0-9])", text):
        return True
    terms = [t for t in re.findall(r"[a-z0-9]+", phrase) if len(t) > 1]
    return bool(terms) and all(
        re.search(r"(?<![a-z0-9])" + re.escape(t) + r"(?![a-z0-9])", text) for t in set(terms))


def _archive_request(session: requests.Session, params: dict, attempts: int = 2) -> tuple[list | None, str]:
    """调用一次 Arctic Shift 归档接口；422/429 限流时退避重试一次。返回 (data, error)。"""
    url = ARCHIVE_API + "?" + urlencode(params)
    error = ""
    for attempt in range(attempts):
        try:
            response = session.get(url, timeout=40, headers={"Accept": "application/json"})
            response.raise_for_status()
            payload = response.json()
            if isinstance(payload, dict) and isinstance(payload.get("data"), list):
                return payload["data"], ""
            error = "unexpected archive payload"
        except requests.HTTPError as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            error = str(exc)[:120]
            if status in (422, 429) and attempt < attempts - 1:
                time.sleep(5)
                continue
        except (requests.RequestException, ValueError) as exc:
            error = str(exc)[:140]
        break
    return None, error


def search_reddit_archive(session: requests.Session, keyword: str, cutoff: datetime,
                          rejected: dict, subs: list[str] | None = None, page_size: int = 100,
                          max_pages: int = 3, budget_seconds: int = 180) -> tuple[list[dict], dict]:
    """Reddit 公开归档检索（Arctic Shift 免登录 API）。

    优先走「版块 + 关键词 + 时间窗」服务端检索（1 次请求覆盖完整窗口）；
    接口限流/超时（422/429 "Timeout. Maybe slow down a bit"）时，自动降级为抓该版块
    最新帖（不含关键词，翻页）再本地严格过滤。
    """
    if subs is None:
        env_subs = [s.strip() for s in (os.getenv("SEARCH_SUBREDDITS") or "").split(",") if s.strip()]
        subs = env_subs or ARCHIVE_SUBREDDITS
    started = time.time()
    rows, errors, per_sub, seen_ids = [], [], [], set()
    candidates = 0

    def accept(row: dict, sub_default: str, strict: bool) -> bool:
        nonlocal candidates
        candidate_id = str(row.get("id") or "")
        if not candidate_id or candidate_id in seen_ids:
            return False
        seen_ids.add(candidate_id)
        candidates += 1
        title = clean(row.get("title") or "")
        body = clean(row.get("selftext") or "")
        sub_name = str(row.get("subreddit") or sub_default)
        if row.get("over_18"):
            rejected["over_18"] = rejected.get("over_18", 0) + 1
            return False
        if not title or title.strip().lower() in ("[removed by reddit]", "[deleted]"):
            rejected["invalid"] += 1
            return False
        if is_promo_subreddit(sub_name) or is_promo_text(title, body):
            rejected["promo_or_deal"] = rejected.get("promo_or_deal", 0) + 1
            return False
        relevant = is_strictly_relevant(keyword, title, body) if strict else is_relevant(keyword, title, body)
        if not relevant:
            rejected["irrelevant"] += 1
            return False
        try:
            published_dt = datetime.fromtimestamp(float(row.get("created_utc")), timezone.utc)
        except (TypeError, ValueError, OverflowError, OSError):
            rejected["invalid"] += 1
            return False
        if published_dt < cutoff:
            rejected["outside_period"] += 1
            return False
        link = "https://www.reddit.com/r/%s/comments/%s/" % (sub_name, candidate_id)
        canonical = normalize_url(link)
        if not canonical or not is_platform_content_url("reddit", link):
            rejected["invalid"] += 1
            return False
        rows.append({
            "platform": "reddit", "title": title, "url": link,
            "canonical_url": canonical,
            "published_at": published_dt.isoformat(timespec="seconds").replace("+00:00", "Z"),
            "raw_text": body[:1200] if body else title,
            "meta": {
                "content_type": "post",
                "evidence_type": "archived_reddit_post",
                "evidence_strength": "public_archive_post_text",
                "quality_flags": ["platform_domain_verified", "public_archive_post_text", "author_not_contacted"],
                "rights_basis": "public_post_archive_api",
                "likes": row.get("score") if row.get("score") is not None else "",
                "comments": row.get("num_comments") if row.get("num_comments") is not None else "",
                "subreddit": sub_name,
                "author": str(row.get("author") or ""),
                "source_provider": "arctic_shift_archive",
                "note": "Reddit 公开归档接口（Arctic Shift）返回的真实帖文：标题/正文来自原帖，未联系作者，建议打开原链接核对。",
            },
        })
        return True

    for sub in subs:
        if time.time() - started > budget_seconds:
            errors.append("归档检索超出 %ds 时间预算，剩余版块已跳过" % budget_seconds)
            break
        got, pages, error, mode = 0, 0, "", "keyword"
        # 1) 服务端关键词检索
        batch, query_error = _archive_request(session, {
            "subreddit": sub, "query": keyword, "limit": page_size, "sort": "desc",
            "after": cutoff.strftime("%Y-%m-%dT%H:%M:%SZ"), "fields": ARCHIVE_FIELDS,
        })
        if batch is not None:
            pages += 1
            for row in batch:
                if accept(row, sub, strict=False):
                    got += 1
        else:
            error = query_error
            # 2) 限流/超时兜底：抓最新帖翻页 + 本地严格过滤
            mode = "newest_fallback"
            cursor = None
            for _ in range(max_pages):
                params = {"subreddit": sub, "limit": page_size, "sort": "desc",
                          "fields": ARCHIVE_FIELDS}
                # Avoid timeout on active subreddits: fetch newest rows, then enforce
                # the cutoff locally while paging backward with the before cursor.
                if cursor:
                    params["before"] = datetime.fromtimestamp(cursor, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                batch, page_error = _archive_request(session, params)
                if batch is None:
                    error = page_error or error
                    break
                pages += 1
                if not batch:
                    break
                for row in batch:
                    if accept(row, sub, strict=True):
                        got += 1
                oldest = min(float(r.get("created_utc") or 0) for r in batch)
                cursor = oldest
                if len(batch) < page_size or oldest <= cutoff.timestamp():
                    break
                if time.time() - started > budget_seconds:
                    break
        per_sub.append({"subreddit": sub, "rows": got, "pages": pages, "mode": mode,
                        "error": error[:120] if (not got and error) else ""})
        if not got and error:
            errors.append("%s: %s" % (sub, error[:100]))
        time.sleep(1.0)  # 版块之间留间隔，避免触发归档接口限流
    return rows, {"candidate_count": candidates, "errors": errors, "per_subreddit": per_sub}


def search_reddit(session: requests.Session, keyword: str, cutoff: datetime, rejected: dict) -> tuple[list[dict], dict]:
    """Reddit 通道：公开归档接口为主（免登录、实时可查），官方 search.json 仅作补充尝试。"""
    rows, errors, request_samples = [], [], []
    url = "https://www.reddit.com/search.json?" + urlencode({
        "q": keyword, "sort": "new", "t": "month", "limit": 100, "raw_json": 1,
    })
    native_candidates = 0
    native_errors = []
    try:
        response = session.get(url, timeout=15)
        response.raise_for_status()
        payload = response.json()
        for child in payload.get("data", {}).get("children", []):
            native_candidates += 1
            data = child.get("data", {})
            title = clean(data.get("title", ""))
            description = clean(data.get("selftext", ""))
            if not title:
                rejected["invalid"] += 1
                continue
            if not is_relevant(keyword, title, description):
                rejected["irrelevant"] += 1
                continue
            created = data.get("created_utc")
            published_dt = datetime.fromtimestamp(float(created), timezone.utc) if created else None
            if published_dt and published_dt < cutoff:
                rejected["outside_period"] += 1
                continue
            permalink = data.get("permalink", "")
            if not permalink.startswith("/"):
                rejected["invalid"] += 1
                continue
            link = "https://www.reddit.com" + permalink
            published = published_dt.strftime("%a, %d %b %Y %H:%M:%S GMT") if published_dt else ""
            rows.append({
                "platform": "reddit", "title": title, "url": link,
                "canonical_url": normalize_url(link), "published_at": published,
                "raw_text": description,
            })
    except (requests.RequestException, ValueError, TypeError, KeyError) as exc:
        native_errors.append(str(exc)[:160])
    request_samples.append({"engine": "reddit_search_json", "request_url": url,
                            "feed_titles": [row["title"][:160] for row in rows[:3]]})
    archive_rows, archive_stats = search_reddit_archive(session, keyword, cutoff, rejected)
    rows.extend(archive_rows)
    if archive_rows:
        # 归档已拿到结果时不把官方接口的 403 当作失败；只保留个别版块的错误
        errors.extend(archive_stats.get("errors", []))
    else:
        errors.extend(native_errors)
        errors.extend(archive_stats.get("errors", []))
    request_samples.append({
        "engine": "arctic_shift_archive",
        "feed_titles": [row["title"][:160] for row in archive_rows[:5]],
        "subreddits": archive_stats.get("per_subreddit", []),
    })
    return rows, {
        "candidate_count": native_candidates + archive_stats.get("candidate_count", 0),
        "errors": errors,
        "rejected_samples": [],
        "request_samples": request_samples,
    }


def parse_engine_results(response, engine: str) -> list[dict]:
    if engine == "google":
        return parse_google_results(response)
    if engine == "duckduckgo":
        parser = DuckDuckGoHtmlResultParser()
        parser.feed(getattr(response, "text", "") or "")
        return [row for row in parser.items if row.get("title") and row.get("link")]
    if engine == "duckduckgo_lite":
        parser = GenericSearchResultParser()
        parser.feed(getattr(response, "text", "") or "")
        return [row for row in parser.items if row.get("title") and row.get("link")]
    if engine in ("bing", "bing_rss"):
        return parse_search_results(response)
    parser = GenericSearchResultParser()
    parser.feed(getattr(response, "text", "") or "")
    return parser.items


class GenericSearchResultParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.items, self.anchor, self.in_heading = [], None, False
    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = (attrs.get("class") or "").lower()
        if tag == "a" and any(x in classes for x in ("snippet-title", "result-header", "title", "result-link")):
            self.anchor = {"title": "", "link": attrs.get("href", ""), "description": ""}
            self.in_heading = True
    def handle_data(self, data):
        if self.anchor is not None and self.in_heading:
            self.anchor["title"] += data
    def handle_endtag(self, tag):
        if tag == "a" and self.anchor is not None:
            title = clean(self.anchor["title"])
            link = self.anchor["link"]
            if title and link.startswith(("http://", "https://")):
                self.items.append({"title": title, "link": link, "description": "", "published": ""})
            self.anchor = None
            self.in_heading = False


class YouComMCPClient:
    """Keyless You.com MCP client; free profile documents 100 searches/day."""
    ENDPOINT = "https://api.you.com/mcp/free"

    def __init__(self, session):
        self.session = session
        self.session_id = None
        self.sequence = 0
        self.ready = False

    def _post(self, payload):
        headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        response = self.session.post(self.ENDPOINT, json=payload, headers=headers, timeout=35)
        sid = response.headers.get("Mcp-Session-Id")
        if sid:
            self.session_id = sid
        response.raise_for_status()
        if response.status_code == 202 or not response.content:
            return {}
        if "text/event-stream" in response.headers.get("Content-Type", ""):
            for line in reversed(response.text.splitlines()):
                if line.startswith("data:"):
                    return json.loads(line[5:].strip())
            raise ValueError("You.com MCP returned an empty event stream")
        return response.json()

    def initialize(self):
        self._post({
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "trend-bot", "version": "1.0"},
            },
        })
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
        self._post({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        self.ready = True

    def search(self, keyword, domains, cutoff, rejected):
        if not self.ready:
            self.initialize()
        if self.sequence:
            time.sleep(5)
        self.sequence += 1
        payload = self._post({
            "jsonrpc": "2.0", "id": self.sequence + 2, "method": "tools/call",
            "params": {
                "name": "you-search",
                "arguments": {"query": keyword, "count": 50},
                "_meta": {"com.you.com/search": {"include_domains": domains, "count": 50}},
            },
        })
        result = payload.get("result", {})
        if payload.get("error"):
            raise ValueError(str(payload["error"])[:200])
        candidates = []
        def walk(value):
            if isinstance(value, dict):
                title = value.get("title") or value.get("name")
                link = value.get("url") or value.get("link")
                if isinstance(title, str) and isinstance(link, str) and link.startswith(("http://", "https://")):
                    candidates.append({
                        "title": clean(title),
                        "link": link,
                        "description": clean(str(value.get("description") or value.get("snippet") or value.get("text") or "")),
                        "published": str(value.get("published_date") or value.get("published_at") or value.get("page_age") or value.get("date") or value.get("publishedTimeText") or ""),
                    })
                for child in value.values():
                    walk(child)
            elif isinstance(value, list):
                for child in value:
                    walk(child)
            elif isinstance(value, str):
                try:
                    parsed = json.loads(value)
                    if isinstance(parsed, (dict, list)):
                        walk(parsed)
                except (ValueError, TypeError):
                    for title, link in re.findall(r"\[([^\]]+)\]\((https?://[^)]+)\)", value):
                        candidates.append({"title": clean(title), "link": link, "description": "", "published": ""})
        raw_content = result.get("content") or []
        raw_preview = " ".join(str(part.get("text", "")) for part in raw_content if isinstance(part, dict))[:1800]
        if result.get("isError"):
            raise ValueError(raw_preview or "You.com MCP tool returned an error")
        walk(result.get("structuredContent") or result.get("structured_content") or raw_content or result)
        if not candidates and raw_preview:
            for title, link in re.findall(r"(?m)^(.{5,180})\\s*\\n\\s*(https?://\\S+)", raw_preview):
                candidates.append({"title": clean(title), "link": link.rstrip(").,"),
                                   "description": "", "published": ""})
        rows, seen = [], set()
        for node in candidates:
            title, link = node["title"], node["link"]
            if title.casefold() == "pinterest" and node["description"]:
                title = clean(re.split(r"\s+[·•|]\s+|(?<=[.!?])\s+", node["description"], maxsplit=1)[0])[:180] or title
            platform_name = next((name for name, allowed in DOMAINS.items()
                                  if belongs_to_platform(link, allowed)), "")
            if not title or not platform_name or not belongs_to_platform(link, domains) or not is_platform_content_url(platform_name, link):
                rejected["wrong_platform_domain"] += 1
                continue
            if not is_relevant(keyword, title, node["description"]):
                rejected["irrelevant"] += 1
                continue
            published_dt = parse_published(node["published"])
            if published_dt and published_dt < cutoff:
                rejected["outside_period"] += 1
                continue
            canonical = normalize_url(link)
            if canonical and canonical not in seen:
                seen.add(canonical)
                rows.append({"platform": platform_name, "title": title, "url": link,
                             "canonical_url": canonical, "published_at": node["published"],
                             "raw_text": node["description"]})
        return rows, {"candidate_count": len(candidates), "errors": [],
                      "rejected_samples": [],
                      "request_samples": [{"engine": "you.com_mcp", "result_keys": list(result.keys()),
                                           "raw_preview": raw_preview,
                                           "feed_titles": [x["title"][:160] for x in rows[:5]]}]}


def search_platform(session: requests.Session, name: str, domains: list[str], keyword: str,
                    cutoff: datetime, rejected: dict) -> tuple[list[dict], dict]:
    """Search public indexes through several no-key engines; never claim native platform API data."""
    rows, errors, rejected_samples, request_samples, provider_outcomes = [], [], [], [], []
    candidate_count, seen = 0, set()

    def accept(node, provider):
        nonlocal candidate_count
        candidate_count += 1
        title = clean(node.get("title") or "")
        link = node.get("url") or node.get("link") or ""
        desc = clean(node.get("content") or node.get("description") or node.get("snippet") or "")
        if not title or not link:
            rejected["invalid"] += 1
            return
        if not belongs_to_platform(link, domains) or not is_platform_content_url(name, link):
            rejected["wrong_platform_domain"] += 1
            if len(rejected_samples) < 12:
                rejected_samples.append({"engine": provider, "title": title[:140], "resolved_url": link[:400]})
            return
        if not is_relevant(keyword, title, desc):
            rejected["irrelevant"] += 1
            return
        published = node.get("published_date") or node.get("published_at") or node.get("published") or ""
        dt = parse_published(published)
        if dt and dt < cutoff:
            rejected["outside_period"] += 1
            return
        canonical = normalize_url(link)
        if canonical and canonical not in seen:
            seen.add(canonical)
            rows.append({
                "platform": name, "title": title, "url": link, "canonical_url": canonical,
                "published_at": published,
                "published_date_precision": "search_index_estimate" if dt else "unknown",
                "source_provider": provider, "collection_mode": "public_search_index",
                "raw_text": desc,
            })

    key = os.getenv("TAVILY_API_KEY", "").strip()
    if key:
        try:
            response = session.post(
                "https://api.tavily.com/search",
                json={"query": keyword, "search_depth": "advanced", "max_results": 20,
                      "include_domains": domains, "include_domains_mode": "restrict",
                      "start_date": cutoff.strftime("%Y-%m-%d")},
                headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
                timeout=35,
            )
            response.raise_for_status()
            nodes = response.json().get("results", [])
            before = len(rows)
            for node in nodes:
                accept(node, "tavily_public_index")
            provider_outcomes.append({
                "provider": "tavily",
                "status": "success" if len(rows) > before else "no_qualified_results",
                "candidate_count": len(nodes), "count": len(rows) - before,
            })
        except (requests.RequestException, ValueError, TypeError) as exc:
            errors.append("tavily: " + str(exc)[:160])
            provider_outcomes.append({"provider": "tavily", "status": "blocked_or_failed", "error": str(exc)[:160]})
    else:
        provider_outcomes.append({"provider": "tavily", "status": "not_configured"})

    # TikTok and Instagram are especially poorly covered by a single Google query.
    # Probe three independent public search frontends, with post/video-specific queries.
    # These are index discovery leads only; page access/login and post dates are not inferred.
    ua = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
    headers = {"User-Agent": ua, "Accept-Language": "en-US,en;q=0.9"}
    targets = []
    for domain in domains:
        if name == "tiktok":
            targets.append((domain, f'site:{domain}/video/ "{keyword}"'))
        elif name == "instagram":
            targets.append((domain, f'site:{domain}/p/ "{keyword}"'))
            targets.append((domain, f'site:{domain}/reel/ "{keyword}"'))
        else:
            targets.append((domain, f'site:{domain} "{keyword}"'))

    engines = [("google", "https://www.google.com/search", "google_public_index")]
    if name in ("tiktok", "instagram"):
        engines.extend([
            ("bing", "https://www.bing.com/search", "bing_public_index"),
            ("duckduckgo", "https://html.duckduckgo.com/html/", "duckduckgo_public_index"),
        ])

    if not rows:
        for domain, query in targets:
            for engine, base_url, provider in engines:
                request_url = base_url + "?" + urlencode(
                    {"q": query, "num": "20", "filter": "0"} if engine == "google"
                    else ({"q": query, "count": "20", "setlang": "en-us"} if engine == "bing"
                          else {"q": query})
                )
                before = len(rows)
                try:
                    response = session.get(request_url, timeout=14, headers=headers)
                    response.raise_for_status()
                    body = getattr(response, "text", "") or ""
                    lower = body.casefold()
                    if not body or any(flag in lower for flag in (
                        "unusual traffic", "our systems have detected", "captcha", "verify you are human"
                    )):
                        provider_outcomes.append({
                            "provider": engine, "status": "blocked_or_empty",
                            "http_status": getattr(response, "status_code", 0),
                            "query_domain": domain,
                        })
                        errors.append(f"{engine}/{domain}: challenge or empty response")
                        continue
                    if engine == "google":
                        nodes = parse_google_results(response)
                    elif engine == "bing":
                        parser = BingHtmlResultParser()
                        parser.feed(body)
                        nodes = parser.items
                    else:
                        parser = DuckDuckGoHtmlResultParser()
                        parser.feed(body)
                        nodes = parser.items
                    for node in nodes:
                        accept(node, provider)
                    provider_outcomes.append({
                        "provider": engine,
                        "status": "success" if len(rows) > before else "no_qualified_results",
                        "http_status": getattr(response, "status_code", 200),
                        "candidate_count": len(nodes), "count": len(rows) - before,
                        "query_domain": domain,
                    })
                    request_samples.append({
                        "engine": engine, "http_status": getattr(response, "status_code", 200),
                        "query_domain": domain, "request_url": request_url[:500],
                        "feed_titles": [x.get("title", "")[:120] for x in nodes[:4]],
                    })
                except (requests.RequestException, ValueError, TypeError) as exc:
                    errors.append(f"{engine}/{domain}: " + str(exc)[:140])
                    provider_outcomes.append({
                        "provider": engine, "status": "blocked_or_failed",
                        "error": str(exc)[:140], "query_domain": domain,
                    })

    usable = any(x.get("status") in ("success", "no_qualified_results") for x in provider_outcomes)
    return rows, {
        "candidate_count": candidate_count, "errors": errors,
        "rejected_samples": rejected_samples, "request_samples": request_samples,
        "providers": provider_outcomes, "usable_provider": usable,
        "collection_mode": "public_search_index",
    }

def load_recent_cached_results(keyword: str, platform: str, now: datetime, seen_urls: set[str], max_age_hours: int = 24) -> tuple[list[dict], str]:
    """Reuse only recently collected, same-keyword platform records when live search is unavailable."""
    directory = "output/consumer/tasks"
    if not os.path.isdir(directory):
        return [], ""
    best_rows, best_task = [], ""
    best_time = None
    for filename in os.listdir(directory):
        if not filename.endswith(".json"):
            continue
        path = os.path.join(directory, filename)
        try:
            with open(path, "r", encoding="utf-8") as file:
                payload = json.load(file)
            if payload.get("keyword", "").casefold() != keyword.casefold():
                continue
            generated = parse_published(payload.get("generated_at", ""))
            if not generated or (now - generated).total_seconds() > max_age_hours * 3600:
                continue
            rows = []
            for item in payload.get("items", []):
                if item.get("platform") != platform:
                    continue
                collected = parse_published(item.get("collected_at", ""))
                if not collected or (now - collected).total_seconds() > max_age_hours * 3600:
                    continue
                url = item.get("url", "")
                canonical = normalize_url(url)
                if not canonical or canonical in seen_urls or not is_platform_content_url(platform, url):
                    continue
                row = dict(item)
                if row.get("title", "").casefold() == "pinterest" and row.get("raw_text"):
                    row["title"] = clean(re.split(r"\s+[·•|]\s+|(?<=[.!?])\s+", row["raw_text"], maxsplit=1)[0])[:180] or row["title"]
                row["quality_flags"] = list(row.get("quality_flags", []))
                if "cached_result" not in row["quality_flags"]:
                    row["quality_flags"].append("cached_result")
                row["cache_status"] = "reused_recent_prior_collection"
                row["cache_origin_task_id"] = row.get("cache_origin_task_id") or payload.get("task_id", "")
                row["canonical_url"] = canonical
                rows.append(row)
            if rows:
                latest_collected = max(parse_published(row.get("collected_at", "")) for row in rows)
                if best_time is None or latest_collected > best_time:
                    best_rows, best_task, best_time = rows, rows[0].get("cache_origin_task_id", payload.get("task_id", "")), latest_collected
        except (OSError, ValueError, TypeError):
            continue
    return best_rows, best_task


def run() -> dict:
    keyword = (os.getenv("SEARCH_KEYWORD") or "").strip()
    platform = (os.getenv("SEARCH_PLATFORM") or "all").strip().lower()
    period = int(os.getenv("SEARCH_PERIOD_DAYS") or "30")
    task_id = str(os.getenv("SEARCH_TASK_ID") or datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S"))
    if not keyword:
        raise SystemExit("SEARCH_KEYWORD is required")
    if platform not in ("all", *DOMAINS):
        raise SystemExit("Unsupported platform")
    if period not in (7, 30, 90):
        raise SystemExit("Unsupported period")

    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=period)
    selected = DOMAINS if platform == "all" else {platform: DOMAINS[platform]}
    session = requests.Session()
    session.headers.update({"User-Agent": "trend-bot/1.0 (public consumer-demand research)"})
    you_client = YouComMCPClient(session)
    you_rows_by_platform = {name: [] for name in DOMAINS}
    you_request_sample = {}
    if os.getenv("ENABLE_YOU_MCP", "false").strip().lower() in ("1","true","yes"):
        try:
            you_client.initialize()
            all_domains = list(dict.fromkeys(domain for values in DOMAINS.values() for domain in values))
            you_all_rows, you_global_stats = you_client.search(keyword, all_domains, cutoff, {"wrong_platform_domain":0,"irrelevant":0,"duplicate":0,"invalid":0,"outside_period":0})
            for row in you_all_rows:
                row["source_provider"] = row.get("source_provider") or "you_com_public_index"
                row["collection_mode"] = "public_search_index"
                you_rows_by_platform[row["platform"]].append(row)
            you_request_sample = (you_global_stats.get("request_samples") or [{}])[0]
            you_search_error = ""
        except (requests.RequestException, ValueError, TypeError, KeyError) as exc:
            you_search_error = str(exc)[:180]
    else:
        you_search_error = ""
        you_request_sample = {"engine":"you.com_mcp","status":"disabled_by_default"}
    items = []
    sources = []
    seen_urls = set()
    rejected = {"wrong_platform_domain": 0, "irrelevant": 0, "duplicate": 0, "invalid": 0,
                "outside_period": 0, "over_18": 0, "promo_or_deal": 0}

    for name, domains in selected.items():
        # Search-engine discovery is the common no-key fallback for every platform.
        # Reddit's public JSON endpoint is attempted as an additional source, not a dependency.
        candidates = []
        stats = {"candidate_count": 0, "errors": [], "rejected_samples": [], "request_samples": []}
        if name == "reddit":
            native_rows, native_stats = search_reddit(session, keyword, cutoff, rejected)
            candidates.extend(native_rows)
            stats["candidate_count"] += native_stats.get("candidate_count", 0)
            stats["errors"].extend(native_stats.get("errors", []))
            stats["request_samples"].extend(native_stats.get("request_samples", []))
        elif name == "youtube":
            if os.getenv("YOUTUBE_API_KEY", "").strip():
                native_rows, native_stats = search_youtube_api(session, keyword, cutoff, rejected)
            else:
                native_rows, native_stats = search_youtube(session, keyword, cutoff, rejected)
            candidates.extend(native_rows)
            stats["candidate_count"] += native_stats.get("candidate_count", 0)
            stats["errors"].extend(native_stats.get("errors", []))
            stats["request_samples"].extend(native_stats.get("request_samples", []))
        candidates.extend(you_rows_by_platform[name])
        stats["candidate_count"] += len(you_rows_by_platform[name])
        if you_search_error:
            stats["errors"].append("You.com MCP: " + you_search_error)
        stats["request_samples"].append({
            "engine": "you.com_mcp", "feed_titles": [row["title"][:160] for row in you_rows_by_platform[name][:5]],
            "total_domain_results": len(you_rows_by_platform[name]),
            "raw_preview": you_request_sample.get("raw_preview", "")[:500] if name == "reddit" else "",
        })
        indexed_rows, indexed_stats = search_platform(session, name, domains, keyword, cutoff, rejected)
        candidates.extend(indexed_rows)
        stats["candidate_count"] += indexed_stats.get("candidate_count", 0)
        stats["errors"].extend(indexed_stats.get("errors", []))
        stats["rejected_samples"].extend(indexed_stats.get("rejected_samples", []))
        stats["request_samples"].extend(indexed_stats.get("request_samples", []))
        added = 0
        for candidate in candidates:
            canonical = candidate["canonical_url"]
            if canonical in seen_urls:
                rejected["duplicate"] += 1
                continue
            seen_urls.add(canonical)
            record_id = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:20]
            pub_dt = parse_published(candidate["published_at"])
            meta = candidate.get("meta") or {}
            quality_flags = list(meta.get("quality_flags") or [
                "platform_domain_verified", "public_index_snippet_only", "author_and_context_not_verified"])
            if pub_dt is None:
                quality_flags.append("publication_date_unverified")
            record = {
                "record_id": record_id, "platform": name,
                "source_domain": urlparse(canonical).hostname,
                "is_platform_verified": True,
                "content_type": meta.get("content_type", "search_result"),
                "evidence_type": meta.get("evidence_type", "public_platform_index_result"),
                "evidence_strength": meta.get("evidence_strength", "unverified_search_snippet"),
                "quality_flags": quality_flags,
                "title": candidate["title"], "url": candidate["url"],
                "canonical_url": canonical, "published_at": candidate["published_at"],
                "raw_text": candidate["raw_text"], "search_keyword": keyword,
                "collected_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
                "views": meta.get("views", ""), "likes": meta.get("likes", ""),
                "comments": meta.get("comments", ""),
                "rights_basis": meta.get("rights_basis", "public_search_index_snippet"),
                "note": meta.get("note", "仅为搜索引擎公开索引标题/摘要；域名已校验，但作者身份、完整上下文和真实使用经历未核验。"),
            }
            preserve_publication_precision(candidate, record)
            record["source_provider"] = (candidate.get("source_provider") or meta.get("source_provider")
                                         or ("arctic_shift_archive" if name == "reddit" else "unknown_public_source"))
            record["collection_mode"] = (candidate.get("collection_mode") or
                                         ("native_public_archive" if name == "reddit" else
                                          ("native_public_page" if name == "youtube" else "public_search_index")))
            for extra_key in ("subreddit", "author"):
                if meta.get(extra_key):
                    record[extra_key] = meta[extra_key]
            items.append(record)
            added += 1
        errors = stats["errors"]
        providers = list(stats.get("providers") or indexed_stats.get("providers") or [])
        if stats.get("unavailable"):
            status = "未配置公开检索接口"
        elif added and errors:
            status = "部分结果"
        elif added:
            status = "成功"
        elif providers and not any(x.get("status") in ("success","no_qualified_results") for x in providers):
            status = "搜索源受限"
        elif errors and not stats.get("usable_provider"):
            status = "搜索源受限"
        elif errors:
            status = "搜索失败"
        else:
            status = "无合格结果"
        platform_rows = [x for x in items if x.get("platform") == name]
        exact_count = sum(1 for x in platform_rows if x.get("published_at") and
                          x.get("published_date_precision","exact") not in
                          ("relative_estimate","estimated","approximate","search_index_estimate","unknown"))
        estimated_count = sum(1 for x in platform_rows if x.get("published_at") and
                              x.get("published_date_precision") in
                              ("relative_estimate","estimated","approximate","search_index_estimate"))
        undated_count = sum(1 for x in platform_rows if not x.get("published_at"))
        native_rows = [x for x in platform_rows if str(x.get("collection_mode","")).startswith("native")]
        native_count = len(native_rows)
        native_provider_counts = {}
        for row in native_rows:
            provider_name = row.get("source_provider") or "unknown_native_source"
            native_provider_counts[provider_name] = native_provider_counts.get(provider_name, 0) + 1
        known_provider_names = {x.get("provider") for x in providers}
        for provider_name, provider_count in native_provider_counts.items():
            if provider_name not in known_provider_names:
                providers.append({"provider":provider_name,"status":"success","count":provider_count,
                                  "collection_mode":next((x.get("collection_mode") for x in native_rows
                                                          if x.get("source_provider") == provider_name),"native")})
        source_modes = {str(x.get("collection_mode") or "") for x in platform_rows}
        if native_count and added > native_count:
            collection_mode = "mixed"
        elif source_modes == {"native_public_archive"}:
            collection_mode = "public_archive"
        elif source_modes == {"native_public_page"}:
            collection_mode = "public_page"
        elif source_modes == {"native_api"}:
            collection_mode = "native_api"
        elif source_modes and all(x.startswith("native") for x in source_modes):
            collection_mode = "native_multi"
        elif source_modes:
            collection_mode = "public_search_index"
        else:
            collection_mode = "public_search_index"
        sources.append({
            "source":name,"status":status,"count":added,"candidate_count":stats["candidate_count"],
            "collection_mode":collection_mode,
            "native_count":native_count,"search_index_count":max(0,added-native_count),
            "exact_date_count":exact_count,"estimated_date_count":estimated_count,"undated_count":undated_count,
            "providers":providers,"rejected_samples":stats["rejected_samples"],
            "request_samples":stats["request_samples"],
            "note":("; ".join(errors) if errors else
                    ("本平台没有取得合格公开内容；这不代表市场没有需求。" if not added else
                     "结果通过平台域名与内容路径校验；搜索索引发现不等于平台原生 API。")),
        })

    # Cache reuse is opt-in only; default tasks never represent old rows as live.
    allow_cache = os.getenv("SEARCH_ALLOW_CACHE", "false").strip().lower() in ("1","true","yes")
    for source in sources:
        name = source["source"]
        if not allow_cache or source["count"] or name not in DOMAINS: continue
        cached_rows, cached_task_id = load_recent_cached_results(keyword, name, now, seen_urls)
        if not cached_rows:
            continue
        added_cached = 0
        for row in cached_rows:
            canonical = row["canonical_url"]
            if canonical in seen_urls:
                continue
            seen_urls.add(canonical)
            items.append(row)
            added_cached += 1
        if added_cached:
            source["count"] = added_cached
            source["status"] = "缓存结果"
            source["cache_source_task_id"] = cached_task_id
            source["note"] = "本次实时检索未取得新结果；复用24小时内同关键词的历史平台内容。原始采集时间保留，发布日期未核验的记录仍标记为未核验。"

    # 搜索意图词：Amazon / eBay / Bing 搜索框建议 + Google Trends 相关查询。
    # 这是需求发现线索，不是搜索量；Google Trends 单独失败不拖垮其它来源。
    search_demand = None
    if platform == "all" and suggest_channel is not None:
        try:
            search_demand = suggest_channel.collect(session, keyword)
            google_terms, google_provider = suggest_channel.collect_google_trends(session, keyword)
            search_demand.setdefault("providers", []).append(google_provider)
            search_demand["google_trends_topics"] = google_provider.get("topics", [])
            by_term = {str(row.get("term", "")).casefold(): row for row in search_demand.get("terms", [])}
            for term in google_terms:
                key = term.casefold()
                if key == keyword.casefold():
                    continue
                row = by_term.get(key)
                if row is None:
                    row = {"term": term, "keyword": term, "providers": [], "provider_count": 0,
                           "best_rank": 999, "depths": ["google_trends_related"],
                           "contains_keyword": keyword.casefold() in key}
                    search_demand.setdefault("terms", []).append(row)
                    by_term[key] = row
                if "google_trends" not in row.setdefault("providers", []):
                    row["providers"].append("google_trends")
                row["provider_count"] = len(row["providers"])
            search_demand["terms"].sort(key=lambda row: (
                -int(row.get("provider_count", 0)),
                int(row.get("best_rank", 999)),
                str(row.get("term", "")).casefold()))
            for rank, row in enumerate(search_demand["terms"], start=1):
                row["rank"] = rank
            search_demand["count"] = len(search_demand["terms"])
            search_demand["cross_platform_count"] = sum(
                1 for row in search_demand["terms"] if int(row.get("provider_count", 0)) >= 2)
            search_demand["cross_source_count"] = search_demand["cross_platform_count"]
            search_demand["google_trends_status"] = google_provider.get("status")
        except Exception as exc:
            search_demand = {"keyword": keyword, "count": 0, "terms": [], "providers": [],
                             "error": (type(exc).__name__ + ": " + str(exc))[:180]}

    generated_at = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    payload = {
        "schema_version": "3.4", "task_id": task_id, "status": "completed",
        "keyword": keyword, "platform": platform,
        "period_days": period, "generated_at": generated_at,
        "count": len(items), "items": items, "sources": sources,
        "keyword_signals": extract_keyword_signals(items, seed_keyword=keyword),
        "search_demand": search_demand,
        "quality_summary": {
            "unique_records": len(items), "rejected_records": rejected,
            "platform_domain_verified": True,
            "limitations": [
                "Reddit results come from the public Arctic Shift archive API (real post text). Other platforms depend on what public indexes expose; You.com MCP and Bing RSS are low-volume fallbacks.",
                "Search snippets do not establish author identity, purchase history, or genuine product experience.",
                "Missing publication dates are marked unverified; the search-engine after filter is not independent date verification.",
                "No retailer/manufacturer pages are substituted when social-platform results are unavailable.",
            ],
        },
        "method": "Reddit public archive API and YouTube Data API v3 (when YOUTUBE_API_KEY is set) or public YouTube search page; Tavily (when TAVILY_API_KEY is set) and Google HTML are public search-index fallbacks; strict platform-native URL/path validation; index dates and relative YouTube dates remain estimated; undated records are excluded from verified trend windows; cache disabled by default; Amazon/eBay/Bing autocomplete plus Google Trends related queries form a separate search-intent layer.",
        "freshness_policy": {"generated_at":generated_at,"cache_enabled":allow_cache,
                             "undated_excluded_from_time_windows":True,
                             "estimated_dates_excluded_from_verified_growth":True,
                             "published_at_format":"ISO-8601 UTC or empty string",
                             "configured_optional_adapters":{"tavily":bool(os.getenv("TAVILY_API_KEY")),
                                                              "youtube_data_api_v3":bool(os.getenv("YOUTUBE_API_KEY")),
                                                              "you_com_mcp":os.getenv("ENABLE_YOU_MCP","false").lower() in ("1","true","yes")}},
    }

    os.makedirs("output/consumer/tasks", exist_ok=True)
    os.makedirs("output/workbench", exist_ok=True)
    trend_payload = persist_trend_payload(payload, root_dir=".")
    payload["trend_summary"]={"file":"output/workbench/latest_consumer_trends.json","history_file":"output/consumer/trend_history/"+slugify(keyword)+".json","lifecycle":trend_payload.get("lifecycle",{}),"seasonality":trend_payload.get("seasonality",{})}
    with open(f"output/consumer/tasks/{task_id}.json", "w", encoding="utf-8") as file:
        json.dump(payload, file, ensure_ascii=False, indent=2)
    with open("output/consumer/latest_task.json", "w", encoding="utf-8") as file:
        json.dump(payload, file, ensure_ascii=False, indent=2)
    with open("output/workbench/latest_consumer_keywords.json", "w", encoding="utf-8") as file:
        json.dump(payload["keyword_signals"], file, ensure_ascii=False, indent=2)
    latest_search_demand=search_demand or {"schema_version":"1.0","keyword":keyword,"generated_at":generated_at,"count":0,"terms":[],"providers":[],"not_collected":True,"note":"本次任务未采集搜索下拉词，避免沿用旧任务结果。"}
    with open("output/workbench/latest_search_demand.json","w",encoding="utf-8") as file: json.dump(latest_search_demand,file,ensure_ascii=False,indent=2)
    print(json.dumps({
        "task_id": task_id, "keyword": keyword,
        "count": len(items), "sources": sources, "rejected_records": rejected,
        "search_demand_terms": (search_demand or {}).get("count", 0),
    }, ensure_ascii=False))
    return payload


if __name__ == "__main__":
    run()
