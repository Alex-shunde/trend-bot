# -*- coding: utf-8 -*-
"""Evidence-based consumer trend snapshots; cached/undated records never count as growth."""
from __future__ import annotations
import hashlib, json, re
from datetime import datetime, timedelta, timezone
from pathlib import Path
STOP=set("""a about after again all also am an and any are as at be been before being between both but by can could did do does doing down during each few for from get got had has have he her here him his how i if in into is it its just me more most my new no nor not now of off on once only or other our out over own same she should so some such than that the their them then there these they this those through to too under until up very was we were what when where which while who why will with would you your s t ve re ll""".split())
GENERIC=set("home house room space decor decoration ideas thing things stuff look style product products item items something".split())
NOISE={"a lot","a lot of","kind of","sort of","not sure","no idea","want to","i want","i love","i think","i have","have a","into a","the room","the space","a little","lot of","there is","there are","it is","this is","what is","how to","how do","can you","do you","does it","would be","could be","should be","need to","going to","moved into","looking for","need help","love to hear","feel like","any ideas","need some","help me","home was built","s bathroom"}
BRAND_PHRASES=("home depot","home decorators collection","glacier bay","style selections","hampton bay","allen roth","lowes","lowe s","ikea","wayfair","walmart","target","kohler","moen","delta faucet","american standard")
BRAND_NGRAMS=set()
for phrase in BRAND_PHRASES:
    words=phrase.split()
    for n in range(1,min(4,len(words))+1):
        for i in range(len(words)-n+1):
            BRAND_NGRAMS.add(" ".join(words[i:i+n]))
VOCAB={
 "style_or_aesthetic":set("modern farmhouse rustic minimalist boho vintage coastal industrial maximalist cottagecore scandinavian".split()),
 "material_or_finish":set("wood wooden metal brass ceramic glass marble stone rattan wicker linen cotton velvet acrylic matte glossy".split()),
 "size_or_fit":set("small large narrow wide compact 24 30 36 inch inches floating".split()),
 "function_or_feature":set("storage organizer organiser adjustable removable foldable stackable waterproof modular lighting lighted motion timer charging".split()),
 "use_case_or_scenario":set("renter renters apartment entryway bathroom kitchen bedroom nursery patio dorm gift wedding holiday".split()),
 "pain_point":set("damage clutter slippery leaking rust mold scratch unstable difficult".split())}
def _dt(v):
    if not v:return None
    try:
        x=datetime.fromisoformat(str(v).replace("Z","+00:00"))
        if x.tzinfo is None:x=x.replace(tzinfo=timezone.utc)
        return x.astimezone(timezone.utc)
    except (ValueError,TypeError,OverflowError):return None
def slugify(v):
    s=re.sub(r"[^a-z0-9]+","-",str(v or "").casefold()).strip("-")[:64]
    return s or hashlib.sha1(str(v).encode()).hexdigest()[:12]
def _category(term):
    words=set(re.findall(r"[a-z0-9-]+",term.casefold()))
    for name,vocab in VOCAB.items():
        if words&vocab:return name
    return "product_or_need_phrase"
def _good(tokens):
    phrase=" ".join(tokens)
    if len(tokens)<2 or len(tokens)>4 or phrase in NOISE:return False
    if phrase in BRAND_NGRAMS or any(len(token)==1 for token in tokens):return False
    if any(phrase.startswith(x+" ") for x in NOISE):return False
    if tokens[0] in STOP or tokens[-1] in STOP:return False
    if all(x in GENERIC for x in tokens):return False
    if sum(x in STOP for x in tokens)>1:return False
    return len(phrase.replace(" ",""))>=7
def clean_keyword_signals(rows,seed_keyword="",limit=160):
    token_re=re.compile(r"[A-Za-z][A-Za-z0-9'&-]*"); out={}
    for row in rows or []:
        eid=str(row.get("record_id") or "").strip()
        if not eid:continue
        text=" ".join(str(row.get(k) or "") for k in ("title","raw_text"))
        toks=[x.casefold().strip("-'&") for x in token_re.findall(text)]; seen=set()
        for n in (2,3,4):
            for i in range(max(0,len(toks)-n+1)):
                part=toks[i:i+n]
                if not _good(part):continue
                term=" ".join(part)
                if term in seen:continue
                seen.add(term)
                x=out.setdefault(term,{"keyword":term,"normalized_keyword":term,"evidence_count":0,"evidence_ids":[],"urls":[],"platforms":[],"examples":[],"category":_category(term)})
                if eid in x["evidence_ids"]:continue
                x["evidence_count"]+=1;x["evidence_ids"].append(eid)
                if row.get("url"):x["urls"].append(row["url"])
                p=str(row.get("platform") or "").lower()
                if p and p not in x["platforms"]:x["platforms"].append(p)
                if len(x["examples"])<3:x["examples"].append(str(row.get("title") or "")[:160])
    rows=[x for x in out.values() if x["evidence_count"]>=2]
    for x in rows:
        x["count"]=x["evidence_count"];x["platform_count"]=len(x["platforms"])
        x["signal_strength"]="cross_platform_evidence" if x["platform_count"]>=2 else "repeated_evidence"
    rows.sort(key=lambda x:(-x["platform_count"],-x["evidence_count"],x["keyword"]))
    return rows[:limit]
