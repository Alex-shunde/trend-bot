# -*- coding: utf-8 -*-
"""升温榜：把当前的 Amazon 榜单快照和历史快照对比。

只回答两件事（不估算销量、不估算搜索量）：
  1. 哪些商品是新进榜、哪些名次明显往上爬；
  2. 哪些词在最近的商品标题里出现得比上次多。

输入是 workbench.export 写出的 rank 结构 {updated, generated_at, boards:[{key,name,items:[...]}]}；
输出写到 output/workbench/latest_rising_radar.json，同时把每天的快照存进
output/workbench/rank_history/rank_YYYYMMDD.json，供下一次对比。
"""

import difflib
import html
import json
import os
import re
import time

RISER_MIN_DELTA = 5          # 名次上升至少这么多位才算「跃升」
TITLE_MATCH_THRESHOLD = 0.72  # 无 ASIN 时用标题相似度判断是不是同一商品
KEYWORD_MIN_NOW = 4           # 词在本次快照至少出现在 4 个商品标题里
KEYWORD_MIN_LIFT = 1.6        # 本次次数 / 上次次数 至少 1.6 倍
KEYWORD_MIN_DELTA = 2         # 绝对增量至少 2
KEYWORD_LIMIT = 40
PER_BOARD_LIMIT = 8
HISTORY_KEEP = 16
BASELINE_TARGET_DAYS = 7      # 基线优先挑 7 天前左右的那一份

STOPWORDS = set("""
a an the and or but if in on at to for of with from by as is are was were be been being it its this that these those
i you your our we they them their he she his her not no yes so than then there here what which who how why when where
can could would should will just do does did done have has had having about into over under up down out off again very
too also more most some any all each other such only own same few both one two three four five six seven eight nine ten
get got make made new best top plus pro max ultra super premium quality heavy duty soft warm cozy thick thin large small
medium mini extra set pack pcs pc piece pieces count inch inches ft cm mm oz ml lb lbs home decor decorative decoration
gift gifts women men kids adults girls boys him mom dad birthday christmas xmas holiday valentine wedding baby
white black grey gray beige brown blue green red pink gold silver clear multi color colors
fast girl girls couples couple unframed framed version
with without for and the from
""".split())

_TOKEN_RE = re.compile(r"[^a-z0-9]+")


def _norm_title(title):
    text = html.unescape(str(title or "")).lower()
    text = _TOKEN_RE.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()


def _match_prev(item, prev_items):
    """在上一份快照里找同一个商品：先按 ASIN，找不到再按标题相似度。"""
    asin = str(item.get("asin") or "").strip()
    if asin:
        for prev in prev_items:
            if str(prev.get("asin") or "").strip() == asin:
                return prev, 1.0
    norm = _norm_title(item.get("title"))
    if not norm:
        return None, 0.0
    best, best_score = None, 0.0
    for prev in prev_items:
        prev_norm = _norm_title(prev.get("title"))
        if not prev_norm:
            continue
        score = difflib.SequenceMatcher(None, norm, prev_norm).ratio()
        if score > best_score:
            best, best_score = prev, score
    if best is not None and best_score >= TITLE_MATCH_THRESHOLD:
        return best, best_score
    return None, best_score


def _item_payload(item, prev_rank=None):
    out = {
        "rank": item.get("rank"),
        "title": html.unescape(str(item.get("title") or "")),
        "asin": str(item.get("asin") or ""),
        "price": item.get("price") or "",
        "rating": item.get("rating") or "",
        "reviews": item.get("reviews") or "",
        "url": item.get("url") or "",
    }
    if prev_rank is not None:
        out["prev_rank"] = prev_rank
        out["delta"] = int(prev_rank) - int(item.get("rank") or 0)
    return out


def _diff_board(current_board, prev_board):
    items = current_board.get("items") or []
    prev_items = (prev_board or {}).get("items") or []
    new_items, risers = [], []
    for item in items:
        if not item.get("rank"):
            continue
        if prev_items:
            matched, _score = _match_prev(item, prev_items)
        else:
            matched = None
        if matched is None:
            new_items.append(_item_payload(item))
            continue
        delta = int(matched.get("rank") or 0) - int(item.get("rank") or 0)
        if delta >= RISER_MIN_DELTA:
            risers.append(_item_payload(item, prev_rank=matched.get("rank")))
    new_items.sort(key=lambda x: int(x.get("rank") or 99))
    risers.sort(key=lambda x: (-int(x.get("delta") or 0), int(x.get("rank") or 99)))
    return new_items[:PER_BOARD_LIMIT], risers[:PER_BOARD_LIMIT]


def _grams(title):
    # 带数字的片段基本是尺寸/规格（34l 4w 12x16），不进热词
    words = [w for w in _norm_title(title).split()
             if len(w) > 1 and not any(ch.isdigit() for ch in w) and w not in STOPWORDS]
    out = set()
    for size in (1, 2, 3):
        for idx in range(len(words) - size + 1):
            gram = words[idx:idx + size]
            if gram[0] in STOPWORDS or gram[-1] in STOPWORDS:
                continue
            if size == 1 and len(gram[0]) < 5:
                continue
            out.add(" ".join(gram))
    return out


def _title_docs(boards):
    """按归一化标题去重，同一商品出现在多个榜里只算一次。"""
    seen, docs = set(), []
    for board in boards or []:
        key = str(board.get("key") or "")
        for item in board.get("items") or []:
            norm = _norm_title(item.get("title"))
            if not norm or norm in seen:
                continue
            seen.add(norm)
            docs.append({
                "board": key,
                "title": html.unescape(str(item.get("title") or "")),
                "grams": _grams(item.get("title")),
            })
    return docs


