# -*- coding: utf-8 -*-
"""每周趋势采集主入口。

用法：
    python run.py                  # 正常采集
    python run.py --strict         # 任一数据源全挂则返回非零退出码，让 Action 变红

GitHub Actions 上不需要任何额外参数，靠环境变量 ETSY_API_KEY 决定是否启用官方 API。
"""

import argparse
import os
import sys
import time

import yaml

from trendbot import (amazon, consumer, etsy, exploding, newscn, nrf, pinterest, report, rising,
                      tiktok, tiktokshop, workbench)
from trendbot.net import SourceError, make_session

ROOT = os.path.dirname(os.path.abspath(__file__))


def load_config(path):
    with open(path, encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def norm(text):
    """归一化，用于跨源匹配：去掉 #、空格、大小写。"""
    return "".join(ch for ch in str(text).lower() if ch.isalnum())


def build_watch_rows(keywords, etsy_results, tiktok_rows, listing_counts, prev=None,
                     shop_rows=None):
    """把自选关键词在两侧榜单里各查一遍，并标出本周掉榜的词。"""
    etsy_map, tiktok_map = {}, {}
    for parsed in etsy_results:
        for idx, kw in enumerate(parsed["top20"], start=1):
            etsy_map.setdefault(norm(kw), idx)
    for row in tiktok_rows:
        tiktok_map.setdefault(norm(row["hashtag"]), row["rank"])

    prev_etsy, prev_tiktok = {}, {}
    if prev:
        for data in (prev.get("etsy") or {}).values():
            for idx, kw in enumerate(data.get("top20") or [], start=1):
                prev_etsy.setdefault(norm(kw), idx)
        for row in prev.get("tiktok") or []:
            prev_tiktok.setdefault(norm(row.get("hashtag")), row.get("rank"))

    out = []
    for kw in keywords:
        key = norm(kw)
        tokens = [t for t in str(kw).lower().split() if t]
        hits = 0
        for item in shop_rows or []:
            title = (item.get("title") or "").lower()
            if tokens and all(t in title for t in tokens):
                hits += 1
        out.append({
            "keyword": kw,
            "etsy_rank": etsy_map.get(key),
            "tiktok_rank": tiktok_map.get(key),
            "etsy_listings": (listing_counts or {}).get(kw),
            "prev_etsy_rank": prev_etsy.get(key),
            "prev_tiktok_rank": prev_tiktok.get(key),
            "shop_hits": hits,
        })
    return out


def main():
    parser = argparse.ArgumentParser(description="每周抓取 TikTok / Etsy 热搜关键词")
    parser.add_argument("--config", default=os.path.join(ROOT, "config.yaml"))
    parser.add_argument("--out", default=os.path.join(ROOT, "output"))
    parser.add_argument("--regions", default="",
                        help="逗号分隔的地区代码，覆盖 config.yaml，如 us,uk")
    parser.add_argument("--only", default="",
                        help="只跑指定数据源，逗号分隔：amazon,exploding,nrf,pinterest,rising,"
                             "etsy,tiktok_shop,tiktok,news_cn,consumer")
    parser.add_argument("--strict", action="store_true")
    args = parser.parse_args()

    cfg = load_config(args.config)
    if args.regions:
        picked = [r.strip().lower() for r in args.regions.split(",") if r.strip()]
        if picked:
            cfg.setdefault("etsy", {})["regions"] = picked
            cfg.setdefault("tiktok_shop", {})["regions"] = picked
            cfg.setdefault("tiktok", {})["countries"] = [r.upper() for r in picked]
            print(f"本次只跑地区：{', '.join(picked)}")
    only = {x.strip().lower() for x in args.only.split(",") if x.strip()}

    def want(key, default=True):
        """--only 优先；否则看 config.yaml 里各源的 enabled。"""
        if only:
            return key in only
        return (cfg.get(key) or {}).get("enabled", default)

    snapshot_dir = os.path.join(ROOT, "data", "snapshots")
    session = make_session()
    started = time.time()

    etsy_results, tiktok_rows, shop_rows, logs = [], [], [], []

    # ---- Etsy
    if want("etsy"):
        regions = (cfg["etsy"].get("regions") or ["us"])
        try:
            results, etsy_logs = etsy.collect(session, regions)
            etsy_results.extend(results)
            logs.extend(etsy_logs)
        except Exception as exc:  # noqa: BLE001 - 任何意外都不能让整个任务挂掉
            note = (str(exc) or type(exc).__name__).splitlines()[0][:200]
            logs.append({"source": "eRank 月度报告", "status": "失败", "strategy": "-",
                         "count": 0, "seconds": 0, "note": note})

    # ---- Etsy Open API（可选）
    listing_counts = {}
    watch_keywords = ((cfg.get("watch") or {}).get("keywords")) or []
    if want("etsy") and (cfg.get("etsy") or {}).get("use_open_api") and watch_keywords:
        listing_counts, api_log = etsy.fetch_open_api(
            session, watch_keywords, os.environ.get("ETSY_API_KEY"))
        logs.append(api_log)

    # ---- TikTok Shop 官方榜（首选：服务端渲染，不需要浏览器和签名）
    if want("tiktok_shop"):
        ts = cfg.get("tiktok_shop") or {}
        try:
            rows, shop_logs = tiktokshop.collect(session, ts.get("regions") or ["us"])
            shop_rows.extend(rows)
            logs.extend(shop_logs)
        except Exception as exc:  # noqa: BLE001
            note = (str(exc) or type(exc).__name__).splitlines()[0][:200]
            logs.append({"source": "TikTok Shop 官方榜", "status": "失败",
                         "strategy": "SSR JSON", "count": 0, "seconds": 0, "note": note})

    # ---- TikTok 热门话题（备选：需要 Creative Center 接口或浏览器）
    if want("tiktok"):
        tc = cfg.get("tiktok") or {}
        try:
            rows, tk_logs = tiktok.collect(
                session,
                tc.get("countries") or ["US"],
                str(tc.get("period") or "7"),
                int(tc.get("limit") or 20),
                bool(tc.get("use_browser", True)),
            )
            tiktok_rows.extend(rows)
            logs.extend(tk_logs)
        except Exception as exc:  # noqa: BLE001
            note = (str(exc) or type(exc).__name__).splitlines()[0][:200]
            logs.append({"source": "TikTok Creative Center", "status": "失败", "strategy": "-",
                         "count": 0, "seconds": 0, "note": note})

    # ---- TikTok 人工兜底：自动抓取全挂时，读 data/tiktok_manual.csv
    if not tiktok_rows:
        manual_rows, manual_log = tiktok.load_manual(
            os.path.join(ROOT, "data", "tiktok_manual.csv"))
        if manual_log:
            logs.append(manual_log)
            tiktok_rows.extend(manual_rows)

    # ---- Amazon 榜单（畅销榜 + 新品榜；选品的硬信号，也是工作台「实时榜单」的数据源）
    extra_keywords, extra_news, charts = [], [], []
    if want("amazon"):
        ac = cfg.get("amazon") or {}
        try:
            chart_rows, chart_news, chart_log = amazon.collect(
                session,
                ac.get("categories"),
                tuple(ac.get("kinds") or ["bestsellers", "new-releases"]),
                int(ac.get("top") or 30),
            )
            charts.extend(chart_rows)
            extra_news.extend(chart_news)
            logs.append(chart_log)
        except Exception as exc:  # noqa: BLE001
            logs.append({"source": "Amazon 榜单", "status": "失败", "strategy": "SSR HTML",
                         "count": 0, "seconds": 0,
                         "note": (str(exc) or type(exc).__name__)[:180]})

    # ---- Exploding Topics（正在起量的搜索词）
    if want("exploding"):
        ec = cfg.get("exploding") or {}
        rows, news_rows, log = exploding.collect(
            session, int(ec.get("limit") or 60), ec.get("categories") or None)
        extra_keywords.extend(rows)
        extra_news.extend(news_rows)
        logs.append(log)

    # ---- NRF 冬季假日数据（预测值 + 消费者调查 + 礼物品类偏好）
    if want("nrf"):
        news_rows, log = nrf.collect(session)
        extra_news.extend(news_rows)
        logs.append(log)

    # ---- Pinterest Predicts（年度报告；实时抓不到用本地快照）
    if want("pinterest"):
        pc = cfg.get("pinterest") or {}
        rows, news_rows, log = pinterest.collect(
            session, allow_snapshot=bool(pc.get("allow_snapshot", True)))
        extra_keywords.extend(rows)
        extra_news.extend(news_rows)
        logs.append(log)

    # ---- Rising Trends（Pro API；没 Key 就跳过，交给 Amazon 新品榜）
    if want("rising"):
        rc = cfg.get("rising") or {}
        rows, news_rows, log = rising.collect(
            session, rc.get("api_key") or None,
            rc.get("timeframe") or "1y",
            int(rc.get("limit") or 50),
            rc.get("types"),
            rc.get("min_volume"),
        )
        extra_keywords.extend(rows)
        extra_news.extend(news_rows)
        logs.append(log)

    # ---- 跨境资讯（雨果网 / 亿邦动力 / AMZ123 / Amazon 官方公告）
    # 资讯页要的是行业新闻，不是榜单摘要，所以这一路单独产出，优先级高于榜单衍生资讯
    media_news = []
    if want("news_cn"):
        nc = cfg.get("news_cn") or {}
        try:
            media_news, news_logs = newscn.collect(
                session, int(nc.get("per_source") or 8), nc.get("sources") or None)
            logs.extend(news_logs)
        except Exception as exc:  # noqa: BLE001
            logs.append({"source": "跨境资讯", "status": "失败", "strategy": "列表页解析",
                         "count": 0, "seconds": 0,
                         "note": (str(exc) or type(exc).__name__)[:180]})

    # ---- 消费者需求雷达（零付费：读取人工整理的公开内容 CSV）
    if want("consumer"):
        try:
            consumer_summary, consumer_log = consumer.process(ROOT, args.out)
            logs.append(consumer_log)
            print(f"  消费者内容 {consumer_summary['count']} 条，信号预标记 {consumer_summary['records_with_signal_phrases']} 条")
        except Exception as exc:  # noqa: BLE001
            logs.append({"source": "消费者公开内容（人工导入）", "status": "失败",
                         "strategy": "CSV 导入", "count": 0, "seconds": 0,
                         "note": (str(exc) or type(exc).__name__)[:180]})

    # ---- 对比 + 出报告
    prev = report.load_latest(snapshot_dir)
    watch_rows = build_watch_rows(watch_keywords, etsy_results, tiktok_rows,
                                  listing_counts, prev, shop_rows)

    xlsx_path, csv_paths = report.build(
        etsy_results, tiktok_rows, shop_rows, watch_rows, logs, prev, args.out)

    # 导出工作台能直接吃的数据包（由本地每周一的定时任务取走）
    wb_paths, kw_count, news_count = workbench.export(
        etsy_results, shop_rows, tiktok_rows, logs, args.out,
        extra_keywords=extra_keywords, extra_news=extra_news, charts=charts,
        media_news=media_news, social_config=cfg.get("social_radar"))

    if etsy_results or tiktok_rows or shop_rows:
        report.save_snapshot(snapshot_dir, {
            "date": time.strftime("%Y-%m-%d"),
            "etsy": {p["region"]: {"top20": p["top20"], "climbers": p.get("climbers") or []}
                     for p in etsy_results},
            "tiktok": tiktok_rows,
            "tiktok_shop": shop_rows,
        })

    # ---- 控制台摘要
    ok = [l for l in logs if l["status"] == "成功"]
    bad = [l for l in logs if l["status"] == "失败"]
    skip = [l for l in logs if l["status"] == "跳过"]
    print(f"\n运行完成，耗时 {time.time() - started:.1f}s")
    print(f"  成功源 {len(ok)} 个，失败源 {len(bad)} 个，跳过 {len(skip)} 个")
    print(f"  Etsy 关键词 {sum(len(p['top20']) for p in etsy_results)} 条")
    for p in etsy_results:
        print(f"    · {(p.get('region') or '').upper()} 报告日期 {p.get('report_date') or '未识别'}")
    print(f"  TikTok 官方热销 {len(shop_rows)} 条")
    print(f"  TikTok 话题 {len(tiktok_rows)} 条")
    print(f"  Amazon 榜单 {len(charts)} 个（{sum(len(c['items']) for c in charts)} 条商品）")
    print(f"  其它源关键词 {len(extra_keywords)} 条 / 资讯 {len(extra_news)} 条")
    print(f"  跨境资讯 {len(media_news)} 条（雨果网 / 亿邦动力 / AMZ123 / Amazon 公告）")
    print(f"  工作台数据包：关键词 {kw_count} 个 / 资讯 {news_count} 条")
    print(f"  报表 {xlsx_path}")
    for l in bad:
        print(f"  [失败] {l['source']}：{l['note'][:120]}")

    _write_step_summary(etsy_results, shop_rows, tiktok_rows, logs, kw_count,
                        news_count, extra_keywords, charts)

    if args.strict and not ok:
        return 1
    return 0


def _write_step_summary(etsy_results, shop_rows, tiktok_rows, logs, kw_count,
                        news_count, extra_keywords=None, charts=None):
    """GitHub Actions 的运行页上显示一张摘要表，省得每次都点进日志找。"""
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    lines = ["## 本周采集结果", "",
             f"- Etsy 关键词：{sum(len(p['top20']) for p in etsy_results)} 条"
             f"（报告日期 {'; '.join(p.get('report_date') or '未识别' for p in etsy_results) or '—'}）",
             f"- TikTok Shop 官方热销：{len(shop_rows)} 条",
             f"- TikTok 热门话题：{len(tiktok_rows)} 条",
             (f"- Amazon 榜单：{len(charts)} 个榜 / "
              f"{sum(len(c.get('items') or []) for c in charts)} 条商品" if charts else
              "- Amazon 榜单：未采集"),
             f"- 其它源关键词：{len(extra_keywords or [])} 条",
             f"- 工作台数据包：关键词 {kw_count} 个 / 资讯 {news_count} 条", "",
             "| 数据源 | 状态 | 条数 | 备注 |", "| --- | --- | --- | --- |"]
    for l in logs:
        note = (l.get("note") or "").replace("|", "｜")[:110]
        lines.append(f"| {l['source']} | {l['status']} | {l['count']} | {note} |")
    try:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
    except OSError:
        pass


if __name__ == "__main__":
    sys.exit(main())
