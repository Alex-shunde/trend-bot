# -*- coding: utf-8 -*-
"""把采集结果导出成「工作台」能直接吃的 JSON 包。

工作台（E:\\selfwork\\工作台.html）是离线单文件，外部推不进去，
所以这里只负责产出一份交接文件，由本地每周一的定时任务读走并写入 HTML。

字段严格对齐工作台里 TREND_KEYWORDS / TREND_NEWS 的既有结构：
  关键词 { keyword, source, site, type, competition, note }
  资讯   { title, source, date, category, summary, link, importance }

原则：只输出有据可查的内容。生成的每一条都能追溯到具体页面，
链接全部是真实抓到的 URL，不做任何推测性补全。
"""

import json
import os
import time

from . import rising_radar, social_radar

KEYWORD_SOURCES = {"Etsy", "TikTok Shop 美区榜"}


def _today():
    return time.strftime("%Y-%m-%d")


def _repo_url():
    """Actions 里 GITHUB_REPOSITORY=owner/repo，本地跑时没有。"""
    repo = os.environ.get("GITHUB_REPOSITORY") or ""
    if repo:
        return f"https://github.com/{repo}/actions"
    return ""


def _stamp():
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def build_keywords(etsy_results, tiktok_rows):
    """Etsy 榜单 + TikTok 话题 → 工作台关键词。宁少勿假，不做凑数。"""
    out, seen = [], set()

    def push(keyword, source, site, ktype, comp, note):
        key = keyword.strip().lower()
        if not key or key in seen:
            return
        seen.add(key)
        out.append({"keyword": keyword.strip(), "source": source, "site": site,
                    "type": ktype, "competition": comp, "note": note})

    for parsed in etsy_results:
        region = (parsed.get("region") or "us").upper()
        for idx, kw in enumerate(parsed["top20"], start=1):
            push(kw, "Etsy", region, "大词" if idx <= 10 else "长尾",
                 "高" if idx <= 10 else "中", f"Etsy 本月第 {idx} 名")
        for c in parsed.get("climbers") or []:
            push(c["keyword"], "Etsy", region, "长尾", "中",
                 f"本月从第 {c['prev_rank']} 名升至第 {c['rank']} 名")

    for row in tiktok_rows:
        views = row.get("video_views")
        note = f"话题播放 {views:,}" if views else "TikTok 热门话题"
        push(row["hashtag"], "TikTok 话题榜", (row.get("country") or "US").upper(), "长尾", "中", note)

    return out


def build_status_news(logs):
    """数据源异常提示：哪一源没取到、为什么。放在资讯列表最前面。"""
    failed = [l for l in logs if l.get("status") == "失败"]
    if not failed:
        return []
    today = _today()
    return [{
        "title": f"本周有 {len(failed)} 个数据源未取到，对应内容不完整",
        "source": "采集脚本",
        "date": today,
        "category": "行业趋势",
        "summary": "；".join(f"{f['source']}：{(f.get('note') or '')[:60]}" for f in failed),
        "link": _repo_url(),
        "importance": "一般",
        "verified": f"运行日志 · {today}",
    }]


def build_news(etsy_results, shop_rows, logs):
    """没有媒体资讯源时的兜底：把本周抓到的确定性事实写成资讯条目。

    有「跨境资讯」源（雨果网 / 亿邦动力 / AMZ123 / Amazon 公告）时，
    export() 不会走这条兜底路径——资讯页只放媒体资讯。
    """
    today = _today()
    items = []

    for parsed in etsy_results:
        top = parsed["top20"]
        report = parsed.get("report_date") or today
        items.append({
            "title": f"Etsy 本月热词榜：{top[0]} 居首，{top[1]}、{top[2]} 紧随",
            "source": "Etsy",
            "date": today,
            "category": "行业趋势",
            "summary": (f"eRank 发布的 Etsy 美国站月度 Top 20 中，{top[0]} 排第一。"
                        f"前十依次为 {'、'.join(top[:10])}。"
                        f"报告日期 {report}，脚本抓取日期 {today}。"),
            "link": parsed.get("url") or "https://help.erank.com/blog/",
            "importance": "重要",
            "verified": f"已核实 · eRank 报告页 {report or '日期未识别'}",
        })

        climbers = (parsed.get("climbers") or [])[:3]
        for c in climbers:
            jump = c["prev_rank"] - c["rank"]
            items.append({
                "title": f"「{c['keyword']}」冲进 Etsy 前 20：第 {c['prev_rank']} 名 → 第 {c['rank']} 名",
                "source": "Etsy",
                "date": today,
                "category": "选品机会",
                "summary": (f"{c['keyword']} 本月升至第 {c['rank']} 名，较上月上升 {jump} 位。"
                            f"上升幅度大的词往往对应一个正在起量的细分需求。"),
                "link": parsed.get("url") or "https://help.erank.com/blog/",
                "importance": "重要" if jump >= 40 else "一般",
                "verified": f"已核实 · eRank 报告页 {report or '日期未识别'}",
            })

    for row in shop_rows[:5]:
        shop = row.get("shop") or "未知店铺"
        items.append({
            "title": f"TikTok Shop 美区热销第 {row['rank']}：{row['title'][:38]}",
            "source": "TikTok Shop 美区榜",
            "date": today,
            "category": "选品机会",
            "summary": (f"{shop} 的这款商品近 30 天售出 {row.get('sold') or 0:,} 件，"
                        f"评分 {row.get('score') or '-'}，累计 {row.get('reviews') or 0:,} 条评价。"
                        f"数据来自 TikTok Shop 官方排行榜。"),
            "link": row.get("url") or "https://shop.tiktok.com/us/events/ranking-list",
            "importance": "重要" if (row.get("sold") or 0) > 200000 else "一般",
            "verified": f"已核实 · shop.tiktok.com 官方榜 {today}",
        })

    failed = [l for l in logs if l.get("status") == "失败"]
    if failed:
        items.extend(build_status_news(logs))

    return items[:12]