def _rising_keywords(current_boards, prev_boards):
    now_docs = _title_docs(current_boards)
    prev_docs = _title_docs(prev_boards)
    now_counts, prev_counts = {}, {}
    now_boards, examples = {}, {}
    for doc in now_docs:
        for gram in doc["grams"]:
            now_counts[gram] = now_counts.get(gram, 0) + 1
            now_boards.setdefault(gram, [])
            if doc["board"] not in now_boards[gram]:
                now_boards[gram].append(doc["board"])
            examples.setdefault(gram, [])
            if len(examples[gram]) < 2:
                examples[gram].append(doc["title"][:96])
    for doc in prev_docs:
        for gram in doc["grams"]:
            prev_counts[gram] = prev_counts.get(gram, 0) + 1

    rows = []
    for gram, now in now_counts.items():
        prev = prev_counts.get(gram, 0)
        lift = round((now + 1) / float(prev + 1), 2)
        delta = now - prev
        if now < KEYWORD_MIN_NOW or lift < KEYWORD_MIN_LIFT or delta < KEYWORD_MIN_DELTA:
            continue
        rows.append({
            "term": gram,
            "now": now,
            "prev": prev,
            "delta": delta,
            "lift": lift,
            "boards": now_boards.get(gram, []),
            "examples": examples.get(gram, []),
        })
    rows.sort(key=lambda x: (-x["delta"], -x["lift"], -x["now"], x["term"]))
    return rows[:KEYWORD_LIMIT]


def build(current, previous, base_date=""):
    current_boards = (current or {}).get("boards") or []
    prev_boards = (previous or {}).get("boards") or []
    prev_by_key = {str(b.get("key") or ""): b for b in prev_boards}

    board_rows = []
    new_total = riser_total = 0
    for board in current_boards:
        key = str(board.get("key") or "")
        prev_board = prev_by_key.get(key)
        new_items, risers = _diff_board(board, prev_board)
        new_total += len(new_items)
        riser_total += len(risers)
        board_rows.append({
            "key": key,
            "name": board.get("name") or key,
            "kind": "new-releases" if key.startswith("new-releases") else "bestsellers",
            "new": new_items,
            "risers": risers,
        })

    keywords = _rising_keywords(current_boards, prev_boards) if prev_boards else []
    gap_days = 0
    if previous and current:
        try:
            import datetime
            fmt = "%Y-%m-%d %H:%M"
            cur = str(current.get("updated") or "")[:16]
            prev = str(previous.get("updated") or "")[:16]
            gap_days = (datetime.datetime.strptime(cur, fmt)
                        - datetime.datetime.strptime(prev, fmt)).days
        except Exception:
            gap_days = 0

    return {
        "schema_version": "1.0",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "current_updated": current.get("updated") or "",
        "previous_updated": (previous or {}).get("updated") or "",
        "previous_date": base_date or "",
        "gap_days": gap_days,
        "compared": bool(previous),
        "summary": {
            "boards_compared": len(board_rows),
            "new_entries": new_total,
            "risers": riser_total,
            "rising_keywords": len(keywords),
        },
        "boards": board_rows,
        "keywords": keywords,
    }


def _date_to_ordinal(text):
    text = str(text or "").strip()
    if len(text) != 8 or not text.isdigit():
        return None
    import datetime
    try:
        return datetime.date(int(text[:4]), int(text[4:6]), int(text[6:8])).toordinal()
    except ValueError:
        return None


def pick_baseline(history_dir, current_date, target_days=BASELINE_TARGET_DAYS):
    """从历史快照里挑一份做基线：优先 current_date 往前 target_days 天左右那一份。"""
    if not os.path.isdir(history_dir):
        return "", None
    current_ord = _date_to_ordinal(current_date)
    if current_ord is None:
        return "", None
    candidates = []
    for name in os.listdir(history_dir):
        match = re.match(r"^rank_(\d{8})\.json$", name)
        if not match:
            continue
        ordinal = _date_to_ordinal(match.group(1))
        if ordinal is None or ordinal >= current_ord:
            continue
        candidates.append((abs((current_ord - ordinal) - target_days), current_ord - ordinal,
                           match.group(1), name))
    if not candidates:
        return "", None
    # 距离目标天数最接近的；并列时取更晚（更近）的那份
    candidates.sort(key=lambda x: (x[0], -x[1]))
    _, _, date_text, name = candidates[0]
    try:
        with open(os.path.join(history_dir, name), encoding="utf-8") as fh:
            return date_text, json.load(fh)
    except Exception:
        return "", None


def save_history(history_dir, date_text, rank):
    os.makedirs(history_dir, exist_ok=True)
    path = os.path.join(history_dir, "rank_{}.json".format(date_text))
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(rank, fh, ensure_ascii=False, indent=2)
    files = sorted(n for n in os.listdir(history_dir) if re.match(r"^rank_\d{8}\.json$", n))
    for old in files[:-HISTORY_KEEP]:
        try:
            os.remove(os.path.join(history_dir, old))
        except OSError:
            pass
    return path


def write_rising(target, rank, date_text=None):
    """写入历史 + latest_rising_radar.json，返回生成的 payload。"""
    date_text = date_text or time.strftime("%Y%m%d")
    history_dir = os.path.join(target, "rank_history")
    base_date, baseline = pick_baseline(history_dir, date_text)
    save_history(history_dir, date_text, rank)
    payload = build(rank, baseline, base_date=base_date)
    with open(os.path.join(target, "latest_rising_radar.json"), "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    return payload
