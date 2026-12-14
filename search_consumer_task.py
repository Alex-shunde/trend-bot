# -*- coding: utf-8 -*-
"""One-off keyword search over publicly indexed platform pages (Bing RSS)."""
import os, re, json, hashlib, html, xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode
import requests

DOMAINS = {
    "reddit": ["reddit.com"],
    "facebook": ["facebook.com"],
    "tiktok": ["tiktok.com"],
    "youtube": ["youtube.com", "youtu.be"],
}

def clean(s):
    return re.sub(r"\\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()

def run():
    keyword = (os.getenv("SEARCH_KEYWORD") or "").strip()
    platform = (os.getenv("SEARCH_PLATFORM") or "all").strip().lower()
    period = int(os.getenv("SEARCH_PERIOD_DAYS") or "30")
    task_id = str(os.getenv("SEARCH_TASK_ID") or datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S"))
    if not keyword: raise SystemExit("SEARCH_KEYWORD is required")
    if platform not in ("all", *DOMAINS): raise SystemExit("Unsupported platform")
    if period not in (7,30,90): raise SystemExit("Unsupported period")
    selected = DOMAINS if platform == "all" else {platform: DOMAINS[platform]}
    after = (datetime.now(timezone.utc)-timedelta(days=period)).strftime("%Y-%m-%d")
    sess = requests.Session()
    sess.headers.update({"User-Agent":"Mozilla/5.0 (compatible; PersonalResearch/1.0)"})
    items=[]; sources=[]; seen=set()
    for name, domains in selected.items():
        count_before=len(items); errors=[]
        for domain in domains:
            q=f'site:{domain} "{keyword}" after:{after}'
            url="https://www.bing.com/search?"+urlencode({"q":q,"format":"rss","count":20})
            try:
                r=sess.get(url,timeout=25); r.raise_for_status()
                root=ET.fromstring(r.content)
                for node in root.findall(".//item"):
                    title=clean(node.findtext("title"))
                    link=clean(node.findtext("link"))
                    desc=clean(node.findtext("description"))
                    pub=clean(node.findtext("pubDate"))
                    if not link or not title: continue
                    key=hashlib.sha256((name+"|"+link).encode()).hexdigest()[:20]
                    if key in seen: continue
                    seen.add(key)
                    items.append({
                        "record_id":key,"platform":name,"category":"Home Decor",
                        "content_type":"search_result","title":title,"url":link,
                        "published_at":pub,"raw_text":desc,"search_keyword":keyword,
                        "collected_at":datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00","Z"),
                        "views":"","likes":"","rights_basis":"public_search_index_snippet",
                        "note":"搜索引擎公开索引结果；摘要可能不完整或过期，请打开原链接核验。"
                    })
            except Exception as e:
                errors.append(str(e)[:180])
        sources.append({
            "source":name,
            "status":"成功" if len(items)>count_before else ("无结果" if not errors else "搜索失败"),
            "count":len(items)-count_before,
            "note":"; ".join(errors) if errors else "Bing RSS public index; title/snippet/link only"
        })
    payload={
        "task_id":task_id,"status":"completed","keyword":keyword,"platform":platform,
        "period_days":period,
        "generated_at":datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00","Z"),
        "count":len(items),"items":items,"sources":sources,
        "method":"Bing RSS public index; no platform login, no direct scraping, no comments harvesting"
    }
    out=os.path.join("output","consumer","tasks"); os.makedirs(out,exist_ok=True)
    os.makedirs(os.path.join("output","consumer"),exist_ok=True)
    with open(os.path.join(out,task_id+".json"),"w",encoding="utf-8") as f:
        json.dump(payload,f,ensure_ascii=False,indent=2)
    with open(os.path.join("output","consumer","latest_task.json"),"w",encoding="utf-8") as f:
        json.dump(payload,f,ensure_ascii=False,indent=2)
    phrases={}
    for row in items:
        txt=clean(row.get("title","")+" "+row.get("raw_text",""))
        for m in re.finditer(r"[A-Za-z][A-Za-z'&-]*(?:\\s+[A-Za-z][A-Za-z'&-]*){1,3}",txt):
            phrase=m.group(0).strip(" -'&")
            if keyword.casefold() in phrase.casefold() or phrase.casefold()==keyword.casefold():
                k=phrase.casefold()
                phrases.setdefault(k,{"keyword":phrase,"count":0,"evidence_ids":[],"urls":[],"platforms":[]})
                p=phrases[k]
                p["count"]+=1; p["evidence_ids"].append(row["record_id"])
                p["urls"].append(row["url"]); p["platforms"].append(row["platform"])
    os.makedirs("output/workbench",exist_ok=True)
    with open(os.path.join("output","workbench","latest_consumer_keywords.json"),"w",encoding="utf-8") as f:
        json.dump(list(phrases.values()),f,ensure_ascii=False,indent=2)
    print(json.dumps({"task_id":task_id,"keyword":keyword,"count":len(items),"sources":sources},ensure_ascii=False))

if __name__=="__main__":
    run()
