# -*- coding: utf-8 -*-
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import patch

import search_consumer_task as search


class FakeResponse:
    def __init__(self, content, url=""):
        self.content = content
        self.text = content.decode("utf-8", "replace") if isinstance(content, bytes) else str(content)
        self.url = url

    def raise_for_status(self):
        return None

    def json(self):
        return json.loads(self.content)


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.headers = {}

    def get(self, url, timeout=25, **kwargs):
        if not self.responses:
            raise AssertionError("Unexpected additional HTTP request")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item if isinstance(item, FakeResponse) else FakeResponse(item)


def rss(items):
    body = "".join(
        "<item><title>{}</title><link>{}</link><description>{}</description><pubDate>{}</pubDate></item>".format(*row)
        for row in items
    )
    return ("<?xml version='1.0'?><rss><channel>" + body + "</channel></rss>").encode()


class ConsumerSearchTests(unittest.TestCase):
    def test_google_html_parser_extracts_organic_results(self):
        response = FakeResponse(b'<html><a href="https://www.reddit.com/r/a"><h3>Bathroom vanity ideas</h3></a></html>')
        rows = search.parse_google_results(response)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["link"], "https://www.reddit.com/r/a")
        self.assertIn("Bathroom vanity", rows[0]["title"])

    def test_bing_html_parser_extracts_organic_results(self):
        response = FakeResponse(b'<html><li class="b_algo"><h2><a href="https://www.reddit.com/r/a">Bathroom vanity ideas</a></h2><div><p>Discussion about bathroom vanity storage</p></div></li></html>')
        rows = search.parse_search_results(response)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["link"], "https://www.reddit.com/r/a")
        self.assertIn("Bathroom vanity", rows[0]["title"])

    def test_youtube_search_page_extracts_recent_matching_videos(self):
        import json
        payload = {"contents": {"videoRenderer": {
            "videoId": "abc",
            "title": {"runs": [{"text": "Bathroom vanity makeover"}]},
            "publishedTimeText": {"simpleText": "2d ago"},
            "descriptionSnippet": {"runs": [{"text": "Bathroom vanity storage"}]}
        }}}
        page = ("var ytInitialData = " + json.dumps(payload) + ";").encode()
        rejected = {"wrong_platform_domain": 0, "irrelevant": 0, "duplicate": 0, "invalid": 0, "outside_period": 0}
        rows, stats = search.search_youtube(
            FakeSession([FakeResponse(page)]), "bathroom vanity",
            datetime.now(timezone.utc)-timedelta(days=30), rejected
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["platform"], "youtube")
        self.assertIn("youtube.com/watch", rows[0]["url"])


    def test_platform_host_validation_rejects_lookalike_domain(self):
        self.assertTrue(search.belongs_to_platform("https://www.reddit.com/r/test", ["reddit.com"]))
        self.assertTrue(search.belongs_to_platform("https://old.reddit.com/r/test", ["reddit.com"]))
        self.assertFalse(search.belongs_to_platform("https://reddit.com.example.org/r/test", ["reddit.com"]))
        self.assertFalse(search.belongs_to_platform("https://notreddit.com/r/test", ["reddit.com"]))

    def test_social_content_url_filter_rejects_marketplaces_and_storefronts(self):
        self.assertTrue(search.is_platform_content_url("reddit", "https://reddit.com/r/a/comments/123/post"))
        self.assertFalse(search.is_platform_content_url("reddit", "https://reddit.com/r/a/"))
        self.assertTrue(search.is_platform_content_url("facebook", "https://www.facebook.com/groups/123/posts/456"))
        self.assertFalse(search.is_platform_content_url("facebook", "https://www.facebook.com/marketplace/category/bathroom-vanities/"))
        self.assertTrue(search.is_platform_content_url("tiktok", "https://www.tiktok.com/@creator/video/123"))
        self.assertFalse(search.is_platform_content_url("tiktok", "https://shop.tiktok.com/us/k/bathroom-vanity"))
        self.assertTrue(search.is_platform_content_url("pinterest", "https://www.pinterest.com/pin/123/"))

    def test_bing_redirect_url_is_unwrapped_before_domain_check(self):
        import base64
        target = "https://www.reddit.com/r/homedecor/comments/abc/example"
        token = "a1" + base64.urlsafe_b64encode(target.encode()).decode().rstrip("=")
        wrapped = "https://www.bing.com/ck/a?u=" + token
        self.assertEqual(search.unwrap_search_url(wrapped), target)

    def test_bing_click_redirect_follows_final_platform_url(self):
        wrapped = "https://www.bing.com/ck/a?u=opaque"
        target = "https://www.reddit.com/r/bathroomvanity/comments/abc/post"
        session = FakeSession([FakeResponse(b"", url=target)])
        self.assertEqual(search.resolve_search_result_url(session, wrapped), target)

    def test_instagram_and_pinterest_domains_are_supported(self):
        self.assertTrue(search.belongs_to_platform("https://www.instagram.com/p/abc", search.DOMAINS["instagram"]))
        self.assertTrue(search.belongs_to_platform("https://www.pinterest.com/pin/123", search.DOMAINS["pinterest"]))

    def test_url_normalization_removes_tracking_and_fragments(self):
        self.assertEqual(
            search.normalize_url("http://www.reddit.com/r/a/?utm_source=x&b=2#top"),
            "https://reddit.com/r/a?b=2",
        )

    def test_relevance_uses_word_boundaries(self):
        self.assertTrue(search.is_relevant("wall hooks", "Best wall hooks", "for small spaces"))
        self.assertFalse(search.is_relevant("art", "party decoration ideas", ""))

    def test_keyword_signals_count_unique_evidence_not_repeated_mentions(self):
        rows = [
            {"record_id": "a", "platform": "reddit", "url": "https://reddit.com/a",
             "title": "Removable wall hooks", "raw_text": "Removable wall hooks are useful."},
            {"record_id": "b", "platform": "youtube", "url": "https://youtube.com/b",
             "title": "Removable wall hooks", "raw_text": "I use removable wall hooks."},
        ]
        signals = search.extract_keyword_signals(rows)
        target = next(x for x in signals if x["keyword"].casefold() == "removable wall hooks")
        self.assertEqual(target["evidence_count"], 2)
        self.assertEqual(target["count"], 2)
        self.assertEqual(target["platform_count"], 2)
        self.assertEqual(target["signal_strength"], "cross_platform_evidence")

    def test_search_platform_filters_domain_relevance_and_date(self):
        old = (datetime.now(timezone.utc) - timedelta(days=180)).strftime("%a, %d %b %Y %H:%M:%S GMT")
        recent = (datetime.now(timezone.utc) - timedelta(days=2)).strftime("%a, %d %b %Y %H:%M:%S GMT")
        xml = rss([
            ("Removable wall hooks for renters", "https://www.reddit.com/r/home/comments/a/removable-wall-hooks?utm_source=x", "A useful removable wall hooks discussion", recent),
            ("Removable wall hooks", "https://reddit.com.example.org/r/a", "Looks similar but wrong host", recent),
            ("Party art ideas", "https://reddit.com/r/home/comments/c/oldomments/b/irrelevant", "Irrelevant to the keyword", recent),
            ("Removable wall hooks old", "https://reddit.com/r/home/c", "Old result", old),
        ])
        rejected = {"wrong_platform_domain": 0, "irrelevant": 0, "duplicate": 0, "invalid": 0, "outside_period": 0}
        rows, stats = search.search_platform(
            FakeSession([xml] * 2), "reddit", ["reddit.com"], "removable wall hooks",
            datetime.now(timezone.utc)-timedelta(days=30), rejected
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(stats["candidate_count"], 4)
        self.assertEqual(rejected["wrong_platform_domain"], 1)
        self.assertEqual(rejected["outside_period"], 1)

    def test_run_writes_category_free_payload_and_cross_platform_signal_for_valid_results(self):
        recent = (datetime.now(timezone.utc) - timedelta(days=2)).strftime("%a, %d %b %Y %H:%M:%S GMT")
        reddit = rss([("Removable wall hooks for renters", "https://reddit.com/r/home/a", "Removable wall hooks help renters avoid wall damage", recent)])
        facebook = rss([])
        tiktok = rss([("Removable wall hooks test", "https://www.tiktok.com/@creator/video/1", "I tested removable wall hooks in my apartment", recent)])
        instagram = rss([])
        pinterest = rss([])
        youtube = rss([])
        youtu_be = rss([])
        reddit_rows = [
            {"platform": "reddit", "title": "Removable wall hooks for renters",
             "url": "https://www.reddit.com/r/home/a", "canonical_url": "https://reddit.com/r/home/a",
             "published_at": recent, "raw_text": "Removable wall hooks help renters avoid wall damage"},
            {"platform": "reddit", "title": "Removable wall hooks test",
             "url": "https://www.reddit.com/r/home/b", "canonical_url": "https://reddit.com/r/home/b",
             "published_at": recent, "raw_text": "I tested removable wall hooks in my apartment"},
        ]
        with tempfile.TemporaryDirectory() as root:
            old_cwd = os.getcwd()
            try:
                os.chdir(root)
                with patch.dict(os.environ, {"SEARCH_KEYWORD": "removable wall hooks", "SEARCH_PLATFORM": "all", "SEARCH_PERIOD_DAYS": "30", "SEARCH_TASK_ID": "67890"}, clear=False):
                    with patch.object(search.requests, "Session", return_value=FakeSession([])):
                        with patch.object(search.YouComMCPClient, "initialize", return_value=None):
                            with patch.object(search.YouComMCPClient, "search", return_value=([], {"candidate_count": 0, "errors": [], "request_samples": []})):
                                with patch.object(search, "search_reddit", return_value=(reddit_rows, {"candidate_count": 2, "errors": [], "rejected_samples": [], "request_samples": []})):
                                    with patch.object(search, "search_youtube", return_value=([], {"candidate_count": 0, "errors": [], "rejected_samples": [], "request_samples": []})):
                                        with patch.object(search, "search_platform", return_value=([], {"candidate_count": 0, "errors": [], "rejected_samples": [], "request_samples": []})):
                                            payload = search.run()
                self.assertEqual(payload["count"], 2)
                self.assertNotIn("category", payload)
                self.assertTrue(all("category" not in row for row in payload["items"]))
                signal = next(x for x in payload["keyword_signals"] if x["keyword"].casefold() == "removable wall hooks")
                self.assertEqual(signal["evidence_count"], 2)
                self.assertEqual(signal["signal_strength"], "repeated_evidence")
                self.assertEqual(signal["platform_count"], 1)
            finally:
                os.chdir(old_cwd)

    def test_run_writes_empty_current_task_and_keyword_file(self):
        empty = rss([])
        with tempfile.TemporaryDirectory() as root:
            old_cwd = os.getcwd()
            try:
                os.chdir(root)
                with patch.dict(os.environ, {"SEARCH_KEYWORD": "home decor", "SEARCH_PLATFORM": "all", "SEARCH_PERIOD_DAYS": "30", "SEARCH_TASK_ID": "12345"}, clear=False):
                    with patch.object(search.requests, "Session", return_value=FakeSession([empty] * 40)):
                        with patch.object(search.YouComMCPClient, "initialize", return_value=None):
                            with patch.object(search.YouComMCPClient, "search", return_value=([], {"candidate_count": 0, "errors": [], "request_samples": []})):
                                payload = search.run()
                self.assertEqual(payload["count"], 0)
                self.assertEqual(payload["task_id"], "12345")
                self.assertTrue(os.path.isfile("output/consumer/tasks/12345.json"))
                self.assertTrue(os.path.isfile("output/consumer/latest_task.json"))
                with open("output/workbench/latest_consumer_keywords.json", encoding="utf-8") as file:
                    self.assertEqual(json.load(file), [])
            finally:
                os.chdir(old_cwd)


if __name__ == "__main__":
    unittest.main()
