"""
Comprehensive unit tests for Phase 2 — Open Data Enrichment:
- 2A: Discover Uni / OfS Graduate Outcomes & Continuation (CSV + grounded fallback + --skip-llm)
- 2B: Google CrUX API Real-User Core Web Vitals (URL hit, 404 -> origin fallback, no-key skip, DB migration)
- 2C: HESA Domicile Enrolments (wide + long HESA format) & Home Office UKVI Visa Trends (auto YoY %)
- 2D: ONS Private Rent & Affordability (CSV + cohort ranking) & OpenAlex Research Momentum (polite UA + 24h cache)
- MS Fabric 17-table Parquet export & dashboard JSON payload integrity
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import open_data_ingester
import seo_auditor
import storage

REPO_DIR = Path(__file__).resolve().parent.parent


class DummyResponse:
    def __init__(self, status_code: int, payload: dict | None = None, text: str = ""):
        self.status_code = status_code
        self._payload = payload or {}
        self.text = text or json.dumps(self._payload)

    def json(self):
        return self._payload


class TestPhase2OpenDataEnrichment(unittest.TestCase):
    def setUp(self) -> None:
        self.config = json.loads((REPO_DIR / "config.json").read_text(encoding="utf-8"))
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self.tmp.name)
        self.db_path = self.tmp_dir / "test_phase2.db"
        self._orig_cache = open_data_ingester.OPEN_DATA_CACHE_DIR
        open_data_ingester.OPEN_DATA_CACHE_DIR = self.tmp_dir / "cache"

    def tearDown(self) -> None:
        open_data_ingester.OPEN_DATA_CACHE_DIR = self._orig_cache
        self.tmp.cleanup()

    def test_config_has_verified_city_ons_and_ror_for_all_16(self) -> None:
        insts = self.config["institutions"]
        self.assertEqual(len(insts), 16)
        for inst in insts:
            self.assertTrue(inst.get("ukprn"), f"Missing ukprn for {inst['institution_id']}")
            self.assertTrue(inst.get("city"), f"Missing city for {inst['institution_id']}")
            self.assertRegex(
                inst.get("ons_area_code", ""),
                r"^E0[678]\d{6}$",
                f"Invalid ons_area_code for {inst['institution_id']}",
            )
            self.assertRegex(
                inst.get("ror_id", ""),
                r"^https://ror\.org/[a-z0-9]{9}$",
                f"Invalid ror_id for {inst['institution_id']}",
            )
        hull = next(i for i in insts if i["institution_id"] == "hull")
        self.assertEqual(hull["ons_area_code"], "E06000010")
        self.assertEqual(hull["ror_id"], "https://ror.org/04nkhwh30")

    def test_safe_alter_table_migrations_on_legacy_db(self) -> None:
        # Create a legacy pre-Phase-2 SQLite database lacking Phase 2 columns
        conn = sqlite3.connect(self.db_path)
        conn.executescript(
            """
            CREATE TABLE dim_institutions (
                institution_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                ukprn TEXT,
                search_aliases_json TEXT,
                is_hull INTEGER NOT NULL DEFAULT 0,
                tef_rating TEXT,
                times_rank INTEGER,
                guardian_rank INTEGER,
                cug_rank INTEGER,
                subject_rank_times INTEGER,
                subject_rank_guardian INTEGER,
                subject_rank_cug INTEGER,
                cms_platform TEXT,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE dim_courses (
                course_key TEXT PRIMARY KEY,
                institution_id TEXT NOT NULL,
                subject_area TEXT NOT NULL,
                course_title TEXT NOT NULL,
                degree_type TEXT,
                ucas_code TEXT,
                url TEXT NOT NULL,
                resolved_url TEXT,
                http_status INTEGER,
                is_active INTEGER NOT NULL DEFAULT 1,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE fact_web_seo_metrics (
                audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
                audit_date TEXT NOT NULL,
                course_key TEXT NOT NULL,
                url TEXT NOT NULL,
                device TEXT NOT NULL,
                perf_score INTEGER,
                accessibility_score INTEGER,
                best_practices_score INTEGER,
                seo_score INTEGER,
                lcp_ms REAL,
                cls REAL,
                inp_ms REAL,
                title_tag TEXT,
                title_len INTEGER,
                meta_description TEXT,
                meta_desc_len INTEGER,
                h1_count INTEGER,
                h2_count INTEGER,
                word_count INTEGER,
                canonical_url TEXT,
                missing_alt_count INTEGER,
                total_images INTEGER,
                schema_types TEXT,
                has_course_schema INTEGER DEFAULT 0,
                has_faq_schema INTEGER DEFAULT 0,
                has_video_schema INTEGER DEFAULT 0,
                chat_widget TEXT,
                sticky_cta_detected INTEGER DEFAULT 0,
                cms_platform TEXT,
                martech_pixels TEXT,
                psi_status TEXT DEFAULT 'ok'
            );
            INSERT INTO dim_institutions (institution_id, name, ukprn, is_hull, updated_at)
            VALUES ('hull', 'University of Hull', '10007149', 1, '2026-01-01T00:00:00Z');
            """
        )
        conn.commit()
        conn.close()

        # Run init_db() + sync_config_to_db() -> must migrate cleanly without dropping rows
        storage.init_db(self.db_path)
        storage.sync_config_to_db(self.config, self.db_path)

        conn = storage.get_conn(self.db_path)
        try:
            inst_cols = {c[1] for c in conn.execute("PRAGMA table_info(dim_institutions)").fetchall()}
            seo_cols = {c[1] for c in conn.execute("PRAGMA table_info(fact_web_seo_metrics)").fetchall()}
            self.assertTrue({"city", "ons_area_code", "ror_id"}.issubset(inst_cols))
            self.assertTrue(
                {"crux_lcp_p75_ms", "crux_inp_p75_ms", "crux_cls_p75", "crux_scope"}.issubset(seo_cols)
            )
            hull_row = conn.execute("SELECT * FROM dim_institutions WHERE institution_id='hull'").fetchone()
            self.assertEqual(hull_row["ons_area_code"], "E06000010")
            self.assertEqual(hull_row["city"], "Kingston upon Hull")
        finally:
            conn.close()

    def test_2a_graduate_outcomes_csv_and_skip_llm(self) -> None:
        csv_file = self.tmp_dir / "discover_uni_outcomes.csv"
        csv_file.write_text(
            "UKPRN,CAH_CODE,SUBJECT_NAME,SURVEY_YEAR,MEDIAN_SALARY_15M_GBP,HIGHLY_SKILLED_PCT,IN_WORK_OR_STUDY_PCT,CONTINUATION_PCT,FIRST_OR_21_PCT\n"
            "10007149,CAH16-01-01,Law,2023/24,£26000,72.5%,89.0%,91.2%,78.4%\n"
            "10007149,CAH17-01-01,Business and management,2023/24,£27500,74.0%,90.1%,90.5%,76.0%\n"
            "10007167,CAH16,Law,2023/24,31000,83.0,93.0,95.4,88.1\n"
            "99999999,CAH16,Law,2023/24,40000,90.0,95.0,96.0,90.0\n",
            encoding="utf-8",
        )
        rows = open_data_ingester.load_discover_uni_outcomes_csv(csv_file, self.config)
        self.assertEqual(len(rows), 3)
        hull_law = next(r for r in rows if r["institution_id"] == "hull" and r["subject_area"] == "Law")
        self.assertEqual(hull_law["median_salary_15m_gbp"], 26000)
        self.assertEqual(hull_law["highly_skilled_pct"], 72.5)
        self.assertEqual(hull_law["continuation_pct"], 91.2)
        self.assertEqual(hull_law["data_source"], "discover_uni_csv")

        # Missing CSV + skip_llm=True returns cleanly with zero LLM calls
        missing_rows, usage = open_data_ingester.ingest_graduate_outcomes(
            self.config, csv_path=self.tmp_dir / "nonexistent.csv", skip_llm=True
        )
        self.assertEqual(missing_rows, [])
        self.assertEqual(usage, [])

    def test_2b_crux_url_hit_and_origin_fallback(self) -> None:
        # 1. No API key -> clean skip
        with mock.patch.dict(os.environ, {"PAGESPEED_API_KEY": ""}, clear=False):
            res_skip = seo_auditor.fetch_crux_metrics("https://www.hull.ac.uk/study/law", "mobile")
            self.assertEqual(res_skip["crux_scope"], "none")
            self.assertEqual(res_skip["crux_status"], "skipped_no_key")

        # 2. Exact URL hit
        url_payload = {
            "record": {
                "metrics": {
                    "largest_contentful_paint": {"percentiles": {"p75": 2140}},
                    "interaction_to_next_paint": {"percentiles": {"p75": 145}},
                    "cumulative_layout_shift": {"percentiles": {"p75": "0.06"}},
                }
            }
        }
        with mock.patch.dict(os.environ, {"PAGESPEED_API_KEY": "test_key"}, clear=False):
            with mock.patch("seo_auditor.requests.post", return_value=DummyResponse(200, url_payload)) as m_post:
                res_url = seo_auditor.fetch_crux_metrics("https://www.hull.ac.uk/study/law", "PHONE")
                self.assertEqual(res_url["crux_scope"], "url")
                self.assertEqual(res_url["crux_lcp_p75_ms"], 2140.0)
                self.assertEqual(res_url["crux_inp_p75_ms"], 145.0)
                self.assertEqual(res_url["crux_cls_p75"], 0.06)
                self.assertEqual(m_post.call_count, 1)

        # 3. URL 404 -> falls back automatically to university origin
        origin_payload = {
            "record": {
                "metrics": {
                    "largest_contentful_paint": {"percentiles": {"p75": 2780}},
                    "interaction_to_next_paint": {"percentiles": {"p75": 190}},
                    "cumulative_layout_shift": {"percentiles": {"p75": "0.09"}},
                }
            }
        }
        with mock.patch.dict(os.environ, {"PAGESPEED_API_KEY": "test_key"}, clear=False):
            with mock.patch(
                "seo_auditor.requests.post",
                side_effect=[DummyResponse(404), DummyResponse(200, origin_payload)],
            ) as m_post:
                res_org = seo_auditor.fetch_crux_metrics("https://www.hull.ac.uk/study/law", "DESKTOP")
                self.assertEqual(res_org["crux_scope"], "origin")
                self.assertEqual(res_org["crux_lcp_p75_ms"], 2780.0)
                self.assertEqual(m_post.call_count, 2)
                second_body = m_post.call_args_list[1].kwargs["json"]
                self.assertEqual(second_body, {"origin": "https://www.hull.ac.uk", "formFactor": "DESKTOP"})

    def test_2c_hesa_domicile_and_ukvi_visas_with_yoy(self) -> None:
        # HESA long-format CSV with preamble lines
        hesa_file = self.tmp_dir / "hesa_domicile.csv"
        hesa_file.write_text(
            "Title: HESA Table 28\n"
            "UKPRN,Academic Year,Country of permanent address,Level of study,Mode of study,Number\n"
            "10007149,2024/25,India,All undergraduate,All,145\n"
            "10007149,2024/25,India,All postgraduate,All,1820\n"
            "10007149,2024/25,China (PRC),All undergraduate,All,310\n"
            "10007149,2024/25,France,All undergraduate,All,40\n"
            "10007167,2024/25,Nigeria,All postgraduate,All,420\n",
            encoding="utf-8",
        )
        enrols = open_data_ingester.load_hesa_domicile_csv(hesa_file, self.config)
        self.assertEqual(len(enrols), 3)  # France excluded
        hull_india = next(r for r in enrols if r["institution_id"] == "hull" and r["country"] == "India")
        self.assertEqual(hull_india["ug_enrolments"], 145)
        self.assertEqual(hull_india["pg_enrolments"], 1820)
        self.assertEqual(hull_india["total_enrolments"], 1965)
        hull_china = next(r for r in enrols if r["institution_id"] == "hull" and r["country"] == "China")
        self.assertEqual(hull_china["total_enrolments"], 310)

        # UKVI quarterly visas with automatic YoY computation
        ukvi_file = self.tmp_dir / "ukvi_visas.csv"
        ukvi_file.write_text(
            "Quarter,Nationality,Visa Type Group,Grants\n"
            "2024 Q4,India,Study,10000\n"
            "2025-Q4,India,Study,12000\n"
            "Q4 2024,Nigeria,Sponsored Study,8000\n"
            "Q4 2025,Nigeria,Sponsored Study,6000\n"
            "2025 Q4,India,Work,99999\n",
            encoding="utf-8",
        )
        visas = open_data_ingester.load_ukvi_visas_csv(ukvi_file, self.config)
        india_q4 = next(v for v in visas if v["country"] == "India" and v["quarter"] == "2025 Q4")
        nigeria_q4 = next(v for v in visas if v["country"] == "Nigeria" and v["quarter"] == "2025 Q4")
        self.assertEqual(india_q4["student_visas_granted"], 12000)
        self.assertEqual(india_q4["yoy_change_pct"], 20.0)
        self.assertEqual(nigeria_q4["yoy_change_pct"], -25.0)

    def test_2d_ons_rents_ranking_and_openalex_cache(self) -> None:
        ons_file = self.tmp_dir / "ons_rents.csv"
        ons_file.write_text(
            "Time period,Area code,Area name,Rental price,Rental price one bed,Annual change\n"
            "2026-09,E06000010,Kingston upon Hull,690,495,6.5\n"
            "2026-10,E06000010,Kingston upon Hull,697,501,6.9\n"
            "2026-10,E08000035,Leeds,1120,840,5.2\n"
            "2026-10,E06000014,York,1210,920,4.8\n",
            encoding="utf-8",
        )
        rents = open_data_ingester.load_ons_rents_file(ons_file, self.config)
        # 5 institutions share those 3 local authorities (Hull, Leeds Beckett, Leeds, YSJ, York)
        self.assertEqual(len(rents), 5)
        hull_r = next(r for r in rents if r["institution_id"] == "hull")
        leeds_r = next(r for r in rents if r["institution_id"] == "leeds")
        leeds_b = next(r for r in rents if r["institution_id"] == "leeds-beckett")
        york_r = next(r for r in rents if r["institution_id"] == "york")
        self.assertEqual(hull_r["reference_period"], "2026-10")
        self.assertEqual(hull_r["median_monthly_rent_gbp"], 697)
        self.assertEqual(hull_r["affordability_rank_in_cohort"], 1)
        self.assertEqual(leeds_r["affordability_rank_in_cohort"], 2)
        self.assertEqual(leeds_b["affordability_rank_in_cohort"], 2)
        self.assertEqual(york_r["affordability_rank_in_cohort"], 4)

        # OpenAlex live call + 24h local cache
        hull_inst = next(i for i in self.config["institutions"] if i["institution_id"] == "hull")
        works_resp = DummyResponse(
            200,
            {
                "meta": {"count": 120},
                "results": [
                    {"id": "W1", "cited_by_count": 30, "open_access": {"is_oa": True}, "primary_topic": {"display_name": "Corporate Law"}},
                    {"id": "W2", "cited_by_count": 18, "open_access": {"is_oa": False}, "primary_topic": {"display_name": "Human Rights"}},
                ],
            },
        )
        oa_resp = DummyResponse(200, {"group_by": [{"key": "true", "count": 90}, {"key": "false", "count": 30}]})
        topics_resp = DummyResponse(
            200,
            {
                "group_by": [
                    {"key_display_name": "International Law", "count": 25},
                    {"key_display_name": "Commercial Law", "count": 19},
                ]
            },
        )
        with mock.patch("open_data_ingester.requests.get", side_effect=[works_resp, oa_resp, topics_resp]) as m_get:
            first = open_data_ingester.fetch_openalex_research_metrics(hull_inst, "Law", window_years=3)
            self.assertEqual(first["status"], "ok")
            self.assertFalse(first["from_cache"])
            self.assertEqual(first["works_count_3yr"], 120)
            self.assertEqual(first["cited_by_count_3yr"], 48)
            self.assertEqual(first["citations_per_work"], 0.4)
            self.assertEqual(first["open_access_pct"], 75.0)
            self.assertIn("International Law", first["top_research_topics"])
            self.assertEqual(m_get.call_count, 3)

            # Second call hits 24h cache with zero network requests
            second = open_data_ingester.fetch_openalex_research_metrics(hull_inst, "Law", window_years=3)
            self.assertTrue(second["from_cache"])
            self.assertEqual(m_get.call_count, 3)

    def test_fabric_17_table_parquet_export_and_dashboard_json(self) -> None:
        storage.init_db(self.db_path)
        storage.sync_config_to_db(self.config, self.db_path)

        storage.save_graduate_outcome(
            {
                "institution_id": "hull",
                "ukprn": "10007149",
                "subject_area": "Law",
                "survey_year": "2023/24",
                "median_salary_15m_gbp": 26000,
                "highly_skilled_pct": 72.5,
                "in_work_or_study_pct": 89.0,
                "continuation_pct": 91.2,
                "first_or_21_pct": 78.4,
                "data_source": "discover_uni_csv",
                "source_url": "https://discoveruni.gov.uk/",
            },
            db_path=self.db_path,
        )
        storage.save_intl_enrolments(
            [
                {
                    "institution_id": "hull",
                    "ukprn": "10007149",
                    "academic_year": "2024/25",
                    "country": "India",
                    "ug_enrolments": 145,
                    "pg_enrolments": 1820,
                    "total_enrolments": 1965,
                }
            ],
            db_path=self.db_path,
        )
        storage.save_ukvi_visa_trends(
            [
                {
                    "quarter": "2025 Q4",
                    "country": "India",
                    "student_visas_granted": 12000,
                    "yoy_change_pct": 20.0,
                }
            ],
            db_path=self.db_path,
        )
        storage.save_city_affordability(
            [
                {
                    "institution_id": "hull",
                    "city": "Kingston upon Hull",
                    "ons_area_code": "E06000010",
                    "reference_period": "2026-10",
                    "median_monthly_rent_gbp": 697,
                    "one_bed_rent_gbp": 501,
                    "rent_yoy_pct": 6.9,
                    "affordability_rank_in_cohort": 1,
                    "data_source": "ons_pipr_live",
                }
            ],
            db_path=self.db_path,
        )
        storage.save_research_metric(
            {
                "institution_id": "hull",
                "subject_area": "Law",
                "window_years": 3,
                "works_count_3yr": 120,
                "cited_by_count_3yr": 480,
                "citations_per_work": 4.0,
                "open_access_pct": 75.0,
                "top_research_topics": "International Law; Commercial Law",
                "openalex_url": "https://openalex.org/works",
            },
            db_path=self.db_path,
        )

        fx_dir = self.tmp_dir / "fabric"
        fx = storage.export_fabric_star_schema(export_dir=fx_dir, db_path=self.db_path)
        table_names = {t["table"] for t in fx["tables"]}
        self.assertGreaterEqual(len(table_names), 17)
        for req_tbl in (
            "fact_graduate_outcomes",
            "fact_intl_enrolments",
            "fact_ukvi_visa_trends",
            "fact_city_affordability",
            "fact_research_metrics",
        ):
            self.assertIn(req_tbl, table_names)
            self.assertTrue((fx_dir / f"{req_tbl}.{fx['format']}").exists())

        dash_out = self.tmp_dir / "dashboard_data.json"
        # Protect repo docs/data.json from test overwrite by patching BASE_DIR
        with mock.patch.object(storage, "BASE_DIR", self.tmp_dir):
            storage.export_dashboard_json(fabric_summary=fx, output_path=dash_out, db_path=self.db_path)
        payload = json.loads(dash_out.read_text(encoding="utf-8"))
        self.assertEqual(len(payload["latest_graduate_outcomes"]), 1)
        self.assertEqual(len(payload["latest_intl_enrolments"]), 1)
        self.assertEqual(len(payload["latest_ukvi_visa_trends"]), 1)
        self.assertEqual(len(payload["latest_city_affordability"]), 1)
        self.assertEqual(len(payload["latest_research_metrics"]), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
