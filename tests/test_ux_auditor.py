"""
Unit tests for Objective Page UX & Visual Polish Auditor (ux_auditor.py)
and fact_ux_visual_audit persistence / Fabric Parquet / dashboard JSON export.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import storage
import ux_auditor


class TestUxAuditorScoring(unittest.TestCase):
    def test_flesch_reading_ease_distinguishes_plain_vs_dense_prose(self) -> None:
        plain = (
            "You will study business with real local companies. You work in small teams on live briefs. "
            "There are no formal exams on this course. Instead you build a clear portfolio of real work. "
            "Our tutors support you every week so you grow your skills and prepare for a strong career."
        )
        dense = (
            "Interdisciplinary epistemological conceptualisations surrounding macroeconomic institutional "
            "governance necessitate multidimensional methodological operationalisation throughout "
            "contemporary organisational frameworks and internationalised regulatory jurisdictions. "
            "Undergraduate participants systematically contextualise econometric indeterminacies "
            "whilst evaluating jurisprudential accountability mechanisms across multinational enterprises."
        )
        f_plain = ux_auditor.compute_flesch_reading_ease(plain)
        f_dense = ux_auditor.compute_flesch_reading_ease(dense)
        self.assertIsNotNone(f_plain)
        self.assertIsNotNone(f_dense)
        self.assertGreater(f_plain, f_dense + 25.0)

    def test_deterministic_ux_score_rewards_complete_modern_page_over_bare_broken_page(self) -> None:
        modern_dom = {
            "assurl_anchor_broken": 0,
            "broken_images_count": 0,
            "console_errors_count": 0,
            "avg_paragraph_words": 28.0,
            "long_paragraphs_count": 0,
            "flesch_reading_ease": 58.0,
            "heading_count": 16,
            "word_count": 1800,
            "mobile_h1_above_fold": 1,
            "mobile_cta_above_fold": 1,
            "mobile_hero_img_above_fold": 1,
            "floating_overlays_count": 1,
            "content_images_count": 12,
            "video_embeds_count": 2,
        }
        modern_snap = {
            "entry_requirements": "112 UCAS points",
            "fees_home": "£9,535",
            "fees_international": "£17,500",
            "modules_yr1": "Mod A, Mod B",
            "assessments": "Exam-free Authentic Business Learning",
            "accreditations": "AACSB, CMI",
            "employability_outcomes": "95% in work or study",
            "talking_heads_count": 2,
        }
        modern_du = {"evidence_level": "Course-Specific Qualitative"}

        bare_dom = {
            "assurl_anchor_broken": 1,  # Dead #CourseHowYouAreAssessed link!
            "broken_images_count": 2,
            "console_errors_count": 4,
            "avg_paragraph_words": 72.0,
            "long_paragraphs_count": 10,
            "flesch_reading_ease": 31.0,
            "heading_count": 2,
            "word_count": 2500,
            "mobile_h1_above_fold": 1,
            "mobile_cta_above_fold": 0,
            "mobile_hero_img_above_fold": 0,
            "floating_overlays_count": 4,
            "content_images_count": 1,
            "video_embeds_count": 0,
        }
        bare_snap = {
            "entry_requirements": "104 UCAS points",
            "fees_home": "£9,535",
            "modules_yr1": "Mod A",
            "assessments": "Not stated on page",
            "talking_heads_count": 0,
        }
        bare_du = {"evidence_level": "No Results Found"}

        s_mod = ux_auditor.compute_deterministic_ux_score(modern_dom, modern_snap, modern_du)
        s_bare = ux_auditor.compute_deterministic_ux_score(bare_dom, bare_snap, bare_du)
        self.assertGreaterEqual(s_mod["deterministic_ux_score"], 90)
        self.assertLessEqual(s_bare["deterministic_ux_score"], 35)
        self.assertGreater(s_mod["cma_completeness_score"], s_bare["cma_completeness_score"])
        self.assertGreater(s_mod["tech_hygiene_score"], s_bare["tech_hygiene_score"])

    def test_combine_overall_ux_score_weighting(self) -> None:
        self.assertEqual(ux_auditor.combine_overall_ux_score(80, 60, 50, 90), 71)
        self.assertEqual(ux_auditor.combine_overall_ux_score(80, 60, None, None), 71)
        self.assertEqual(ux_auditor.combine_overall_ux_score(80, None, None, None), 80)
        self.assertIsNone(ux_auditor.combine_overall_ux_score(None, None, None, None))


class TestStorageUxVisualAudit(unittest.TestCase):
    def test_save_and_export_ux_visual_audit(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            db_path = tmp / "test.db"
            fabric_dir = tmp / "fabric"
            dash_json = tmp / "data.json"

            storage.init_db(db_path=db_path)
            cfg = {
                "institutions": [
                    {"institution_id": "hull", "name": "University of Hull", "ukprn": "10007149", "is_hull": True}
                ],
                "courses": [
                    {
                        "course_key": "hull-bm-ug",
                        "institution_id": "hull",
                        "subject_area": "Business Management",
                        "course_title": "BA (Hons) Business Management",
                        "url": "https://www.hull.ac.uk/study/bm",
                    }
                ],
            }
            storage.sync_config_to_db(cfg, db_path=db_path)
            storage.save_ux_visual_audit(
                {
                    "course_key": "hull-bm-ug",
                    "institution_id": "hull",
                    "subject_area": "Business Management",
                    "source_url": "https://www.hull.ac.uk/study/bm",
                    "ux_status": "ok",
                    "http_status": 200,
                    "desktop_screenshot_rel": "screenshots/hull-bm-ug_desktop.jpg",
                    "mobile_screenshot_rel": "screenshots/hull-bm-ug_mobile.jpg",
                    "deterministic_ux_score": 84,
                    "visual_ux_score": 80,
                    "overall_ux_score": 79,
                    "cma_completeness_score": 23.0,
                    "tech_hygiene_score": 15.0,
                    "scannability_score": 16.0,
                    "mobile_fold_score": 16.0,
                    "media_proof_score": 14.0,
                    "rubric_modernity": 4,
                    "rubric_above_fold": 4,
                    "rubric_scannability": 4,
                    "rubric_clutter": 4,
                    "rubric_trust": 4,
                    "visual_verdict": "Modern & Scannable Hero",
                    "console_errors_count": 1,
                    "console_errors_json": json.dumps(
                        [
                            {
                                "text": "HTTP 404 failed resource",
                                "url": "https://www.hull.ac.uk/study/undergraduate/courses/site-elements/fonts/signifier/signifier-regular.woff2",
                                "status": 404,
                                "is_first_party": True,
                            }
                        ]
                    ),
                    "broken_images_json": json.dumps([{"src": "https://www.hull.ac.uk/img/missing.jpg", "alt": "Hero"}]),
                    "missing_du_anchors_json": json.dumps(["study", "future"]),
                    "missing_flag": 0,
                    "missing_reason": "",
                },
                db_path=db_path,
            )

            fx = storage.export_fabric_star_schema(export_dir=fabric_dir, db_path=db_path)
            names = [t["table"] for t in fx["tables"]]
            self.assertIn("fact_ux_visual_audit", names)
            self.assertEqual(len(names), 26)

            storage.export_dashboard_json(fabric_summary=fx, output_path=dash_json, db_path=db_path)
            payload = json.loads(dash_json.read_text(encoding="utf-8"))
            self.assertEqual(len(payload["latest_ux_visual_audit"]), 1)
            row = payload["latest_ux_visual_audit"][0]
            self.assertEqual(row["overall_ux_score"], 79)
            errs = json.loads(row["console_errors_json"])
            self.assertEqual(len(errs), 1)
            self.assertEqual(errs[0]["status"], 404)
            self.assertTrue(errs[0]["is_first_party"])
            self.assertEqual(json.loads(row["missing_du_anchors_json"]), ["study", "future"])
            self.assertEqual(len(json.loads(row["broken_images_json"])), 1)

    def test_alter_table_migration_adds_ux_diagnostic_json_columns(self) -> None:
        import sqlite3

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "legacy.db"
            conn = sqlite3.connect(db_path)
            conn.execute(
                """
                CREATE TABLE fact_ux_visual_audit (
                    ux_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    snapshot_date TEXT NOT NULL,
                    course_key TEXT NOT NULL,
                    institution_id TEXT NOT NULL,
                    subject_area TEXT NOT NULL
                )
                """
            )
            conn.commit()
            conn.close()

            storage.init_db(db_path=db_path)
            conn = sqlite3.connect(db_path)
            cols = {c[1] for c in conn.execute("PRAGMA table_info(fact_ux_visual_audit)").fetchall()}
            conn.close()
            self.assertIn("console_errors_json", cols)
            self.assertIn("broken_images_json", cols)
            self.assertIn("missing_du_anchors_json", cols)

    def test_dim_courses_study_level_migration_and_sync(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            db_path = tmp / "pg_test.db"
            dash_json = tmp / "data.json"
            storage.init_db(db_path=db_path)
            cfg = {
                "institutions": [
                    {"institution_id": "hull", "name": "University of Hull", "ukprn": "10007149", "is_hull": True}
                ],
                "courses": [
                    {
                        "course_key": "hull-bm-ug",
                        "institution_id": "hull",
                        "subject_area": "Business Management",
                        "course_title": "BA (Hons) Business Management",
                        "url": "https://www.hull.ac.uk/study/bm",
                    },
                    {
                        "course_key": "hull-bm-pg",
                        "institution_id": "hull",
                        "subject_area": "Business Management",
                        "study_level": "PG",
                        "course_title": "MSc Business Management",
                        "url": "https://www.hull.ac.uk/study/postgraduate-taught/courses/business-management-msc",
                    },
                ],
            }
            storage.sync_config_to_db(cfg, db_path=db_path)
            storage.export_dashboard_json(output_path=dash_json, db_path=db_path)
            payload = json.loads(dash_json.read_text(encoding="utf-8"))
            by_key = {c["course_key"]: c for c in payload["courses"]}
            self.assertEqual(by_key["hull-bm-ug"]["study_level"], "UG")
            self.assertEqual(by_key["hull-bm-pg"]["study_level"], "PG")


if __name__ == "__main__":
    unittest.main()
