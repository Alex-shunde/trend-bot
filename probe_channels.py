# -*- coding: utf-8 -*-
"""Actions 出口探测：哪些免 Key 通道可用（一次性探针，用完可删）。"""
import json
import subprocess
import sys

import requests

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")


def get(url, **kw):
    headers = kw.pop("headers", {})
    headers.setdefault("User-Agent", UA)
    headers.setdefault("Accept-Language", "en-US,en;q=0.9")
    try:
        r = requests.get(url, headers=headers, timeout=25, **kw)
        return r.status_code, r.text
    except Exception as exc:  # noqa: BLE001
        return 0, "ERR %s: %s" % (type(exc).__name__, str(exc)[:160])


def main():
    out = {}

    st, body = get("https://www.reddit.com/svc/shreddit/search/?q=home%20decor&type=posts")
    out["reddit_shreddit"] = {
        "status": st,
        "len": len(body),
        "post_units": body.count('view-events="search/view/post"'),
        "no_results": body.count('view-events="search/view/no_results"'),
        "head": body[:120] if st != 200 else "",
    }

    st, body = get("https://html.duckduckgo.com/html/?q=home+decor+trends+2026")
    out["ddg_html"] = {"status": st, "len": len(body), "results": body.count('class="result__a"')}

    st, body = get("https://www.startpage.com/do/search?q=home+decor+trends+2026")
    out["startpage"] = {"status": st, "len": len(body), "results": body.count("result")}

    st, body = get("https://search.brave.com/search?q=home+decor+trends+2026")
    out["brave_html"] = {"status": st, "len": len(body), "results": body.count("snippet")}

    st, body = get("https://www.bing.com/search?q=home+decor+trends+2026")
    out["bing_html"] = {"status": st, "len": len(body), "results": body.count("b_algo")}

    st, body = get("https://www.youtube.com/results?search_query=amazon+home+decor+finds&sp=EgQIBRAB")
    out["youtube_search_page"] = {
        "status": st,
        "len": len(body),
        "video_renderers": body.count('"videoRenderer"'),
        "has_initial_data": "ytInitialData" in body,
    }

    # yt-dlp 搜索（免 Key）
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "yt_dlp", "-J", "--flat-playlist",
             "ytsearchdate10:amazon home decor finds"],
            capture_output=True, text=True, timeout=120)
        if proc.returncode == 0:
            info = json.loads(proc.stdout)
            entries = info.get("entries") or []
            out["ytdlp_search"] = {
                "ok": True,
                "count": len(entries),
                "sample": [
                    {k: e.get(k) for k in ("id", "title", "view_count", "duration", "timestamp")}
                    for e in entries[:3]
                ],
            }
        else:
            out["ytdlp_search"] = {"ok": False, "err": (proc.stderr or "")[-300:]}
    except Exception as exc:  # noqa: BLE001
        out["ytdlp_search"] = {"ok": False, "err": "%s: %s" % (type(exc).__name__, str(exc)[:200])}

    st, body = get("https://hn.algolia.com/api/v1/search_by_date?query=home%20decor&tags=story")
    try:
        hits = json.loads(body).get("nbHits") if st == 200 else None
    except Exception:  # noqa: BLE001
        hits = None
    out["hn_algolia"] = {"status": st, "hits": hits}

    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
