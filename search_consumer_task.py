# -*- coding: utf-8 -*-
"""Keyword search over publicly indexed social-platform pages (Bing RSS).

Only URLs whose final RSS link host belongs to the requested platform are kept.
This is public-index discovery, not platform scraping or a complete sample of users.
"""
import os
import re
import json
import hashlib
import html
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlencode, urlparse, urlunparse, parse_qsl, urlencode as encode_qs

import requests

DOMAINS = {
    "reddit": ["reddit.com"],
    "facebook": ["facebook.com"],
    "tiktok": ["tiktok.com"],
    "youtube": ["youtube.com", "youtu.be"],
}
TRACKING_PARAMS = {
    "fbclid", "gclid", "ref", "ref_src", "utm_source", "utm_medium",
    "utm_campaign", "utm_term", "utm_content",
}


def clean(value):
    value = html.unescape(re.sub(r"<[^>]+>", " ", value or ""))
    return re.sub(r"\s+", " ", value).strip()


def normalize_url(value):
    """Return a stable URL for deduplication, or an empty string if invalid."""
    try:
        parsed = urlparse((value or "").strip())
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return ""
        host = parsed.hostname.lower().removeprefix("www.")
        path = parsed.path.rstrip("/") or "/"
        query = [
            (key, val) for key, val in parse_qsl(parsed.query, keep_blank_values=True)
            if key.lower() not in TRACKING_PARAMS
        ]
        query.sort()
        return urlunparse(("https", host, path, "", encode_qs(query), ""))
    except Exception:
        return ""


def belongs_to_platform(url, domains):
    try:
        host = (urlparse(url).hostname or "").lower().rstrip(".")
        return any(host == domain or host.endswith("." + domain) for domain in domains)
    except Exception:
        return False