def _cached(item):
    return bool(item.get("cache_status") or item.get("cache_origin_task_id") or "cached_result" in (item.get("quality_flags") or []))
def build_snapshot(payload):
    gen=_dt(payload.get("generated_at")) or datetime.now(timezone.utc)
    period=int(payload.get("period_days") or 0)
    items=payload.get("items") or []
    platforms={}
    for source in payload.get("sources") or []:
        name=str(source.get("source") or "").lower()
        if name:
            platforms[name]={
                "status":source.get("status") or "unknown",
                "candidate_count":int(source.get("candidate_count") or 0),
                "collection_mode":source.get("collection_mode") or "unknown",
                "providers":source.get("providers") or [],
                "native_count":int(source.get("native_count") or 0),
                "search_index_count":int(source.get("search_index_count") or 0),
                "exact_date_count":int(source.get("exact_date_count") or 0),
                "estimated_date_count":int(source.get("estimated_date_count") or 0),
                "live_count":0,"cached_count":0,"dated_count":0,
                "estimated_dated_count":0,"undated_count":0,
                "latest_published_at":"","latest_estimated_published_at":"",
                "errors":[source.get("note")] if source.get("note") else []
            }
    windows={str(n):{"available":period>=n,"verified_live_count":0,
        "estimated_live_count":0,"cached_count":0,"undated_count":0} for n in (7,30,90)}
    live=cached=dated=estimated=undated=0
    for item in items:
        platform=str(item.get("platform") or "unknown").lower()
        row=platforms.setdefault(platform,{
            "status":"unknown","candidate_count":0,"live_count":0,"cached_count":0,
            "dated_count":0,"estimated_dated_count":0,"undated_count":0,
            "latest_published_at":"","latest_estimated_published_at":"","errors":[]})
        is_cached=_cached(item)
        if is_cached:
            cached+=1
            row["cached_count"]+=1
        else:
            live+=1
            row["live_count"]+=1
        published=_dt(item.get("published_at"))
        precision=str(item.get("published_date_precision") or "exact").lower()
        is_estimated=precision in ("relative_estimate","estimated","approximate","search_index_estimate")
        if published:
            if is_estimated:
                estimated+=1
                row["estimated_dated_count"]+=1
                latest_key="latest_estimated_published_at"
            else:
                dated+=1
                row["dated_count"]+=1
                latest_key="latest_published_at"
            if not row[latest_key] or published.isoformat()>row[latest_key]:
                row[latest_key]=published.isoformat().replace("+00:00","Z")
            age=(gen-published).total_seconds()/86400
            if 0<=age:
                for n,bucket in windows.items():
                    if period>=int(n) and age<=int(n):
                        if is_cached:
                            bucket["cached_count"]+=1
                        elif is_estimated:
                            bucket["estimated_live_count"]+=1
                        else:
                            bucket["verified_live_count"]+=1
        else:
            undated+=1
            row["undated_count"]+=1
            for bucket in windows.values():
                bucket["undated_count"]+=1

    search_demand=payload.get("search_demand") or {}
    search_terms=[]
    seen_terms=set()
    for raw in search_demand.get("terms") or []:
        term=str(raw.get("term") or raw.get("keyword") or "").strip()
        normalized=" ".join(re.findall(r"[a-z0-9]+",term.casefold()))
        if not term or not normalized or normalized in seen_terms:
            continue
        seen_terms.add(normalized)
        search_terms.append({
            "term":term,
            "normalized_term":normalized,
            "providers":sorted({str(x).lower() for x in (raw.get("providers") or []) if x}),
            "provider_count":int(raw.get("provider_count") or len(raw.get("providers") or [])),
            "rank":int(raw.get("rank") or 0),
            "best_rank":int(raw.get("best_rank") or raw.get("rank") or 0),
            "depths":list(raw.get("depths") or [])
        })
    search_terms.sort(key=lambda x:(x["rank"] or 999999,-x["provider_count"],x["term"].casefold()))
    search_demand_snapshot={
        "generated_at":search_demand.get("generated_at") or payload.get("generated_at"),
        "count":int(search_demand.get("count") or 0),
        "cross_platform_count":int(search_demand.get("cross_platform_count") or 0),
        "providers":search_demand.get("providers") or [],
        "terms":search_terms[:200]
    }
    return {
        "task_id":str(payload.get("task_id") or ""),
        "keyword":str(payload.get("keyword") or "").strip(),
        "keyword_key":" ".join(str(payload.get("keyword") or "").casefold().split()),
        "generated_at":gen.isoformat().replace("+00:00","Z"),
        "date":gen.date().isoformat(),
        "period_days":period,
        "date_policy_version":"exact_only_v2",
        "total_items":len(items),
        "live_items":live,
        "cached_items":cached,
        "dated_items":dated,
        "estimated_dated_items":estimated,
        "undated_items":undated,
        "platforms":dict(sorted(platforms.items())),
        "windows":windows,
        "search_demand":search_demand_snapshot,
        "keyword_signals":(payload.get("keyword_signals") or [])[:160]
    }


