# -*- coding: utf-8 -*-
"""TikTok Creative Center 热门标签采集。

两条策略：
  A. 直接调 Creative Center 的 JSON 接口（快、省资源，但需要正确的鉴权头，
     缺头时返回 code:40101 no permission）
  B. 用无头浏览器打开页面，截获页面自己发出的同一个 XHR 请求
     （慢一些，但浏览器会自己生成 cookie 和时间戳，通过率高得多）

A 失败就自动落到 B；两条都失败就上报失败，不假装成功。
"""

import json
import os
import time

from .net import SourceError, get, polite_sleep

API_URL = "https://ads.tiktok.com/creative_radar_api/v1/popular_trend/hashtag/list"
PAGE_URL = (
    "https://ads.tiktok.com/business/creativecenter/inspiration/popular/hashtag/pc/en"
)


def _find_records(obj):
    """在任意嵌套的 JSON 里找出「看起来是热门标签」的列表。

    接口字段名换过好几次（hashtag_name / hashtagName / name），
    写死路径一定会挂，所以按结构特征找。
    """
    if isinstance(obj, list):
        if obj and isinstance(obj[0], dict):
            keys = {"hashtag_name", "hashtagName", "name", "hashtag"}
            if keys & set(obj[0].keys()) and len(obj[0].keys()) >= 3:
                return obj
        for item in obj:
            found = _find_records(item)
            if found:
                return found
    elif isinstance(obj, dict):
        for value in obj.values():
            found = _find_records(value)
            if found:
                return found
    return None


def _pick(record, *names, default=None):
    for n in names:
        if n in record and record[n] not in (None, ""):
            return record[n]
    return default


def parse_payload(payload, country):
    """把接口原始 JSON 转成统一的字典列表。"""
    records = _find_records(payload)
    if not records:
        code = payload.get("code") if isinstance(payload, dict) else None
        msg = payload.get("msg") if isinstance(payload, dict) else None
        raise SourceError(f"TikTok 返回里没有标签数据（code={code}, msg={msg}）")

    rows = []
    for idx, rec in enumerate(records, start=1):
        rows.append({
            "country": country,
            "rank": int(_pick(rec, "rank", "position", default=idx) or idx),
            "hashtag": str(_pick(rec, "hashtag_name", "hashtagName", "name", "hashtag", default="")).strip(),
            "video_views": _to_int(_pick(rec, "video_views", "videoViews", "views", "view_cnt")),
            "publish_cnt": _to_int(_pick(rec, "publish_cnt", "publishCnt", "video_cnt", "post_cnt")),
            "trend": _pick(rec, "trend", "trend_type", default=""),
        })
    rows = [r for r in rows if r["hashtag"]]
    rows.sort(key=lambda r: r["rank"])
    return rows


def _to_int(value):
    try:
        return int(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return None


def fetch_via_api(session, country, period="7", limit=20):
    """策略 A：直接调接口。"""
    params = {
        "page": 1,
        "limit": limit,
        "period": period,
        "country_code": country,
        "sort_by": "popular",
    }
    headers = {
        "accept": "application/json, text/plain, */*",
        "referer": f"{PAGE_URL}?countryCode={country}&period={period}",
        "lang": "en",
        "timestamp": str(int(time.time())),
    }
    resp = get(session, API_URL, params=params, headers=headers, retries=2)
    try:
        payload = resp.json()
    except json.JSONDecodeError:
        raise SourceError("TikTok 接口返回的不是 JSON（可能被重定向到登录页）")
    return parse_payload(payload, country)


def fetch_via_browser(country, period="7", limit=20, timeout_ms=45000):
    """策略 B：无头浏览器渲染页面并截获 XHR。

    需要 playwright，且 playwright install --with-deps chromium 已执行过。
    """
    url = f"{PAGE_URL}?countryCode={country}&period={period}"
    captured = {}

    def _on_response(resp):
        if "popular_trend/hashtag/list" in resp.url and "data" not in captured:
            try:
                captured["data"] = resp.json()
            except Exception:
                pass

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise SourceError("未安装 playwright，跳过浏览器兜底")

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(args=["--no-sandbox", "--disable-dev-shm-usage"])
            ctx = browser.new_context(user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ), locale="en-US")
            page = ctx.new_page()
            page.on("response", _on_response)
            page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            # 给 XHR 一点时间回来
            for _ in range(30):
                if "data" in captured:
                    break
                page.wait_for_timeout(500)
            browser.close()
    except Exception as exc:  # noqa: BLE001 - playwright 的 TargetClosedError 等
        # 这里必须转成 SourceError：否则调用栈会一路冒到报表里，把日志列撑爆
        first = (str(exc) or type(exc).__name__).splitlines()[0]
        raise SourceError(f"浏览器兜底失败：{first[:180]}")

    if "data" not in captured:
        raise SourceError("浏览器已渲染页面，但没有截获到标签数据接口")
    return parse_payload(captured["data"], country)


