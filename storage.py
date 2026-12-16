"""
SQLite storage, longitudinal diff engine, and MS Fabric Parquet Star-Schema exporter.
"""

from __future__ import annotations

import csv
import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "hull_intel.db"
DEFAULT_FABRIC_DIR = BASE_DIR / "exports" / "fabric"
DASHBOARD_DATA_PATH = BASE_DIR / "dashboard" / "data.json"

TRACKED_DIFF_FIELDS = [
    "entry_requirements",
    "ucas_tariff_min",
    "ucas_tariff_max",
    "ielts_overall",
    "ielts_min_component",
    "ib_points",
    "english_alt_tests",
    "intl_entry_summary",
    "fees_home",
    "fee_home_gbp",
    "fees_international",
    "fee_intl_gbp",
    "international_opportunities",
    "modules_yr1",
    "modules_yr2",
    "modules_yr3",
    "assessments",
    "usps",
    "equipment_facilities",
    "authentic_learning",
    "employability_outcomes",
    "accreditations",
    "subject_ranking_claimed",
    "talking_heads_count",
    "talking_heads_summary",
    "other_programmes",
]


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def get_conn(db_path: Path = DB_PATH) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def init_db(db_path: Path = DB_PATH) -> None:
    conn = get_conn(db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS dim_institutions (
                institution_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                ukprn TEXT,
                city TEXT,
                ons_area_code TEXT,
                ror_id TEXT,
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

            CREATE TABLE IF NOT EXISTS bridge_institution_cohorts (
                institution_id TEXT NOT NULL,
                cohort_name TEXT NOT NULL,
                PRIMARY KEY (institution_id, cohort_name),
                FOREIGN KEY (institution_id) REFERENCES dim_institutions(institution_id)
            );

            CREATE TABLE IF NOT EXISTS bridge_course_cohorts (
                course_key TEXT NOT NULL,
                cohort_name TEXT NOT NULL,
                PRIMARY KEY (course_key, cohort_name),
                FOREIGN KEY (course_key) REFERENCES dim_courses(course_key)
            );

            CREATE TABLE IF NOT EXISTS dim_courses (
                course_key TEXT PRIMARY KEY,
                institution_id TEXT NOT NULL,
                subject_area TEXT NOT NULL,
                study_level TEXT NOT NULL DEFAULT 'UG',
                course_title TEXT NOT NULL,
                degree_type TEXT,
                ucas_code TEXT,
                url TEXT NOT NULL,
                resolved_url TEXT,
                http_status INTEGER,
                is_active INTEGER NOT NULL DEFAULT 1,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (institution_id) REFERENCES dim_institutions(institution_id)
            );

            CREATE TABLE IF NOT EXISTS fact_course_snapshots (
                snapshot_id INTEGER PRIMARY KEY AUTOINCREMENT,
                snapshot_date TEXT NOT NULL,
                course_key TEXT NOT NULL,
                source_url TEXT NOT NULL,
                is_wayback_baseline INTEGER NOT NULL DEFAULT 0,
                wayback_timestamp TEXT,
                content_hash TEXT NOT NULL,
                word_count INTEGER,
                entry_requirements TEXT,
                ucas_tariff_min INTEGER,
                ucas_tariff_max INTEGER,
                ielts_overall REAL,
                ielts_min_component REAL,
                ib_points INTEGER,
                english_alt_tests TEXT,
                intl_foundation_pathway TEXT,
                intl_entry_summary TEXT,
                fees_home TEXT,
                fee_home_gbp INTEGER,
                fees_international TEXT,
                fee_intl_gbp INTEGER,
                international_opportunities TEXT,
                modules_yr1 TEXT,
                modules_yr2 TEXT,
                modules_yr3 TEXT,
                assessments TEXT,
                usps TEXT,
                equipment_facilities TEXT,
                authentic_learning TEXT,
                employability_outcomes TEXT,
                accreditations TEXT,
                subject_ranking_claimed TEXT,
                talking_heads_count INTEGER DEFAULT 0,
                talking_heads_summary TEXT,
                other_programmes TEXT,
                module_source TEXT DEFAULT 'course_page',
                evidence_json TEXT,
                llm_model TEXT,
                scrape_status TEXT NOT NULL DEFAULT 'ok',
                scrape_notes TEXT,
                FOREIGN KEY (course_key) REFERENCES dim_courses(course_key)
            );

            CREATE INDEX IF NOT EXISTS idx_snapshots_course_date
                ON fact_course_snapshots (course_key, snapshot_date DESC);

            CREATE INDEX IF NOT EXISTS idx_snapshots_hash
                ON fact_course_snapshots (course_key, content_hash);

            CREATE TABLE IF NOT EXISTS fact_course_changes (
                change_id INTEGER PRIMARY KEY AUTOINCREMENT,
                detected_date TEXT NOT NULL,
                course_key TEXT NOT NULL,
                from_snapshot_id INTEGER,
                to_snapshot_id INTEGER,
                comparison_type TEXT NOT NULL DEFAULT 'live_diff',
                field_name TEXT NOT NULL,
                old_value TEXT,
                new_value TEXT,
                change_type TEXT NOT NULL,
                FOREIGN KEY (course_key) REFERENCES dim_courses(course_key)
            );

            CREATE TABLE IF NOT EXISTS fact_web_seo_metrics (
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
                crux_lcp_p75_ms REAL,
                crux_inp_p75_ms REAL,
                crux_cls_p75 REAL,
                crux_scope TEXT,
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
                psi_status TEXT DEFAULT 'ok',
                FOREIGN KEY (course_key) REFERENCES dim_courses(course_key)
            );

            CREATE INDEX IF NOT EXISTS idx_seo_course_date
                ON fact_web_seo_metrics (course_key, audit_date DESC);

            CREATE TABLE IF NOT EXISTS fact_api_usage (
                usage_id INTEGER PRIMARY KEY AUTOINCREMENT,
                called_at TEXT NOT NULL,
                provider TEXT NOT NULL,
                model_or_endpoint TEXT,
                course_key TEXT,
                status TEXT NOT NULL,
                input_tokens INTEGER DEFAULT 0,
                output_tokens INTEGER DEFAULT 0,
                total_tokens INTEGER DEFAULT 0,
                estimated_cost_usd REAL DEFAULT 0.0,
                latency_ms INTEGER DEFAULT 0
            );

            CREATE INDEX IF NOT EXISTS idx_api_usage_date
                ON fact_api_usage (called_at DESC);

            CREATE TABLE IF NOT EXISTS fact_intl_country_reqs (
                req_id INTEGER PRIMARY KEY AUTOINCREMENT,
                snapshot_date TEXT NOT NULL,
                institution_id TEXT NOT NULL,
                country TEXT NOT NULL,
                source_url TEXT NOT NULL,
                content_hash TEXT NOT NULL,
                primary_qualification TEXT,
                direct_entry_ug TEXT,
                required_score_summary TEXT,
                normalised_pct_min INTEGER,
                english_waiver_accepted TEXT,
                english_waiver_details TEXT,
                foundation_or_pathway_notes TEXT,
                evidence_quote TEXT,
                llm_model TEXT,
                FOREIGN KEY (institution_id) REFERENCES dim_institutions(institution_id)
            );

            CREATE INDEX IF NOT EXISTS idx_intl_reqs_inst_country
                ON fact_intl_country_reqs (institution_id, country, snapshot_date DESC);

            CREATE TABLE IF NOT EXISTS fact_sentiment_mentions (
                mention_id INTEGER PRIMARY KEY AUTOINCREMENT,
                harvested_at TEXT NOT NULL,
                institution_id TEXT NOT NULL,
                subject_area TEXT NOT NULL,
                source_platform TEXT NOT NULL,
                external_id TEXT NOT NULL,
                query_scope TEXT,
                title TEXT,
                excerpt TEXT,
                url TEXT,
                published_at TEXT,
                upvotes INTEGER DEFAULT 0,
                comment_count INTEGER DEFAULT 0,
                sentiment_score REAL,
                sentiment_label TEXT,
                primary_aspect TEXT,
                content_hash TEXT,
                FOREIGN KEY (institution_id) REFERENCES dim_institutions(institution_id)
            );

            CREATE INDEX IF NOT EXISTS idx_sentiment_mentions_inst_subj
                ON fact_sentiment_mentions (institution_id, subject_area, harvested_at DESC);

            CREATE TABLE IF NOT EXISTS fact_sentiment_aspects (
                aspect_row_id INTEGER PRIMARY KEY AUTOINCREMENT,
                snapshot_date TEXT NOT NULL,
                institution_id TEXT NOT NULL,
                subject_area TEXT NOT NULL,
                aspect_key TEXT NOT NULL,
                aspect_label TEXT NOT NULL,
                sentiment_score REAL,
                sentiment_label TEXT NOT NULL,
                mention_count INTEGER DEFAULT 0,
                key_themes TEXT,
                praise_points TEXT,
                friction_points TEXT,
                verbatim_quote TEXT,
                quote_source_url TEXT,
                overall_sentiment_score REAL,
                overall_label TEXT,
                executive_summary TEXT,
                top_applicant_questions TEXT,
                data_source TEXT NOT NULL,
                content_hash TEXT NOT NULL,
                llm_model TEXT,
                FOREIGN KEY (institution_id) REFERENCES dim_institutions(institution_id)
            );

            CREATE INDEX IF NOT EXISTS idx_sentiment_aspects_hash
                ON fact_sentiment_aspects (institution_id, subject_area, content_hash);

            CREATE INDEX IF NOT EXISTS idx_sentiment_aspects_inst_subj
                ON fact_sentiment_aspects (institution_id, subject_area, snapshot_date DESC);

            CREATE TABLE IF NOT EXISTS fact_nss_metrics (
                nss_id INTEGER PRIMARY KEY AUTOINCREMENT,
                snapshot_date TEXT NOT NULL,
                institution_id TEXT NOT NULL,
                ukprn TEXT,
                subject_area TEXT NOT NULL,
                subject_level TEXT NOT NULL DEFAULT 'subject',
                survey_year TEXT,
                overall_positivity_pct REAL,
                teaching_pct REAL,
                learning_opps_pct REAL,
                assessment_feedback_pct REAL,
                academic_support_pct REAL,
                organisation_mgmt_pct REAL,
                learning_resources_pct REAL,
                student_voice_pct REAL,
                response_rate_pct REAL,
                respondents_count INTEGER,
                benchmark_delta_pct REAL,
                source_type TEXT NOT NULL,
                source_url TEXT,
                notes TEXT,
                llm_model TEXT,
                FOREIGN KEY (institution_id) REFERENCES dim_institutions(institution_id)
            );

            CREATE INDEX IF NOT EXISTS idx_nss_inst_subj
                ON fact_nss_metrics (institution_id, subject_area, snapshot_date DESC);

            CREATE TABLE IF NOT EXISTS fact_graduate_outcomes (
                outcome_id INTEGER PRIMARY KEY AUTOINCREMENT,
                snapshot_date TEXT NOT NULL,
                institution_id TEXT NOT NULL,
                ukprn TEXT,
                subject_area TEXT NOT NULL,
                survey_year TEXT,
                median_salary_15m_gbp INTEGER,
                highly_skilled_pct REAL,
                in_work_or_study_pct REAL,
                continuation_pct REAL,
                completion_pct REAL,
                first_or_21_pct REAL,
                data_source TEXT NOT NULL,
                source_url TEXT,
                FOREIGN KEY (institution_id) REFERENCES dim_institutions(institution_id)
            );

            CREATE INDEX IF NOT EXISTS idx_grad_outcomes_inst_subj
                ON fact_graduate_outcomes (institution_id, subject_area, snapshot_date DESC);

            CREATE TABLE IF NOT EXISTS fact_intl_enrolments (
                enrolment_id INTEGER PRIMARY KEY AUTOINCREMENT,
                snapshot_date TEXT NOT NULL,
                institution_id TEXT NOT NULL,
                ukprn TEXT,
                academic_year TEXT NOT NULL,
                country TEXT NOT NULL,
                ug_enrolments INTEGER DEFAULT 0,
                pg_enrolments INTEGER DEFAULT 0,
                total_enrolments INTEGER DEFAULT 0,
                data_source TEXT DEFAULT 'hesa_csv',
                FOREIGN KEY (institution_id) REFERENCES dim_institutions(institution_id)
            );

            CREATE INDEX IF NOT EXISTS idx_intl_enrolments_inst_country
                ON fact_intl_enrolments (institution_id, country, academic_year DESC);

            CREATE TABLE IF NOT EXISTS fact_ukvi_visa_trends (
                visa_id INTEGER PRIMARY KEY AUTOINCREMENT,
                snapshot_date TEXT NOT NULL,
                quarter TEXT NOT NULL,
                country TEXT NOT NULL,
                student_visas_granted INTEGER NOT NULL,
                yoy_change_pct REAL,
                data_source TEXT DEFAULT 'ukvi_csv'
            );

            CREATE INDEX IF NOT EXISTS idx_ukvi_country_quarter
                ON fact_ukvi_visa_trends (country, quarter DESC);

            CREATE TABLE IF NOT EXISTS fact_city_affordability (
                affordability_id INTEGER PRIMARY KEY AUTOINCREMENT,
                snapshot_date TEXT NOT NULL,
                institution_id TEXT NOT NULL,
                city TEXT,
                ons_area_code TEXT,
                reference_period TEXT,
                median_monthly_rent_gbp INTEGER,
                one_bed_rent_gbp INTEGER,
                rent_yoy_pct REAL,
                affordability_rank_in_cohort INTEGER,
                data_source TEXT NOT NULL,
                FOREIGN KEY (institution_id) REFERENCES dim_institutions(institution_id)
            );

            CREATE INDEX IF NOT EXISTS idx_city_affordability_inst
                ON fact_city_affordability (institution_id, snapshot_date DESC);

            CREATE TABLE IF NOT EXISTS fact_research_metrics (
                research_id INTEGER PRIMARY KEY AUTOINCREMENT,
                snapshot_date TEXT NOT NULL,
                institution_id TEXT NOT NULL,
                subject_area TEXT NOT NULL,
                window_years INTEGER NOT NULL DEFAULT 3,
                works_count_3yr INTEGER DEFAULT 0,
                cited_by_count_3yr INTEGER DEFAULT 0,
                citations_per_work REAL DEFAULT 0.0,
                open_access_pct REAL,
                top_research_topics TEXT,
                openalex_url TEXT,
                FOREIGN KEY (institution_id) REFERENCES dim_institutions(institution_id)
            );

            CREATE INDEX IF NOT EXISTS idx_research_inst_subj
                ON fact_research_metrics (institution_id, subject_area, snapshot_date DESC);

            CREATE TABLE IF NOT EXISTS fact_discover_uni_assessment (
                assessment_id INTEGER PRIMARY KEY AUTOINCREMENT,
                snapshot_date TEXT NOT NULL,
                course_key TEXT NOT NULL,
                institution_id TEXT NOT NULL,
                ukprn TEXT,
                subject_area TEXT NOT NULL,
                discover_uni_url TEXT,
                discover_uni_status TEXT NOT NULL DEFAULT 'ok',
                course_title_official TEXT,
                assurl TEXT,
                lturl TEXT,
                employurl TEXT,
                accreditations_statutory TEXT,
                nss_assessment_pct REAL,
                nss_teaching_pct REAL,
                entry_alevel_pct REAL,
                entry_other_he_pct REAL,
                entry_access_pct REAL,
                entry_foundation_pct REAL,
                entry_other_pct REAL,
                continuation_pct REAL,
                go_in_work_study_pct REAL,
                go_highly_skilled_pct REAL,
                go_useful_pct REAL,
                go_meaningful_pct REAL,
                go_future_pct REAL,
                salary_15m_gbp INTEGER,
                salary_3yr_gbp INTEGER,
                salary_5yr_gbp INTEGER,
                accordion_types TEXT,
                hidden_snippets_recovered INTEGER DEFAULT 0,
                assessment_style TEXT,
                evidence_level TEXT,
                coursework_pct INTEGER,
                exam_pct INTEGER,
                practical_pct INTEGER,
                assessment_formats TEXT,
                assessment_summary TEXT,
                spec_cycle TEXT,
                assessment_source_type TEXT,
                assessment_source_url TEXT,
                missing_flag INTEGER NOT NULL DEFAULT 0,
                missing_reason TEXT,
                FOREIGN KEY (course_key) REFERENCES dim_courses(course_key),
                FOREIGN KEY (institution_id) REFERENCES dim_institutions(institution_id)
            );

            CREATE INDEX IF NOT EXISTS idx_du_assess_course_date
                ON fact_discover_uni_assessment (course_key, snapshot_date DESC);

            CREATE TABLE IF NOT EXISTS fact_ux_visual_audit (
                ux_id INTEGER PRIMARY KEY AUTOINCREMENT,
                snapshot_date TEXT NOT NULL,
                course_key TEXT NOT NULL,
                institution_id TEXT NOT NULL,
                subject_area TEXT NOT NULL,
                source_url TEXT,
                ux_status TEXT NOT NULL DEFAULT 'ok',
                http_status INTEGER DEFAULT 0,
                desktop_screenshot_rel TEXT,
                mobile_screenshot_rel TEXT,
                deterministic_ux_score INTEGER,
                visual_ux_score INTEGER,
                overall_ux_score INTEGER,
                cma_completeness_score REAL,
                tech_hygiene_score REAL,
                scannability_score REAL,
                mobile_fold_score REAL,
                media_proof_score REAL,
                assurl_anchor_checked TEXT,
                assurl_anchor_broken INTEGER DEFAULT 0,
                broken_images_count INTEGER DEFAULT 0,
                content_images_count INTEGER DEFAULT 0,
                video_embeds_count INTEGER DEFAULT 0,
                console_errors_count INTEGER DEFAULT 0,
                console_errors_json TEXT,
                broken_images_json TEXT,
                missing_du_anchors_json TEXT,
                avg_paragraph_words REAL,
                long_paragraphs_count INTEGER DEFAULT 0,
                flesch_reading_ease REAL,
                mobile_h1_above_fold INTEGER DEFAULT 0,
                mobile_cta_above_fold INTEGER DEFAULT 0,
                mobile_hero_img_above_fold INTEGER DEFAULT 0,
                floating_overlays_count INTEGER DEFAULT 0,
                rubric_modernity INTEGER,
                rubric_above_fold INTEGER,
                rubric_scannability INTEGER,
                rubric_clutter INTEGER,
                rubric_trust INTEGER,
                visual_strengths TEXT,
                visual_weaknesses TEXT,
                visual_verdict TEXT,
                llm_model TEXT,
                missing_flag INTEGER NOT NULL DEFAULT 0,
                missing_reason TEXT,
                FOREIGN KEY (course_key) REFERENCES dim_courses(course_key),
                FOREIGN KEY (institution_id) REFERENCES dim_institutions(institution_id)
            );

            CREATE INDEX IF NOT EXISTS idx_ux_visual_course_date
                ON fact_ux_visual_audit (course_key, snapshot_date DESC);

            CREATE TABLE IF NOT EXISTS fact_institution_accommodation (
                accom_id INTEGER PRIMARY KEY AUTOINCREMENT,
                snapshot_date TEXT NOT NULL,
                institution_id TEXT NOT NULL,
                source_url TEXT NOT NULL,
                price_page_url TEXT,
                content_hash TEXT,
                academic_year TEXT,
                overall_weekly_min_gbp REAL,
                overall_weekly_max_gbp REAL,
                standard_weekly_min_gbp REAL,
                standard_weekly_max_gbp REAL,
                ensuite_weekly_min_gbp REAL,
                ensuite_weekly_max_gbp REAL,
                studio_weekly_min_gbp REAL,
                studio_weekly_max_gbp REAL,
                contract_weeks TEXT,
                bills_included TEXT,
                catered_options TEXT,
                first_year_guarantee TEXT,
                perks_summary TEXT,
                evidence_quote TEXT,
                private_student_avg_weekly_gbp REAL,
                private_student_source_url TEXT,
                private_student_quote TEXT,
                llm_model TEXT,
                status TEXT NOT NULL DEFAULT 'ok',
                notes TEXT,
                FOREIGN KEY (institution_id) REFERENCES dim_institutions(institution_id)
            );

            CREATE INDEX IF NOT EXISTS idx_inst_accom_date
                ON fact_institution_accommodation (institution_id, snapshot_date DESC);

            CREATE TABLE IF NOT EXISTS fact_institution_profile (
                profile_id INTEGER PRIMARY KEY AUTOINCREMENT,
                snapshot_date TEXT NOT NULL,
                institution_id TEXT NOT NULL,
                source_url TEXT NOT NULL,
                content_hash TEXT,
                campus_type TEXT,
                campus_facilities TEXT,
                virtual_tour_live TEXT,
                clubs_societies_count TEXT,
                su_highlights TEXT,
                campus_to_city_distance TEXT,
                london_rail_time TEXT,
                part_time_work_support TEXT,
                city_life_summary TEXT,
                tef_student_experience TEXT,
                tef_student_outcomes TEXT,
                hesa_total_students INTEGER,
                hesa_intl_pct REAL,
                student_staff_ratio REAL,
                green_league_class TEXT,
                wusca_highlight TEXT,
                nss_wellbeing_pct REAL,
                safety_context TEXT,
                evidence_quote TEXT,
                llm_model TEXT,
                status TEXT NOT NULL DEFAULT 'ok',
                FOREIGN KEY (institution_id) REFERENCES dim_institutions(institution_id)
            );

            CREATE INDEX IF NOT EXISTS idx_inst_profile_date
                ON fact_institution_profile (institution_id, snapshot_date DESC);

            CREATE TABLE IF NOT EXISTS fact_institution_bursaries (
                bursary_id INTEGER PRIMARY KEY AUTOINCREMENT,
                snapshot_date TEXT NOT NULL,
                institution_id TEXT NOT NULL,
                source_url TEXT NOT NULL,
                content_hash TEXT,
                means_tested_bursary TEXT,
                income_threshold TEXT,
                merit_scholarship TEXT,
                cost_of_living_perks TEXT,
                open_day_travel_bursary TEXT,
                evidence_quote TEXT,
                llm_model TEXT,
                status TEXT NOT NULL DEFAULT 'ok',
                FOREIGN KEY (institution_id) REFERENCES dim_institutions(institution_id)
            );

            CREATE INDEX IF NOT EXISTS idx_inst_bursaries_date
                ON fact_institution_bursaries (institution_id, snapshot_date DESC);

            CREATE TABLE IF NOT EXISTS fact_institution_open_days (
                openday_id INTEGER PRIMARY KEY AUTOINCREMENT,
                snapshot_date TEXT NOT NULL,
                institution_id TEXT NOT NULL,
                source_url TEXT NOT NULL,
                content_hash TEXT,
                upcoming_dates_json TEXT,
                dates_summary TEXT,
                travel_incentives TEXT,
                virtual_open_days TEXT,
                evidence_quote TEXT,
                llm_model TEXT,
                status TEXT NOT NULL DEFAULT 'ok',
                FOREIGN KEY (institution_id) REFERENCES dim_institutions(institution_id)
            );

            CREATE INDEX IF NOT EXISTS idx_inst_opendays_date
                ON fact_institution_open_days (institution_id, snapshot_date DESC);

            CREATE TABLE IF NOT EXISTS fact_institution_transport (
                transport_id INTEGER PRIMARY KEY AUTOINCREMENT,
                snapshot_date TEXT NOT NULL,
                institution_id TEXT NOT NULL,
                station_name TEXT,
                station_to_campus_mins INTEGER,
                station_to_campus_mode TEXT,
                student_bus_pass_annual_gbp REAL,
                bus_operator_scheme TEXT,
                free_campus_shuttle TEXT,
                walk_cycle_rating TEXT,
                london_rail_mins INTEGER,
                regional_rail_summary TEXT,
                nearest_intl_airport TEXT,
                airport_transit_mins INTEGER,
                transport_score INTEGER,
                score_breakdown TEXT,
                FOREIGN KEY (institution_id) REFERENCES dim_institutions(institution_id)
            );

            CREATE INDEX IF NOT EXISTS idx_inst_transport_date
                ON fact_institution_transport (institution_id, snapshot_date DESC);

            CREATE TABLE IF NOT EXISTS fact_whatuni_reviews (
                whatuni_id INTEGER PRIMARY KEY AUTOINCREMENT,
                institution_id TEXT NOT NULL,
                snapshot_date TEXT NOT NULL,
                whatuni_institution_id TEXT,
                profile_url TEXT,
                reviews_url TEXT,
                overall_rating REAL,
                wusca_overall_rating REAL,
                review_count INTEGER,
                halls_rating REAL,
                city_life_rating REAL,
                facilities_rating REAL,
                su_rating REAL,
                student_support_rating REAL,
                career_prospects_rating REAL,
                status TEXT DEFAULT 'ok',
                FOREIGN KEY (institution_id) REFERENCES dim_institutions(institution_id)
            );

            CREATE INDEX IF NOT EXISTS idx_whatuni_reviews_date
                ON fact_whatuni_reviews (institution_id, snapshot_date DESC);

            CREATE TABLE IF NOT EXISTS fact_competitor_emails (
                email_id INTEGER PRIMARY KEY AUTOINCREMENT,
                message_uid TEXT NOT NULL UNIQUE,
                institution_id TEXT NOT NULL,
                received_at TEXT NOT NULL,
                response_mins INTEGER,
                sender_name TEXT,
                sender_domain TEXT,
                crm_platform_hint TEXT,
                subject TEXT,
                snippet TEXT,
                funnel_stage TEXT,
                personalisation_score INTEGER,
                key_hook TEXT,
                urgency_tactic TEXT,
                cta_count INTEGER DEFAULT 0,
                content_hash TEXT,
                llm_model TEXT,
                FOREIGN KEY (institution_id) REFERENCES dim_institutions(institution_id)
            );

            CREATE INDEX IF NOT EXISTS idx_comp_emails_inst_date
                ON fact_competitor_emails (institution_id, received_at DESC);
            """
        )
        # Lightweight schema migrations for existing SQLite databases
        inst_cols = {c[1] for c in conn.execute("PRAGMA table_info(dim_institutions)").fetchall()}
        for col_name, col_def in (
            ("ukprn", "TEXT"),
            ("city", "TEXT"),
            ("ons_area_code", "TEXT"),
            ("ror_id", "TEXT"),
            ("search_aliases_json", "TEXT"),
        ):
            if col_name not in inst_cols:
                conn.execute(f"ALTER TABLE dim_institutions ADD COLUMN {col_name} {col_def}")
        accom_cols = {c[1] for c in conn.execute("PRAGMA table_info(fact_institution_accommodation)").fetchall()}
        for col_name, col_def in (
            ("private_student_avg_weekly_gbp", "REAL"),
            ("private_student_source_url", "TEXT"),
            ("private_student_quote", "TEXT"),
        ):
            if col_name not in accom_cols:
                conn.execute(f"ALTER TABLE fact_institution_accommodation ADD COLUMN {col_name} {col_def}")
        prof_cols = {c[1] for c in conn.execute("PRAGMA table_info(fact_institution_profile)").fetchall()}
        for col_name, col_def in (
            ("tef_student_experience", "TEXT"),
            ("tef_student_outcomes", "TEXT"),
            ("hesa_total_students", "INTEGER"),
            ("hesa_intl_pct", "REAL"),
            ("student_staff_ratio", "REAL"),
            ("green_league_class", "TEXT"),
            ("wusca_highlight", "TEXT"),
            ("nss_wellbeing_pct", "REAL"),
            ("safety_context", "TEXT"),
        ):
            if col_name not in prof_cols:
                conn.execute(f"ALTER TABLE fact_institution_profile ADD COLUMN {col_name} {col_def}")

        seo_cols = {c[1] for c in conn.execute("PRAGMA table_info(fact_web_seo_metrics)").fetchall()}
        for col_name, col_def in (
            ("crux_lcp_p75_ms", "REAL"),
            ("crux_inp_p75_ms", "REAL"),
            ("crux_cls_p75", "REAL"),
            ("crux_scope", "TEXT"),
        ):
            if col_name not in seo_cols:
                conn.execute(f"ALTER TABLE fact_web_seo_metrics ADD COLUMN {col_name} {col_def}")

        out_cols = {c[1] for c in conn.execute("PRAGMA table_info(fact_graduate_outcomes)").fetchall()}
        if "completion_pct" not in out_cols:
            conn.execute("ALTER TABLE fact_graduate_outcomes ADD COLUMN completion_pct REAL")

        ux_cols = {c[1] for c in conn.execute("PRAGMA table_info(fact_ux_visual_audit)").fetchall()}
        for col_name, col_def in (
            ("console_errors_json", "TEXT"),
            ("broken_images_json", "TEXT"),
            ("missing_du_anchors_json", "TEXT"),
        ):
            if col_name not in ux_cols:
                conn.execute(f"ALTER TABLE fact_ux_visual_audit ADD COLUMN {col_name} {col_def}")

        course_cols = {c[1] for c in conn.execute("PRAGMA table_info(dim_courses)").fetchall()}
        if "study_level" not in course_cols:
            conn.execute("ALTER TABLE dim_courses ADD COLUMN study_level TEXT NOT NULL DEFAULT 'UG'")

        cols = {c[1] for c in conn.execute("PRAGMA table_info(fact_course_snapshots)").fetchall()}
        for col_name, col_def in (
            ("module_source", "TEXT DEFAULT 'course_page'"),
            ("fees_home", "TEXT"),
            ("fee_home_gbp", "INTEGER"),
            ("fees_international", "TEXT"),
            ("fee_intl_gbp", "INTEGER"),
            ("ielts_overall", "REAL"),
            ("ielts_min_component", "REAL"),
            ("ib_points", "INTEGER"),
            ("english_alt_tests", "TEXT"),
            ("intl_foundation_pathway", "TEXT"),
            ("intl_entry_summary", "TEXT"),
        ):
            if col_name not in cols:
                conn.execute(f"ALTER TABLE fact_course_snapshots ADD COLUMN {col_name} {col_def}")
        conn.commit()
    finally:
        conn.close()


def sync_config_to_db(config: dict[str, Any], db_path: Path = DB_PATH) -> None:
    conn = get_conn(db_path)
    now = utc_now_iso()
    try:
        for inst in config.get("institutions", []):
            conn.execute(
                """
                INSERT INTO dim_institutions (
                    institution_id, name, ukprn, city, ons_area_code, ror_id,
                    search_aliases_json, is_hull, tef_rating,
                    times_rank, guardian_rank, cug_rank,
                    subject_rank_times, subject_rank_guardian, subject_rank_cug,
                    updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(institution_id) DO UPDATE SET
                    name = excluded.name,
                    ukprn = excluded.ukprn,
                    city = excluded.city,
                    ons_area_code = excluded.ons_area_code,
                    ror_id = excluded.ror_id,
                    search_aliases_json = excluded.search_aliases_json,
                    is_hull = excluded.is_hull,
                    tef_rating = excluded.tef_rating,
                    times_rank = excluded.times_rank,
                    guardian_rank = excluded.guardian_rank,
                    cug_rank = excluded.cug_rank,
                    subject_rank_times = excluded.subject_rank_times,
                    subject_rank_guardian = excluded.subject_rank_guardian,
                    subject_rank_cug = excluded.subject_rank_cug,
                    updated_at = excluded.updated_at
                """,
                (
                    inst["institution_id"],
                    inst["name"],
                    inst.get("ukprn"),
                    inst.get("city"),
                    inst.get("ons_area_code"),
                    inst.get("ror_id"),
                    json.dumps(inst.get("search_aliases") or [], ensure_ascii=False),
                    1 if inst.get("is_hull") else 0,
                    inst.get("tef_rating"),
                    inst.get("times_rank"),
                    inst.get("guardian_rank"),
                    inst.get("cug_rank"),
                    inst.get("subject_rank_times"),
                    inst.get("subject_rank_guardian"),
                    inst.get("subject_rank_cug"),
                    now,
                ),
            )
            conn.execute(
                "DELETE FROM bridge_institution_cohorts WHERE institution_id = ?",
                (inst["institution_id"],),
            )
            for cohort in inst.get("cohorts", []):
                conn.execute(
                    """
                    INSERT OR IGNORE INTO bridge_institution_cohorts (institution_id, cohort_name)
                    VALUES (?, ?)
                    """,
                    (inst["institution_id"], cohort),
                )

        for course in config.get("courses", []):
            study_level = (course.get("study_level") or "UG").strip().upper()
            conn.execute(
                """
                INSERT INTO dim_courses (
                    course_key, institution_id, subject_area, study_level, course_title,
                    degree_type, ucas_code, url, is_active, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                ON CONFLICT(course_key) DO UPDATE SET
                    institution_id = excluded.institution_id,
                    subject_area = excluded.subject_area,
                    study_level = excluded.study_level,
                    course_title = excluded.course_title,
                    degree_type = excluded.degree_type,
                    ucas_code = excluded.ucas_code,
                    url = excluded.url,
                    updated_at = excluded.updated_at
                """,
                (
                    course["course_key"],
                    course["institution_id"],
                    course["subject_area"],
                    study_level,
                    course["course_title"],
                    course.get("degree_type"),
                    course.get("ucas_code"),
                    course["url"],
                    now,
                ),
            )
            conn.execute(
                "DELETE FROM bridge_course_cohorts WHERE course_key = ?",
                (course["course_key"],),
            )
            for c_cohort in course.get("cohorts", []):
                conn.execute(
                    """
                    INSERT OR IGNORE INTO bridge_course_cohorts (course_key, cohort_name)
                    VALUES (?, ?)
                    """,
                    (course["course_key"], c_cohort),
                )
        conn.commit()
    finally:
        conn.close()


def update_course_http_info(
    course_key: str, resolved_url: str, http_status: int, cms_platform: str | None = None, db_path: Path = DB_PATH
) -> None:
    conn = get_conn(db_path)
    try:
        conn.execute(
            "UPDATE dim_courses SET resolved_url = ?, http_status = ?, updated_at = ? WHERE course_key = ?",
            (resolved_url, http_status, utc_now_iso(), course_key),
        )
        if cms_platform:
            conn.execute(
                """
                UPDATE dim_institutions
                SET cms_platform = ?
                WHERE institution_id = (SELECT institution_id FROM dim_courses WHERE course_key = ?)
                """,
                (cms_platform, course_key),
            )
        conn.commit()
    finally:
        conn.close()


def get_cached_extraction_by_hash(
    course_key: str, content_hash: str, db_path: Path = DB_PATH
) -> dict[str, Any] | None:
    """Return a prior LLM-populated snapshot if this exact page hash was already extracted."""
    conn = get_conn(db_path)
    try:
        row = conn.execute(
            """
            SELECT * FROM fact_course_snapshots
            WHERE course_key = ? AND content_hash = ? AND llm_model IS NOT NULL AND llm_model != ''
            ORDER BY snapshot_id DESC LIMIT 1
            """,
            (course_key, content_hash),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def get_latest_snapshot(
    course_key: str, is_wayback: bool = False, db_path: Path = DB_PATH
) -> dict[str, Any] | None:
    conn = get_conn(db_path)
    try:
        row = conn.execute(
            """
            SELECT * FROM fact_course_snapshots
            WHERE course_key = ? AND is_wayback_baseline = ?
            ORDER BY snapshot_id DESC LIMIT 1
            """,
            (course_key, 1 if is_wayback else 0),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def save_snapshot(snapshot: dict[str, Any], db_path: Path = DB_PATH) -> int:
    conn = get_conn(db_path)
    try:
        cur = conn.execute(
            """
            INSERT INTO fact_course_snapshots (
                snapshot_date, course_key, source_url, is_wayback_baseline, wayback_timestamp,
                content_hash, word_count,
                entry_requirements, ucas_tariff_min, ucas_tariff_max,
                ielts_overall, ielts_min_component, ib_points,
                english_alt_tests, intl_foundation_pathway, intl_entry_summary,
                fees_home, fee_home_gbp, fees_international, fee_intl_gbp,
                international_opportunities, modules_yr1, modules_yr2, modules_yr3,
                assessments, usps, equipment_facilities, authentic_learning,
                employability_outcomes, accreditations, subject_ranking_claimed,
                talking_heads_count, talking_heads_summary, other_programmes, module_source,
                evidence_json, llm_model, scrape_status, scrape_notes
            ) VALUES (
                :snapshot_date, :course_key, :source_url, :is_wayback_baseline, :wayback_timestamp,
                :content_hash, :word_count,
                :entry_requirements, :ucas_tariff_min, :ucas_tariff_max,
                :ielts_overall, :ielts_min_component, :ib_points,
                :english_alt_tests, :intl_foundation_pathway, :intl_entry_summary,
                :fees_home, :fee_home_gbp, :fees_international, :fee_intl_gbp,
                :international_opportunities, :modules_yr1, :modules_yr2, :modules_yr3,
                :assessments, :usps, :equipment_facilities, :authentic_learning,
                :employability_outcomes, :accreditations, :subject_ranking_claimed,
                :talking_heads_count, :talking_heads_summary, :other_programmes, :module_source,
                :evidence_json, :llm_model, :scrape_status, :scrape_notes
            )
            """,
            snapshot,
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def _norm_val(val: Any) -> str:
    if val is None:
        return ""
    return " ".join(str(val).strip().split())


def compute_and_save_diffs(
    course_key: str,
    old_snap: dict[str, Any],
    new_snap: dict[str, Any],
    old_id: int,
    new_id: int,
    comparison_type: str = "live_diff",
    db_path: Path = DB_PATH,
) -> list[dict[str, Any]]:
    """Compare tracked fields between two snapshots and record deltas in fact_course_changes."""
    changes: list[dict[str, Any]] = []
    now = utc_now_iso()

    for field in TRACKED_DIFF_FIELDS:
        old_v = _norm_val(old_snap.get(field))
        new_v = _norm_val(new_snap.get(field))
        if old_v == new_v:
            continue
        if not old_v and new_v:
            ctype = "added"
        elif old_v and not new_v:
            ctype = "removed"
        else:
            ctype = "modified"
        changes.append(
            {
                "detected_date": now,
                "course_key": course_key,
                "from_snapshot_id": old_id,
                "to_snapshot_id": new_id,
                "comparison_type": comparison_type,
                "field_name": field,
                "old_value": old_v,
                "new_value": new_v,
                "change_type": ctype,
            }
        )

    if changes:
        conn = get_conn(db_path)
        try:
            # Avoid duplicating identical wayback_12m diffs on re-runs
            if comparison_type == "wayback_12m":
                conn.execute(
                    "DELETE FROM fact_course_changes WHERE course_key = ? AND comparison_type = 'wayback_12m'",
                    (course_key,),
                )
            conn.executemany(
                """
                INSERT INTO fact_course_changes (
                    detected_date, course_key, from_snapshot_id, to_snapshot_id,
                    comparison_type, field_name, old_value, new_value, change_type
                ) VALUES (
                    :detected_date, :course_key, :from_snapshot_id, :to_snapshot_id,
                    :comparison_type, :field_name, :old_value, :new_value, :change_type
                )
                """,
                changes,
            )
            conn.commit()
        finally:
            conn.close()

    return changes


def log_api_usage(
    provider: str,
    model_or_endpoint: str,
    course_key: str,
    status: str,
    input_tokens: int = 0,
    output_tokens: int = 0,
    total_tokens: int = 0,
    estimated_cost_usd: float = 0.0,
    latency_ms: int = 0,
    db_path: Path = DB_PATH,
) -> None:
    conn = get_conn(db_path)
    try:
        conn.execute(
            """
            INSERT INTO fact_api_usage (
                called_at, provider, model_or_endpoint, course_key, status,
                input_tokens, output_tokens, total_tokens, estimated_cost_usd, latency_ms
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                utc_now_iso(),
                provider,
                model_or_endpoint,
                course_key,
                status,
                int(input_tokens or 0),
                int(output_tokens or 0),
                int(total_tokens or (int(input_tokens or 0) + int(output_tokens or 0))),
                float(estimated_cost_usd or 0.0),
                int(latency_ms or 0),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def backfill_usage_if_empty(db_path: Path = DB_PATH) -> None:
    """Seed fact_api_usage from existing snapshots/SEO rows if this is a fresh upgrade."""
    conn = get_conn(db_path)
    try:
        count = conn.execute("SELECT COUNT(*) FROM fact_api_usage").fetchone()[0]
        if count > 0:
            return
        snaps = conn.execute(
            "SELECT snapshot_date, course_key, llm_model, word_count FROM fact_course_snapshots WHERE llm_model IS NOT NULL AND llm_model != ''"
        ).fetchall()
        for s in snaps:
            est_in = int((s["word_count"] or 2500) * 1.35) + 450
            est_out = 650
            est_cost = (est_in / 1_000_000) * 0.15 + (est_out / 1_000_000) * 0.60
            conn.execute(
                """
                INSERT INTO fact_api_usage (
                    called_at, provider, model_or_endpoint, course_key, status,
                    input_tokens, output_tokens, total_tokens, estimated_cost_usd, latency_ms
                ) VALUES (?, 'gemini', ?, ?, 'ok_backfilled', ?, ?, ?, ?, 0)
                """,
                (s["snapshot_date"], s["llm_model"], s["course_key"], est_in, est_out, est_in + est_out, round(est_cost, 6)),
            )
        seos = conn.execute(
            "SELECT audit_date, course_key, device, psi_status FROM fact_web_seo_metrics WHERE psi_status != 'skipped'"
        ).fetchall()
        for m in seos:
            conn.execute(
                """
                INSERT INTO fact_api_usage (
                    called_at, provider, model_or_endpoint, course_key, status,
                    input_tokens, output_tokens, total_tokens, estimated_cost_usd, latency_ms
                ) VALUES (?, 'pagespeed', ?, ?, ?, 0, 0, 0, 0.0, 0)
                """,
                (m["audit_date"], f"psi-{m['device']}", m["course_key"], m["psi_status"]),
            )
        conn.commit()
    finally:
        conn.close()


def get_cached_intl_req_by_hash(
    institution_id: str, country: str, content_hash: str, db_path: Path = DB_PATH
) -> dict[str, Any] | None:
    conn = get_conn(db_path)
    try:
        row = conn.execute(
            """
            SELECT * FROM fact_intl_country_reqs
            WHERE institution_id = ? AND country = ? AND content_hash = ?
              AND llm_model IS NOT NULL AND llm_model != ''
            ORDER BY req_id DESC LIMIT 1
            """,
            (institution_id, country, content_hash),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def save_intl_country_req(rec: dict[str, Any], db_path: Path = DB_PATH) -> int:
    conn = get_conn(db_path)
    try:
        cur = conn.execute(
            """
            INSERT INTO fact_intl_country_reqs (
                snapshot_date, institution_id, country, source_url, content_hash,
                primary_qualification, direct_entry_ug, required_score_summary,
                normalised_pct_min, english_waiver_accepted, english_waiver_details,
                foundation_or_pathway_notes, evidence_quote, llm_model
            ) VALUES (
                :snapshot_date, :institution_id, :country, :source_url, :content_hash,
                :primary_qualification, :direct_entry_ug, :required_score_summary,
                :normalised_pct_min, :english_waiver_accepted, :english_waiver_details,
                :foundation_or_pathway_notes, :evidence_quote, :llm_model
            )
            """,
            rec,
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def save_web_seo_metric(metric: dict[str, Any], db_path: Path = DB_PATH) -> None:
    payload = {
        "crux_lcp_p75_ms": None,
        "crux_inp_p75_ms": None,
        "crux_cls_p75": None,
        "crux_scope": None,
        **metric,
    }
    conn = get_conn(db_path)
    try:
        conn.execute(
            """
            INSERT INTO fact_web_seo_metrics (
                audit_date, course_key, url, device,
                perf_score, accessibility_score, best_practices_score, seo_score,
                lcp_ms, cls, inp_ms,
                crux_lcp_p75_ms, crux_inp_p75_ms, crux_cls_p75, crux_scope,
                title_tag, title_len, meta_description, meta_desc_len,
                h1_count, h2_count, word_count, canonical_url,
                missing_alt_count, total_images, schema_types,
                has_course_schema, has_faq_schema, has_video_schema,
                chat_widget, sticky_cta_detected, cms_platform, martech_pixels, psi_status
            ) VALUES (
                :audit_date, :course_key, :url, :device,
                :perf_score, :accessibility_score, :best_practices_score, :seo_score,
                :lcp_ms, :cls, :inp_ms,
                :crux_lcp_p75_ms, :crux_inp_p75_ms, :crux_cls_p75, :crux_scope,
                :title_tag, :title_len, :meta_description, :meta_desc_len,
                :h1_count, :h2_count, :word_count, :canonical_url,
                :missing_alt_count, :total_images, :schema_types,
                :has_course_schema, :has_faq_schema, :has_video_schema,
                :chat_widget, :sticky_cta_detected, :cms_platform, :martech_pixels, :psi_status
            )
            """,
            payload,
        )
        conn.commit()
    finally:
        conn.close()


# =============================================================================
# Layer 3 (Beta): Applicant Sentiment & NSS Storage Helpers
# =============================================================================


def get_cached_sentiment_by_hash(
    institution_id: str,
    subject_area: str,
    content_hash: str,
    db_path: Path = DB_PATH,
) -> list[dict[str, Any]] | None:
    """Return prior LLM-populated 6-aspect rows if this exact corpus hash was already analysed."""
    conn = get_conn(db_path)
    try:
        latest_row = conn.execute(
            """
            SELECT snapshot_date FROM fact_sentiment_aspects
            WHERE institution_id = ? AND subject_area = ? AND content_hash = ?
              AND llm_model IS NOT NULL AND llm_model != ''
            ORDER BY aspect_row_id DESC LIMIT 1
            """,
            (institution_id, subject_area, content_hash),
        ).fetchone()
        if not latest_row:
            return None
        rows = conn.execute(
            """
            SELECT * FROM fact_sentiment_aspects
            WHERE institution_id = ? AND subject_area = ? AND content_hash = ?
              AND snapshot_date = ?
            ORDER BY aspect_row_id ASC
            """,
            (institution_id, subject_area, content_hash, latest_row["snapshot_date"]),
        ).fetchall()
        return [dict(r) for r in rows] if rows else None
    finally:
        conn.close()


def save_sentiment_mentions(
    institution_id: str,
    subject_area: str,
    mentions: list[dict[str, Any]],
    per_mention_sentiments: dict[str, Any] | None = None,
    content_hash: str = "",
    db_path: Path = DB_PATH,
    replace_existing: bool = True,
) -> int:
    """Persist harvested applicant/student mentions for (institution_id, subject_area)."""
    if not mentions:
        return 0
    conn = get_conn(db_path)
    now = utc_now_iso()
    per_map = per_mention_sentiments or {}
    saved = 0
    try:
        if replace_existing:
            conn.execute(
                """
                DELETE FROM fact_sentiment_mentions
                WHERE institution_id = ? AND subject_area = ?
                """,
                (institution_id, subject_area),
            )
        for m in mentions:
            ext_id = str(m.get("external_id") or "").strip()
            platform = str(m.get("source_platform") or "reddit").strip()
            if not ext_id:
                continue
            if not replace_existing:
                conn.execute(
                    """
                    DELETE FROM fact_sentiment_mentions
                    WHERE institution_id = ? AND subject_area = ? AND source_platform = ? AND external_id = ?
                    """,
                    (institution_id, subject_area, platform, ext_id),
                )
            sent = per_map.get(ext_id) if isinstance(per_map.get(ext_id), dict) else {}
            conn.execute(
                """
                INSERT INTO fact_sentiment_mentions (
                    harvested_at, institution_id, subject_area, source_platform, external_id,
                    query_scope, title, excerpt, url, published_at, upvotes, comment_count,
                    sentiment_score, sentiment_label, primary_aspect, content_hash
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    now,
                    institution_id,
                    subject_area,
                    platform,
                    ext_id,
                    m.get("query_scope") or "subject_specific",
                    m.get("title") or "",
                    m.get("excerpt") or "",
                    m.get("url") or "",
                    m.get("published_at") or "",
                    int(m.get("upvotes") or 0),
                    int(m.get("comment_count") or 0),
                    sent.get("sentiment_score"),
                    sent.get("sentiment_label"),
                    sent.get("primary_aspect"),
                    content_hash,
                ),
            )
            saved += 1
        conn.commit()
        return saved
    finally:
        conn.close()


def save_sentiment_aspects(
    institution_id: str,
    subject_area: str,
    extracted: dict[str, Any],
    content_hash: str,
    db_path: Path = DB_PATH,
) -> int:
    """Persist all 6 extracted sentiment aspects for an institution x subject snapshot."""
    aspects = extracted.get("aspects") or []
    if not aspects:
        return 0
    conn = get_conn(db_path)
    now = utc_now_iso()
    top_qs = extracted.get("top_applicant_questions") or []
    top_qs_str = " ; ".join(str(q).strip() for q in top_qs if str(q).strip()) if isinstance(top_qs, list) else str(top_qs)
    try:
        rows_to_insert = []
        for asp in aspects:
            rows_to_insert.append(
                {
                    "snapshot_date": now,
                    "institution_id": institution_id,
                    "subject_area": subject_area,
                    "aspect_key": asp["aspect_key"],
                    "aspect_label": asp.get("aspect_label") or asp["aspect_key"],
                    "sentiment_score": asp.get("sentiment_score"),
                    "sentiment_label": asp.get("sentiment_label") or "Not Discussed",
                    "mention_count": int(asp.get("mention_count") or 0),
                    "key_themes": asp.get("key_themes") or "",
                    "praise_points": asp.get("praise_points") or "",
                    "friction_points": asp.get("friction_points") or "",
                    "verbatim_quote": asp.get("verbatim_quote") or "",
                    "quote_source_url": asp.get("quote_source_url") or "",
                    "overall_sentiment_score": extracted.get("overall_sentiment_score"),
                    "overall_label": extracted.get("overall_label") or "Insufficient Data",
                    "executive_summary": extracted.get("executive_summary") or "",
                    "top_applicant_questions": top_qs_str,
                    "data_source": extracted.get("data_source") or "reddit_live",
                    "content_hash": content_hash,
                    "llm_model": extracted.get("llm_model") or "",
                }
            )
        conn.executemany(
            """
            INSERT INTO fact_sentiment_aspects (
                snapshot_date, institution_id, subject_area, aspect_key, aspect_label,
                sentiment_score, sentiment_label, mention_count, key_themes,
                praise_points, friction_points, verbatim_quote, quote_source_url,
                overall_sentiment_score, overall_label, executive_summary,
                top_applicant_questions, data_source, content_hash, llm_model
            ) VALUES (
                :snapshot_date, :institution_id, :subject_area, :aspect_key, :aspect_label,
                :sentiment_score, :sentiment_label, :mention_count, :key_themes,
                :praise_points, :friction_points, :verbatim_quote, :quote_source_url,
                :overall_sentiment_score, :overall_label, :executive_summary,
                :top_applicant_questions, :data_source, :content_hash, :llm_model
            )
            """,
            rows_to_insert,
        )
        conn.commit()
        return len(rows_to_insert)
    finally:
        conn.close()


def get_latest_nss_metric(
    institution_id: str,
    subject_area: str,
    source_type: str | None = None,
    db_path: Path = DB_PATH,
) -> dict[str, Any] | None:
    conn = get_conn(db_path)
    try:
        if source_type:
            row = conn.execute(
                """
                SELECT * FROM fact_nss_metrics
                WHERE institution_id = ? AND subject_area = ? AND source_type = ?
                ORDER BY nss_id DESC LIMIT 1
                """,
                (institution_id, subject_area, source_type),
            ).fetchone()
        else:
            row = conn.execute(
                """
                SELECT * FROM fact_nss_metrics
                WHERE institution_id = ? AND subject_area = ?
                ORDER BY CASE WHEN source_type = 'ofs_csv' THEN 0 ELSE 1 END, nss_id DESC
                LIMIT 1
                """,
                (institution_id, subject_area),
            ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def save_nss_metric(rec: dict[str, Any], db_path: Path = DB_PATH) -> int:
    conn = get_conn(db_path)
    try:
        cur = conn.execute(
            """
            INSERT INTO fact_nss_metrics (
                snapshot_date, institution_id, ukprn, subject_area, subject_level, survey_year,
                overall_positivity_pct, teaching_pct, learning_opps_pct,
                assessment_feedback_pct, academic_support_pct, organisation_mgmt_pct,
                learning_resources_pct, student_voice_pct, response_rate_pct,
                respondents_count, benchmark_delta_pct, source_type, source_url, notes, llm_model
            ) VALUES (
                :snapshot_date, :institution_id, :ukprn, :subject_area, :subject_level, :survey_year,
                :overall_positivity_pct, :teaching_pct, :learning_opps_pct,
                :assessment_feedback_pct, :academic_support_pct, :organisation_mgmt_pct,
                :learning_resources_pct, :student_voice_pct, :response_rate_pct,
                :respondents_count, :benchmark_delta_pct, :source_type, :source_url, :notes, :llm_model
            )
            """,
            rec,
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


# =============================================================================
# Phase 2: Open Data Enrichment Storage Helpers
# =============================================================================


def save_graduate_outcome(rec: dict[str, Any], db_path: Path = DB_PATH) -> int:
    """Persist a Discover Uni / OfS graduate outcome & continuation row."""
    payload = {
        "snapshot_date": rec.get("snapshot_date") or utc_now_iso(),
        "institution_id": rec["institution_id"],
        "ukprn": rec.get("ukprn") or "",
        "subject_area": rec["subject_area"],
        "survey_year": rec.get("survey_year") or "",
        "median_salary_15m_gbp": rec.get("median_salary_15m_gbp"),
        "highly_skilled_pct": rec.get("highly_skilled_pct"),
        "in_work_or_study_pct": rec.get("in_work_or_study_pct"),
        "continuation_pct": rec.get("continuation_pct"),
        "completion_pct": rec.get("completion_pct"),
        "first_or_21_pct": rec.get("first_or_21_pct"),
        "data_source": rec.get("data_source") or "discover_uni_csv",
        "source_url": rec.get("source_url") or "",
    }
    conn = get_conn(db_path)
    try:
        cur = conn.execute(
            """
            INSERT INTO fact_graduate_outcomes (
                snapshot_date, institution_id, ukprn, subject_area, survey_year,
                median_salary_15m_gbp, highly_skilled_pct, in_work_or_study_pct,
                continuation_pct, completion_pct, first_or_21_pct, data_source, source_url
            ) VALUES (
                :snapshot_date, :institution_id, :ukprn, :subject_area, :survey_year,
                :median_salary_15m_gbp, :highly_skilled_pct, :in_work_or_study_pct,
                :continuation_pct, :completion_pct, :first_or_21_pct, :data_source, :source_url
            )
            """,
            payload,
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def save_intl_enrolments(records: list[dict[str, Any]], db_path: Path = DB_PATH) -> int:
    """Upsert HESA provider-by-domicile international enrolment records."""
    if not records:
        return 0
    conn = get_conn(db_path)
    now = utc_now_iso()
    saved = 0
    try:
        for rec in records:
            conn.execute(
                """
                DELETE FROM fact_intl_enrolments
                WHERE institution_id = ? AND academic_year = ? AND country = ?
                """,
                (rec["institution_id"], rec["academic_year"], rec["country"]),
            )
            conn.execute(
                """
                INSERT INTO fact_intl_enrolments (
                    snapshot_date, institution_id, ukprn, academic_year, country,
                    ug_enrolments, pg_enrolments, total_enrolments, data_source
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rec.get("snapshot_date") or now,
                    rec["institution_id"],
                    rec.get("ukprn") or "",
                    rec["academic_year"],
                    rec["country"],
                    int(rec.get("ug_enrolments") or 0),
                    int(rec.get("pg_enrolments") or 0),
                    int(rec.get("total_enrolments") or 0),
                    rec.get("data_source") or "hesa_csv",
                ),
            )
            saved += 1
        conn.commit()
        return saved
    finally:
        conn.close()


def save_ukvi_visa_trends(records: list[dict[str, Any]], db_path: Path = DB_PATH) -> int:
    """Upsert Home Office UKVI quarterly student visa grant records."""
    if not records:
        return 0
    conn = get_conn(db_path)
    now = utc_now_iso()
    saved = 0
    try:
        for rec in records:
            conn.execute(
                """
                DELETE FROM fact_ukvi_visa_trends
                WHERE quarter = ? AND country = ?
                """,
                (rec["quarter"], rec["country"]),
            )
            conn.execute(
                """
                INSERT INTO fact_ukvi_visa_trends (
                    snapshot_date, quarter, country, student_visas_granted,
                    yoy_change_pct, data_source
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    rec.get("snapshot_date") or now,
                    rec["quarter"],
                    rec["country"],
                    int(rec.get("student_visas_granted") or 0),
                    rec.get("yoy_change_pct"),
                    rec.get("data_source") or "ukvi_csv",
                ),
            )
            saved += 1
        conn.commit()
        return saved
    finally:
        conn.close()


def save_city_affordability(records: list[dict[str, Any]], db_path: Path = DB_PATH) -> int:
    """Upsert ONS private rental / city affordability records per institution."""
    if not records:
        return 0
    conn = get_conn(db_path)
    now = utc_now_iso()
    saved = 0
    try:
        for rec in records:
            conn.execute(
                """
                DELETE FROM fact_city_affordability
                WHERE institution_id = ? AND reference_period = ?
                """,
                (rec["institution_id"], rec.get("reference_period") or ""),
            )
            conn.execute(
                """
                INSERT INTO fact_city_affordability (
                    snapshot_date, institution_id, city, ons_area_code, reference_period,
                    median_monthly_rent_gbp, one_bed_rent_gbp, rent_yoy_pct,
                    affordability_rank_in_cohort, data_source
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rec.get("snapshot_date") or now,
                    rec["institution_id"],
                    rec.get("city") or "",
                    rec.get("ons_area_code") or "",
                    rec.get("reference_period") or "",
                    rec.get("median_monthly_rent_gbp"),
                    rec.get("one_bed_rent_gbp"),
                    rec.get("rent_yoy_pct"),
                    rec.get("affordability_rank_in_cohort"),
                    rec.get("data_source") or "ons_pipr_csv",
                ),
            )
            saved += 1
        conn.commit()
        return saved
    finally:
        conn.close()


def save_research_metric(rec: dict[str, Any], db_path: Path = DB_PATH) -> int:
    """Persist an OpenAlex trailing-window research momentum record."""
    payload = {
        "snapshot_date": rec.get("snapshot_date") or utc_now_iso(),
        "institution_id": rec["institution_id"],
        "subject_area": rec["subject_area"],
        "window_years": int(rec.get("window_years") or 3),
        "works_count_3yr": int(rec.get("works_count_3yr") or 0),
        "cited_by_count_3yr": int(rec.get("cited_by_count_3yr") or 0),
        "citations_per_work": float(rec.get("citations_per_work") or 0.0),
        "open_access_pct": rec.get("open_access_pct"),
        "top_research_topics": rec.get("top_research_topics") or "",
        "openalex_url": rec.get("openalex_url") or "",
    }
    conn = get_conn(db_path)
    try:
        cur = conn.execute(
            """
            INSERT INTO fact_research_metrics (
                snapshot_date, institution_id, subject_area, window_years,
                works_count_3yr, cited_by_count_3yr, citations_per_work,
                open_access_pct, top_research_topics, openalex_url
            ) VALUES (
                :snapshot_date, :institution_id, :subject_area, :window_years,
                :works_count_3yr, :cited_by_count_3yr, :citations_per_work,
                :open_access_pct, :top_research_topics, :openalex_url
            )
            """,
            payload,
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def save_discover_uni_assessment(rec: dict[str, Any], db_path: Path = DB_PATH) -> int:
    """Persist a Discover Uni statutory profile & assessment methods record per course."""
    payload = {
        "snapshot_date": rec.get("snapshot_date") or utc_now_iso(),
        "course_key": rec["course_key"],
        "institution_id": rec["institution_id"],
        "ukprn": rec.get("ukprn") or "",
        "subject_area": rec.get("subject_area") or "",
        "discover_uni_url": rec.get("discover_uni_url") or "",
        "discover_uni_status": rec.get("discover_uni_status") or "ok",
        "course_title_official": rec.get("course_title_official") or "",
        "assurl": rec.get("assurl") or "",
        "lturl": rec.get("lturl") or "",
        "employurl": rec.get("employurl") or "",
        "accreditations_statutory": rec.get("accreditations_statutory") or "",
        "nss_assessment_pct": rec.get("nss_assessment_pct"),
        "nss_teaching_pct": rec.get("nss_teaching_pct"),
        "entry_alevel_pct": rec.get("entry_alevel_pct"),
        "entry_other_he_pct": rec.get("entry_other_he_pct"),
        "entry_access_pct": rec.get("entry_access_pct"),
        "entry_foundation_pct": rec.get("entry_foundation_pct"),
        "entry_other_pct": rec.get("entry_other_pct"),
        "continuation_pct": rec.get("continuation_pct"),
        "go_in_work_study_pct": rec.get("go_in_work_study_pct"),
        "go_highly_skilled_pct": rec.get("go_highly_skilled_pct"),
        "go_useful_pct": rec.get("go_useful_pct"),
        "go_meaningful_pct": rec.get("go_meaningful_pct"),
        "go_future_pct": rec.get("go_future_pct"),
        "salary_15m_gbp": rec.get("salary_15m_gbp"),
        "salary_3yr_gbp": rec.get("salary_3yr_gbp"),
        "salary_5yr_gbp": rec.get("salary_5yr_gbp"),
        "accordion_types": rec.get("accordion_types") or "",
        "hidden_snippets_recovered": int(rec.get("hidden_snippets_recovered") or 0),
        "assessment_style": rec.get("assessment_style") or "No Results Found",
        "evidence_level": rec.get("evidence_level") or "No Results Found",
        "coursework_pct": rec.get("coursework_pct"),
        "exam_pct": rec.get("exam_pct"),
        "practical_pct": rec.get("practical_pct"),
        "assessment_formats": rec.get("assessment_formats") or "",
        "assessment_summary": rec.get("assessment_summary") or "",
        "spec_cycle": rec.get("spec_cycle") or "",
        "assessment_source_type": rec.get("assessment_source_type") or "not_found",
        "assessment_source_url": rec.get("assessment_source_url") or "",
        "missing_flag": int(rec.get("missing_flag") or 0),
        "missing_reason": rec.get("missing_reason") or "",
    }
    conn = get_conn(db_path)
    try:
        conn.execute(
            "DELETE FROM fact_discover_uni_assessment WHERE course_key = ?",
            (payload["course_key"],),
        )
        cur = conn.execute(
            """
            INSERT INTO fact_discover_uni_assessment (
                snapshot_date, course_key, institution_id, ukprn, subject_area,
                discover_uni_url, discover_uni_status, course_title_official,
                assurl, lturl, employurl, accreditations_statutory,
                nss_assessment_pct, nss_teaching_pct,
                entry_alevel_pct, entry_other_he_pct, entry_access_pct, entry_foundation_pct, entry_other_pct,
                continuation_pct, go_in_work_study_pct, go_highly_skilled_pct,
                go_useful_pct, go_meaningful_pct, go_future_pct,
                salary_15m_gbp, salary_3yr_gbp, salary_5yr_gbp,
                accordion_types, hidden_snippets_recovered,
                assessment_style, evidence_level,
                coursework_pct, exam_pct, practical_pct,
                assessment_formats, assessment_summary, spec_cycle,
                assessment_source_type, assessment_source_url,
                missing_flag, missing_reason
            ) VALUES (
                :snapshot_date, :course_key, :institution_id, :ukprn, :subject_area,
                :discover_uni_url, :discover_uni_status, :course_title_official,
                :assurl, :lturl, :employurl, :accreditations_statutory,
                :nss_assessment_pct, :nss_teaching_pct,
                :entry_alevel_pct, :entry_other_he_pct, :entry_access_pct, :entry_foundation_pct, :entry_other_pct,
                :continuation_pct, :go_in_work_study_pct, :go_highly_skilled_pct,
                :go_useful_pct, :go_meaningful_pct, :go_future_pct,
                :salary_15m_gbp, :salary_3yr_gbp, :salary_5yr_gbp,
                :accordion_types, :hidden_snippets_recovered,
                :assessment_style, :evidence_level,
                :coursework_pct, :exam_pct, :practical_pct,
                :assessment_formats, :assessment_summary, :spec_cycle,
                :assessment_source_type, :assessment_source_url,
                :missing_flag, :missing_reason
            )
            """,
            payload,
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def patch_snapshot_assessments(
    course_key: str, assessments_text: str, db_path: Path = DB_PATH
) -> bool:
    """
    If the latest live snapshot for course_key has missing/blank assessments
    ('Not stated on page'), upgrade it with newly decoded accordion/ASSURL assessment copy.
    """
    if not assessments_text or assessments_text.strip().lower() in ("no results found", "not stated on page"):
        return False
    conn = get_conn(db_path)
    try:
        row = conn.execute(
            """
            SELECT snapshot_id, assessments FROM fact_course_snapshots
            WHERE course_key = ? AND is_wayback_baseline = 0
            ORDER BY snapshot_id DESC LIMIT 1
            """,
            (course_key,),
        ).fetchone()
        if not row:
            return False
        cur_val = (row["assessments"] or "").strip().lower()
        if not cur_val or cur_val.startswith("not stated") or cur_val.startswith("skipped"):
            conn.execute(
                "UPDATE fact_course_snapshots SET assessments = ? WHERE snapshot_id = ?",
                (assessments_text.strip(), row["snapshot_id"]),
            )
            conn.commit()
            return True
        return False
    finally:
        conn.close()


def save_ux_visual_audit(rec: dict[str, Any], db_path: Path = DB_PATH) -> int:
    """Persist a Layer A (deterministic) + Layer B (visual rubric) UX audit record per course."""
    payload = {
        "snapshot_date": rec.get("snapshot_date") or utc_now_iso(),
        "course_key": rec["course_key"],
        "institution_id": rec["institution_id"],
        "subject_area": rec.get("subject_area") or "",
        "source_url": rec.get("source_url") or "",
        "ux_status": rec.get("ux_status") or "ok",
        "http_status": int(rec.get("http_status") or 0),
        "desktop_screenshot_rel": rec.get("desktop_screenshot_rel") or "",
        "mobile_screenshot_rel": rec.get("mobile_screenshot_rel") or "",
        "deterministic_ux_score": rec.get("deterministic_ux_score"),
        "visual_ux_score": rec.get("visual_ux_score"),
        "overall_ux_score": rec.get("overall_ux_score"),
        "cma_completeness_score": rec.get("cma_completeness_score"),
        "tech_hygiene_score": rec.get("tech_hygiene_score"),
        "scannability_score": rec.get("scannability_score"),
        "mobile_fold_score": rec.get("mobile_fold_score"),
        "media_proof_score": rec.get("media_proof_score"),
        "assurl_anchor_checked": rec.get("assurl_anchor_checked") or "",
        "assurl_anchor_broken": int(rec.get("assurl_anchor_broken") or 0),
        "broken_images_count": int(rec.get("broken_images_count") or 0),
        "content_images_count": int(rec.get("content_images_count") or 0),
        "video_embeds_count": int(rec.get("video_embeds_count") or 0),
        "console_errors_count": int(rec.get("console_errors_count") or 0),
        "console_errors_json": rec.get("console_errors_json") or "[]",
        "broken_images_json": rec.get("broken_images_json") or "[]",
        "missing_du_anchors_json": rec.get("missing_du_anchors_json") or "[]",
        "avg_paragraph_words": rec.get("avg_paragraph_words"),
        "long_paragraphs_count": int(rec.get("long_paragraphs_count") or 0),
        "flesch_reading_ease": rec.get("flesch_reading_ease"),
        "mobile_h1_above_fold": int(rec.get("mobile_h1_above_fold") or 0),
        "mobile_cta_above_fold": int(rec.get("mobile_cta_above_fold") or 0),
        "mobile_hero_img_above_fold": int(rec.get("mobile_hero_img_above_fold") or 0),
        "floating_overlays_count": int(rec.get("floating_overlays_count") or 0),
        "rubric_modernity": rec.get("rubric_modernity"),
        "rubric_above_fold": rec.get("rubric_above_fold"),
        "rubric_scannability": rec.get("rubric_scannability"),
        "rubric_clutter": rec.get("rubric_clutter"),
        "rubric_trust": rec.get("rubric_trust"),
        "visual_strengths": rec.get("visual_strengths") or "",
        "visual_weaknesses": rec.get("visual_weaknesses") or "",
        "visual_verdict": rec.get("visual_verdict") or "",
        "llm_model": rec.get("llm_model") or "",
        "missing_flag": int(rec.get("missing_flag") or 0),
        "missing_reason": rec.get("missing_reason") or "",
    }
    conn = get_conn(db_path)
    try:
        conn.execute(
            "DELETE FROM fact_ux_visual_audit WHERE course_key = ?",
            (payload["course_key"],),
        )
        cur = conn.execute(
            """
            INSERT INTO fact_ux_visual_audit (
                snapshot_date, course_key, institution_id, subject_area, source_url,
                ux_status, http_status, desktop_screenshot_rel, mobile_screenshot_rel,
                deterministic_ux_score, visual_ux_score, overall_ux_score,
                cma_completeness_score, tech_hygiene_score, scannability_score,
                mobile_fold_score, media_proof_score,
                assurl_anchor_checked, assurl_anchor_broken,
                broken_images_count, content_images_count, video_embeds_count, console_errors_count,
                console_errors_json, broken_images_json, missing_du_anchors_json,
                avg_paragraph_words, long_paragraphs_count, flesch_reading_ease,
                mobile_h1_above_fold, mobile_cta_above_fold, mobile_hero_img_above_fold, floating_overlays_count,
                rubric_modernity, rubric_above_fold, rubric_scannability, rubric_clutter, rubric_trust,
                visual_strengths, visual_weaknesses, visual_verdict, llm_model,
                missing_flag, missing_reason
            ) VALUES (
                :snapshot_date, :course_key, :institution_id, :subject_area, :source_url,
                :ux_status, :http_status, :desktop_screenshot_rel, :mobile_screenshot_rel,
                :deterministic_ux_score, :visual_ux_score, :overall_ux_score,
                :cma_completeness_score, :tech_hygiene_score, :scannability_score,
                :mobile_fold_score, :media_proof_score,
                :assurl_anchor_checked, :assurl_anchor_broken,
                :broken_images_count, :content_images_count, :video_embeds_count, :console_errors_count,
                :console_errors_json, :broken_images_json, :missing_du_anchors_json,
                :avg_paragraph_words, :long_paragraphs_count, :flesch_reading_ease,
                :mobile_h1_above_fold, :mobile_cta_above_fold, :mobile_hero_img_above_fold, :floating_overlays_count,
                :rubric_modernity, :rubric_above_fold, :rubric_scannability, :rubric_clutter, :rubric_trust,
                :visual_strengths, :visual_weaknesses, :visual_verdict, :llm_model,
                :missing_flag, :missing_reason
            )
            """,
            payload,
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def get_latest_institution_accommodation(
    institution_id: str, db_path: Path = DB_PATH
) -> dict[str, Any] | None:
    conn = get_conn(db_path)
    try:
        row = conn.execute(
            """
            SELECT * FROM fact_institution_accommodation
            WHERE institution_id = ?
            ORDER BY snapshot_date DESC, accom_id DESC
            LIMIT 1
            """,
            (institution_id,),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def save_institution_accommodation(
    institution_id: str,
    source_url: str,
    data: dict[str, Any],
    price_page_url: str | None = None,
    content_hash: str | None = None,
    llm_model: str = "",
    status: str = "ok",
    notes: str = "",
    db_path: Path = DB_PATH,
) -> int:
    def _num(v: Any) -> float | None:
        if v is None or v == "":
            return None
        try:
            f = float(v)
            return round(f, 2) if f > 0 else None
        except (TypeError, ValueError):
            return None

    conn = get_conn(db_path)
    try:
        cur = conn.execute(
            """
            INSERT INTO fact_institution_accommodation (
                snapshot_date, institution_id, source_url, price_page_url, content_hash,
                academic_year, overall_weekly_min_gbp, overall_weekly_max_gbp,
                standard_weekly_min_gbp, standard_weekly_max_gbp,
                ensuite_weekly_min_gbp, ensuite_weekly_max_gbp,
                studio_weekly_min_gbp, studio_weekly_max_gbp,
                contract_weeks, bills_included, catered_options,
                first_year_guarantee, perks_summary, evidence_quote,
                private_student_avg_weekly_gbp, private_student_source_url, private_student_quote,
                llm_model, status, notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                utc_now_iso()[:10],
                institution_id,
                source_url,
                price_page_url or source_url,
                content_hash or "",
                str(data.get("academic_year") or ""),
                _num(data.get("overall_weekly_min_gbp")),
                _num(data.get("overall_weekly_max_gbp")),
                _num(data.get("standard_weekly_min_gbp")),
                _num(data.get("standard_weekly_max_gbp")),
                _num(data.get("ensuite_weekly_min_gbp")),
                _num(data.get("ensuite_weekly_max_gbp")),
                _num(data.get("studio_weekly_min_gbp")),
                _num(data.get("studio_weekly_max_gbp")),
                str(data.get("contract_weeks") or ""),
                str(data.get("bills_included") or "Not stated"),
                str(data.get("catered_options") or "Not stated"),
                str(data.get("first_year_guarantee") or "Not stated"),
                str(data.get("perks_summary") or "Not stated"),
                str(data.get("evidence_quote") or ""),
                _num(data.get("private_student_avg_weekly_gbp")),
                str(data.get("private_student_source_url") or ""),
                str(data.get("private_student_quote") or ""),
                llm_model,
                status,
                notes,
            ),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def get_latest_institution_profile(
    institution_id: str, db_path: Path = DB_PATH
) -> dict[str, Any] | None:
    conn = get_conn(db_path)
    try:
        row = conn.execute(
            """
            SELECT * FROM fact_institution_profile
            WHERE institution_id = ?
            ORDER BY snapshot_date DESC, profile_id DESC
            LIMIT 1
            """,
            (institution_id,),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def save_institution_profile(
    institution_id: str,
    source_url: str,
    data: dict[str, Any],
    content_hash: str = "",
    llm_model: str = "",
    status: str = "ok",
    db_path: Path = DB_PATH,
) -> int:
    conn = get_conn(db_path)
    try:
        cur = conn.execute(
            """
            INSERT INTO fact_institution_profile (
                snapshot_date, institution_id, source_url, content_hash,
                campus_type, campus_facilities, virtual_tour_live,
                clubs_societies_count, su_highlights,
                campus_to_city_distance, london_rail_time,
                part_time_work_support, city_life_summary,
                evidence_quote, llm_model, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                utc_now_iso()[:10],
                institution_id,
                source_url,
                content_hash,
                str(data.get("campus_type") or "Not stated"),
                str(data.get("campus_facilities") or "Not stated"),
                str(data.get("virtual_tour_live") or "Not stated"),
                str(data.get("clubs_societies_count") or "Not stated"),
                str(data.get("su_highlights") or "Not stated"),
                str(data.get("campus_to_city_distance") or "Not stated"),
                str(data.get("london_rail_time") or "Not stated"),
                str(data.get("part_time_work_support") or "Not stated"),
                str(data.get("city_life_summary") or "Not stated"),
                str(data.get("evidence_quote") or ""),
                llm_model,
                status,
            ),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def save_institution_bursaries(
    institution_id: str,
    source_url: str,
    data: dict[str, Any],
    content_hash: str = "",
    llm_model: str = "",
    status: str = "ok",
    db_path: Path = DB_PATH,
) -> int:
    conn = get_conn(db_path)
    try:
        cur = conn.execute(
            """
            INSERT INTO fact_institution_bursaries (
                snapshot_date, institution_id, source_url, content_hash,
                means_tested_bursary, income_threshold, merit_scholarship,
                cost_of_living_perks, open_day_travel_bursary,
                evidence_quote, llm_model, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                utc_now_iso()[:10],
                institution_id,
                source_url,
                content_hash,
                str(data.get("means_tested_bursary") or "Not stated"),
                str(data.get("income_threshold") or "Not stated"),
                str(data.get("merit_scholarship") or "Not stated"),
                str(data.get("cost_of_living_perks") or "Not stated"),
                str(data.get("open_day_travel_bursary") or "Not stated"),
                str(data.get("evidence_quote") or ""),
                llm_model,
                status,
            ),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def save_institution_open_days(
    institution_id: str,
    source_url: str,
    data: dict[str, Any],
    content_hash: str = "",
    llm_model: str = "",
    status: str = "ok",
    db_path: Path = DB_PATH,
) -> int:
    dates = data.get("upcoming_dates") or []
    if not isinstance(dates, list):
        dates = []
    conn = get_conn(db_path)
    try:
        cur = conn.execute(
            """
            INSERT INTO fact_institution_open_days (
                snapshot_date, institution_id, source_url, content_hash,
                upcoming_dates_json, dates_summary, travel_incentives,
                virtual_open_days, evidence_quote, llm_model, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                utc_now_iso()[:10],
                institution_id,
                source_url,
                content_hash,
                json.dumps(dates),
                str(data.get("dates_summary") or "Not stated"),
                str(data.get("travel_incentives") or "Not stated"),
                str(data.get("virtual_open_days") or "Not stated"),
                str(data.get("evidence_quote") or ""),
                llm_model,
                status,
            ),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def update_institution_profile_benchmarks(
    institution_id: str,
    fields: dict[str, Any],
    db_path: Path = DB_PATH,
) -> None:
    conn = get_conn(db_path)
    try:
        row = conn.execute(
            "SELECT profile_id FROM fact_institution_profile WHERE institution_id=? ORDER BY snapshot_date DESC, profile_id DESC LIMIT 1",
            (institution_id,),
        ).fetchone()
        if not row:
            return
        conn.execute(
            """
            UPDATE fact_institution_profile
            SET tef_student_experience=?, tef_student_outcomes=?,
                hesa_total_students=?, hesa_intl_pct=?, student_staff_ratio=?,
                green_league_class=?, wusca_highlight=?, nss_wellbeing_pct=?, safety_context=?
            WHERE profile_id=?
            """,
            (
                fields.get("tef_student_experience"),
                fields.get("tef_student_outcomes"),
                fields.get("hesa_total_students"),
                fields.get("hesa_intl_pct"),
                fields.get("student_staff_ratio"),
                fields.get("green_league_class"),
                fields.get("wusca_highlight"),
                fields.get("nss_wellbeing_pct"),
                fields.get("safety_context"),
                row["profile_id"],
            ),
        )
        conn.commit()
    finally:
        conn.close()


def save_institution_transport(
    institution_id: str,
    data: dict[str, Any],
    db_path: Path = DB_PATH,
) -> int:
    conn = get_conn(db_path)
    try:
        conn.execute("DELETE FROM fact_institution_transport WHERE institution_id = ?", (institution_id,))
        cur = conn.execute(
            """
            INSERT INTO fact_institution_transport (
                snapshot_date, institution_id, station_name, station_to_campus_mins,
                station_to_campus_mode, student_bus_pass_annual_gbp, bus_operator_scheme,
                free_campus_shuttle, walk_cycle_rating, london_rail_mins,
                regional_rail_summary, nearest_intl_airport, airport_transit_mins,
                transport_score, score_breakdown
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                utc_now_iso()[:10],
                institution_id,
                str(data.get("station_name") or ""),
                int(data["station_to_campus_mins"]) if data.get("station_to_campus_mins") is not None else None,
                str(data.get("station_to_campus_mode") or ""),
                float(data["student_bus_pass_annual_gbp"]) if data.get("student_bus_pass_annual_gbp") is not None else None,
                str(data.get("bus_operator_scheme") or ""),
                str(data.get("free_campus_shuttle") or "No"),
                str(data.get("walk_cycle_rating") or ""),
                int(data["london_rail_mins"]) if data.get("london_rail_mins") is not None else None,
                str(data.get("regional_rail_summary") or ""),
                str(data.get("nearest_intl_airport") or ""),
                int(data["airport_transit_mins"]) if data.get("airport_transit_mins") is not None else None,
                int(data.get("transport_score") or 0),
                str(data.get("score_breakdown") or ""),
            ),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def save_whatuni_reviews(
    institution_id: str,
    rec: dict[str, Any],
    db_path: Path = DB_PATH,
) -> None:
    """Upsert latest Whatuni Verified Student Review ratings for one institution."""
    snap_date = utc_now_iso()[:10]
    with get_conn(db_path) as conn:
        conn.execute("DELETE FROM fact_whatuni_reviews WHERE institution_id = ?", (institution_id,))
        conn.execute(
            """
            INSERT INTO fact_whatuni_reviews (
                institution_id, snapshot_date, whatuni_institution_id,
                profile_url, reviews_url, overall_rating, wusca_overall_rating,
                review_count, halls_rating, city_life_rating, facilities_rating,
                su_rating, student_support_rating, career_prospects_rating, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                institution_id,
                snap_date,
                rec.get("whatuni_institution_id"),
                rec.get("profile_url"),
                rec.get("reviews_url"),
                rec.get("overall_rating"),
                rec.get("wusca_overall_rating"),
                rec.get("review_count"),
                rec.get("halls_rating"),
                rec.get("city_life_rating"),
                rec.get("facilities_rating"),
                rec.get("su_rating"),
                rec.get("student_support_rating"),
                rec.get("career_prospects_rating"),
                rec.get("status") or "ok",
            ),
        )


def save_competitor_email(
    rec: dict[str, Any],
    db_path: Path = DB_PATH,
) -> bool:
    """Insert a competitor CRM email if message_uid is new. Returns True if inserted."""
    with get_conn(db_path) as conn:
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO fact_competitor_emails (
                message_uid, institution_id, received_at, response_mins,
                sender_name, sender_domain, crm_platform_hint, subject, snippet,
                funnel_stage, personalisation_score, key_hook, urgency_tactic,
                cta_count, content_hash, llm_model
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                rec.get("message_uid"),
                rec.get("institution_id"),
                rec.get("received_at"),
                rec.get("response_mins"),
                rec.get("sender_name"),
                rec.get("sender_domain"),
                rec.get("crm_platform_hint"),
                rec.get("subject"),
                rec.get("snippet"),
                rec.get("funnel_stage"),
                rec.get("personalisation_score"),
                rec.get("key_hook"),
                rec.get("urgency_tactic"),
                rec.get("cta_count", 0),
                rec.get("content_hash"),
                rec.get("llm_model"),
            ),
        )
        return cur.rowcount > 0


def export_fabric_star_schema(
    export_dir: Path | None = None, db_path: Path = DB_PATH
) -> dict[str, Any]:
    """
    Export all star-schema dimension, bridge, and fact tables (including Layer 2 Intl,
    Layer 3 Sentiment & NSS, Phase 2 Open Data, Discover Uni Assessment, and Visual UX Audit tables)
    to Apache Parquet (.parquet) for MS Fabric Lakehouse (plus CSV fallback if pyarrow is unavailable).
    """
    custom_env_dir = os.getenv("FABRIC_EXPORT_DIR", "").strip()
    out_dir = Path(custom_env_dir) if (export_dir is None and custom_env_dir) else (export_dir or DEFAULT_FABRIC_DIR)
    out_dir.mkdir(parents=True, exist_ok=True)

    tables = [
        "dim_institutions",
        "bridge_institution_cohorts",
        "bridge_course_cohorts",
        "dim_courses",
        "fact_course_snapshots",
        "fact_course_changes",
        "fact_web_seo_metrics",
        "fact_intl_country_reqs",
        "fact_sentiment_mentions",
        "fact_sentiment_aspects",
        "fact_nss_metrics",
        "fact_graduate_outcomes",
        "fact_intl_enrolments",
        "fact_ukvi_visa_trends",
        "fact_city_affordability",
        "fact_research_metrics",
        "fact_discover_uni_assessment",
        "fact_ux_visual_audit",
        "fact_institution_accommodation",
        "fact_institution_profile",
        "fact_institution_bursaries",
        "fact_institution_open_days",
        "fact_institution_transport",
        "fact_whatuni_reviews",
        "fact_competitor_emails",
        "fact_api_usage",
    ]

    try:
        import pandas as pd  # type: ignore
        import pyarrow  # noqa: F401  # type: ignore
        has_parquet = True
    except ImportError:
        has_parquet = False

    conn = get_conn(db_path)
    summary: dict[str, Any] = {
        "exported_at": utc_now_iso(),
        "export_dir": str(out_dir),
        "format": "parquet" if has_parquet else "csv",
        "tables": [],
    }

    try:
        for table in tables:
            rows = [dict(r) for r in conn.execute(f"SELECT * FROM {table}").fetchall()]
            row_count = len(rows)
            if has_parquet:
                import pandas as pd  # type: ignore

                if rows:
                    df = pd.DataFrame(rows)
                else:
                    cols = [
                        c[1] for c in conn.execute(f"PRAGMA table_info({table})").fetchall()
                    ]
                    df = pd.DataFrame(columns=cols)
                parquet_path = out_dir / f"{table}.parquet"
                df.to_parquet(parquet_path, index=False, engine="pyarrow")
                file_path = str(parquet_path)
                size_bytes = parquet_path.stat().st_size
            else:
                cols = [c[1] for c in conn.execute(f"PRAGMA table_info({table})").fetchall()]
                csv_path = out_dir / f"{table}.csv"
                with csv_path.open("w", newline="", encoding="utf-8") as f:
                    writer = csv.DictWriter(f, fieldnames=cols)
                    writer.writeheader()
                    writer.writerows(rows)
                file_path = str(csv_path)
                size_bytes = csv_path.stat().st_size

            summary["tables"].append(
                {
                    "table": table,
                    "rows": row_count,
                    "file": file_path,
                    "size_bytes": size_bytes,
                }
            )
    finally:
        conn.close()

    return summary


def export_dashboard_json(
    fabric_summary: dict[str, Any] | None = None,
    output_path: Path = DASHBOARD_DATA_PATH,
    db_path: Path = DB_PATH,
) -> Path:
    """Build a compact JSON payload for the local HTML preview dashboard."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    conn = get_conn(db_path)
    try:
        institutions = [dict(r) for r in conn.execute("SELECT * FROM dim_institutions").fetchall()]
        cohorts_rows = [dict(r) for r in conn.execute("SELECT * FROM bridge_institution_cohorts").fetchall()]
        cohort_map: dict[str, list[str]] = {}
        for cr in cohorts_rows:
            cohort_map.setdefault(cr["institution_id"], []).append(cr["cohort_name"])
        for inst in institutions:
            inst["cohorts"] = cohort_map.get(inst["institution_id"], [])
            raw_aliases = inst.get("search_aliases_json")
            try:
                inst["search_aliases"] = json.loads(raw_aliases) if raw_aliases else []
            except Exception:
                inst["search_aliases"] = []

        courses = [dict(r) for r in conn.execute("SELECT * FROM dim_courses WHERE is_active = 1").fetchall()]
        course_cohort_rows = [dict(r) for r in conn.execute("SELECT * FROM bridge_course_cohorts").fetchall()]
        course_cohort_map: dict[str, list[str]] = {}
        for ccr in course_cohort_rows:
            course_cohort_map.setdefault(ccr["course_key"], []).append(ccr["cohort_name"])
        for c in courses:
            c["course_cohorts"] = course_cohort_map.get(c["course_key"], [])

        # Latest live snapshot per course (ignore placeholder --skip-llm snapshots when real ones exist)
        latest_snapshots: dict[str, dict[str, Any]] = {}
        for c in courses:
            row = conn.execute(
                """
                SELECT * FROM fact_course_snapshots
                WHERE course_key = ? AND is_wayback_baseline = 0
                  AND COALESCE(entry_requirements, '') NOT LIKE 'Skipped (%'
                ORDER BY snapshot_id DESC LIMIT 1
                """,
                (c["course_key"],),
            ).fetchone()
            if not row:
                row = conn.execute(
                    """
                    SELECT * FROM fact_course_snapshots
                    WHERE course_key = ? AND is_wayback_baseline = 0
                    ORDER BY snapshot_id DESC LIMIT 1
                    """,
                    (c["course_key"],),
                ).fetchone()
            if row:
                snap = dict(row)
                if snap.get("evidence_json"):
                    try:
                        snap["evidence"] = json.loads(snap["evidence_json"])
                    except json.JSONDecodeError:
                        snap["evidence"] = {}
                else:
                    snap["evidence"] = {}
                latest_snapshots[c["course_key"]] = snap

        changes = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM fact_course_changes ORDER BY change_id DESC LIMIT 250"
            ).fetchall()
        ]

        # Latest mobile + desktop SEO metrics per course (prefer latest 'ok' Lighthouse run so --skip-seo never blanks scores)
        latest_seo: dict[str, dict[str, dict[str, Any]]] = {}
        for c in courses:
            ck = c["course_key"]
            latest_seo[ck] = {}
            for dev in ("mobile", "desktop"):
                row = conn.execute(
                    """
                    SELECT * FROM fact_web_seo_metrics
                    WHERE course_key = ? AND device = ? AND psi_status = 'ok'
                    ORDER BY audit_id DESC LIMIT 1
                    """,
                    (ck, dev),
                ).fetchone()
                if not row:
                    row = conn.execute(
                        """
                        SELECT * FROM fact_web_seo_metrics
                        WHERE course_key = ? AND device = ?
                        ORDER BY audit_id DESC LIMIT 1
                        """,
                        (ck, dev),
                    ).fetchone()
                if row:
                    latest_seo[ck][dev] = dict(row)

        # API Usage summary & recent log
        today_prefix = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        usage_rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM fact_api_usage ORDER BY usage_id DESC LIMIT 200"
            ).fetchall()
        ]
        all_usage = [dict(r) for r in conn.execute("SELECT * FROM fact_api_usage").fetchall()]
        gemini_calls = [u for u in all_usage if u["provider"] == "gemini" and u["status"] != "cache_hit"]
        gemini_cache_hits = [u for u in all_usage if u["provider"] == "gemini" and u["status"] == "cache_hit"]
        psi_calls = [u for u in all_usage if u["provider"] == "pagespeed"]
        psi_today = [u for u in psi_calls if (u["called_at"] or "").startswith(today_prefix)]
        gemini_today = [u for u in gemini_calls if (u["called_at"] or "").startswith(today_prefix)]

        total_in = sum(int(u["input_tokens"] or 0) for u in gemini_calls)
        total_out = sum(int(u["output_tokens"] or 0) for u in gemini_calls)
        total_cost_usd = round(sum(float(u["estimated_cost_usd"] or 0.0) for u in gemini_calls), 5)

        api_usage_summary = {
            "gemini_total_calls": len(gemini_calls),
            "gemini_calls_today": len(gemini_today),
            "gemini_cache_hits": len(gemini_cache_hits),
            "gemini_input_tokens": total_in,
            "gemini_output_tokens": total_out,
            "gemini_total_tokens": total_in + total_out,
            "estimated_cost_usd": total_cost_usd,
            "estimated_cost_gbp": round(total_cost_usd * 0.79, 5),
            "pagespeed_total_calls": len(psi_calls),
            "pagespeed_calls_today": len(psi_today),
            "pagespeed_daily_quota": 25000,
            "recent_calls": usage_rows[:60],
        }

        # Latest Layer 2 international country equivalencies (institution x country)
        intl_rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT r.* FROM fact_intl_country_reqs r
                INNER JOIN (
                    SELECT institution_id, country, MAX(req_id) AS max_id
                    FROM fact_intl_country_reqs
                    GROUP BY institution_id, country
                ) m ON r.req_id = m.max_id
                ORDER BY r.country, r.institution_id
                """
            ).fetchall()
        ]

        # Latest Layer 3 (Beta): 6-aspect sentiment per (institution x subject)
        sentiment_aspect_rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT a.* FROM fact_sentiment_aspects a
                INNER JOIN (
                    SELECT institution_id, subject_area, aspect_key, MAX(aspect_row_id) AS max_id
                    FROM fact_sentiment_aspects
                    GROUP BY institution_id, subject_area, aspect_key
                ) m ON a.aspect_row_id = m.max_id
                ORDER BY a.subject_area, a.institution_id, a.aspect_row_id
                """
            ).fetchall()
        ]

        sentiment_mention_rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT * FROM fact_sentiment_mentions
                ORDER BY CASE WHEN subject_area = 'Institution' THEN 0 ELSE 1 END,
                         upvotes DESC, harvested_at DESC
                LIMIT 500
                """
            ).fetchall()
        ]

        # Latest Layer 3 (Beta): NSS metrics per (institution x subject), preferring official ofs_csv over grounded fallback
        nss_all = [
            dict(r)
            for r in conn.execute(
                """
                SELECT * FROM fact_nss_metrics
                ORDER BY CASE WHEN source_type = 'ofs_csv' THEN 0 ELSE 1 END, nss_id DESC
                """
            ).fetchall()
        ]
        nss_seen: set[tuple[str, str]] = set()
        latest_nss_rows: list[dict[str, Any]] = []
        for nr in nss_all:
            pair = (nr["institution_id"], nr["subject_area"])
            if pair not in nss_seen:
                nss_seen.add(pair)
                latest_nss_rows.append(nr)

        # Phase 2 (2A): Latest Graduate Outcomes per (institution x subject), preferring official CSV
        grad_all = [
            dict(r)
            for r in conn.execute(
                """
                SELECT * FROM fact_graduate_outcomes
                ORDER BY CASE WHEN data_source = 'discover_uni_csv' THEN 0 ELSE 1 END, outcome_id DESC
                """
            ).fetchall()
        ]
        grad_seen: set[tuple[str, str]] = set()
        latest_grad_outcomes: list[dict[str, Any]] = []
        for gr in grad_all:
            pair = (gr["institution_id"], gr["subject_area"])
            if pair not in grad_seen:
                grad_seen.add(pair)
                latest_grad_outcomes.append(gr)

        # Phase 2 (2C): Latest HESA international enrolments per (institution x country)
        enrol_all = [
            dict(r)
            for r in conn.execute(
                """
                SELECT * FROM fact_intl_enrolments
                ORDER BY academic_year DESC, enrolment_id DESC
                """
            ).fetchall()
        ]
        enrol_seen: set[tuple[str, str]] = set()
        latest_intl_enrolments: list[dict[str, Any]] = []
        for er in enrol_all:
            pair = (er["institution_id"], er["country"])
            if pair not in enrol_seen:
                enrol_seen.add(pair)
                latest_intl_enrolments.append(er)

        # Phase 2 (2C): Latest UKVI quarterly visa trends (keep full recent series + latest per country)
        latest_ukvi_visas = [
            dict(r)
            for r in conn.execute(
                """
                SELECT * FROM fact_ukvi_visa_trends
                ORDER BY quarter DESC, country ASC
                LIMIT 240
                """
            ).fetchall()
        ]

        # Phase 2 (2D): Latest ONS city affordability per institution
        aff_all = [
            dict(r)
            for r in conn.execute(
                """
                SELECT * FROM fact_city_affordability
                ORDER BY reference_period DESC, affordability_id DESC
                """
            ).fetchall()
        ]
        aff_seen: set[str] = set()
        latest_city_affordability: list[dict[str, Any]] = []
        for ar in aff_all:
            iid = ar["institution_id"]
            if iid not in aff_seen:
                aff_seen.add(iid)
                latest_city_affordability.append(ar)

        # Phase 2 (2D): Latest OpenAlex research momentum per (institution x subject)
        res_all = [
            dict(r)
            for r in conn.execute(
                """
                SELECT * FROM fact_research_metrics
                ORDER BY research_id DESC
                """
            ).fetchall()
        ]
        res_seen: set[tuple[str, str]] = set()
        latest_research_metrics: list[dict[str, Any]] = []
        for rr in res_all:
            pair = (rr["institution_id"], rr["subject_area"])
            if pair not in res_seen:
                res_seen.add(pair)
                latest_research_metrics.append(rr)

        # Discover Uni Statutory Profile & Assessment Methods per course
        du_all = [
            dict(r)
            for r in conn.execute(
                """
                SELECT * FROM fact_discover_uni_assessment
                ORDER BY assessment_id DESC
                """
            ).fetchall()
        ]
        du_seen: set[str] = set()
        latest_discover_uni_assessment: list[dict[str, Any]] = []
        for dr in du_all:
            ck_du = dr["course_key"]
            if ck_du not in du_seen:
                du_seen.add(ck_du)
                latest_discover_uni_assessment.append(dr)

        # Visual UX & Screenshot Scorecard per course
        ux_all = [
            dict(r)
            for r in conn.execute(
                """
                SELECT * FROM fact_ux_visual_audit
                ORDER BY ux_id DESC
                """
            ).fetchall()
        ]
        ux_seen: set[str] = set()
        latest_ux_visual_audit: list[dict[str, Any]] = []
        for ur in ux_all:
            ck_u = ur["course_key"]
            if ck_u not in ux_seen:
                ux_seen.add(ck_u)
                latest_ux_visual_audit.append(ur)

        accom_all = [
            dict(r)
            for r in conn.execute(
                """
                SELECT * FROM fact_institution_accommodation
                ORDER BY snapshot_date DESC, accom_id DESC
                """
            ).fetchall()
        ]
        accom_seen: set[str] = set()
        latest_accommodation: list[dict[str, Any]] = []
        for ar in accom_all:
            iid = ar["institution_id"]
            if iid not in accom_seen:
                accom_seen.add(iid)
                latest_accommodation.append(ar)

        prof_all = [
            dict(r)
            for r in conn.execute(
                """
                SELECT * FROM fact_institution_profile
                ORDER BY snapshot_date DESC, profile_id DESC
                """
            ).fetchall()
        ]
        prof_seen: set[str] = set()
        latest_institution_profiles: list[dict[str, Any]] = []
        for pr in prof_all:
            iid = pr["institution_id"]
            if iid not in prof_seen:
                prof_seen.add(iid)
                latest_institution_profiles.append(pr)

        burs_all = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM fact_institution_bursaries ORDER BY snapshot_date DESC, bursary_id DESC"
            ).fetchall()
        ]
        burs_seen: set[str] = set()
        latest_bursaries: list[dict[str, Any]] = []
        for br in burs_all:
            iid = br["institution_id"]
            if iid not in burs_seen:
                burs_seen.add(iid)
                latest_bursaries.append(br)

        od_all = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM fact_institution_open_days ORDER BY snapshot_date DESC, openday_id DESC"
            ).fetchall()
        ]
        od_seen: set[str] = set()
        latest_open_days: list[dict[str, Any]] = []
        for odr in od_all:
            iid = odr["institution_id"]
            if iid not in od_seen:
                od_seen.add(iid)
                try:
                    odr["upcoming_dates"] = json.loads(odr.get("upcoming_dates_json") or "[]")
                except Exception:
                    odr["upcoming_dates"] = []
                latest_open_days.append(odr)

        latest_transport = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM fact_institution_transport ORDER BY transport_score DESC, institution_id ASC"
            ).fetchall()
        ]

        latest_whatuni = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM fact_whatuni_reviews ORDER BY overall_rating DESC, review_count DESC, institution_id ASC"
            ).fetchall()
        ]

        latest_competitor_emails = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM fact_competitor_emails ORDER BY received_at DESC LIMIT 300"
            ).fetchall()
        ]

        # Preserve & merge prior exported sections by key (freshest timestamp wins) when writing
        # to the default production dashboard path so multi-machine runs never overwrite untouched subjects.
        docs_dir = BASE_DIR / "docs"
        existing_payload: dict[str, Any] = {}
        existing_json_path = docs_dir / "data.json"
        is_default_export = output_path.resolve() == DASHBOARD_DATA_PATH.resolve()
        if is_default_export and existing_json_path.exists():
            try:
                existing_payload = json.loads(existing_json_path.read_text(encoding="utf-8"))
            except Exception:
                existing_payload = {}

        def _row_ts(row: dict[str, Any]) -> str:
            return str(
                row.get("snapshot_date")
                or row.get("audit_date")
                or row.get("received_at")
                or row.get("updated_at")
                or ""
            )

        def _merge_records_by_key(
            db_rows: list[dict[str, Any]],
            prev_rows: list[dict[str, Any]] | None,
            key_fn: Any,
        ) -> list[dict[str, Any]]:
            merged: dict[Any, dict[str, Any]] = {}
            for r in prev_rows or []:
                k = key_fn(r)
                if k is not None:
                    merged[k] = r
            for r in db_rows or []:
                k = key_fn(r)
                if k is None:
                    continue
                old = merged.get(k)
                if old is None or _row_ts(r) >= _row_ts(old):
                    merged[k] = r
            return list(merged.values())

        if is_default_export and existing_payload:
            prev_snaps = existing_payload.get("latest_snapshots") or {}
            if prev_snaps:
                merged_snaps = dict(prev_snaps)
                for ck_s, s_row in latest_snapshots.items():
                    old_s = merged_snaps.get(ck_s)
                    if old_s is None or _row_ts(s_row) >= _row_ts(old_s):
                        merged_snaps[ck_s] = s_row
                latest_snapshots = merged_snaps

            if not changes and existing_payload.get("changes"):
                changes = existing_payload["changes"]

            prev_seo = existing_payload.get("latest_seo") or {}
            if prev_seo:
                merged_seo: dict[str, dict[str, Any]] = {}
                all_seo_keys = set(prev_seo.keys()) | set(latest_seo.keys())
                for ck_e in all_seo_keys:
                    p_dev = prev_seo.get(ck_e) or {}
                    n_dev = latest_seo.get(ck_e) or {}
                    comb: dict[str, Any] = {}
                    for dev in set(p_dev.keys()) | set(n_dev.keys()):
                        pv = p_dev.get(dev)
                        nv = n_dev.get(dev)
                        if nv and (not pv or _row_ts(nv) >= _row_ts(pv)):
                            comb[dev] = nv
                        elif pv:
                            comb[dev] = pv
                    merged_seo[ck_e] = comb
                latest_seo = merged_seo

            intl_rows = _merge_records_by_key(
                intl_rows, existing_payload.get("latest_intl_reqs"),
                lambda r: (r.get("institution_id"), r.get("country")),
            )
            sentiment_aspect_rows = _merge_records_by_key(
                sentiment_aspect_rows, existing_payload.get("latest_sentiment_aspects"),
                lambda r: (r.get("institution_id"), r.get("subject_area"), r.get("aspect_key") or r.get("aspect_name") or r.get("aspect")),
            )
            sentiment_mention_rows = _merge_records_by_key(
                sentiment_mention_rows, existing_payload.get("latest_sentiment_mentions"),
                lambda r: (r.get("institution_id"), r.get("subject_area"), r.get("source_url") or r.get("mention_id")),
            )
            latest_nss_rows = _merge_records_by_key(
                latest_nss_rows, existing_payload.get("latest_nss_metrics"),
                lambda r: (r.get("institution_id"), r.get("subject_area")),
            )
            latest_grad_outcomes = _merge_records_by_key(
                latest_grad_outcomes, existing_payload.get("latest_graduate_outcomes"),
                lambda r: (r.get("institution_id"), r.get("subject_area")),
            )
            latest_intl_enrolments = _merge_records_by_key(
                latest_intl_enrolments, existing_payload.get("latest_intl_enrolments"),
                lambda r: (r.get("institution_id"), r.get("academic_year"), r.get("country")),
            )
            latest_ukvi_visas = _merge_records_by_key(
                latest_ukvi_visas, existing_payload.get("latest_ukvi_visa_trends"),
                lambda r: (r.get("quarter"), r.get("country")),
            )
            latest_city_affordability = _merge_records_by_key(
                latest_city_affordability, existing_payload.get("latest_city_affordability"),
                lambda r: r.get("institution_id"),
            )
            latest_research_metrics = _merge_records_by_key(
                latest_research_metrics, existing_payload.get("latest_research_metrics"),
                lambda r: (r.get("institution_id"), r.get("subject_area")),
            )
            latest_discover_uni_assessment = _merge_records_by_key(
                latest_discover_uni_assessment, existing_payload.get("latest_discover_uni_assessment"),
                lambda r: r.get("course_key"),
            )
            latest_ux_visual_audit = _merge_records_by_key(
                latest_ux_visual_audit, existing_payload.get("latest_ux_visual_audit"),
                lambda r: r.get("course_key"),
            )
            latest_accommodation = _merge_records_by_key(
                latest_accommodation, existing_payload.get("latest_accommodation"),
                lambda r: r.get("institution_id"),
            )
            latest_institution_profiles = _merge_records_by_key(
                latest_institution_profiles, existing_payload.get("latest_institution_profiles"),
                lambda r: r.get("institution_id"),
            )
            latest_bursaries = _merge_records_by_key(
                latest_bursaries, existing_payload.get("latest_bursaries"),
                lambda r: r.get("institution_id"),
            )
            latest_open_days = _merge_records_by_key(
                latest_open_days, existing_payload.get("latest_open_days"),
                lambda r: r.get("institution_id"),
            )
            latest_transport = _merge_records_by_key(
                latest_transport, existing_payload.get("latest_transport"),
                lambda r: r.get("institution_id"),
            )
            latest_whatuni = _merge_records_by_key(
                latest_whatuni, existing_payload.get("latest_whatuni"),
                lambda r: r.get("institution_id"),
            )
            latest_competitor_emails = _merge_records_by_key(
                latest_competitor_emails, existing_payload.get("latest_competitor_emails"),
                lambda r: r.get("message_uid") or (r.get("institution_id"), r.get("subject"), r.get("received_at")),
            )
            if not institutions and existing_payload.get("institutions"):
                institutions = existing_payload["institutions"]
            if not courses and existing_payload.get("courses"):
                courses = existing_payload["courses"]

        # Upgrade any snapshot still showing "Not stated on page" if our accordion/ASSURL decoder recovered real copy
        for du_row in latest_discover_uni_assessment:
            ck_du = du_row.get("course_key")
            summ = (du_row.get("assessment_summary") or "").strip()
            if (
                ck_du
                and ck_du in latest_snapshots
                and du_row.get("evidence_level") != "No Results Found"
                and summ
                and summ.lower() != "no results found"
            ):
                cur_a = (latest_snapshots[ck_du].get("assessments") or "").strip().lower()
                if not cur_a or cur_a.startswith("not stated") or cur_a.startswith("skipped"):
                    latest_snapshots[ck_du]["assessments"] = summ

        payload = {
            "generated_at": utc_now_iso(),
            "institutions": institutions,
            "courses": courses,
            "latest_snapshots": latest_snapshots,
            "changes": changes,
            "latest_seo": latest_seo,
            "latest_intl_reqs": intl_rows,
            "latest_sentiment_aspects": sentiment_aspect_rows,
            "latest_sentiment_mentions": sentiment_mention_rows,
            "latest_nss_metrics": latest_nss_rows,
            "latest_graduate_outcomes": latest_grad_outcomes,
            "latest_intl_enrolments": latest_intl_enrolments,
            "latest_ukvi_visa_trends": latest_ukvi_visas,
            "latest_city_affordability": latest_city_affordability,
            "latest_research_metrics": latest_research_metrics,
            "latest_discover_uni_assessment": latest_discover_uni_assessment,
            "latest_ux_visual_audit": latest_ux_visual_audit,
            "latest_accommodation": latest_accommodation,
            "latest_institution_profiles": latest_institution_profiles,
            "latest_bursaries": latest_bursaries,
            "latest_open_days": latest_open_days,
            "latest_transport": latest_transport,
            "latest_whatuni": latest_whatuni,
            "latest_competitor_emails": latest_competitor_emails,
            "fabric_export": fabric_summary or {},
            "api_usage": api_usage_summary,
        }
        json_text = json.dumps(payload, indent=2, ensure_ascii=False)
        output_path.write_text(json_text, encoding="utf-8")
        # Also mirror into docs/ for GitHub Pages publishing when writing to default path
        if output_path.resolve() == DASHBOARD_DATA_PATH.resolve():
            docs_dir.mkdir(parents=True, exist_ok=True)
            (docs_dir / "data.json").write_text(json_text, encoding="utf-8")
            dash_html = BASE_DIR / "dashboard" / "index.html"
            if dash_html.exists():
                (docs_dir / "index.html").write_text(dash_html.read_text(encoding="utf-8"), encoding="utf-8")
        return output_path
    finally:
        conn.close()

