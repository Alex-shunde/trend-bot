# -*- coding: utf-8 -*-
"""Low-cost consumer demand intake. No platform API or paid scraper is used."""
import csv
import hashlib
import json
import os
import re
import time
from collections import Counter

FIELDS = ["platform", "category", "content_type", "title", "url",
          "published_at", "raw_text", "candidate_keywords", "views", "likes", "collected_at"]
ALIASES = {"平台":"platform", "品类":"category", "类目":"category",
           "内容类型":"content_type", "标题":"title", "链接":"url",
           "原文链接":"url", "发布时间":"published_at", "原文":"raw_text",
           "内容":"raw_text", "播放量":"views", "点赞":"likes", "采集日期":"collected_at"}
PATTERNS = {
    "pain_or_frustration": [r"\b(hate|frustrat(?:ed|ing)|annoy(?:ed|ing)|problem|issue|doesn't work|broken)\b",
                            r"\b(tired of|struggle with|hard to|difficult to|can't|cannot)\b"],
    "explicit_need": [r"\b(need|want|wish|looking for|recommend|suggestion|anyone know|is there a)\b",
                      r"\b(would love|if only|why isn't there|why is there no)\b"],
    "purchase_intent": [r"\b(where can i buy|worth buying|willing to pay|would pay|buying|purchase)\b"],
    "workaround_or_alternative": [r"\b(workaround|alternative|instead of|replacement|diy|made my own|hack)\b"],
}


def _clean(value):
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _record_id(row):
    raw = "|".join((row.get("platform", ""), row.get("url", ""), row.get("raw_text", ""))).lower()
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _signals(text):
    value = (text or "").lower()
    return [name for name, patterns in PATTERNS.items()
            if any(re.search(pattern, value, re.I) for pattern in patterns)]


