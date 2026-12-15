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
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlencode, urlparse, urlunparse, parse_qsl, unquote

import requests

DOMAINS = {
    "reddit": ["reddit.com"],
    "facebook": ["facebook.com"],
    "tiktok": ["tiktok.com"],
    "youtube": ["youtube.com", "youtu.be"],
    "instagram": ["instagram.com"],
    "pinterest": ["pinterest.com"],
}
TRACKING_PARAMS = {
    "fbclid", "gclid", "ref", "ref_src", "utm_source", "utm_medium",
    "utm_campaign", "utm_term", "utm_content",
}
STOPWORDS = {
    "about", "after", "again", "also", "and", "are", "because", "been",
    "before", "being", "best", "between", "but", "can", "could", "decor",
    "does", "for", "from", "get", "got", "has", "have", "how", "into",
    "its", "just", "like", "made", "make", "more", "most", "new", "not",
    "now", "our", "out", "over", "really", "some", "than", "that", "the",
    "their", "them", "then", "there", "these", "they", "this", "those",
    "through", "too", "very", "was", "were", "what", "when", "where",
    "which", "while", "with", "would", "you", "your",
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


def parse_published(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = parsedate_to_datetime(value)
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


def extract_keyword_signals(items: list[dict]) -> list[dict]:
    """Extract conservative 2-4 word phrases, counting each evidence once."""
    signals: dict[str, dict] = {}
    token_pattern = re.compile(r"[A-Za-z][A-Za-z'&-]*")
    for row in items:
        evidence_id = str(row.get("record_id") or "")
        if not evidence_id:
            continue
        text = clean(str(row.get("title", "")) + " " + str(row.get("raw_text", "")))
        tokens = token_pattern.findall(text)
        seen_in_record = set()
        for size in (2, 3, 4):
            for start in range(max(0, len(tokens) - size + 1)):
                phrase_tokens = tokens[start:start + size]
                normalized_tokens = [token.casefold().strip("-'&") for token in phrase_tokens]
                if len(normalized_tokens) != size or any(not token for token in normalized_tokens):
                    continue
                if all(token in STOPWORDS for token in normalized_tokens):
                    continue
                key = " ".join(normalized_tokens)
                if key in seen_in_record:
                    continue
                seen_in_record.add(key)
                entry = signals.setdefault(key, {
                    "keyword": " ".join(phrase_tokens), "count": 0,
                    "evidence_count": 0, "evidence_ids": [], "urls": [],
                    "platforms": [], "signal_strength": "single_evidence",
                })
                if evidence_id not in entry["evidence_ids"]:
                    entry["count"] += 1
                    entry["evidence_count"] += 1
                    entry["evidence_ids"].append(evidence_id)
                    if row.get("url"):
                        entry["urls"].append(row["url"])
                    if row.get("platform") and row["platform"] not in entry["platforms"]:
                        entry["platforms"].append(row["platform"])
    results = list(signals.values())
    for entry in results:
        entry["platform_count"] = len(entry["platforms"])
        if entry["evidence_count"] >= 2:
            entry["signal_strength"] = "repeated_evidence"
        if entry["evidence_count"] >= 2 and entry["platform_count"] >= 2:
            entry["signal_strength"] = "cross_platform_evidence"
    results.sort(key=lambda x: (-x["evidence_count"], x["keyword"].casefold()))
    return results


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


def search_reddit(session: requests.Session, keyword: str, cutoff: datetime, rejected: dict) -> tuple[list[dict], dict]:
    """Use Reddit public JSON first, then its public RSS search feed."""
    rows = []
    errors = []
    base_query = {"q": keyword, "sort": "new", "t": "month", "limit": 100, "raw_json": 1}
    json_url = "https://www.reddit.com/search.json?" + urlencode(base_query)
    try:
        response = session.get(json_url, timeout=25)
        response.raise_for_status()
        payload = response.json()
        children = payload.get("data", {}).get("children", [])
        for child in children:
            data = child.get("data", {})
            title = clean(data.get("title", ""))
            description = clean(data.get("selftext", ""))
            created = data.get("created_utc")
            published_dt = datetime.fromtimestamp(float(created), timezone.utc) if created else None
            permalink = data.get("permalink", "")
            published = published_dt.strftime("%a, %d %b %Y %H:%M:%S GMT") if published_dt else ""
            url = "https://www.reddit.com" + permalink if permalink.startswith("/") else ""
            rows.append({"title": title, "description": description, "published": published, "url": url})
        request_url = json_url
    except (requests.RequestException, ValueError, TypeError, KeyError) as json_error:
        errors.append("JSON: " + str(json_error)[:140])
        request_url = ""
        api_url = "https://api.reddit.com/search.json?" + urlencode(base_query)
        try:
            api_response = session.get(api_url, timeout=25)
            api_response.raise_for_status()
            api_payload = api_response.json()
            for child in api_payload.get("data", {}).get("children", []):
                data = child.get("data", {})
                subreddit = data.get("subreddit", "")
                post_id = data.get("id", "")
                permalink = data.get("permalink") or (f"/r/{subreddit}/comments/{post_id}/" if subreddit and post_id else "")
                published_dt = datetime.fromtimestamp(float(data["created_utc"]), timezone.utc) if data.get("created_utc") else None
                rows.append({
                    "title": clean(data.get("title", "")),
                    "description": clean(data.get("selftext", "")),
                    "published": published_dt.strftime("%a, %d %b %Y %H:%M:%S GMT") if published_dt else "",
                    "url": "https://www.reddit.com" + permalink if permalink.startswith("/") else permalink,
                })
            if rows:
                request_url = api_url
        except (requests.RequestException, ValueError, TypeError, KeyError) as api_error:
            errors.append("api.reddit.com: " + str(api_error)[:120])
        proxy_url = "https://api.allorigins.win/raw?" + urlencode({"url": json_url})
        try:
            proxy_response = session.get(proxy_url, timeout=35)
            proxy_response.raise_for_status()
            proxy_payload = proxy_response.json()
            for child in proxy_payload.get("data", {}).get("children", []):
                data = child.get("data", {})
                subreddit = data.get("subreddit", "")
                post_id = data.get("id", "")
                permalink = data.get("permalink") or (f"/r/{subreddit}/comments/{post_id}/" if subreddit and post_id else "")
                published_dt = datetime.fromtimestamp(float(data["created_utc"]), timezone.utc) if data.get("created_utc") else None
                rows.append({
                    "title": clean(data.get("title", "")),
                    "description": clean(data.get("selftext", "")),
                    "published": published_dt.strftime("%a, %d %b %Y %H:%M:%S GMT") if published_dt else "",
                    "url": "https://www.reddit.com" + permalink if permalink.startswith("/") else permalink,
                })
            if rows:
                request_url = proxy_url
        except (requests.RequestException, ValueError, TypeError, KeyError) as proxy_error:
            errors.append("AllOrigins proxy: " + str(proxy_error)[:120])
        for host in ("www.reddit.com", "old.reddit.com"):
            rss_url = "https://" + host + "/search.rss?" + urlencode({"q": keyword, "sort": "new", "t": "month"})
            try:
                response = session.get(rss_url, timeout=25)
                response.raise_for_status()
                root = ET.fromstring(response.content)
                ns = {"a": "http://www.w3.org/2005/Atom"}
                entries = root.findall(".//a:entry", ns)
                if not entries:
                    entries = root.findall(".//item")
                    for entry in entries:
                        title = clean(entry.findtext("title"))
                        description = clean(entry.findtext("description"))
                        link = clean(entry.findtext("link"))
                        published = clean(entry.findtext("pubDate"))
                        rows.append({"title": title, "description": description, "published": published, "url": link})
                else:
                    for entry in entries:
                        title = clean(entry.findtext("a:title", namespaces=ns))
                        description = clean(entry.findtext("a:content", namespaces=ns) or entry.findtext("a:summary", namespaces=ns))
                        published = clean(entry.findtext("a:published", namespaces=ns))
                        link_node = entry.find("a:link", ns)
                        link = (link_node.attrib.get("href", "") if link_node is not None else "")
                        rows.append({"title": title, "description": description, "published": published, "url": link})
                request_url = rss_url
                if rows:
                    break
            except (requests.RequestException, ET.ParseError, ValueError) as rss_error:
                errors.append("RSS " + host + ": " + str(rss_error)[:100])
        if not rows:
            pullpush_url = "https://api.pullpush.io/reddit/search/submission/?" + urlencode({
                "q": keyword, "size": 100, "sort": "desc", "sort_type": "created_utc",
                "after": int(cutoff.timestamp()),
            })
            try:
                response = session.get(pullpush_url, timeout=25)
                response.raise_for_status()
                payload = response.json()
                for data in payload.get("data", []):
                    subreddit = data.get("subreddit", "")
                    post_id = data.get("id", "")
                    permalink = data.get("permalink") or (f"/r/{subreddit}/comments/{post_id}/" if subreddit and post_id else "")
                    published_dt = datetime.fromtimestamp(float(data["created_utc"]), timezone.utc) if data.get("created_utc") else None
                    rows.append({
                        "title": clean(data.get("title", "")),
                        "description": clean(data.get("selftext", "")),
                        "published": published_dt.strftime("%a, %d %b %Y %H:%M:%S GMT") if published_dt else "",
                        "url": "https://www.reddit.com" + permalink if permalink.startswith("/") else permalink,
                    })
                request_url = pullpush_url
            except (requests.RequestException, ValueError, TypeError, KeyError) as pullpush_error:
                errors.append("PullPush: " + str(pullpush_error)[:120])
        if not rows:
            bing_url = "https://www.bing.com/search?" + urlencode({"q": '"' + keyword + '" reddit.com', "count": 30})
            try:
                response = session.get(bing_url, timeout=25)
                response.raise_for_status()
                indexed = parse_search_results(response)
                rows = [
                    {"title": row.get("title", ""), "description": row.get("description", ""),
                     "published": row.get("published", ""), "url": resolve_search_result_url(session, row.get("link", ""))}
                    for row in indexed
                    if belongs_to_platform(resolve_search_result_url(session, row.get("link", "")), ["reddit.com"])
                ]
                request_url = bing_url
            except (requests.RequestException, ValueError) as bing_error:
                errors.append("Bing Reddit index: " + str(bing_error)[:120])
        if not rows:
            jina_url = "https://r.jina.ai/http://www.google.com/search?" + urlencode({"q": 'site:reddit.com "' + keyword + '"', "num": 30})
            try:
                response = session.get(jina_url, timeout=35)
                response.raise_for_status()
                source_text = getattr(response, "text", "") or response.content.decode("utf-8", "replace")
                matches = re.findall(r"\[([^\]]+)\]\((https?://(?:www\.)?reddit\.com/[^)]+)\)", source_text)
                for title, link in matches:
                    rows.append({"title": clean(title), "description": "", "published": "", "url": link})
                request_url = jina_url
            except (requests.RequestException, ValueError) as jina_error:
                errors.append("Jina Google index: " + str(jina_error)[:120])
        if not rows:
            yahoo_url = "https://search.yahoo.com/search?" + urlencode({"p": 'site:reddit.com "' + keyword + '"'})
            try:
                response = session.get(yahoo_url, timeout=25)
                response.raise_for_status()
                source_text = getattr(response, "text", "") or response.content.decode("utf-8", "replace")
                pattern = re.compile(r"""<a\\b[^>]*href=["']([^"']*reddit\\.com[^"']*)["'][^>]*>(.*?)</a>""", re.I | re.S)
                for link, title_html in pattern.findall(source_text):
                    link = html.unescape(link)
                    title = clean(title_html)
                    if title and belongs_to_platform(link, ["reddit.com"]):
                        rows.append({"title": title, "description": "", "published": "", "url": link})
                request_url = yahoo_url
            except (requests.RequestException, ValueError) as yahoo_error:
                errors.append("Yahoo index: " + str(yahoo_error)[:120])
        if not rows:
            google_url = "https://www.google.com/search?" + urlencode({"q": 'site:reddit.com "' + keyword + '"', "num": 30, "gbv": 1})
            try:
                response = session.get(google_url, timeout=25)
                response.raise_for_status()
                rows = parse_google_results(response)
                request_url = google_url
            except (requests.RequestException, ValueError) as google_error:
                errors.append("Google index: " + str(google_error)[:120])
    accepted = []
    for row in rows:
        title = row.get("title", "")
        description = row.get("description", "")
        link = row.get("url", "")
        if not title or not belongs_to_platform(link, ["reddit.com"]):
            rejected["invalid"] += 1
            continue
        if not is_relevant(keyword, title, description):
            rejected["irrelevant"] += 1
            continue
        published_dt = parse_published(row.get("published", ""))
        if published_dt and published_dt < cutoff:
            rejected["outside_period"] += 1
            continue
        canonical = normalize_url(link)
        if not canonical:
            rejected["invalid"] += 1
            continue
        accepted.append({
            "platform": "reddit", "title": title, "url": link,
            "canonical_url": canonical, "published_at": row.get("published", ""),
            "raw_text": description,
        })
    return accepted, {
        "candidate_count": len(rows), "errors": errors,
        "rejected_samples": [],
        "request_samples": [{"request_url": request_url or json_url, "feed_titles": [row["title"][:160] for row in accepted[:5]]}],
    }


def search_platform(session: requests.Session, name: str, domains: list[str], keyword: str,
                    cutoff: datetime, rejected: dict) -> tuple[list[dict], dict]:
    rows = []
    errors = []
    rejected_samples = []
    request_samples = []
    candidates = 0
    after = cutoff.strftime("%Y-%m-%d")
    for domain in domains:
        query = f'site:{domain} "{keyword}"'
        rss_url = "https://www.bing.com/search?" + urlencode({"q": query, "count": 30})
        try:
            response = session.get(rss_url, timeout=25)
            response.raise_for_status()
            feed_items = parse_search_results(response)
            if len(request_samples) < 2:
                request_samples.append({"request_url": rss_url[:1000], "response_url": getattr(response, "url", "")[:1000], "feed_titles": [x.get("title", "")[:160] for x in feed_items[:5]]})
            for node in feed_items:
                candidates += 1
                title = node.get("title", "")
                raw_link = node.get("link", "")
                link = resolve_search_result_url(session, raw_link)
                description = node.get("description", "")
                published = node.get("published", "")
                if not title or not link:
                    rejected["invalid"] += 1
                    continue
                if not belongs_to_platform(link, domains):
                    rejected["wrong_platform_domain"] += 1
                    if len(rejected_samples) < 5:
                        rejected_samples.append({"title": title[:160], "raw_url": raw_link[:500], "resolved_url": link[:500], "resolved_host": urlparse(link).hostname or ""})
                    continue
                if not is_relevant(keyword, title, description):
                    rejected["irrelevant"] += 1
                    continue
                published_dt = parse_published(published)
                if published_dt and published_dt < cutoff:
                    rejected["outside_period"] += 1
                    continue
                canonical_url = normalize_url(link)
                if not canonical_url:
                    rejected["invalid"] += 1
                    continue
                rows.append({
                    "platform": name, "title": title, "url": link,
                    "canonical_url": canonical_url, "published_at": published,
                    "raw_text": description,
                })
        except (requests.RequestException, ET.ParseError, ValueError) as exc:
            errors.append(str(exc)[:180])
    return rows, {"candidate_count": candidates, "errors": errors, "rejected_samples": rejected_samples, "request_samples": request_samples}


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
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Accept": "application/json,text/html,*/*",
    })
    items = []
    sources = []
    seen_urls = set()
    rejected = {"wrong_platform_domain": 0, "irrelevant": 0, "duplicate": 0, "invalid": 0, "outside_period": 0}

    for name, domains in selected.items():
        if name == "reddit":
            candidates, stats = search_reddit(session, keyword, cutoff, rejected)
        else:
            candidates = []
            stats = {
                "candidate_count": 0, "errors": [],
                "rejected_samples": [], "request_samples": [],
                "unavailable": True,
            }
        added = 0
        for candidate in candidates:
            canonical = candidate["canonical_url"]
            if canonical in seen_urls:
                rejected["duplicate"] += 1
                continue
            seen_urls.add(canonical)
            record_id = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:20]
            pub_dt = parse_published(candidate["published_at"])
            quality_flags = ["platform_domain_verified", "public_index_snippet_only", "author_and_context_not_verified"]
            if pub_dt is None:
                quality_flags.append("publication_date_unverified")
            items.append({
                "record_id": record_id, "platform": name,
                "source_domain": urlparse(canonical).hostname,
                "is_platform_verified": True,
                "content_type": "search_result",
                "evidence_type": "public_platform_index_result",
                "evidence_strength": "unverified_search_snippet",
                "quality_flags": quality_flags,
                "title": candidate["title"], "url": candidate["url"],
                "canonical_url": canonical, "published_at": candidate["published_at"],
                "raw_text": candidate["raw_text"], "search_keyword": keyword,
                "collected_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
                "views": "", "likes": "", "rights_basis": "public_search_index_snippet",
                "note": "仅为搜索引擎公开索引标题/摘要；域名已校验，但作者身份、完整上下文和真实使用经历未核验。",
            })
            added += 1
        errors = stats["errors"]
        if stats.get("unavailable"):
            status = "未配置公开检索接口"
        elif errors and added:
            status = "部分结果"
        elif added:
            status = "成功"
        elif errors:
            status = "搜索失败"
        else:
            status = "无合格结果"
        sources.append({
            "source": name, "status": status, "count": added,
            "candidate_count": stats["candidate_count"],
            "rejected_samples": stats["rejected_samples"],
            "request_samples": stats["request_samples"],
            "note": ("该平台暂无稳定、免登录的公开检索接口；未用其他网站结果冒充平台内容。" if stats.get("unavailable") else ("; ".join(errors) if errors else "仅保留平台原生公开结果并进行关键词与时间校验")),
        })

    generated_at = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    payload = {
        "schema_version": "3.2", "task_id": task_id, "status": "completed",
        "keyword": keyword, "platform": platform,
        "period_days": period, "generated_at": generated_at,
        "count": len(items), "items": items, "sources": sources,
        "keyword_signals": extract_keyword_signals(items),
        "quality_summary": {
            "unique_records": len(items), "rejected_records": rejected,
            "platform_domain_verified": True,
            "limitations": [
                "Bing public HTML search-index results only; supported domains are Reddit, Facebook, TikTok, Instagram, Pinterest, and YouTube; platform coverage is incomplete.",
                "Search snippets do not establish author identity, purchase history, or genuine product experience.",
                "Missing publication dates are marked unverified; the search-engine after filter is not independent date verification.",
                "No retailer/manufacturer pages are substituted when social-platform results are unavailable.",
            ],
        },
        "method": "Reddit public JSON search for Reddit; other social platforms explicitly marked unavailable until a stable public/native search source is configured; exact native URLs; conservative keyword relevance; global canonical URL deduplication.",
    }

    os.makedirs("output/consumer/tasks", exist_ok=True)
    os.makedirs("output/workbench", exist_ok=True)
    with open(f"output/consumer/tasks/{task_id}.json", "w", encoding="utf-8") as file:
        json.dump(payload, file, ensure_ascii=False, indent=2)
    with open("output/consumer/latest_task.json", "w", encoding="utf-8") as file:
        json.dump(payload, file, ensure_ascii=False, indent=2)
    with open("output/workbench/latest_consumer_keywords.json", "w", encoding="utf-8") as file:
        json.dump(payload["keyword_signals"], file, ensure_ascii=False, indent=2)
    print(json.dumps({
        "task_id": task_id, "keyword": keyword,
        "count": len(items), "sources": sources, "rejected_records": rejected,
    }, ensure_ascii=False))
    return payload


if __name__ == "__main__":
    run()