def parse_published(value):
    if not value:
        return None
    try:
        dt = parsedate_to_datetime(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def is_relevant(keyword, title, description):
    text = (title + " " + description).casefold()
    phrase = " ".join(keyword.casefold().split())
    if phrase and phrase in text:
        return True
    terms = [x for x in re.findall(r"[a-z0-9]+", phrase) if len(x) > 1]
    if not terms:
        return False
    matched = sum(1 for term in set(terms) if term in text)
    return matched / len(set(terms)) >= 0.5


def classify_evidence(platform):
    # Domain validation confirms the hosting platform, not the author's identity
    # or whether the snippet expresses a genuine purchase/use experience.
    if platform in ("reddit", "facebook"):
        return "social_post_or_discussion"
    return "social_video_or_post"


def run():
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

    selected = DOMAINS if platform == "all" else {platform: DOMAINS[platform]}
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=period)
    after = cutoff.strftime("%Y-%m-%d")
    session = requests.Session()
    session.headers.update({"User-Agent": "Mozilla/5.0 (compatible; PersonalResearch/1.0)"})

    items = []
    sources = []
    seen_urls = set()
    rejected = {"wrong_platform_domain": 0, "irrelevant": 0, "duplicate": 0, "invalid": 0, "outside_period": 0}

    for name, domains in selected.items():
        before = len(items)
        errors = []
        candidates = 0
        for domain in domains:
            query = f'site:{domain} "{keyword}" after:{after}'
            rss_url = "https://www.bing.com/search?" + urlencode({
                "q": query, "format": "rss", "count": 30
            })
            try:
                response = session.get(rss_url, timeout=25)
                response.raise_for_status()
                root = ET.fromstring(response.content)
                for node in root.findall(".//item"):
                    candidates += 1
                    title = clean(node.findtext("title"))
                    link = clean(node.findtext("link"))
                    description = clean(node.findtext("description"))
                    published = clean(node.findtext("pubDate"))
                    if not title or not link:
                        rejected["invalid"] += 1
                        continue
                    if not belongs_to_platform(link, domains):
                        rejected["wrong_platform_domain"] += 1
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
                    if canonical_url in seen_urls:
                        rejected["duplicate"] += 1
                        continue
                    seen_urls.add(canonical_url)

                    record_id = hashlib.sha256(canonical_url.encode("utf-8")).hexdigest()[:20]
                    collected_at = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
                    items.append({
                        "record_id": record_id,
                        "platform": name,
                        "source_domain": urlparse(canonical_url).hostname,
                        "is_platform_verified": True,
                        "category": "Home Decor",
                        "content_type": "search_result",
                        "evidence_type": classify_evidence(name),
                        "evidence_strength": "unverified_search_snippet",
                        "quality_flags": [
                            "platform_domain_verified",
                            "public_index_snippet_only",
                            "author_and_context_not_verified"
                        ],
                        "title": title,
                        "url": link,
                        "canonical_url": canonical_url,
                        "published_at": published,
                        "raw_text": description,
                        "search_keyword": keyword,
                        "collected_at": collected_at,
                        "views": "",
                        "likes": "",
                        "rights_basis": "public_search_index_snippet",
                        "note": "已校验链接域名属于对应平台；仅为搜索引擎公开索引标题/摘要，未核验作者身份、完整上下文或真实使用经历。"
                    })
            except Exception as exc:
                errors.append(str(exc)[:180])

        added = len(items) - before
        if errors and added:
            status = "部分结果"
        elif added:
            status = "成功"
        elif errors:
            status = "搜索失败"
        else:
            status = "无合格结果"
        sources.append({
            "source": name,
            "status": status,
            "count": added,
            "candidate_count": candidates,
            "note": "; ".join(errors) if errors else "仅保留域名校验通过且与关键词相关的结果"
        })

    generated_at = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    payload = {
        "task_id": task_id,
        "status": "completed",
        "keyword": keyword,
        "platform": platform,
        "period_days": period,
        "generated_at": generated_at,
        "count": len(items),
        "items": items,
        "sources": sources,
        "quality_summary": {
            "unique_records": len(items),
            "rejected_records": rejected,
            "platform_domain_verified": True,
            "limitations": [
                "Bing RSS public-index results only; platform coverage is incomplete.",
                "Search snippets do not establish author identity, purchase history, or genuine product experience.",
                "Missing publication dates cannot be independently checked against the requested period."
            ]
        },
        "method": "Bing RSS public index; exact platform-host validation; relevance filtering; global URL deduplication; no platform login, direct scraping, or comments harvesting"
    }

    output_dir = os.path.join("output", "consumer")
    task_dir = os.path.join(output_dir, "tasks")
    os.makedirs(task_dir, exist_ok=True)
    with open(os.path.join(task_dir, task_id + ".json"), "w", encoding="utf-8") as file:
        json.dump(payload, file, ensure_ascii=False, indent=2)
    with open(os.path.join(output_dir, "latest_task.json"), "w", encoding="utf-8") as file:
        json.dump(payload, file, ensure_ascii=False, indent=2)

    # Keep the legacy keyword output, but count only verified, deduplicated records.
    phrases = {}
    for row in items:
        text = clean(row.get("title", "") + " " + row.get("raw_text", ""))
        for match in re.finditer(r"[A-Za-z][A-Za-z'&-]*(?:\s+[A-Za-z][A-Za-z'&-]*){1,3}", text):
            phrase = match.group(0).strip(" -'&")
            if keyword.casefold() in phrase.casefold():
                key = phrase.casefold()
                phrases.setdefault(key, {
                    "keyword": phrase, "count": 0, "evidence_ids": [],
                    "urls": [], "platforms": []
                })
                entry = phrases[key]
                entry["count"] += 1
                entry["evidence_ids"].append(row["record_id"])
                entry["urls"].append(row["url"])
                entry["platforms"].append(row["platform"])

    os.makedirs(os.path.join("output", "workbench"), exist_ok=True)
    with open(os.path.join("output", "workbench", "latest_consumer_keywords.json"), "w", encoding="utf-8") as file:
        json.dump(list(phrases.values()), file, ensure_ascii=False, indent=2)

    print(json.dumps({
        "task_id": task_id, "keyword": keyword, "count": len(items),
        "sources": sources, "rejected_records": rejected
    }, ensure_ascii=False))


if __name__ == "__main__":
    run()
