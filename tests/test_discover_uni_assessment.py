"""
Unit tests for Universal Accordion & Hydration Decoder (harvester.py),
Discover Uni Statutory Profile & Assessment Methods Ingester (discover_uni_ingester.py),
and fact_discover_uni_assessment persistence/exports (storage.py).
"""

from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path

import discover_uni_ingester
import harvester
import storage


class TestUniversalAccordionDecoder(unittest.TestCase):
    def test_detects_all_major_accordion_frameworks(self) -> None:
        html = """
        <html><body>
          <div data-radix-collection-item data-state="closed"></div>
          <button aria-expanded="false" aria-controls="panel-1" data-bs-toggle="collapse">Assessments</button>
          <div id="panel-1" class="collapse">Hidden bootstrap panel</div>
          <details><summary>Modules</summary><p>Essay and exam</p></details>
          <div class="accordion-item">Custom</div>
          <script id="__NEXT_DATA__" type="application/json">{"props":{"pageProps":{"assessment":"100% coursework"}}}</script>
          <script>window.__reactRouterContext.streamController.enqueue("hello");</script>
        </body></html>
        """
        detected = harvester.detect_accordion_types(html)
        for expected in (
            "Radix UI",
            "Remix/React-Router Stream",
            "Next.js (__NEXT_DATA__)",
            "Bootstrap Collapse",
            "HTML <details>",
            "ARIA Accordion",
            "Custom Accordion",
        ):
            self.assertIn(expected, detected)

    def test_recovers_hidden_remix_radix_and_bootstrap_assessment_copy(self) -> None:
        remix_payload = json.dumps(
            [
                "You don't do exams at work, so why do them at university? "
                "As the birthplace of Authentic Business Learning, assessment is via live projects, coursework and presentations."
            ]
        )
        # Double-encoded JSON string literal inside streamController.enqueue("...")
        encoded_literal = json.dumps(remix_payload)
        html = f"""
        <html><head><title>BA Business Management</title></head><body>
          <h1>BA (Hons) Business Management</h1>
          <div data-state="closed" hidden=""></div>
          <div class="collapse">
            Assessment methods include business reports, consultancy pitches and reflective portfolios across all three years.
          </div>
          <script>window.__reactRouterContext.streamController.enqueue({encoded_literal});</script>
        </body></html>
        """
        t0 = time.time()
        parsed = harvester.parse_html_signals(html, "https://www.hull.ac.uk/test")
        elapsed = time.time() - t0
        self.assertLess(elapsed, 2.0)
        self.assertIn("Radix UI", parsed["accordion_types"])
        self.assertIn("Remix/React-Router Stream", parsed["accordion_types"])
        self.assertGreaterEqual(parsed["hidden_snippets_count"], 1)
        self.assertIn("Authentic Business Learning", parsed["clean_text"])
        self.assertIn("business reports, consultancy pitches", parsed["clean_text"])


