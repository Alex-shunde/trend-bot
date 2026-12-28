# -*- coding: utf-8 -*-
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import patch

import search_consumer_task as search

    # Relative YouTube timestamps are approximate, never exact publication dates.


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
        self.calls = []

    def get(self, url, timeout=25, **kwargs):
        self.calls.append(url)
        if not self.responses:
            raise AssertionError("Unexpected additional HTTP request")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item if isinstance(item, FakeResponse) else FakeResponse(item)

class FakeTavilySession:
    def __init__(self, body):
        self.body = body
        self.headers = {}
        self.calls = []

    def post(self, url, json=None, headers=None, timeout=35):
        self.calls.append({"url":url,"json":json,"headers":headers})
        return FakeResponse(self.body.encode("utf-8"))


def rss(items):
    body = "".join(
        "<item><title>{}</title><link>{}</link><description>{}</description><pubDate>{}</pubDate></item>".format(*row)
        for row in items
    )
    return ("<?xml version='1.0'?><rss><channel>" + body + "</channel></rss>").encode()


class ConsumerSearchTests(unittest.TestCase):
    def test_relative_youtube_age_parser(self):
        now = search.datetime(2026, 12, 16, 3, 0, tzinfo=search.timezone.utc)
        parsed = search.parse_relative_youtube_age("2 weeks ago", now=now)
        self.assertEqual(parsed, now - search.timedelta(days=14))
        self.assertIsNone(search.parse_relative_youtube_age("Published on Dec 12, 2026", now=now))

    def test_publication_precision_survives_unified_record_normalization(self):
        candidate = {"published_date_precision": "relative_estimate", "published_label": "3 days ago"}
        record = search.preserve_publication_precision(candidate, {"platform": "youtube"})
        self.assertEqual(record["published_date_precision"], "relative_estimate")
        self.assertEqual(record["published_label"], "3 days ago")
        empty = search.preserve_publication_precision({}, {"platform": "reddit"})
        self.assertNotIn("published_date_precision", empty)

    def test_relative_youtube_dates_never_become_exact(self):
        now = search.datetime(2026, 12, 16, 3, 0, tzinfo=search.timezone.utc)
        parsed, precision = search.parse_youtube_published_time("3 days ago", now=now)
        self.assertEqual(parsed, now - search.timedelta(days=3))
        self.assertEqual(precision, "relative_estimate")
        _, exact_precision = search.parse_youtube_published_time("2026-12-12T00:00:00Z", now=now)
        self.assertEqual(exact_precision, "exact")
        _, unknown_precision = search.parse_youtube_published_time("some time ago", now=now)
        self.assertEqual(unknown_precision, "unknown")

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
        self.assertEqual(rows[0]["source_provider"], "youtube_public_search_page")
        self.assertEqual(rows[0]["collection_mode"], "native_public_page")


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
        old = (datetime.now(timezone.utc) - timedelta(days=180)).isoformat()
        recent = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
        body = json.dumps({"results":[
            {"title":"Removable wall hooks for renters","url":"https://www.reddit.com/r/home/comments/a/removable-wall-hooks","content":"A useful removable wall hooks discussion","published_date":recent},
            {"title":"Removable wall hooks","url":"https://reddit.com.example.org/r/a","content":"Looks similar but wrong host","published_date":recent},
            {"title":"Party art ideas","url":"https://reddit.com/r/home/comments/b/irrelevant","content":"Irrelevant to the keyword","published_date":recent},
            {"title":"Removable wall hooks old","url":"https://reddit.com/r/home/comments/c/old","content":"Old result","published_date":old},
        ]})
        rejected = {"wrong_platform_domain":0,"irrelevant":0,"duplicate":0,"invalid":0,"outside_period":0}
        session = FakeTavilySession(body)
        cutoff = datetime.now(timezone.utc)-timedelta(days=30)
        with patch.dict(os.environ, {"TAVILY_API_KEY":"test-key"}, clear=False):
            rows, stats = search.search_platform(session, "reddit", ["reddit.com"],
                                                 "removable wall hooks", cutoff, rejected)
        self.assertEqual(len(rows),1)
        self.assertEqual(stats["candidate_count"],4)
        self.assertEqual(rows[0]["source_provider"],"tavily_public_index")
        self.assertEqual(rows[0]["published_date_precision"],"search_index_estimate")
        self.assertEqual(rejected["wrong_platform_domain"],1)
        self.assertEqual(rejected["outside_period"],1)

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

    def test_reddit_archive_keyword_mode_filters_and_builds_rows(self):
        import json
        recent = int((datetime.now(timezone.utc) - timedelta(days=2)).timestamp())
        payload = {"data": [
            {"id": "a1", "title": "Home decor ideas for a small entryway", "selftext": "Looking for home decor that fits tight spaces",
             "created_utc": recent, "score": 12, "num_comments": 4, "subreddit": "HomeDecorating", "author": "u1", "over_18": False},
            {"id": "a2", "title": "[Removed by Reddit]", "selftext": "", "created_utc": recent, "subreddit": "HomeDecorating"},
            {"id": "a3", "title": "Home decor sale", "selftext": "Home decor deals, use code SAVE", "created_utc": recent, "subreddit": "HomeDecorating"},
            {"id": "a4", "title": "Bathroom remodel question", "selftext": "Nothing about the query", "created_utc": recent, "subreddit": "HomeDecorating"},
            {"id": "a5", "title": "Home decor from last year", "selftext": "home decor", "created_utc": recent - 90 * 86400, "subreddit": "HomeDecorating"},
        ]}
        rejected = {"wrong_platform_domain": 0, "irrelevant": 0, "duplicate": 0, "invalid": 0, "outside_period": 0}
        cutoff = datetime.now(timezone.utc) - timedelta(days=30)
        session = FakeSession([FakeResponse(json.dumps(payload).encode())])
        with patch.object(search.time, "sleep", return_value=None):
            rows, stats = search.search_reddit_archive(session, "home decor", cutoff, rejected, subs=["HomeDecorating"])
        from urllib.parse import parse_qs, urlparse
        params = parse_qs(urlparse(session.calls[0]).query)
        self.assertNotIn("sort_type", params)
        self.assertEqual(params["after"][0], cutoff.strftime("%Y-%m-%dT%H:%M:%SZ"))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["platform"], "reddit")
        self.assertIn("/r/HomeDecorating/comments/a1/", rows[0]["url"])
        self.assertEqual(rows[0]["meta"]["source_provider"], "arctic_shift_archive")
        self.assertEqual(rows[0]["meta"]["likes"], 12)
        self.assertEqual(stats["per_subreddit"][0]["mode"], "keyword")
        self.assertGreaterEqual(rejected["promo_or_deal"], 1)
        self.assertGreaterEqual(rejected["invalid"], 1)
        self.assertGreaterEqual(rejected["outside_period"], 1)

    def test_reddit_archive_falls_back_to_newest_posts_when_rate_limited(self):
        import json
        import requests
        recent = int((datetime.now(timezone.utc) - timedelta(days=1)).timestamp())

        class RateLimited(FakeResponse):
            def raise_for_status(self):
                raise requests.HTTPError("422 Client Error", response=type("R", (), {"status_code": 422})())

        limited = RateLimited(json.dumps({"data": None, "error": "Timeout. Maybe slow down a bit"}).encode())
        newest = FakeResponse(json.dumps({"data": [
            {"id": "b1", "title": "Small home budget: how would you spend on decor?", "selftext": "",
             "created_utc": recent, "score": 3, "num_comments": 1, "subreddit": "DesignMyRoom", "author": "u2", "over_18": False},
            {"id": "b2", "title": "Unrelated couch colour", "selftext": "just showing my sofa",
             "created_utc": recent, "score": 1, "num_comments": 0, "subreddit": "DesignMyRoom", "author": "u3", "over_18": False},
        ]}).encode())
        rejected = {"wrong_platform_domain": 0, "irrelevant": 0, "duplicate": 0, "invalid": 0, "outside_period": 0}
        session = FakeSession([limited, limited, newest])
        cutoff = datetime.now(timezone.utc) - timedelta(days=30)
        with patch.object(search.time, "sleep", return_value=None):
            rows, stats = search.search_reddit_archive(session, "home decor", cutoff, rejected, subs=["DesignMyRoom"])
        from urllib.parse import parse_qs, urlparse
        fallback_params = parse_qs(urlparse(session.calls[2]).query)
        self.assertNotIn("after", fallback_params)
        self.assertNotIn("sort_type", fallback_params)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["title"], "Small home budget: how would you spend on decor?")
        self.assertEqual(stats["per_subreddit"][0]["mode"], "newest_fallback")
        self.assertEqual(stats["per_subreddit"][0]["rows"], 1)

    def test_run_writes_empty_current_task_and_keyword_file(self):
        empty = rss([])
        with tempfile.TemporaryDirectory() as root:
            old_cwd = os.getcwd()
            try:
                os.chdir(root)
                with patch.dict(os.environ, {"SEARCH_KEYWORD": "home decor", "SEARCH_PLATFORM": "all", "SEARCH_PERIOD_DAYS": "30", "SEARCH_TASK_ID": "12345"}, clear=False):
                    with patch.object(search.requests, "Session", return_value=FakeSession([empty] * 120)):
                        with patch.object(search.YouComMCPClient, "initialize", return_value=None):
                            with patch.object(search.YouComMCPClient, "search", return_value=([], {"candidate_count": 0, "errors": [], "request_samples": []})):
                                with patch.object(search.suggest_channel, "collect", return_value={"keyword": "home decor", "count": 0, "terms": [], "providers": []}):
                                    payload = search.run()
                self.assertEqual(payload["count"], 0)
                self.assertEqual(payload["task_id"], "12345")
                self.assertTrue(os.path.isfile("output/consumer/tasks/12345.json"))
                self.assertTrue(os.path.isfile("output/consumer/latest_task.json"))
                self.assertTrue(os.path.isfile("output/workbench/latest_search_demand.json"))
                with open("output/workbench/latest_consumer_keywords.json", encoding="utf-8") as file:
                    self.assertEqual(json.load(file), [])
            finally:
                os.chdir(old_cwd)


