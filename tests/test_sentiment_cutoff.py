"""Unit tests for Layer 3 rolling freshness cutoff & stale mention purging."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import sentiment_harvester
import storage


class TestSentimentFreshnessCutoff(unittest.TestCase):
    def test_is_within_cutoff_24_months(self) -> None:
        now = datetime(2026, 12, 9, 12, 0, 0, tzinfo=timezone.utc)
        self.assertTrue(sentiment_harvester.is_within_cutoff("2026-11-01T12:00:00Z", 24, now=now))
        self.assertTrue(sentiment_harvester.is_within_cutoff("2025-01-22T12:00:00Z", 24, now=now))
        self.assertTrue(sentiment_harvester.is_within_cutoff("2024-12-09T12:00:00Z", 24, now=now))
        # Older than 24 months -> rejected
        self.assertFalse(sentiment_harvester.is_within_cutoff("2024-12-01T12:00:00Z", 24, now=now))
        self.assertFalse(sentiment_harvester.is_within_cutoff("2023-07-07T12:00:00Z", 24, now=now))
        # Disabled cutoff (0) accepts historical posts
        self.assertTrue(sentiment_harvester.is_within_cutoff("2020-09-13T12:00:00Z", 0, now=now))

    def test_harvest_reddit_filters_stale_posts(self) -> None:
        inst = {
            "institution_id": "hull",
            "name": "University of Hull",
            "search_aliases": ["University of Hull", "Hull Uni"],
        }
        now_ts = datetime.now(timezone.utc).timestamp()
        stale_ts = datetime(2021, 5, 1, 12, 0, 0, tzinfo=timezone.utc).timestamp()
        fresh_ts = now_ts - (30 * 86400)  # 30 days ago

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "data": {
                "children": [
                    {
                        "data": {
                            "id": "oldpost1",
                            "title": "University of Hull Law experience 2021",
                            "selftext": "Old thread about University of Hull Law.",
                            "permalink": "/r/UniUK/comments/oldpost1/hull_law/",
                            "created_utc": stale_ts,
                            "score": 15,
                            "num_comments": 0,
                        }
                    },
                    {
                        "data": {
                            "id": "newpost1",
                            "title": "University of Hull Law accommodation & teaching",
                            "selftext": "Recent thread about University of Hull Law.",
                            "permalink": "/r/UniUK/comments/newpost1/hull_law_recent/",
                            "created_utc": fresh_ts,
                            "score": 20,
                            "num_comments": 0,
                        }
                    },
                ]
            }
        }

        with (
            patch.object(sentiment_harvester.requests, "get", return_value=mock_resp),
            patch.object(sentiment_harvester, "_save_cache"),
            patch.object(sentiment_harvester.time, "sleep"),
        ):
            res = sentiment_harvester.harvest_reddit_uniuk(
                inst, "Law", force_refresh=True, max_age_months=24
            )

        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["max_age_months"], 24)
        self.assertGreaterEqual(res["skipped_stale"], 1)
        ext_ids = [m["external_id"] for m in res["mentions"]]
        self.assertEqual(ext_ids, ["newpost1"])

    def test_save_sentiment_mentions_purges_expired_rows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.db"
            storage.init_db(db_path)
            storage.sync_config_to_db(
                {
                    "institutions": [
                        {"institution_id": "hull", "name": "University of Hull", "tier": "Baseline"}
                    ],
                    "courses": [],
                },
                db_path=db_path,
            )

            old_mentions = [
                {
                    "source_platform": "reddit",
                    "external_id": "stale_2022",
                    "query_scope": "institution_general",
                    "title": "Old 2022 post",
                    "excerpt": "Legacy discussion",
                    "url": "https://www.reddit.com/r/UniUK/comments/stale_2022/",
                    "published_at": "2022-04-01T12:00:00Z",
                    "upvotes": 10,
                    "comment_count": 5,
                }
            ]
            fresh_mentions = [
                {
                    "source_platform": "reddit",
                    "external_id": "fresh_2026",
                    "query_scope": "institution_general",
                    "title": "Fresh 2026 post",
                    "excerpt": "Current discussion",
                    "url": "https://www.reddit.com/r/UniUK/comments/fresh_2026/",
                    "published_at": "2026-09-29T12:00:00Z",
                    "upvotes": 14,
                    "comment_count": 9,
                }
            ]
            storage.save_sentiment_mentions("hull", "Law", old_mentions, db_path=db_path)
            storage.save_sentiment_mentions("hull", "Law", fresh_mentions, db_path=db_path)

            conn = storage.get_conn(db_path)
            rows = conn.execute(
                "SELECT external_id FROM fact_sentiment_mentions WHERE institution_id='hull' AND subject_area='Law'"
            ).fetchall()
            conn.close()
            self.assertEqual([r["external_id"] for r in rows], ["fresh_2026"])


if __name__ == "__main__":
    unittest.main()
