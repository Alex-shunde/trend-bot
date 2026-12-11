# -*- coding: utf-8 -*-
import csv
import os
import tempfile
import unittest
from trendbot.consumer import load_inbox, process


class ConsumerIntakeTests(unittest.TestCase):
    def test_normalize_dedupe_and_signals(self):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "data"))
            path = os.path.join(root, "data", "consumer_inbox.csv")
            data = [
                ["reddit", "Home", "comment", "A", "https://reddit.com/a", "2026-12-10",
                 "I hate that the hooks keep falling off. I need a better option.", "removable wall hooks", "", "", ""],
                ["reddit", "Home", "comment", "A", "https://reddit.com/a", "2026-12-10",
                 "I hate that the hooks keep falling off. I need a better option.", "", "", "", ""],
                ["youtube", "Decor", "post", "B", "https://youtube.com/b", "2026-12-09",
                 "A neutral product review.", "", "", "", ""],
            ]
            with open(path, "w", encoding="utf-8", newline="") as fh:
                writer = csv.writer(fh)
                writer.writerow(["platform", "category", "content_type", "title", "url",
                                 "published_at", "raw_text", "candidate_keywords", "views", "likes", "collected_at"])
                writer.writerows(data)
            rows, status = load_inbox(path)
            self.assertEqual(len(rows), 2)
            self.assertIn("pain_or_frustration", rows[0]["signal_flags"])
            self.assertIn("explicit_need", rows[0]["signal_flags"])
            self.assertEqual(status["status"], "成功")

    def test_empty_inbox_still_writes_outputs(self):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "data"))
            with open(os.path.join(root, "data", "consumer_inbox.csv"), "w",
                      encoding="utf-8") as fh:
                fh.write("platform,category,content_type,title,url,published_at,raw_text,candidate_keywords,views,likes,collected_at\n")
            summary, _ = process(root, os.path.join(root, "output"))
            self.assertEqual(summary["count"], 0)
            self.assertTrue(os.path.isfile(os.path.join(root, "output", "consumer",
                                                        "weekly_opportunity_prompt.md")))\n            self.assertTrue(os.path.isfile(os.path.join(root, "output", "workbench",\n                                                        "latest_consumer_keywords.json")))


if __name__ == "__main__":
    unittest.main()