AMAZON_BODY = json.dumps({"suggestions": [{"value": "home decor"},
                                          {"value": "home decor wall art"}]})
EBAY_BODY = '/**/vjo.darwin.domain.finding.autofill.AutoFill._do(' + json.dumps(
    {"prefix": "home decor", "res": {"sug": ["home decor wall art", "home decor items."]}}) + ')'
BING_BODY = json.dumps(["home decor", ["home decor items", "home decor living room"]])


class StatusResponse(FakeResponse):
    def __init__(self, content, status=200):
        super().__init__(content)
        self.status_code = status


class UrlSession:
    """按 URL 关键字回固定报文，并记录被请求过的 URL。

    routes 的值可以是：字符串/bytes（固定报文）、Exception（抛出）、
    或者 list（按顺序逐次返回，用来模拟先 204 后 200 这种重试场景）。
    """

    def __init__(self, routes, headers=None):
        self.routes = routes
        self.headers = headers or {}
        self.calls = []

    def get(self, url, timeout=25, **kwargs):
        self.calls.append(url)
        for needle, body in self.routes.items():
            if needle in url:
                if isinstance(body, list):
                    body = body.pop(0) if len(body) > 1 else body[0]
                if isinstance(body, Exception):
                    raise body
                if isinstance(body, StatusResponse):
                    return body
                return FakeResponse(body.encode() if isinstance(body, str) else body)
        raise AssertionError("unrouted url: " + url)


