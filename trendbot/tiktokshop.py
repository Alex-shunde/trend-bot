# -*- coding: utf-8 -*-
"""TikTok Shop 官方排行榜采集。

这是目前最稳的一条 TikTok 数据通路，原因是它只是普通网页：
  - shop.tiktok.com/us/events/ranking-list 是服务端渲染的，HTTP 200，不用登录
  - 商品数据完整地放在 <script id="__MODERN_ROUTER_DATA__"> 的 JSON 里
  - 不需要签名、不需要浏览器、不需要 cookie

给的是「过去 30 天销量榜」，不是话题播放量榜。对选品来说这个更有用：
"某款卖了 234 万件" 能直接指导你的定价和备货，"某话题播放 22 亿" 不能。
"""

import json
import re
import time

from .net import SourceError, get, rotate_ua

BASE = "https://shop.tiktok.com/{region}/events/ranking-list"
ROUTER_SCRIPT = re.compile(
    r'<script[^>]*id="__MODERN_ROUTER_DATA__"[^>]*>(.*?)</script>', re.S)


def _deep_get(obj, key, default=None):
    """在嵌套结构里找第一个同名键，用来对抗字段位置变动。"""
    if isinstance(obj, dict):
        if key in obj:
            return obj[key]
        for value in obj.values():
            got = _deep_get(value, key)
            if got is not None:
                return got
    elif isinstance(obj, list):
        for value in obj:
            got = _deep_get(value, key)
            if got is not None:
                return got
    return default


def _walk_products(obj, out):
    if isinstance(obj, dict):
        if "sold_info" in obj and "product_id" in obj:
            out.append(obj)
        for value in obj.values():
            _walk_products(value, out)
    elif isinstance(obj, list):
        for value in obj:
            _walk_products(value, out)


def _to_int(value):
    try:
        return int(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return None


def parse(html, region):
    match = ROUTER_SCRIPT.search(html)
    if not match:
        raise SourceError(
            f"官方榜页面里没有 __MODERN_ROUTER_DATA__（收到 {len(html)} 字符，页面结构可能变了或被降级）")
    try:
        payload = json.loads(match.group(1))
    except json.JSONDecodeError as exc:
        raise SourceError(f"官方榜 JSON 解析失败：{exc}")

    raw = []
    _walk_products(payload, raw)

    seen, rows = set(), []
    for item in raw:
        pid = str(item.get("product_id"))
        if pid in seen:
            continue
        seen.add(pid)
        rows.append({
            "region": region.upper(),
            "product_id": pid,
            "title": str(item.get("title") or "").strip(),
            "sold": _to_int((item.get("sold_info") or {}).get("sold_count")),
            "score": _deep_get(item, "score"),
            "reviews": _to_int(_deep_get(item, "review_count")),
            "price": _deep_get(item, "sale_price_format"),
            "shop": _deep_get(item, "shop_name") or "",
            "url": f"https://shop.tiktok.com/{region}/pdp/{pid}",
        })

    rows = [r for r in rows if r["title"]]
    rows.sort(key=lambda r: r["sold"] or 0, reverse=True)
    for idx, row in enumerate(rows, start=1):
        row["rank"] = idx
    if not rows:
        raise SourceError("官方榜页面解析出 0 个商品")
    return rows


def collect(session, regions):
    rows, logs = [], []
    for region in regions:
        started = time.time()
        url = BASE.format(region=region)
        data, last_err = None, None
        # 这个站偶尔会返回 200 但内容不对（不是完整页面），所以按「内容对不对」重试，
        # 而不是只看状态码。
        # 2026-12-07 实测：正常页约 900KB，被降级时只有 5.5KB 空壳；
        # 同一天连跑两次（第二次是文档提交顺带触发的）就出现过降级，
        # 说明除了 UA 还有 IP 频次因素。三次 + 逐次拉长间隔，比两次更扛。
        for attempt in range(3):
            try:
                html = get(session, url, retries=2).text
                data = parse(html, region)
                break
            except SourceError as err:
                last_err = err
                if attempt < 2:
                    # 换 UA 再试：这个站会按 UA 返回不同版本的页面；
                    # 顺手带一个 referer，让它看起来像从 tiktok.com 点进来的
                    rotate_ua(session)
                    session.headers["referer"] = "https://www.tiktok.com/"
                    time.sleep(3.0 * (attempt + 1))

        if data:
            rows.extend(data)
            logs.append({
                "source": f"TikTok Shop 官方榜 ({region.upper()})",
                "status": "成功", "strategy": "SSR JSON", "count": len(data),
                "seconds": round(time.time() - started, 1),
                "note": f"前 3 名：{' / '.join(r['title'][:22] for r in data[:3])}",
            })
        else:
            logs.append({
                "source": f"TikTok Shop 官方榜 ({region.upper()})",
                "status": "失败", "strategy": "SSR JSON", "count": 0,
                "seconds": round(time.time() - started, 1),
                "note": str(last_err),
            })
    return rows, logs
