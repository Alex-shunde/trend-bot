# -*- coding: utf-8 -*-
"""只刷新「跨境资讯」，不动关键词 / 榜单 / 报表。

用法（在 trend-bot 目录下）：
    python refresh_news.py                    # 抓 5 个源，写 output/workbench/latest_news.json
    python refresh_news.py --per-source 12    # 每个源取几条（默认 12）
    python refresh_news.py --sources cifnews,amz123,wearesellers
    python refresh_news.py --dry              # 只打印，不写文件
    python refresh_news.py --local-json "D:/WX/selfwork - 2/数据/跨境资讯.json"

为什么不直接用 `python run.py --only news_cn`：run.py 最后一定会调
workbench.export()，而它会把 latest_keywords.json 一起重写；--only 时关键词是空的，
等于把工作台的关键词列表清空。这个脚本只碰资讯文件。
"""

import argparse
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from trendbot import newscn, workbench          # noqa: E402
from trendbot.net import make_session           # noqa: E402


def main():
    ap = argparse.ArgumentParser(description="只刷新工作台的跨境资讯")
    ap.add_argument("--per-source", type=int, default=12, help="每个源取几条")
    ap.add_argument("--sources", default="", help="逗号分隔：cifnews,ebrun,amz123,wearesellers,amazon")
    ap.add_argument("--out", default=os.path.join(HERE, "output"), help="输出根目录（默认 output/）")
    ap.add_argument("--local-json", default="", help="额外写一份工作台本机服务用的 JSON")
    ap.add_argument("--dry", action="store_true", help="只打印统计，不写文件")
    args = ap.parse_args()

    started = time.time()
    kept = [s.strip() for s in args.sources.split(",") if s.strip()]
    rows, logs = newscn.collect(make_session(), args.per_source, kept or None)

    print("=== 采集日志 ===")
    for log in logs:
        print("  %-14s %s  %2d 条  %5.1fs  %s"
              % (log["source"], log["status"], log["count"], log["seconds"], log["note"]))

    rel = [r for r in rows if r.get("relevant")]
    print("\n共 %d 条，其中出口美国相关 %d 条（%.0f%%），耗时 %.1fs"
          % (len(rows), len(rel), 100.0 * len(rel) / max(1, len(rows)), time.time() - started))
    if not rows:
        print("一条都没抓到，不写文件（保留上一次的结果）")
        return 1
    if args.dry:
        for r in rows[:20]:
            print("  %s %-12s %2d %s" % (r["date"], r["source"], r["fit_score"], r["title"][:50]))
        return 0

    news = workbench._merge_news(workbench.build_status_news(logs), rows)
    stamp = workbench._stamp()
    target = os.path.join(args.out, "workbench")
    os.makedirs(target, exist_ok=True)

    def dump(name, payload):
        path = os.path.join(target, name)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        print("  写入 %s（%d 条）" % (path, len(payload.get("items") or [])))

    dump("latest_news.json", {"items": news, "updated": stamp})
    dump("news_%s.json" % time.strftime("%Y%m%d"), {"items": news})

    if args.local_json:
        payload = {
            "ok": True,
            "updated": time.strftime("%Y-%m-%d %H:%M"),
            "count": len(rows),
            "elapsed": round(time.time() - started, 1),
            "items": rows,
            "sources": [{"name": l["source"], "status": l["status"], "count": l["count"],
                         "note": l.get("note") or "", "seconds": l.get("seconds") or 0}
                        for l in logs],
            "errors": [l["source"] + "：" + l["note"] for l in logs if l["status"] != "成功"],
            "mode": "local-refresh",
            "relevant": len(rel),
        }
        os.makedirs(os.path.dirname(os.path.abspath(args.local_json)), exist_ok=True)
        with open(args.local_json, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        print("  写入 %s（%d 条）" % (args.local_json, len(rows)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