class SuggestChannelTests(unittest.TestCase):
    def setUp(self):
        from trendbot import suggest
        self.suggest = suggest

    def test_parsers_handle_each_provider_shape(self):
        s = self.suggest
        self.assertEqual(s.parse_amazon(AMAZON_BODY), ["home decor", "home decor wall art"])
        # eBay 的回调包装 + 结尾句点都要被清掉
        self.assertEqual(s.parse_ebay(EBAY_BODY), ["home decor wall art", "home decor items"])
        self.assertEqual(s.parse_bing(BING_BODY), ["home decor items", "home decor living room"])
        self.assertEqual(s.parse_amazon("not json"), [])
        self.assertEqual(s.parse_ebay(""), [])
        self.assertEqual(s.parse_bing("[1,2,3]"), [])

    def test_collect_counts_cross_platform_terms_and_drops_seed(self):
        session = UrlSession({
            "completion.amazon.com": AMAZON_BODY,
            "autosug.ebay.com": EBAY_BODY,
            "api.bing.com": BING_BODY,
        })
        with patch("trendbot.suggest.time.sleep", return_value=None):
            result = self.suggest.collect(session, "home decor", expand=False)
        terms = {item["term"]: item for item in result["terms"]}
        self.assertNotIn("home decor", terms)            # 种子词本身不算发现
        self.assertEqual(terms["home decor wall art"]["provider_count"], 2)
        self.assertEqual(terms["home decor wall art"]["providers"], ["amazon", "ebay"])
        self.assertEqual(terms["home decor items"]["provider_count"], 2)
        self.assertEqual(terms["home decor items"]["term"], "home decor items")  # 句点已清
        self.assertEqual(result["cross_platform_count"], 2)
        self.assertTrue(all(p["status"] == "成功" for p in result["providers"]))
        self.assertEqual(len(session.calls), 3)

    def test_collect_expands_next_word_long_tail_and_letters(self):
        session = UrlSession({
            "completion.amazon.com": AMAZON_BODY,
            "autosug.ebay.com": EBAY_BODY,
            "api.bing.com": BING_BODY,
        })
        with patch("trendbot.suggest.time.sleep", return_value=None):
            result = self.suggest.collect(session, "home decor", expand=True, letters="s")
        depths = [p["depth"] for p in result["providers"]]
        self.assertEqual(depths.count("base"), 3)
        self.assertEqual(depths.count("next_word"), 1)
        self.assertEqual(depths.count("long_tail"), 1)   # base 里除种子外只剩 1 个词
        self.assertEqual(depths.count("letter"), 2)      # eBay + Bing 各 1 次
        self.assertEqual(len(session.calls), 7)
        self.assertTrue(any("home+decor+s" in url or "home%20decor+s" in url for url in session.calls))

    def test_collect_reports_provider_failure_without_raising(self):
        session = UrlSession({
            "completion.amazon.com": RuntimeError("boom"),
            "autosug.ebay.com": EBAY_BODY,
            "api.bing.com": "not-json",
        })
        with patch("trendbot.suggest.time.sleep", return_value=None):
            result = self.suggest.collect(session, "home decor", expand=False)
        statuses = {p["key"]: p["status"] for p in result["providers"]}
        self.assertEqual(statuses, {"amazon": "失败", "ebay": "成功", "bing": "失败"})
        self.assertTrue(any(p["error"] for p in result["providers"] if p["key"] == "amazon"))
        self.assertTrue(result["terms"])  # 单个通道挂掉不影响其他通道出词

    def test_collect_retries_bing_on_204_empty_response(self):
        # GitHub Actions 的 Azure 出口上 Bing 偶发 204 空体，代码要再试一次
        session = UrlSession({
            "completion.amazon.com": AMAZON_BODY,
            "autosug.ebay.com": EBAY_BODY,
            "api.bing.com": [StatusResponse(b"", status=204), BING_BODY],
        })
        with patch("trendbot.suggest.time.sleep", return_value=None):
            result = self.suggest.collect(session, "home decor", expand=False)
        bing = [p for p in result["providers"] if p["key"] == "bing"]
        self.assertEqual(len(bing), 1)
        self.assertEqual(bing[0]["status"], "成功")
        self.assertEqual(bing[0]["count"], 2)
        self.assertEqual(sum(1 for url in session.calls if "api.bing.com" in url), 2)
        terms = {item["term"]: item for item in result["terms"]}
        self.assertEqual(terms["home decor living room"]["providers"], ["bing"])

    def test_collect_does_not_retry_on_404(self):
        session = UrlSession({
            "completion.amazon.com": AMAZON_BODY,
            "autosug.ebay.com": EBAY_BODY,
            "api.bing.com": StatusResponse(b"", status=404),
        })
        with patch("trendbot.suggest.time.sleep", return_value=None):
            self.suggest.collect(session, "home decor", expand=False)
        self.assertEqual(sum(1 for url in session.calls if "api.bing.com" in url), 1)