class TestDiscoverUniParser(unittest.TestCase):
    def test_parses_statutory_metrics_and_ignores_national_salary_block(self) -> None:
        sample_html = """
        <html><body>
          <h1>BA (Hons) Business Management</h1>
          <a href="https://www.hull.ac.uk/study/bm#study">How the course is assessed</a>
          <a href="https://www.hull.ac.uk/study/bm">Course page</a>
          <a href="https://www.hull.ac.uk/study/bm#future">Employment information</a>
          <section>
            <h2>The teaching on my course</h2>
            <p>92% were positive about the teaching on the course.</p>
          </section>
          <section>
            <h2>Assessment and feedback</h2>
            <p>89% were positive about assessment and feedback on the course.</p>
          </section>
          <div data-label="entry-a_level" data-value="25"></div>
          <div data-label="entry-other_higher_qualifications" data-value="55"></div>
          <div data-label="entry-access_course" data-value="5"></div>
          <div data-label="entry-foundation_course" data-value="5"></div>
          <div data-label="entry-other" data-value="10"></div>
          <div data-label="after-one-year-still_on_course" data-value="72"></div>
          <div data-label="after-one-year-completed_course" data-value="19"></div>
          <div data-label="employment-after-course-now_working" data-value="78"></div>
          <div data-label="employment-after-course-study_and_working" data-value="7"></div>
          <section>
            <h2>Professional accreditation</h2>
            <h3>Chartered Management Institute (CMI)</h3>
          </section>
          <section>
            <h2>Earnings after the course</h2>
            <h3>After 15 months</h3><h2>£27,000</h2>
            <h3>After 3 years</h3><h2>£21,500</h2>
            <h3>After 5 years</h3><h2>£28,500</h2>
            <h2>View for all full-time Management studies graduates in:</h2>
            <h3>After 15 months</h3><h2>£30,000</h2>
            <h3>After 3 years</h3><h2>£27,000</h2>
            <h3>After 5 years</h3><h2>£34,500</h2>
          </section>
          <section>
            <h3>65% In highly skilled work</h3>
            <h3>75% Usefulness</h3>
            <h3>85% Meaningfulness</h3>
            <h3>70% Future</h3>
          </section>
        </body></html>
        """
        rec = discover_uni_ingester.parse_discover_uni_course_html(
            sample_html, "https://www.discoveruni.gov.uk/course-details/10007149/UGBUSMXFU01/FullTime/"
        )
        self.assertEqual(rec["discover_uni_status"], "ok")
        self.assertEqual(rec["course_title_official"], "BA (Hons) Business Management")
        self.assertEqual(rec["assurl"], "https://www.hull.ac.uk/study/bm#study")
        self.assertEqual(rec["nss_teaching_pct"], 92)
        self.assertEqual(rec["nss_assessment_pct"], 89)
        self.assertEqual(rec["entry_alevel_pct"], 25)
        self.assertEqual(rec["entry_other_he_pct"], 55)
        self.assertEqual(rec["continuation_pct"], 91)
        self.assertEqual(rec["go_in_work_study_pct"], 85)
        self.assertEqual(rec["go_highly_skilled_pct"], 65)
        self.assertEqual(rec["go_useful_pct"], 75)
        self.assertEqual(rec["go_meaningful_pct"], 85)
        self.assertEqual(rec["go_future_pct"], 70)
        # Must capture institution salary (£27k/£21.5k/£28.5k), NOT national (£30k/£27k/£34.5k)
        self.assertEqual(rec["salary_15m_gbp"], 27000)
        self.assertEqual(rec["salary_3yr_gbp"], 21500)
        self.assertEqual(rec["salary_5yr_gbp"], 28500)
        self.assertIn("Chartered Management Institute", rec["accreditations_statutory"])

    def test_detects_homepage_redirect_as_not_found(self) -> None:
        redirect_html = "<html><body><h1>Thinking about your uni choices?</h1>" + ("x" * 600) + "</body></html>"
        rec = discover_uni_ingester.parse_discover_uni_course_html(
            redirect_html, "https://www.discoveruni.gov.uk/course-details/10001883/M100DM/FullTime/"
        )
        self.assertEqual(rec["discover_uni_status"], "not_found")
        self.assertEqual(rec["course_title_official"], "")

    def test_verified_numeric_pct_extractor_rejects_pass_marks(self) -> None:
        pass_mark_text = (
            "Our LLB (Hons) awarded at 2:2 (50%) or higher satisfies the Bar Standards Board. "
            "Students must pass modules with 50% or more examinations at 50% or higher."
        )
        cw, ex, pr, _ = discover_uni_ingester._extract_verified_numeric_pcts(pass_mark_text)
        self.assertIsNone(cw)
        self.assertIsNone(ex)
        self.assertIsNone(pr)

        explicit_split = "Assessment across the degree is 70% coursework and 30% written exams."
        cw2, ex2, pr2, _ = discover_uni_ingester._extract_verified_numeric_pcts(explicit_split)
        self.assertEqual((cw2, ex2, pr2), (70, 30, 0))

    def test_generic_boilerplate_detector(self) -> None:
        portsmouth_copy = (
            "Some courses may require specific assessment types, but in general the assessments "
            "will depend on the modules that you take on your course. Many of our courses encourage "
            "inclusive assessments. These could include quizzes and presentations. Some of our courses "
            "offer traditional assessment methods depending on your course subject. This might look like exams."
        )
        is_bp, hits = discover_uni_ingester.is_generic_boilerplate_assessment(portsmouth_copy)
        self.assertTrue(is_bp)
        self.assertGreaterEqual(len(hits), 2)

        hull_bm_copy = (
            "You don't do exams at work, so why do them at university? As the birthplace of "
            "Authentic Business Learning, assessments use live projects with real businesses."
        )
        is_bp2, _ = discover_uni_ingester.is_generic_boilerplate_assessment(hull_bm_copy)
        self.assertFalse(is_bp2)