def load_inbox(path):
    if not os.path.isfile(path):
        return [], {"status": "跳过", "note": "未找到 data/consumer_inbox.csv；请复制 example 模板后填入公开内容。"}
    with open(path, "r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        headers = [ALIASES.get(_clean(h).lower(), _clean(h).lower()) for h in (reader.fieldnames or [])]
        rows, seen = [], set()
        for source in reader:
            raw = {headers[i]: value for i, value in enumerate(source.values()) if i < len(headers)}
            row = {field: _clean(raw.get(field)) for field in FIELDS}
            row["platform"] = row["platform"].lower()
            row["content_type"] = row["content_type"].lower() or "post"
            if not row["platform"] or not row["url"] or not row["raw_text"]:
                continue
            row["record_id"] = _record_id(row)
            if row["record_id"] in seen:
                continue
            seen.add(row["record_id"])
            row["signal_flags"] = _signals(row["raw_text"])
            rows.append(row)
    return rows, {"status": "成功", "note": f"读取 {len(rows)} 条有效内容（去重后）"}


def _build_prompt(rows, week):
    evidence = [{"platform": r["platform"], "category": r["category"],
                 "content_type": r["content_type"], "title": r["title"],
                 "url": r["url"], "published_at": r["published_at"],
                 "raw_text": r["raw_text"], "signal_flags": r["signal_flags"]}
                for r in rows]
    return (
        f"# Consumer Demand Radar — {week}\n\n"
        f"本周收集到 {len(rows)} 条公开内容。请严格基于以下原始证据分析。\n\n"
        "## 分析任务\n"
        "你是一名面向美国 Amazon / eBay 家居与礼品市场的消费者洞察研究员。"
        "不要把播放量高等同于需求强，不要编造评论、购买意愿或市场规模。\n\n"
        "1. 按相似 JTBD、使用场景和痛点聚类，合并重复表达。\n"
        "2. 每个需求簇列出用户、场景、待完成任务、现有解决方案、阻碍/情绪和期望结果。\n"
        "3. 每簇引用至少 2 条不同内容；不足 2 条标注弱信号。\n"
        "4. 区分产品问题、物流问题、价格问题、审美偏好和服务问题。\n"
        "5. 评估重复出现、明确求助/购买意图、替代方案、跨平台验证和新近程度；"
        "说明理由，不能只按播放量打分。\n"
        "6. 提出低成本、工厂可执行的产品改进方向及验证方法。\n"
        "7. 输出机会排序表：需求簇、证据条数、场景、痛点、现有替代方案、产品机会、"
        "风险/待验证问题、优先级。\n"
        "8. 明确区分事实、推断和待验证假设；没有证据就写“未知”。\n\n"
        "## 原始内容证据\n\n"
        "<json>\n" + json.dumps(evidence, ensure_ascii=False, indent=2) + "\n</json>\n"
    )


def process(root_dir, out_dir):
    inbox = os.path.join(root_dir, "data", "consumer_inbox.csv")
    rows, status = load_inbox(inbox)
    target = os.path.join(out_dir, "consumer")
    os.makedirs(target, exist_ok=True)
    stamp, week = time.strftime("%Y-%m-%dT%H:%M:%S%z"), time.strftime("%Y-W%W")
    payload = {"generated_at": stamp, "week": week, "count": len(rows), "items": rows}
    with open(os.path.join(target, "latest_consumer_content.json"), "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    with open(os.path.join(target, "latest_consumer_content.csv"), "w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=FIELDS + ["record_id", "signal_flags"])
        writer.writeheader()
        for row in rows:
            item = dict(row)
            item["signal_flags"] = ";".join(item.get("signal_flags") or [])
            writer.writerow({key: item.get(key, "") for key in writer.fieldnames})
    with open(os.path.join(target, "weekly_opportunity_prompt.md"), "w", encoding="utf-8") as fh:
        fh.write(_build_prompt(rows, week))
    # Stable machine-readable keyword feed for downstream Skills.
    # Only explicitly curated candidate_keywords are exported; no speculative
    # keyword extraction is presented as consumer evidence.
    keyword_evidence = {}
    for row in rows:
        for term in re.split(r"[;；|、,，]", row.get("candidate_keywords", "")):
            term = _clean(term)
            key = term.casefold()
            if not term:
                continue
            entry = keyword_evidence.setdefault(key, {"keyword": term, "urls": set()})
            entry["urls"].add(row["url"])
    keyword_rows = [{
        "keyword": entry["keyword"],
        "source": "Consumer Demand Radar",
        "site": "US",
        "type": "消费者需求候选词",
        "competition": "待验证",
        "note": "经人工/AI复核后录入；独立证据链接数：" + str(len(entry["urls"])),
    } for entry in keyword_evidence.values()]
    workbench_dir = os.path.join(out_dir, "workbench")
    os.makedirs(workbench_dir, exist_ok=True)
    with open(os.path.join(workbench_dir, "latest_consumer_keywords.json"),
              "w", encoding="utf-8") as fh:
        json.dump(keyword_rows, fh, ensure_ascii=False, indent=2)

    summary = {
        "generated_at": stamp, "week": week, "count": len(rows),
        "platforms": dict(Counter(r["platform"] for r in rows)),
        "categories": dict(Counter(r["category"] or "未分类" for r in rows)),
        "records_with_signal_phrases": sum(bool(r["signal_flags"]) for r in rows),
        "files": ["output/consumer/latest_consumer_content.csv",
                  "output/consumer/latest_consumer_content.json",
                  "output/consumer/weekly_opportunity_prompt.md",\n                  "output/workbench/latest_consumer_keywords.json"],
    }
    with open(os.path.join(target, "latest_consumer_meta.json"), "w", encoding="utf-8") as fh:
        json.dump(summary, fh, ensure_ascii=False, indent=2)
    status.update({"source": "消费者公开内容（人工导入）", "count": len(rows),
                   "seconds": 0, "strategy": "CSV 导入 + 规则预标记"})
    return summary, status