if __name__ == "__main__":
    unittest.main()


class GoogleTrendsAutocompleteTests(unittest.TestCase):
    def test_google_trends_parser_handles_anti_xssi_and_topics(self):
        from trendbot import suggest
        payload = {"default": {
            "queries": [{"query": "small bathroom storage"}, {"query": "bathroom vanity ideas"}],
            "topics": [{"title": "Bathroom"}],
        }}
        body = ")]}'\n" + json.dumps(payload)
        self.assertEqual(
            suggest.parse_google_trends(body),
            ["small bathroom storage", "bathroom vanity ideas"],
        )
        self.assertEqual(suggest.parse_google_trends_topics(body), ["Bathroom"])

    def test_google_trends_collector_is_free_and_non_fatal(self):
        from trendbot import suggest
        payload = {"default": {"queries": [{"query": "bathroom vanity ideas"}], "topics": []}}
        session = FakeSession([FakeResponse(b")]}'\n" + json.dumps(payload).encode())])
        terms, provider = suggest.collect_google_trends(session, "bathroom vanity")
        self.assertEqual(terms, ["bathroom vanity ideas"])
        self.assertEqual(provider["status"], "成功")
        self.assertEqual(provider["key"], "google_trends")
        self.assertEqual(provider["topic_count"], 0)
        self.assertIn("trends.google.com/trends/api/autocomplete/", session.calls[0])

    def test_google_trends_failure_returns_status_instead_of_raising(self):
        from trendbot import suggest
        terms, provider = suggest.collect_google_trends(FakeSession([RuntimeError("blocked")]), "bathroom")
        self.assertEqual(terms, [])
        self.assertEqual(provider["status"], "失败")
        self.assertIn("blocked", provider["error"])