class TestStorageDiscoverUniAssessment(unittest.TestCase):
    def test_save_patch_and_export_discover_uni_assessment(self) -> None:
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
            storage.save_snapshot(
                {
                    "snapshot_date": "2026-12-10T00:00:00Z",
                    "course_key": "hull-bm-ug",
                    "source_url": "https://www.hull.ac.uk/study/bm",
                    "is_wayback_baseline": 0,
                    "wayback_timestamp": None,
                    "content_hash": "abc",
                    "word_count": 500,
                    "entry_requirements": "112 UCAS points",
                    "ucas_tariff_min": 112,
                    "ucas_tariff_max": 112,
                    "ielts_overall": 6.0,
                    "ielts_min_component": 5.5,
                    "ib_points": None,
                    "english_alt_tests": "",
                    "intl_foundation_pathway": "",
                    "intl_entry_summary": "",
                    "fees_home": "£9,535",
                    "fee_home_gbp": 9535,
                    "fees_international": "£17,500",
                    "fee_intl_gbp": 17500,
                    "international_opportunities": "",
                    "modules_yr1": "Mod 1",
                    "modules_yr2": "Mod 2",
                    "modules_yr3": "Mod 3",
                    "assessments": "Not stated on page",
                    "usps": "",
                    "equipment_facilities": "",
                    "authentic_learning": "",
                    "employability_outcomes": "",
                    "accreditations": "",
                    "subject_ranking_claimed": "",
                    "talking_heads_count": 0,
                    "talking_heads_summary": "",
                    "other_programmes": "",
                    "module_source": "course_page",
                    "evidence_json": "{}",
                    "llm_model": "test",
                    "scrape_status": "ok",
                    "scrape_notes": "",
                },
                db_path=db_path,
            )

            rec = {
                "course_key": "hull-bm-ug",
                "institution_id": "hull",
                "ukprn": "10007149",
                "subject_area": "Business Management",
                "discover_uni_url": "https://www.discoveruni.gov.uk/course-details/10007149/UGBUSMXFU01/FullTime/",
                "discover_uni_status": "ok",
                "course_title_official": "BA (Hons) Business Management",
                "nss_assessment_pct": 92,
                "accordion_types": "Radix UI, Remix/React-Router Stream",
                "hidden_snippets_recovered": 2,
                "assessment_style": "Exam-Free / Coursework & Applied",
                "evidence_level": "Qualitative Only",
                "assessment_formats": "Live Client / Authentic Projects, Coursework & Essays, Presentations & Pitches",
                "assessment_summary": "Exam-free Authentic Business Learning via live business projects, coursework and presentations.",
                "spec_cycle": "2027/28",
                "assessment_source_type": "course_page_accordion",
                "assessment_source_url": "https://www.hull.ac.uk/study/bm#study",
                "missing_flag": 0,
                "missing_reason": "",
            }
            storage.save_discover_uni_assessment(rec, db_path=db_path)
            patched = storage.patch_snapshot_assessments("hull-bm-ug", rec["assessment_summary"], db_path=db_path)
            self.assertTrue(patched)

            latest = storage.get_latest_snapshot("hull-bm-ug", db_path=db_path)
            self.assertIn("Authentic Business Learning", latest["assessments"])

            fabric_summary = storage.export_fabric_star_schema(export_dir=fabric_dir, db_path=db_path)
            table_names = [t["table"] for t in fabric_summary["tables"]]
            self.assertIn("fact_discover_uni_assessment", table_names)
            self.assertGreaterEqual(len(table_names), 18)

            storage.export_dashboard_json(fabric_summary=fabric_summary, output_path=dash_json, db_path=db_path)
            payload = json.loads(dash_json.read_text(encoding="utf-8"))
            self.assertEqual(len(payload["latest_discover_uni_assessment"]), 1)
            self.assertEqual(
                payload["latest_discover_uni_assessment"][0]["assessment_style"],
                "Exam-Free / Coursework & Applied",
            )


if __name__ == "__main__":
    unittest.main()