def _lifecycle(history,current):
    same=[x for x in history if int(x.get("period_days") or 0)==int(current.get("period_days") or 0) and x.get("date_policy_version")==current.get("date_policy_version")]
    bydate={x.get("date"):x for x in same};pts=sorted(bydate.values(),key=lambda x:x.get("generated_at") or "")
    if len(pts)<3:return {"stage":"insufficient_history","label":"观察中","available":False,"observations":len(pts),"note":"至少需要 3 次不同日期的同关键词、同周期任务。"}
    a,b=_dt(pts[0].get("generated_at")),_dt(pts[-1].get("generated_at"));span=(b-a).days if a and b else 0
    if span<14:return {"stage":"insufficient_history","label":"观察中","available":False,"observations":len(pts),"span_days":span,"note":"历史跨度不足 14 天，暂不判断生命周期。"}
    key="30" if int(current.get("period_days") or 0)>=30 else "7"
    old=int(pts[0].get("windows",{}).get(key,{}).get("verified_live_count") or 0);new=int(pts[-1].get("windows",{}).get(key,{}).get("verified_live_count") or 0)
    if old==0 and new>0:stage,label="emerging","新兴信号"
    elif old>0 and new>=old*1.2:stage,label="growing","增长中"
    elif old>0 and new<=old*.8:stage,label="cooling","降温中"
    else:stage,label="stable","相对稳定"
    return {"stage":stage,"label":label,"available":True,"observations":len(pts),"span_days":span,"window_days":int(key),"baseline_count":old,"current_count":new,"change_pct":round((new-old)/old*100,1) if old else None,"note":"按同周期、可验证发布日期的实时结果量比较；搜索索引覆盖变化仍可能影响样本。"}
def _seasonality(history,current):
    dts=[_dt(x.get("generated_at")) for x in history];dts=[x for x in dts if x];span=(max(dts)-min(dts)).days if len(dts)>=2 else 0
    same=[x for x in history if int(x.get("period_days") or 0)==int(current.get("period_days") or 0) and x.get("date_policy_version")==current.get("date_policy_version")];m={}
    for x in same:
        d=_dt(x.get("generated_at"))
        if d:m.setdefault(d.month,set()).add(d.year)
    repeated=sorted(k for k,v in m.items() if len(v)>=2);years=sorted({y for v in m.values() for y in v});ok=span>=365 and bool(repeated) and len(years)>=2
    return {"available":ok,"status":"comparable_history_available" if ok else "insufficient_historical_coverage","label":"具备跨年对比条件" if ok else "季节性待验证","history_span_days":span,"observed_years":years,"comparable_months":repeated,"note":"只有至少跨年且相同月份存在可比采样，才确认季节性。"}
def build_demand_relations(current,limit=100):
    root=current.get("keyword") or "";rt=set(re.findall(r"[a-z0-9]+",root.casefold()));nodes=[];edges=[]
    for x in current.get("keyword_signals") or []:
        term=str(x.get("keyword") or "").strip();tt=set(re.findall(r"[a-z0-9]+",term.casefold()))
        if not term or term.casefold()==root.casefold() or (rt and not(rt&tt)):continue
        nid=hashlib.sha1(term.casefold().encode()).hexdigest()[:12]
        nodes.append({"id":nid,"label":term,"category":x.get("category") or _category(term),"evidence_count":int(x.get("evidence_count") or x.get("count") or 0),"platforms":x.get("platforms") or [],"platform_count":int(x.get("platform_count") or 0),"evidence_urls":(x.get("urls") or [])[:5]})
        edges.append({"source":"root","target":nid,"relation":"textually_related"})
    nodes.sort(key=lambda x:(-x["platform_count"],-x["evidence_count"],x["label"].casefold()));keep={x["id"] for x in nodes[:limit]}
    return {"root":{"id":"root","label":root},"nodes":nodes[:limit],"edges":[e for e in edges if e["target"] in keep],"note":"关联词来自去噪后的真实内容短语；连线仅表示文本关联，不代表因果关系。"}

