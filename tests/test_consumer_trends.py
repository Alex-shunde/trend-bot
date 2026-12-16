# -*- coding: utf-8 -*-
import json, os, tempfile, unittest
from datetime import datetime, timedelta, timezone
from trendbot.consumer_trends import clean_keyword_signals, build_snapshot, build_trend_payload, persist_trend_payload
class ConsumerTrendTests(unittest.TestCase):
    def test_retailer_brand_and_filler_phrases_are_filtered(self):
        rows=[
            {"record_id":"1","platform":"youtube","title":"Home Decorators Collection Glacier Bay vanity",
             "raw_text":"The Home Depot and Lowe's brands appear in this review."},
            {"record_id":"2","platform":"reddit","title":"Bathroom vanity storage ideas",
             "raw_text":"Need help finding narrow bathroom vanity storage with brass fixtures."},
            {"record_id":"3","platform":"reddit","title":"Bathroom vanity storage ideas for small bathrooms",
             "raw_text":"Narrow bathroom vanity storage helps keep the small bathroom organized."},
            {"record_id":"4","platform":"reddit","title":"I feel like my bathroom is not cohesive",
             "raw_text":"I feel like the bathroom needs more storage, can anyone suggest ideas?"},
        ]
        terms={x["keyword"] for x in clean_keyword_signals(rows,"bathroom vanity")}
        self.assertNotIn("home depot",terms)
        self.assertNotIn("glacier bay",terms)
        self.assertNotIn("home decorators collection",terms)
        self.assertNotIn("need help",terms)
        self.assertNotIn("feel like",terms)
        self.assertIn("bathroom vanity storage",terms)

    def test_noise_filter_keeps_product_terms(self):
        rows=[{"record_id":"1","platform":"reddit","title":"Looking for bathroom vanity storage","raw_text":"Need a narrow bathroom vanity with more storage."},{"record_id":"2","platform":"youtube","title":"Bathroom vanity storage ideas","raw_text":"Narrow vanity storage for small bathrooms."}]
        terms={x["keyword"] for x in clean_keyword_signals(rows,"bathroom vanity")}
        self.assertIn("bathroom vanity",terms);self.assertTrue(any("storage" in x for x in terms))
        self.assertFalse(any(x in terms for x in ("a lot","into a","the room","want to","s bathroom")))
    def test_search_suggestion_terms_are_trended_across_snapshots(self):
        now=datetime(2026,12,16,3,0,tzinfo=timezone.utc); old_at=now-timedelta(days=1)
        old={"task_id":"old","keyword":"bathroom vanity","period_days":30,"generated_at":old_at.isoformat(),"sources":[],"items":[],
             "search_demand":{"generated_at":old_at.isoformat(),"count":1,"cross_platform_count":1,"terms":[
                 {"term":"bathroom vanity with sink","providers":["amazon"],"provider_count":1,"rank":6,"best_rank":2}]}}
        cur={"task_id":"new","keyword":"bathroom vanity","period_days":30,"generated_at":now.isoformat(),"sources":[],"items":[],
             "search_demand":{"generated_at":now.isoformat(),"count":1,"cross_platform_count":2,"terms":[
                 {"term":"bathroom vanity with sink","providers":["amazon","ebay"],"provider_count":2,"rank":2,"best_rank":1}]}}
        trend=build_trend_payload(cur,[build_snapshot(old)])
        self.assertTrue(trend["search_keyword_trends"]["available"])
        term=trend["search_keyword_trends"]["terms"][0]
        self.assertEqual(term["rank_change"],4)
        self.assertEqual(term["provider_change"],1)

    def test_snapshot_separates_fresh_cached_and_undated(self):
        now=datetime.now(timezone.utc);p={"task_id":"1","keyword":"bathroom vanity","period_days":30,"generated_at":now.isoformat(),"sources":[{"source":"reddit","status":"partial","count":3}],"items":[{"platform":"reddit","published_at":(now-timedelta(days=2)).isoformat(),"quality_flags":[]},{"platform":"reddit","published_at":(now-timedelta(days=1)).isoformat(),"quality_flags":["cached_result"]},{"platform":"reddit","published_at":"","quality_flags":[]}]}
        s=build_snapshot(p);self.assertEqual((s["live_items"],s["cached_items"],s["undated_items"]),(2,1,1))
        self.assertEqual(s["windows"]["7"]["verified_live_count"],1);self.assertEqual(s["windows"]["7"]["cached_count"],1);self.assertFalse(s["windows"]["90"]["available"])
    def test_relative_publish_date_is_estimated_and_not_exact_growth(self):
        now=datetime.now(timezone.utc)
        payload={"task_id":"est","keyword":"bathroom vanity","period_days":30,"generated_at":now.isoformat(),
                 "sources":[{"source":"youtube","status":"部分结果","count":1}],
                 "items":[{"platform":"youtube","published_at":(now-timedelta(days=2)).isoformat(),
                           "published_date_precision":"relative_estimate","quality_flags":[]}]}
        snap=build_snapshot(payload)
        self.assertEqual(snap["dated_items"],0)
        self.assertEqual(snap["estimated_dated_items"],1)
        self.assertEqual(snap["windows"]["7"]["verified_live_count"],0)
        self.assertEqual(snap["windows"]["7"]["estimated_live_count"],1)
        self.assertEqual(snap["date_policy_version"],"exact_only_v2")

    def test_lifecycle_needs_three_days_over_fourteen_days(self):
        now=datetime.now(timezone.utc);p={"task_id":"3","keyword":"gallery wall","period_days":30,"generated_at":now.isoformat(),"sources":[],"items":[]};old=now-timedelta(days=20)
        h=[{"task_id":"2","keyword_key":"gallery wall","period_days":30,"date":old.date().isoformat(),"generated_at":old.isoformat(),"windows":{"30":{"verified_live_count":1}}}]
        t=build_trend_payload(p,h);self.assertFalse(t["lifecycle"]["available"]);self.assertFalse(t["seasonality"]["available"])
    def test_persist_writes_snapshot_and_latest(self):
        now=datetime.now(timezone.utc);p={"task_id":"9","keyword":"bathroom vanity","period_days":30,"generated_at":now.isoformat(),"sources":[],"items":[],"keyword_signals":[]}
        with tempfile.TemporaryDirectory() as root:
            persist_trend_payload(p,root);latest=os.path.join(root,"output","workbench","latest_consumer_trends.json");history=os.path.join(root,"output","consumer","trend_history","bathroom-vanity.json")
            self.assertTrue(os.path.isfile(latest));self.assertTrue(os.path.isfile(history))
            with open(latest,encoding="utf-8") as f:self.assertEqual(json.load(f)["task_id"],"9")
if __name__=="__main__":unittest.main()
