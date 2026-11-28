# -*- coding: utf-8 -*-
"""Exploding Topics：正在起量的搜索词。

取的是它前端自己在用的接口 /api/trends，返回 JSON，不需要登录：
    { "trends": [ { keyword, path, briefDescription, growth, searchHistory,
                    keywordDataGlobal, dateLastUpdated, ... } ] }

实测字段：
  keywordDataGlobal  {"vol": 246000}          → 美国月搜索量（真数，不是指数）
  searchHistory      [{"time":..., "value":...}] × 181 个月 → 相对热度序列
  growth             {"60": 83}               → 60 个月 83 倍。接口只给长窗口，
                                                 且 period 参数只吃固定值（传 12 直接 400），
                                                 所以 12/6 个月增长由本地按序列自己算。
  dateLastUpdated    {"keywordDataGlobal": 1794824732} → epoch，不是字符串

产出的每一行都标清口径：12 个月增长、近 6 个月、月搜索量。增长用「本地算的
12 个月」，不用接口的 60 个月倍数——后者动辄 +8300%，对备货决策没有意义。
"""

import time

from .net import SourceError, get

API = "https://explodingtopics.com/api/trends"
SITE = "https://explodingtopics.com/topic/%s"

# 明显不是「商品」的词，收进来只会污染选品清单
NOT_PRODUCT = (
    "software", "platform", "company", "companies", "startup", "app that",
    "social media", "online marketplace", "streaming service", "insurance",
    "bank", "cryptocurrency", "browser extension", "programming",
)


def _volume(item):
    data = item.get("keywordDataGlobal") or {}
    if isinstance(data, dict):
        for key in ("vol", "volume", "searchVolume"):
            if isinstance(data.get(key), (int, float)):
                return int(data[key])
    return None


def _updated(item):
    data = item.get("dateLastUpdated") or {}
    if isinstance(data, dict):
        for value in data.values():
            if isinstance(value, (int, float)) and value > 10**9:
                return time.strftime("%Y-%m-%d", time.localtime(value))
    if isinstance(data, str) and len(data) >= 10:
        return data[:10]
    return ""


def _growth(hist, months):
    """按热度序列算 N 个月增长率。序列是月频，取末尾对比 N 个点前。"""
    if len(hist) <= months:
        return None
    now = hist[-1].get("value")
    base = hist[-1 - months].get("value")
    if not isinstance(now, (int, float)) or not base:
        return None
    return round((now - base) / base * 100)


def parse(payload, limit=60):
    trends = (payload or {}).get("trends") or []
    if not trends:
        raise SourceError("接口返回里没有 trends（可能改了参数或需要登录）")

    rows = []
    for item in trends:
        keyword = (item.get("keyword") or "").strip()
        if not keyword:
            continue
        desc = (item.get("briefDescription") or "").strip()
        if any(bad in desc.lower() for bad in NOT_PRODUCT):
            continue

        hist = sorted(item.get("searchHistory") or [], key=lambda x: x.get("time") or 0)
        vol = _volume(item)
        g12 = _growth(hist, 12)
        g6 = _growth(hist, 6)
        if g12 is None and g6 is None:
            continue

        bits = []
        if g12 is not None:
            bits.append("12 个月 %+d%%" % g12)
        if g6 is not None:
            bits.append("近 6 个月 %+d%%" % g6)
        if vol:
            bits.append("月搜 %s" % format(vol, ","))
        updated = _updated(item)
        if updated:
            bits.append("更新 %s" % updated)

        rows.append({
            "keyword": keyword,
            "source": "Exploding Topics",
            "site": "US",
            "type": "大词" if (vol or 0) >= 50000 else "长尾",
            "competition": "",
            "volume": vol or "",
            "note": " · ".join(bits),
            "link": SITE % (item.get("path") or ""),
            "description": desc[:160],
            "growth_12m": g12,
            "recent_6m": g6,
            "monthly_volume": vol,
        })

    if not rows:
        raise SourceError("趋势条目里没有一条带有效热度序列")

    rows.sort(key=lambda r: (r["growth_12m"] if r["growth_12m"] is not None else -999,
                             r["recent_6m"] if r["recent_6m"] is not None else -999),
              reverse=True)
    return rows[:limit]


def collect(session, limit=60, categories=None):
    """categories: 类目 slug 列表（home / fashion / beauty / food-beverage …）。
    接口实测支持 categories=home；多个类目就分别请求再合并，避免参数格式踩坑。
    """
    started = time.time()
    cats = [c for c in (categories or []) if c]
    try:
        rows, seen = [], set()
        for cat in (cats or [None]):
            params = {"limit": 100, "sort": "growth"}
            if cat:
                params["categories"] = cat
            payload = get(session, API, retries=2, timeout=15, params=params).json()
            for row in parse(payload, 100):
                key = row["keyword"].lower()
                if key in seen:
                    continue
                seen.add(key)
                rows.append(row)
        rows.sort(key=lambda r: (r["growth_12m"] if r["growth_12m"] is not None else -999,
                                 r["recent_6m"] if r["recent_6m"] is not None else -999),
                  reverse=True)
        rows = rows[:limit]
    except Exception as exc:  # noqa: BLE001
        return [], [], {
            "source": "Exploding Topics",
            "status": "失败",
            "strategy": "JSON API",
            "count": 0,
            "seconds": round(time.time() - started, 1),
            "note": (str(exc) or type(exc).__name__)[:180],
        }

    top = rows[:5]
    summary = "按 12 个月搜索增长排序，本周前五：%s。口径是美国 Google 月搜索量，" \
              "已剔掉软件/平台类非商品词。" % "、".join(
                  "%s（%+d%%）" % (r["keyword"], r["growth_12m"] or 0) for r in top) \
        if len(top) == 5 else "按 12 个月搜索增长排序，本周值得看：%s。" % \
        "、".join(r["keyword"] for r in top)
    news = [{
        "title": "Exploding Topics 热度榜：%s 12 个月 %+d%%" % (
            rows[0]["keyword"], rows[0]["growth_12m"] or 0),
        "source": "Exploding Topics",
        "category": "行业趋势",
        "summary": summary,
        "link": "https://explodingtopics.com/",
        "importance": "重要",
        "verified": "已核实 · explodingtopics.com 接口 %s" % time.strftime("%Y-%m-%d"),
    }]

    log = {
        "source": "Exploding Topics",
        "status": "成功",
        "strategy": "JSON API",
        "count": len(rows),
        "seconds": round(time.time() - started, 1),
        "note": "起量词 %d 个（类目 %s，已剔除非商品词）" % (
            len(rows), "/".join(cats) if cats else "全部"),
    }
    return rows, news, log
