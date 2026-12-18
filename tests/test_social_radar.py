# -*- coding: utf-8 -*-
"""社媒（YouTube）升温词单元测试：不联网，用假搜索页与假数据。"""

import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from trendbot import social_radar


def _video(vid, title, age_days, views=1000, query="q"):
    label = "%d days ago" % int(age_days) if age_days >= 1 else "%d hours ago" % int(age_days * 24)
    return {"id": vid, "title": title, "age_label": label, "age_days": age_days,
            "views": views, "channel": "c", "query": query}


def _fake_page(videos):
    """拼一份最小 YouTube 搜索页：ytInitialData 里塞 videoRenderer。"""
    items = []
    for v in videos:
        items.append({"videoRenderer": {
            "videoId": v["id"],
            "title": {"runs": [{"text": v["title"]}]},
            "publishedTimeText": {"simpleText": v["age_label"]},
            "viewCountText": {"simpleText": "%s views" % v["views"]},
            "ownerText": {"runs": [{"text": v["channel"]}]},
        }})
    payload = {"contents": {"twoColumnSearchResultsRenderer": {"primaryContents": {
        "sectionListRenderer": {"contents": [{"itemSectionRenderer": {"contents": items}}]}}}}}
    return "<html><script>var ytInitialData = %s;</script></html>" % json.dumps(payload)