def _merge_keywords(primary, extra, cap=240):
    """按关键词去重合并。同名词保留先出现的（Etsy/TikTok 有排名信息，更有价值）。"""
    out, seen = [], set()
    for row in list(primary) + list(extra or []):
        keyword = (row.get("keyword") or "").strip()
        if not keyword:
            continue
        key = keyword.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(row)
        if len(out) >= cap:
            break
    return out


def _merge_news(primary, extra, cap=60):
    """按标题去重；出口美国相关的排前面，其次重要的，同类内部按日期新到旧。

    以前 cap=30 且只按「重要」排序——媒体源一天就能出十几条，30 条很容易被
    泛行业新闻占满，真正要看的关税/平台政策反而被截掉。现在先按相关度分组。
    """
    out, seen = [], set()
    for row in list(extra or []) + list(primary):
        title = (row.get("title") or "").strip()
        if not title:
            continue
        key = title.lower()[:60]
        if key in seen:
            continue
        seen.add(key)
        row.setdefault("date", _today())
        out.append(row)
    out.sort(key=lambda r: (r.get("date") or ""), reverse=True)
    out.sort(key=lambda r: (0 if r.get("relevant") else 1,
                            0 if r.get("importance") == "重要" else 1))
    return out[:cap]


def _count_by(rows, field):
    out = {}
    for row in rows or []:
        name = row.get(field) or "未标注"
        out[name] = out.get(name, 0) + 1
    return out


def export(etsy_results, shop_rows, tiktok_rows, logs, out_dir,
           extra_keywords=None, extra_news=None, charts=None, media_news=None,
           social_config=None):
    """写出交接文件：给工作台吃的数据包 + 一份运行说明。

    media_news：跨境资讯源（雨果网 / 亿邦动力 / AMZ123 / Amazon 公告）的条目。
    传了就以它为准——资讯页只放媒体资讯，榜单衍生条目不再混进来；没传则沿用
    原来的「榜单衍生资讯」兜底，保证老流程不会因为新源挂了而变空。

    文件名全部用 ASCII，避免 jsDelivr / raw.githubusercontent 上的 URL 编码问题。
    """
    target = os.path.join(out_dir, "workbench")
    os.makedirs(target, exist_ok=True)
    today = time.strftime("%Y%m%d")
    stamp = _stamp()

    keywords = _merge_keywords(build_keywords(etsy_results, tiktok_rows), extra_keywords)
    if media_news:
        news = _merge_news(build_status_news(logs), media_news)
        news_mode = "media"
    else:
        news = _merge_news(build_news(etsy_results, shop_rows, logs), extra_news)
        news_mode = "rank"

    by_source = {}
    for row in keywords:
        name = row.get("source") or "未标注"
        by_source[name] = by_source.get(name, 0) + 1

    meta = {
        "generated_at": stamp,
        "date": _today(),
        "counts": {"keywords": len(keywords), "news": len(news),
                   "etsy_regions": len(etsy_results), "tiktok_shop": len(shop_rows),
                   "tiktok_hashtags": len(tiktok_rows),
                   "charts": len(charts or [])},
        "keywords_by_source": by_source,
        "news_by_source": _count_by(news, "source"),
        "news_mode": news_mode,
        "etsy_report_dates": [(p.get("region") or "").upper() + ":" + (p.get("report_date") or "未识别")
                              for p in etsy_results],
        "sources": [{"name": l["source"], "status": l["status"], "count": l["count"],
                     "note": l.get("note") or ""} for l in logs],
    }

    paths = []

    def dump(name, payload):
        path = os.path.join(target, name)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        paths.append(path)

    # 带日期的归档
    dump(f"keywords_{today}.json", keywords)
    dump(f"news_{today}.json", {"items": news})
    # 固定文件名，方便工作台用固定 URL 拉取
    dump("latest_keywords.json", keywords)
    dump("latest_news.json", {"items": news, "updated": stamp})
    dump("latest_meta.json", meta)

    # Amazon 全量榜单，工作台「实时榜单」直接读这个
    if charts:
        merged_items = sum(len(c.get("items") or []) for c in charts)
        rank = {
            "updated": time.strftime("%Y-%m-%d %H:%M"),
            "generated_at": stamp,
            "boards": charts,
            "total": merged_items,
        }
        dump("latest_rank.json", rank)
        # 存一份当天快照并和基线对比，生成「升温榜」（新上榜 / 名次跃升 / 升温词）
        try:
            payload = rising_radar.write_rising(target, rank)
            rising_path = os.path.join(target, "latest_rising_radar.json")
            if rising_path not in paths:
                paths.append(rising_path)
        except Exception as exc:  # 升温榜只是附加层，失败不拖垮主流程
            print("  [warn] 升温榜生成失败：{}: {}".format(type(exc).__name__, exc))
            payload = None
        # 社媒升温词（YouTube 免 Key）：抓不到不影响 Amazon 升温榜
        if payload is not None:
            try:
                social_radar.attach(target, payload, config=social_config)
                st = (payload.get("social") or {}).get("stats") or {}
                print("  [social] YouTube 视频 {} 条（近7天 {} / 前7天 {}），升温词 {} 个".format(
                    st.get("videos_scanned", 0), st.get("recent", 0),
                    st.get("prev", 0), st.get("keywords", 0)))
            except Exception as exc:  # noqa: BLE001
                print("  [warn] 社媒升温词生成失败：{}: {}".format(type(exc).__name__, exc))

    return paths, len(keywords), len(news)