def collect(session, countries, period="7", limit=20, use_browser=True):
    """按国家逐个采集，返回 (数据行, 日志行)。单个国家失败不影响其他。"""
    rows, logs = [], []
    for country in countries:
        started = time.time()
        try:
            rows.extend(fetch_via_api(session, country, period, limit))
            logs.append(_log(country, "成功", "策略A 接口", "", started, rows))
        except SourceError as err:
            if not use_browser:
                logs.append(_log(country, "失败", "策略A 接口", str(err), started, rows))
                continue
            try:
                polite_sleep()
                data = fetch_via_browser(country, period, limit)
                rows.extend(data)
                logs.append(_log(country, "成功", "策略B 浏览器", f"策略A 失败：{err}", started, data))
            except SourceError as err2:
                logs.append(_log(country, "失败", "策略A+B", f"{err} / {err2}", started, []))
        polite_sleep()
    return rows, logs


def _log(country, status, strategy, note, started, data):
    return {
        "source": f"TikTok Creative Center ({country})",
        "status": status,
        "strategy": strategy,
        "count": len(data) if isinstance(data, list) else 0,
        "seconds": round(time.time() - started, 1),
        "note": note,
    }


# ------------------------------------------------------------------ 人工兜底

MANUAL_HEADERS = {
    "country": {"country", "国家", "市场", "region"},
    "hashtag": {"hashtag", "话题", "关键词", "keyword", "tag"},
    "video_views": {"video_views", "播放量", "播放", "views", "view"},
    "publish_cnt": {"publish_cnt", "视频数", "作品数", "posts", "videos"},
    "rank": {"rank", "排名", "position"},
}


def _map_headers(fieldnames):
    mapping = {}
    for raw in fieldnames or []:
        name = (raw or "").strip()
        low = name.lower()
        for canon, aliases in MANUAL_HEADERS.items():
            if canon in mapping:
                continue
            if low in aliases or name in aliases:
                mapping[canon] = raw
                break
    return mapping


def load_manual(path):
    """读取人工整理的 CSV（比如从 FastMoss 后台导出）。

    自动抓取失败时这是最后一道保险：把文件放到 data/tiktok_manual.csv，
    下次运行就会并进报表，日志里标注「手动导入」以免和自动数据混淆。
    表头中英文都认：国家/country、话题/hashtag、播放量/views。
    """
    import csv

    if not os.path.exists(path):
        return [], None

    started = time.time()
    with open(path, encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        mapping = _map_headers(reader.fieldnames)
        if "hashtag" not in mapping:
            return [], {"source": "人工导入 TikTok", "status": "失败", "strategy": "CSV",
                        "count": 0, "seconds": 0,
                        "note": f"没有识别到话题列，表头实际是 {reader.fieldnames}"}

        rows = []
        for rec in reader:
            hashtag = str(rec.get(mapping["hashtag"]) or "").strip()
            if not hashtag:
                continue
            rows.append({
                "country": str(rec.get(mapping.get("country", ""), "") or "—").strip(),
                "rank": _to_int(rec.get(mapping.get("rank", ""))) or len(rows) + 1,
                "hashtag": hashtag,
                "video_views": _to_int(rec.get(mapping.get("video_views", ""))),
                "publish_cnt": _to_int(rec.get(mapping.get("publish_cnt", ""))),
                "trend": "",
            })

    rows.sort(key=lambda r: r["rank"])
    return rows, {"source": "人工导入 TikTok", "status": "成功" if rows else "失败",
                  "strategy": "CSV 兜底", "count": len(rows),
                  "seconds": round(time.time() - started, 1),
                  "note": f"来自 {os.path.basename(path)}"}