class SocialRadarTests(unittest.TestCase):
    def test_parse_age_days(self):
        self.assertEqual(social_radar.parse_age_days("3 days ago"), 3)
        self.assertEqual(social_radar.parse_age_days("2 weeks ago"), 14)
        self.assertEqual(social_radar.parse_age_days("Streamed 2 days ago"), 2)
        self.assertEqual(social_radar.parse_age_days("12 hours ago"), 0.5)
        self.assertAlmostEqual(social_radar.parse_age_days("1 month ago"), 30)
        # YouTube 搜索页真实格式：缩写
        self.assertEqual(social_radar.parse_age_days("3d ago"), 3)
        self.assertEqual(social_radar.parse_age_days("2w ago"), 14)
        self.assertEqual(social_radar.parse_age_days("4mo ago"), 120)
        self.assertEqual(social_radar.parse_age_days("2y ago"), 730)
        self.assertAlmostEqual(social_radar.parse_age_days("9h ago"), 9 / 24.0)
        self.assertAlmostEqual(social_radar.parse_age_days("30m ago"), 30 / 1440.0)
        self.assertIsNone(social_radar.parse_age_days(""))
        self.assertIsNone(social_radar.parse_age_days("Live now"))

    def test_parse_views(self):
        self.assertEqual(social_radar.parse_views("1.2M views"), 1200000)
        self.assertEqual(social_radar.parse_views("12K views"), 12000)
        self.assertEqual(social_radar.parse_views("1,234 views"), 1234)
        self.assertEqual(social_radar.parse_views("No views"), 0)
        self.assertIsNone(social_radar.parse_views(""))
        self.assertIsNone(social_radar.parse_views("watching now"))

    def test_extract_videos_from_search_page(self):
        page = _fake_page([
            _video("abc123", "Candle Warmer Lamp Setup", 2, 5600),
            _video("def456", "Amazon Home Finds Cozy", 9, 700),
            _video("abc123", "duplicate id", 1, 1),
        ])
        rows = social_radar.extract_videos(page)
        self.assertEqual([r["id"] for r in rows], ["abc123", "def456"])
        self.assertEqual(rows[0]["title"], "Candle Warmer Lamp Setup")
        self.assertEqual(rows[0]["age_days"], 2)
        self.assertEqual(rows[0]["views"], 5600)
        self.assertEqual(rows[0]["channel"], "c")
        self.assertEqual(rows[1]["age_days"], 9)
        self.assertEqual(social_radar.extract_videos("<html>no data</html>"), [])

    def test_rising_keywords_thresholds(self):
        videos = [
            _video("1", "Candle Warmer Lamp Review", 2, 100),
            _video("2", "Candle Warmer Lamp Setup", 5, 200),
            _video("3", "Best Candle Warmer Lamp", 6, 300),
            _video("4", "Candle Warmer Lamp Cheap", 12, 50),
            # 固定出现的平台词不应进结果
            _video("5", "Amazon Home Finds Ideas", 1, 100),
            _video("6", "Amazon Home Finds Ideas", 2, 100),
            _video("7", "Amazon Home Finds Ideas", 3, 100),
            _video("8", "Amazon Home Finds Ideas", 12, 100),
            _video("9", "Amazon Home Finds Ideas", 16, 100),
            _video("10", "Amazon Home Finds Ideas", 17, 100),
            _video("11", "Amazon Home Finds Ideas", 18, 100),
            _video("12", "Amazon Home Finds Ideas", 20, 100),
            # 之前多现在少：不算升温
            _video("13", "Satin Pillowcase", 16, 100),
            _video("14", "Satin Pillowcase Two", 17, 100),
            _video("15", "Satin Pillowcase Three", 18, 100),
            _video("16", "Satin Pillowcase Four", 19, 100),
            _video("17", "Satin Pillowcase Five", 20, 100),
            _video("18", "Satin Pillowcase Six", 5, 100),
            # 长词组覆盖的单词只留词组
            _video("19", "Last Minute Gift", 1, 100),
            _video("20", "Last Minute Gift Two", 2, 100),
            _video("21", "Last Minute Gift Three", 3, 100),
            _video("22", "Last Minute Gift Four", 4, 100),
            # 超过 28 天的旧视频不参与
            _video("23", "Bean Bag Chair", 29, 100),
        ]
        rows = social_radar.rising_keywords(videos)
        terms = {r["term"]: r for r in rows}
        self.assertIn("candle warmer lamp", terms)
        self.assertEqual(terms["candle warmer lamp"]["now"], 4)
        self.assertEqual(terms["candle warmer lamp"]["prev"], 0)
        self.assertGreaterEqual(terms["candle warmer lamp"]["lift"], 1.6)
        self.assertNotIn("amazon", terms)
        self.assertNotIn("bean bag chair", terms)
        self.assertNotIn("amazon home finds ideas", terms)
        self.assertIn("last minute", terms)
        self.assertNotIn("minute", terms)
        # 被 3 词词组覆盖的 2 词片段不重复列出
        self.assertNotIn("candle warmer", terms)
        self.assertNotIn("warmer lamp", terms)

    def test_collect_handles_single_query_failure(self):
        pages = {
            social_radar.search_url("q1"): _fake_page([
                _video("a1", "Mini Projector Review", 1, 500, "q1"),
                _video("a2", "Mini Projector Setup", 2, 600, "q1"),
                _video("a3", "Mini Projector Cheap", 4, 700, "q1"),
                _video("a4", "Mini Projector Setup Easy", 6, 800, "q1"),
            ]),
        }
        calls = []

        def fake_fetch(url):
            calls.append(url)
            if "q2" in url:
                raise RuntimeError("blocked")
            return pages[url]

        data = social_radar.collect(["q1", "q2"], fetcher=fake_fetch, sleep=0)
        self.assertEqual(len(calls), 2)
        self.assertEqual(data["stats"]["queries_ok"], 1)
        self.assertEqual(data["stats"]["videos_scanned"], 4)
        self.assertEqual(len(data["errors"]), 1)
        self.assertIn("blocked", data["errors"][0])
        terms = {k["term"] for k in data["keywords"]}
        self.assertIn("projector", terms)
        self.assertEqual(len(data["videos"]), 4)
        self.assertEqual(data["videos"][0]["views"], 800)

    def test_attach_writes_social_into_rising_payload(self):
        work = tempfile.mkdtemp()
        try:
            target = os.path.join(work, "workbench")
            os.makedirs(target)
            rising = {"schema_version": "1.0", "compared": True, "boards": [], "keywords": []}
            with open(os.path.join(target, "latest_rising_radar.json"), "w", encoding="utf-8") as fh:
                json.dump(rising, fh)
            page = _fake_page([
                _video("a1", "Cloud Couch Review", 1, 500, "amazon home finds"),
                _video("a2", "Cloud Couch Setup", 2, 600, "amazon home finds"),
                _video("a3", "Cloud Couch Cheap", 3, 700, "amazon home finds"),
                _video("a4", "Cloud Couch Cozy", 5, 800, "amazon home finds"),
            ])
            payload = dict(rising)
            social_radar.attach(target, payload, config={"enabled": True, "queries": ["amazon home finds"]},
                                fetcher=lambda url: page, sleep=0)
            with open(os.path.join(target, "latest_rising_radar.json"), encoding="utf-8") as fh:
                saved = json.load(fh)
            self.assertIn("social", saved)
            self.assertEqual(saved["social"]["source"], "youtube")
            terms = {k["term"] for k in saved["social"]["keywords"]}
            self.assertIn("cloud couch", terms)
            self.assertEqual(saved["compared"], True)
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def test_attach_skips_when_disabled(self):
        payload = {"schema_version": "1.0", "boards": [], "keywords": []}
        out = social_radar.attach(tempfile.gettempdir(), payload, config={"enabled": False})
        self.assertNotIn("social", out)


if __name__ == "__main__":
    unittest.main()
