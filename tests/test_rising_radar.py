# -*- coding: utf-8 -*-
"""升温榜（趋势快照对比）单元测试：不联网，只测匹配 / 阈值 / 基线挑选。"""

import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from trendbot import rising_radar


def _item(rank, title, asin="", **extra):
    row = {"rank": rank, "title": title, "asin": asin, "price": "$19.99",
           "rating": "4.5", "reviews": "10", "url": "https://www.amazon.com/dp/" + (asin or "X")}
    row.update(extra)
    return row


def _rank(updated, boards):
    return {"updated": updated, "generated_at": updated, "boards": boards, "total": 0}


class RisingRadarTests(unittest.TestCase):
    def test_new_entries_and_risers_by_asin(self):
        prev = _rank("2026-12-07 10:00", [{
            "key": "bestsellers_home", "name": "畅销榜 · 家居厨房总榜",
            "items": [_item(2, "Old Lamp A", "B000000001"),
                      _item(20, "Candle Warmer Lamp", "B000000002")],
        }])
        cur = _rank("2026-12-15 10:00", [{
            "key": "bestsellers_home", "name": "畅销榜 · 家居厨房总榜",
            "items": [_item(1, "Candle Warmer Lamp", "B000000002"),
                      _item(5, "Brand New Mug", "B000000009"),
                      _item(3, "Old Lamp A", "B000000001")],
        }])
        payload = rising_radar.build(cur, prev, base_date="20261207")
        board = payload["boards"][0]
        self.assertEqual([x["asin"] for x in board["new"]], ["B000000009"])
        self.assertEqual(len(board["risers"]), 1)
        self.assertEqual(board["risers"][0]["asin"], "B000000002")
        self.assertEqual(board["risers"][0]["prev_rank"], 20)
        self.assertEqual(board["risers"][0]["delta"], 19)
        self.assertEqual(payload["summary"]["new_entries"], 1)
        self.assertEqual(payload["summary"]["risers"], 1)
        self.assertEqual(payload["gap_days"], 8)
        self.assertTrue(payload["compared"])

    def test_title_similarity_fallback_when_asin_changes(self):
        # 同一商品换了变体 ASIN，标题几乎一样：应判为同一商品而不是新上榜
        prev = _rank("2026-12-07 10:00", [{
            "key": "bestsellers_decor", "name": "畅销榜 · 家居装饰",
            "items": [_item(18, "Personalized Christmas Ornaments Custom Family Name", "B0OLD00001")],
        }])
        cur = _rank("2026-12-15 10:00", [{
            "key": "bestsellers_decor", "name": "畅销榜 · 家居装饰",
            "items": [_item(3, "Personalized Christmas Ornaments Custom Family Name", "B0NEW00002")],
        }])
        board = rising_radar.build(cur, prev)["boards"][0]
        self.assertEqual(board["new"], [])
        self.assertEqual(len(board["risers"]), 1)
        self.assertEqual(board["risers"][0]["prev_rank"], 18)

    def test_small_rank_change_is_not_a_riser(self):
        prev = _rank("2026-12-07 10:00", [{
            "key": "bestsellers_wall", "name": "墙饰",
            "items": [_item(10, "Canvas Print Set", "B0AAAAAAAA")],
        }])
        cur = _rank("2026-12-15 10:00", [{
            "key": "bestsellers_wall", "name": "墙饰",
            "items": [_item(7, "Canvas Print Set", "B0AAAAAAAA")],
        }])
        board = rising_radar.build(cur, prev)["boards"][0]
        self.assertEqual(board["risers"], [])
        self.assertEqual(board["new"], [])

    def test_rising_keywords_need_volume_and_lift(self):
        prev = _rank("2026-12-07 10:00", [{
            "key": "bestsellers_decor", "name": "装饰",
            "items": [_item(1, "Christmas Ornament Set", "B01"),
                      _item(2, "Ornament Storage Box", "B02")],
        }])
        cur_items = [_item(i + 1, "Christmas Ornament %d" % i, "B1%d" % i) for i in range(5)]
        cur_items += [_item(10, "Plain Vase", "B199"), _item(11, "Plain Vase Two", "B198")]
        cur = _rank("2026-12-15 10:00", [{
            "key": "bestsellers_decor", "name": "装饰", "items": cur_items,
        }])
        payload = rising_radar.build(cur, prev)
        terms = {x["term"]: x for x in payload["keywords"]}
        # christmas 属停用词（节日词常年出现），真正被统计的是 ornament
        self.assertIn("ornament", terms)
        self.assertEqual(terms["ornament"]["now"], 5)
        self.assertEqual(terms["ornament"]["prev"], 2)
        self.assertGreaterEqual(terms["ornament"]["lift"], 1.6)
        self.assertEqual(terms["ornament"]["boards"], ["bestsellers_decor"])
        # 只在本次出现 1 次的词不够量级，不应进入
        self.assertNotIn("vase two", terms)

    def test_no_previous_snapshot_returns_empty_diff(self):
        cur = _rank("2026-12-15 10:00", [{
            "key": "bestsellers_home", "name": "家居",
            "items": [_item(1, "Something", "B0Z")],
        }])
        payload = rising_radar.build(cur, None)
        self.assertFalse(payload["compared"])
        self.assertEqual(payload["keywords"], [])
        self.assertEqual(payload["boards"][0]["risers"], [])

    def test_pick_baseline_prefers_snapshot_near_seven_days(self):
        work = tempfile.mkdtemp()
        try:
            hist = os.path.join(work, "rank_history")
            os.makedirs(hist)
            for date_text in ("20261201", "20261208", "20261214"):
                with open(os.path.join(hist, "rank_%s.json" % date_text), "w", encoding="utf-8") as fh:
                    json.dump({"updated": date_text}, fh)
            # 20261215 往前 7 天是 20261208，应挑它而不是最近的 20261214
            date_text, _payload = rising_radar.pick_baseline(hist, "20261215")
            self.assertEqual(date_text, "20261208")
            # 没有更早的快照时不硬凑
            self.assertEqual(rising_radar.pick_baseline(hist, "20261201")[0], "")
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def test_write_rising_creates_history_and_latest_file(self):
        work = tempfile.mkdtemp()
        try:
            target = os.path.join(work, "workbench")
            os.makedirs(target)
            old = _rank("2026-12-08 10:00", [{
                "key": "bestsellers_home", "name": "家居",
                "items": [_item(15, "Candle Warmer Lamp Timer", "B0CANDLE01")],
            }])
            cur = _rank("2026-12-15 10:00", [{
                "key": "bestsellers_home", "name": "家居",
                "items": [_item(2, "Candle Warmer Lamp Timer", "B0CANDLE01")],
            }])
            rising_radar.save_history(os.path.join(target, "rank_history"), "20261208", old)
            payload = rising_radar.write_rising(target, cur, date_text="20261215")
            self.assertEqual(payload["previous_date"], "20261208")
            self.assertEqual(payload["summary"]["risers"], 1)
            with open(os.path.join(target, "latest_rising_radar.json"), encoding="utf-8") as fh:
                saved = json.load(fh)
            self.assertEqual(saved["current_updated"], "2026-12-15 10:00")
            self.assertTrue(os.path.isfile(os.path.join(target, "rank_history", "rank_20261215.json")))
        finally:
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