def build_search_keyword_trends(history, current, limit=30):
    """Compare autocomplete suggestion ranks/coverage, never infer search volume."""
    period = int(current.get("period_days") or 0)
    same_period = [x for x in history
        if int(x.get("period_days") or 0) == period
        and x.get("date_policy_version") == current.get("date_policy_version")
        and str(x.get("date") or "") < str(current.get("date") or "")
        and (x.get("search_demand") or {}).get("terms")]
    same_period.sort(key=lambda x: x.get("generated_at") or "")
    baseline = same_period[-1] if same_period else None
    previous = {x.get("normalized_term"): x
        for x in (((baseline or {}).get("search_demand") or {}).get("terms") or [])
        if x.get("normalized_term")}
    current_terms = ((current.get("search_demand") or {}).get("terms") or [])
    rows = []
    for item in current_terms[:limit]:
        key = item.get("normalized_term")
        old = previous.get(key) if key else None
        rank = int(item.get("rank") or 0)
        old_rank = int(old.get("rank") or 0) if old else 0
        providers = int(item.get("provider_count") or 0)
        old_providers = int(old.get("provider_count") or 0) if old else 0
        rows.append({"term": item.get("term"), "current_rank": rank,
            "previous_rank": old_rank or None,
            "rank_change": old_rank - rank if old and old_rank and rank else None,
            "current_provider_count": providers,
            "previous_provider_count": old_providers if old else None,
            "provider_change": providers - old_providers if old else None,
            "status": "持续出现" if old else ("首次观察" if baseline else "等待历史基线"),
            "providers": item.get("providers") or []})
    return {"available": bool(baseline and current_terms),
        "baseline_date": baseline.get("date") if baseline else None,
        "current_date": current.get("date"),
        "baseline_task_id": baseline.get("task_id") if baseline else None,
        "compared_terms": len(rows) if baseline else 0, "terms": rows,
        "note": "比较同关键词、同周期较早日期的 Amazon/eBay/Bing 搜索建议排名和平台覆盖；不是搜索量或销量。" if baseline else "暂无更早日期的同关键词快照，先累计历史采样。"}

def build_trend_payload(payload,history):
    cur=build_snapshot(payload);merged=[x for x in history if x.get("task_id")!=cur["task_id"]]+[cur];merged.sort(key=lambda x:x.get("generated_at") or "")
    kh=[x for x in merged if x.get("keyword_key")==cur["keyword_key"]]
    return {"schema_version":"1.0","keyword":cur["keyword"],"generated_at":cur["generated_at"],"task_id":cur["task_id"],"period_days":cur["period_days"],"current":cur,"history":kh[-90:],"lifecycle":_lifecycle(kh,cur),"seasonality":_seasonality(kh,cur),"search_keyword_trends":build_search_keyword_trends(kh,cur),"demand_relations":build_demand_relations(cur),"interpretation_rules":{"fresh_only":True,"cached_excluded_from_growth":True,"undated_excluded_from_windows":True,"search_volume_not_inferred":True}}

def persist_trend_payload(payload,root_dir="."):
    root=Path(root_dir);hd=root/"output"/"consumer"/"trend_history";hd.mkdir(parents=True,exist_ok=True)
    keyword=str(payload.get("keyword") or "");hp=hd/(slugify(keyword)+".json");history=[]
    if hp.exists():
        try:history=json.loads(hp.read_text(encoding="utf-8")).get("snapshots",[])
        except (OSError,ValueError,TypeError):history=[]
    cur=build_snapshot(payload);history=[x for x in history if x.get("task_id")!=cur["task_id"]]+[cur];history.sort(key=lambda x:x.get("generated_at") or "")
    cutoff=datetime.now(timezone.utc)-timedelta(days=550);history=[x for x in history if (_dt(x.get("generated_at")) or cutoff)>=cutoff]
    hp.write_text(json.dumps({"keyword":keyword,"updated_at":cur["generated_at"],"snapshots":history},ensure_ascii=False,indent=2),encoding="utf-8")
    trend=build_trend_payload(payload,history);out=root/"output"/"workbench"/"latest_consumer_trends.json";out.parent.mkdir(parents=True,exist_ok=True)
    out.write_text(json.dumps(trend,ensure_ascii=False,indent=2),encoding="utf-8")
    return trend
