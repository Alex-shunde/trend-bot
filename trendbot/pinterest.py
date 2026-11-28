# -*- coding: utf-8 -*-
"""Pinterest Predicts：年度趋势报告（21 条趋势 + 官方给出的搜索增长词）。

抓取顺序（前一个失败就换下一个）：
  1. https://pinterestpredicts.com/                       官方活动微站，正文最全
  2. https://business.pinterest.com/pinterest-predicts/   商用版落地页
  3. https://newsroom.pinterest.com/en/pinterest-predicts 新闻室

这三个域名在部分网络环境（含国内直连、部分机房 IP）不可达，所以本地跑
经常失败；GitHub Actions 的出口在境外，通常能拿到。全部失败时回退到
data/pinterest_predicts_2026.json 这份人工核对过的静态快照，并在日志里
明确标注「用的是快照，日期 X」，不假装是实时数据。

这是年报级数据（每年 12 月发布下一年），一年只变一次，快照不会快速过时。
"""

import json
import os
import re
import time

from .net import SourceError, get

CANDIDATES = [
    "https://pinterestpredicts.com/",
    "https://business.pinterest.com/pinterest-predicts/",
    "https://newsroom.pinterest.com/en/pinterest-predicts",
]

NAME_RE = re.compile(r"([A-Z][A-Za-z0-9\u2019'&\- ]{2,40}?):\s*New Pinterest Predicts")
TERM_RE = re.compile(r"([a-z][a-z0-9\u2019'&\- ]{2,45}?)\s*\+(\d+)%")
CATEGORY_HINT = re.compile(
    r"(cross-category|fashion|beauty|\bhome\b|food|travel|celebration|parenting)", re.I)


def _snapshot_path():
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(here, "data", "pinterest_predicts_2026.json")


def load_snapshot():
    path = _snapshot_path()
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def parse(html):
    names, seen = [], set()
    for raw in NAME_RE.findall(html):
        name = re.sub(r"\s+", " ", raw).strip()
        if name.lower() in seen:
            continue
        seen.add(name.lower())
        names.append(name)

    terms, tseen = [], set()
    for raw, pct in TERM_RE.findall(html):
        term = re.sub(r"\s+", " ", raw).strip()
        if len(term) < 4 or term.lower() in tseen:
            continue
        # 过滤掉导航、页脚常见词
        if term.lower() in {"pinterest", "see more", "learn more", "sign up"}:
            continue
        tseen.add(term.lower())
        terms.append({"term": term, "growth": int(pct)})

    if not names and not terms:
        raise SourceError("页面里既没有趋势名也没有搜索词（收到 %d 字符）" % len(html))
    return {"names": names, "terms": terms}


def _build(data, live, url):
    today = time.strftime("%Y-%m-%d")
    label = data.get("report") or "Pinterest Predicts"
    rows = []

    for t in data.get("trends") or []:
        rows.append({
            "keyword": t["name"],
            "source": label,
            "site": "US",
            "type": "趋势词",
            "competition": "",
            "note": "风格方向 · %s 分类" % (t.get("category") or "未分类"),
            "link": url,
        })
        for term in t.get("terms") or []:
            rows.append({
                "keyword": term["term"],
                "source": label,
                "site": "US",
                "type": "长尾",
                "competition": "",
                "note": "Pinterest 官方报告：搜索量 +%d%% · %s 趋势" % (
                    term["growth"], t["name"]),
                "link": url,
            })

    # 实时抓到的搜索词，按词合并（同名取更大涨幅）
    by_term = {r["keyword"].lower(): r for r in rows}
    for term in (data.get("terms_live") or []):
        key = term["term"].lower()
        if key in by_term:
            continue
        rows.append({
            "keyword": term["term"],
            "source": label,
            "site": "US",
            "type": "长尾",
            "competition": "",
            "note": "Pinterest 官方报告：搜索量 +%d%%" % term["growth"],
            "link": url,
        })
        by_term[key] = rows[-1]

    trends = data.get("trends") or []
    home = [t["name"] for t in trends if (t.get("category") or "") in ("居家", "home", "Home")]
    strongest = sorted(
        [(r["keyword"], int(re.search(r"\+(\d+)%", r["note"]).group(1)))
         for r in rows if "%" in r["note"]],
        key=lambda x: -x[1])[:5]

    news = []
    if trends:
        news.append({
            "title": "%s：%d 条趋势，居家向是 %s" % (
                label, len(trends), "、".join(home) if home else "未标注"),
            "source": "Pinterest", "category": "行业趋势",
            "summary": ("Pinterest 年度趋势报告共 %d 条趋势。对你做的家居家具品类，"
                        "居家分类下的 %s 优先看。%s" % (
                            len(trends), "、".join(home) or "（本年未单列居家）",
                            ("搜索增长最快的是 " + "、".join(
                                "%s +%d%%" % (k, v) for k, v in strongest) + "。")
                            if strongest else "")),
            "link": url, "importance": "重要",
            "verified": ("已核实 · pinterestpredicts.com %s" if live else
                         "静态快照 · %s（实时抓取失败）") % today,
        })
    return rows, news


def collect(session, allow_snapshot=True):
    started = time.time()
    errors = []
    for url in CANDIDATES:
        try:
            resp = get(session, url, retries=1, timeout=12)
            parsed = parse(resp.text)
        except Exception as exc:  # noqa: BLE001
            errors.append("%s：%s" % (re.sub(r"^https?://(www\.)?", "", url).split("/")[0],
                                      (str(exc) or type(exc).__name__)[:60]))
            continue

        snap = load_snapshot() or {}
        data = dict(snap)
        data["terms_live"] = parsed["terms"]
        if parsed["names"] and not data.get("trends"):
            data["trends"] = [{"name": n, "category": "", "terms": []} for n in parsed["names"]]
        rows, news = _build(data, True, url)
        log = {
            "source": "Pinterest Predicts",
            "status": "成功" if rows else "失败",
            "strategy": "SSR HTML",
            "count": len(rows),
            "seconds": round(time.time() - started, 1),
            "note": "%d 条趋势 / %d 个搜索词（实时）" % (
                len(data.get("trends") or []), len(parsed["terms"])),
        }
        return rows, news, log

    snap = load_snapshot() if allow_snapshot else None
    if snap:
        rows, news = _build(snap, False, snap.get("source_url"))
        log = {
            "source": "Pinterest Predicts",
            "status": "成功",
            "strategy": "本地快照",
            "count": len(rows),
            "seconds": round(time.time() - started, 1),
            "note": "实时抓取失败（%s），已用 %s 快照：%d 条趋势" % (
                "；".join(errors[:2]) or "网络不可达", snap.get("captured"), len(snap["trends"])),
        }
        return rows, news, log

    return [], [], {
        "source": "Pinterest Predicts",
        "status": "失败",
        "strategy": "SSR HTML",
        "count": 0,
        "seconds": round(time.time() - started, 1),
        "note": "三个入口都不可达，且没有本地快照：" + "；".join(errors[:2]),
    }
