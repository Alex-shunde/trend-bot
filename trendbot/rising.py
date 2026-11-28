# -*- coding: utf-8 -*-
"""Rising Trends：按增长排名的美国 Google 搜索需求。

官方 API（需 Pro 订阅，Key 在 risingtrends.co/dashboard/api 生成，只显示一次）：
    GET https://www.risingtrends.co/api/v1/trends
        ?timeframe=1y&sort=growth&page=1&limit=25&type=products
    Authorization: Bearer rt_live_...

字段：name / search_volume（美国月搜索量）/ growth_pct / growth_timeframe /
      categories / type / is_new / momentum / status / url
额度：30 次/分钟、300 次/天、1500 次/月。

没配 Key 时不会报错到中断任务，而是标记「跳过」，并把上升信号交给
Amazon 新品榜承担——那同样是市场用真金白银投出来的。
"""

import os
import time

from .net import SourceError, get

API = "https://www.risingtrends.co/api/v1/trends"
KEY_ENV = "RISINGTRENDS_API_KEY"


def _log(status, note, count=0, seconds=0.0):
    return {"source": "Rising Trends", "status": status, "strategy": "官方 API",
            "count": count, "seconds": seconds, "note": note}


def collect(session, api_key=None, timeframe="1y", limit=50, types=None, min_volume=None):
    started = time.time()
    key = (api_key or os.environ.get(KEY_ENV) or "").strip()
    if not key:
        return [], [], _log("跳过", "未配置 %s（Pro 才开放），上升信号由 Amazon 新品榜承担" % KEY_ENV)

    params = {"timeframe": timeframe, "sort": "growth", "page": 1, "limit": min(int(limit), 50)}
    if min_volume:
        params["min_volume"] = int(min_volume)
    if types:
        params["type"] = types[0]

    headers = {"Authorization": "Bearer " + key, "Accept": "application/json"}
    try:
        resp = get(session, API, timeout=25, params=params, headers=headers)
        payload = resp.json()
    except SourceError as exc:
        msg = str(exc)
        if "401" in msg:
            msg = "Key 无效或已吊销（401）"
        elif "403" in msg:
            msg = "该 Key 没有 Pro 权限（403 subscription_required）"
        elif "429" in msg:
            msg = "触发额度限制（429）"
        return [], [], _log("失败", msg)
    except Exception as exc:  # noqa: BLE001
        return [], [], _log("失败", (str(exc) or type(exc).__name__)[:160])

    data = payload.get("data") or []
    if not data:
        return [], [], _log("失败", "接口返回 data 为空")

    rows = []
    for item in data:
        name = (item.get("name") or "").strip()
        if not name:
            continue
        vol = item.get("search_volume")
        pct = item.get("growth_pct")
        cats = item.get("categories") or []
        bits = []
        if vol:
            bits.append("美国月搜 %s" % format(int(vol), ","))
        if pct is not None:
            bits.append("%s %+.0f%%" % (item.get("growth_timeframe") or timeframe, float(pct)))
        if item.get("is_new"):
            bits.append("新出现")
        if item.get("momentum"):
            bits.append("momentum %s" % item["momentum"])
        if cats:
            bits.append(" / ".join(str(c) for c in cats[:2]))
        rows.append({
            "keyword": name,
            "source": "Rising Trends",
            "site": "US",
            "type": "大词" if (vol or 0) >= 50000 else "长尾",
            "competition": "",
            "volume": vol or "",
            "note": " · ".join(bits) or "起量词",
            "link": item.get("url") or "https://www.risingtrends.co/",
            "monthly_volume": vol,
            "growth_pct": pct,
        })

    news = []
    if rows:
        top = max(rows, key=lambda r: r.get("growth_pct") or -10**9)
        meta = payload.get("meta") or {}
        news.append({
            "title": "Rising Trends 增长最快：%s（%s）" % (top["keyword"], top["note"]),
            "source": "Rising Trends", "category": "选品机会",
            "summary": ("按 %s 增长排序，%s 排第一。数据截至 %s，口径为美国 Google 月搜索量。" % (
                timeframe, top["keyword"], meta.get("data_through") or "未知")),
            "link": top["link"], "importance": "重要",
            "verified": "已核实 · risingtrends.co API %s" % time.strftime("%Y-%m-%d"),
        })

    quota = ((payload.get("meta") or {}).get("quota_remaining") or {})
    note = "起量词 %d 个" % len(rows)
    if quota:
        note += "；剩余额度 日 %s / 月 %s" % (quota.get("day", "-"), quota.get("month", "-"))
    return rows, news, _log("成功", note, len(rows), round(time.time() - started, 1))
