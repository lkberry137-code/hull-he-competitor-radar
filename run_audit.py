"""
Main CLI runner for the University of Hull HE Competitor & Web/SEO Intelligence Radar.
"""

from __future__ import annotations

import argparse
import functools
import http.server
import json
import socketserver
import time
import os
from pathlib import Path
from typing import Any

import discover_uni_ingester
import extractor
import harvester
import open_data_ingester
import sentiment_harvester
import seo_auditor
import storage
import ux_auditor


def load_dotenv_simple(env_path: Path) -> None:
    """Zero-dependency .env loader so the tool runs even without python-dotenv."""
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"


def load_config(path: Path = CONFIG_PATH) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def build_snapshot_record(
    course_key: str,
    source_url: str,
    harvest_data: dict[str, Any],
    extracted: dict[str, Any],
    is_wayback: bool = False,
    wayback_ts: str | None = None,
    scrape_status: str = "ok",
    scrape_notes: str = "",
) -> dict[str, Any]:
    return {
        "snapshot_date": storage.utc_now_iso(),
        "course_key": course_key,
        "source_url": source_url,
        "is_wayback_baseline": 1 if is_wayback else 0,
        "wayback_timestamp": wayback_ts,
        "content_hash": harvest_data.get("content_hash", ""),
        "word_count": harvest_data.get("word_count", 0),
        "entry_requirements": extracted.get("entry_requirements"),
        "ucas_tariff_min": extracted.get("ucas_tariff_min"),
        "ucas_tariff_max": extracted.get("ucas_tariff_max"),
        "ielts_overall": extracted.get("ielts_overall"),
        "ielts_min_component": extracted.get("ielts_min_component"),
        "ib_points": extracted.get("ib_points"),
        "english_alt_tests": extracted.get("english_alt_tests"),
        "intl_foundation_pathway": extracted.get("intl_foundation_pathway"),
        "intl_entry_summary": extracted.get("intl_entry_summary"),
        "fees_home": extracted.get("fees_home"),
        "fee_home_gbp": extracted.get("fee_home_gbp"),
        "fees_international": extracted.get("fees_international"),
        "fee_intl_gbp": extracted.get("fee_intl_gbp"),
        "international_opportunities": extracted.get("international_opportunities"),
        "modules_yr1": extracted.get("modules_yr1"),
        "modules_yr2": extracted.get("modules_yr2"),
        "modules_yr3": extracted.get("modules_yr3"),
        "assessments": extracted.get("assessments"),
        "usps": extracted.get("usps"),
        "equipment_facilities": extracted.get("equipment_facilities"),
        "authentic_learning": extracted.get("authentic_learning"),
        "employability_outcomes": extracted.get("employability_outcomes"),
        "accreditations": extracted.get("accreditations"),
        "subject_ranking_claimed": extracted.get("subject_ranking_claimed"),
        "talking_heads_count": harvest_data.get("talking_heads_count", 0),
        "talking_heads_summary": harvest_data.get("talking_heads_summary", ""),
        "other_programmes": extracted.get("other_programmes"),
        "module_source": extracted.get("module_source", "course_page"),
        "evidence_json": json.dumps(extracted.get("evidence_quotes") or {}, ensure_ascii=False),
        "llm_model": extracted.get("llm_model", ""),
        "scrape_status": scrape_status,
        "scrape_notes": scrape_notes,
    }


def extract_with_hash_cache(
    course_key: str,
    inst_name: str,
    course_title: str,
    harvest_data: dict[str, Any],
    skip_llm: bool,
    force_llm: bool,
) -> dict[str, Any]:
    if skip_llm:
        return extractor.empty_extraction("Skipped (--skip-llm)")

    content_hash = harvest_data["content_hash"]
    if not force_llm:
        cached = storage.get_cached_extraction_by_hash(course_key, content_hash)
        if cached:
            print(f"    [LLM cache hit] Content hash unchanged ({content_hash[:10]}) — skipping API call.")
            storage.log_api_usage(
                provider="gemini",
                model_or_endpoint=cached.get("llm_model") or "cache",
                course_key=course_key,
                status="cache_hit",
            )
            return {
                **cached,
                "evidence_quotes": json.loads(cached.get("evidence_json") or "{}"),
            }

    print(f"    [Gemini] Extracting 17 course fields ({harvest_data['word_count']} words)...")
    res = extractor.extract_course_fields_gemini(
        institution_name=inst_name,
        course_title=course_title,
        clean_text=harvest_data["clean_text"],
        accreditation_badges=harvest_data.get("accreditation_badges"),
    )
    usage = res.get("_usage") or {}
    if usage:
        storage.log_api_usage(
            provider="gemini",
            model_or_endpoint=usage.get("model", ""),
            course_key=course_key,
            status="ok",
            input_tokens=usage.get("input_tokens", 0),
            output_tokens=usage.get("output_tokens", 0),
            total_tokens=usage.get("total_tokens", 0),
            estimated_cost_usd=usage.get("estimated_cost_usd", 0.0),
            latency_ms=usage.get("latency_ms", 0),
        )
    return res


def cmd_verify_urls(config: dict[str, Any]) -> None:
    print("\n=== Verifying Live Course URLs ===")
    for course in config["courses"]:
        res = harvester.verify_url(course["url"])
        flag = "OK  " if res["ok"] else "FAIL"
        print(f"  [{flag}] {course['institution_id']:18} | HTTP {res['status']:3} | {res['title']}")
        if res["resolved_url"] != course["url"]:
            print(f"         ↳ Redirected to: {res['resolved_url']}")


def cmd_serve(port: int = 8765) -> None:
    dash_dir = BASE_DIR / "dashboard"
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(dash_dir))
    print(f"\nServing local preview dashboard at http://localhost:{port}")
    print("Press Ctrl+C to stop.")
    with socketserver.TCPServer(("127.0.0.1", port), handler) as httpd:
        httpd.serve_forever()


def _slice_country_section(full_text: str, country: str) -> str:
    """For single-page country hubs (e.g. York St John), slice text around the country heading."""
    idx = full_text.lower().find(country.lower())
    if idx < 0:
        return full_text[:35000]
    start = max(0, idx - 400)
    return full_text[start : start + 14000]


def run_intl_countries_audit(config: dict[str, Any], args: argparse.Namespace) -> None:
    """Layer 2: Harvest & normalise UG entry requirements for Hull's priority international markets."""
    countries = config.get("priority_intl_markets") or ["India", "Nigeria", "China", "Pakistan", "Ghana", "Bangladesh"]
    only_set = {x.strip().lower() for x in args.only.split(",") if x.strip()}
    hub_cache: dict[str, dict[str, Any]] = {}

    print(f"\n=== Layer 2 International Markets Audit ({', '.join(countries)}) ===")
    for inst in config["institutions"]:
        inst_id = inst["institution_id"]
        if only_set and inst_id.lower() not in only_set:
            continue
        tpl = (inst.get("intl_country_url_template") or "").strip()
        if not tpl:
            print(f"  [SKIP] {inst['name']} — no intl_country_url_template configured.")
            continue

        is_single_hub = "{country}" not in tpl
        use_pw = bool(inst.get("intl_use_playwright"))
        for country in countries:
            slug = country.lower().replace(" ", "-")
            url = tpl if is_single_hub else tpl.replace("{country}", slug)
            print(f"\n>>> [{inst['name']} × {country}] {url}")

            # Reuse hub fetch if this university puts all countries on one page
            if is_single_hub and url in hub_cache:
                raw_harvest = hub_cache[url]
            else:
                # Use Playwright for JS-rendered country pages (e.g. Hull Contensis tabs), else lightweight requests
                cached = None if args.force_refresh else harvester._load_fresh_cache(url, 24.0)
                if cached and (not use_pw or cached.get("word_count", 0) >= 350):
                    raw_harvest = cached
                elif use_pw:
                    try:
                        raw_harvest = harvester.harvest_page_playwright(url, force_refresh=args.force_refresh)
                    except Exception as exc:
                        print(f"    [ERROR] {exc}")
                        continue
                    time.sleep(1.5)
                else:
                    try:
                        raw_harvest = harvester.harvest_page_requests(url, timeout=20)
                        raw_harvest["waf_blocked"] = harvester.is_waf_or_block_page(
                            raw_harvest["clean_text"], raw_harvest["seo"].get("title_tag", ""), raw_harvest["word_count"]
                        )
                        if not raw_harvest["waf_blocked"] and raw_harvest["http_status"] == 200 and raw_harvest["word_count"] >= 120:
                            harvester._save_cache(url, raw_harvest)
                        elif raw_harvest["http_status"] == 200 and raw_harvest["word_count"] < 120 and not raw_harvest["waf_blocked"]:
                            raw_harvest = harvester.harvest_page_playwright(url, force_refresh=args.force_refresh)
                    except Exception as exc:
                        print(f"    [ERROR] {exc}")
                        continue
                    time.sleep(1.2)
                if is_single_hub:
                    hub_cache[url] = raw_harvest

            if raw_harvest.get("waf_blocked") or raw_harvest.get("http_status", 0) >= 400:
                print(f"    [SKIP/BLOCKED] HTTP {raw_harvest.get('http_status')} (waf_blocked={raw_harvest.get('waf_blocked')})")
                continue

            page_text = _slice_country_section(raw_harvest["clean_text"], country) if is_single_hub else raw_harvest["clean_text"]
            content_hash = harvester.compute_content_hash(f"{country}::{page_text}")

            if not args.force_llm:
                cached_req = storage.get_cached_intl_req_by_hash(inst_id, country, content_hash)
                if cached_req:
                    print(f"    [LLM cache hit] Unchanged ({content_hash[:10]}) — skipping Gemini call.")
                    storage.log_api_usage("gemini", f"{cached_req.get('llm_model', 'cache')} (intl-l2)", f"{inst_id}-{slug}", "cache_hit")
                    continue

            print(f"    [Gemini L2] Normalising {country} UG requirements ({len(page_text.split())} words)...")
            try:
                res = extractor.extract_intl_country_req_gemini(inst["name"], country, page_text)
            except Exception as exc:
                print(f"    [LLM ERROR] {exc}")
                continue

            usage = res.get("_usage") or {}
            if usage:
                storage.log_api_usage(
                    provider="gemini",
                    model_or_endpoint=f"{usage.get('model', '')} (intl-l2)",
                    course_key=f"{inst_id}-{slug}",
                    status="ok",
                    input_tokens=usage.get("input_tokens", 0),
                    output_tokens=usage.get("output_tokens", 0),
                    total_tokens=usage.get("total_tokens", 0),
                    estimated_cost_usd=usage.get("estimated_cost_usd", 0.0),
                    latency_ms=usage.get("latency_ms", 0),
                )

            rec = {
                "snapshot_date": storage.utc_now_iso(),
                "institution_id": inst_id,
                "country": country,
                "source_url": raw_harvest.get("resolved_url", url),
                "content_hash": content_hash,
                "primary_qualification": res.get("primary_qualification"),
                "direct_entry_ug": res.get("direct_entry_ug"),
                "required_score_summary": res.get("required_score_summary"),
                "normalised_pct_min": res.get("normalised_pct_min"),
                "english_waiver_accepted": res.get("english_waiver_accepted"),
                "english_waiver_details": res.get("english_waiver_details"),
                "foundation_or_pathway_notes": res.get("foundation_or_pathway_notes"),
                "evidence_quote": res.get("evidence_quote"),
                "llm_model": res.get("llm_model", ""),
            }
            storage.save_intl_country_req(rec)
            print(
                f"      ↳ Direct Entry: {rec['direct_entry_ug']} | Min%: {rec['normalised_pct_min']} | "
                f"Eng Waiver: {rec['english_waiver_accepted']} | Qual: {str(rec['primary_qualification'])[:45]}"
            )


def ingest_nss_csv(
    csv_path: str,
    config: dict[str, Any],
    subjects: list[str] | None = None,
) -> int:
    """Load an official OfS / Discover Uni NSS CSV file into fact_nss_metrics (matched on UKPRN)."""
    print(f"\n=== Loading Official OfS / Discover Uni NSS CSV: {csv_path} ===")
    rows = sentiment_harvester.load_ofs_nss_csv(csv_path, config, subjects=subjects)
    if not rows:
        print("  [WARNING] No matching UKPRN / subject rows found in the provided NSS CSV.")
        return 0
    for rec in rows:
        storage.save_nss_metric(rec)
        print(
            f"  [OfS CSV] {rec['institution_id']:18} | {rec['subject_area']:19} | "
            f"Overall={rec['overall_positivity_pct']}% | Teaching={rec['teaching_pct']}% "
            f"(level={rec['subject_level']}, year={rec['survey_year']})"
        )
    print(f"  Saved {len(rows)} official NSS record(s) to fact_nss_metrics.")
    return len(rows)


def run_sentiment_pulse_audit(config: dict[str, Any], args: argparse.Namespace) -> None:
    """
    Whole-Institution Organic Student Voice (Area 2) across all configured institutions
    by default, or subject-specific when --subject is explicitly passed.
    """
    inst_map = {i["institution_id"]: i for i in config.get("institutions", [])}
    only_set = {x.strip().lower() for x in args.only.split(",") if x.strip()}
    subject_filter = (args.subject or "").strip().lower()

    # 1. Optional official OfS/Discover Uni NSS CSV ingest first
    if args.nss_csv:
        all_subjects_for_nss = []
        for c in config.get("courses", []):
            s = c.get("subject_area", "").strip()
            if s and s not in all_subjects_for_nss:
                all_subjects_for_nss.append(s)
        try:
            ingest_nss_csv(args.nss_csv, config, subjects=all_subjects_for_nss)
        except Exception as exc:
            print(f"  [NSS CSV ERROR] {exc}")

    # Whole-Institution mode by default (no --subject specified)
    if not subject_filter or subject_filter == "institution":
        target_insts = [
            i for i in config.get("institutions", [])
            if not only_set or i["institution_id"].lower() in only_set
        ]
        max_age_months = getattr(
            args, "sentiment_max_age_months", sentiment_harvester.DEFAULT_MAX_AGE_MONTHS
        )
        print(f"\n=== Area 2: Whole-Institution Organic Student Voice ({len(target_insts)} institutions · last {max_age_months}m) ===")
        subj = "Institution"
        for inst in target_insts:
            inst_id = inst["institution_id"]
            usage_key = f"{inst_id}-institution-pulse"
            print(f"\n>>> [{inst['name']} · Whole Institution]")
            harvested = sentiment_harvester.harvest_institution_sentiment(
                inst, subj, force_refresh=args.force_refresh, max_age_months=max_age_months
            )
            mentions = harvested["mentions"]
            corpus_hash = harvested["content_hash"]
            cache_tag = " [24h cache]" if harvested["reddit_from_cache"] else ""
            print(
                f"    [Harvest] Reddit={harvested['reddit_status']} "
                f"({len(mentions)} unique threads){cache_tag} | {harvested.get('reddit_note', '')}"
            )

            if args.skip_llm:
                storage.save_sentiment_mentions(inst_id, subj, mentions, content_hash=corpus_hash)
                print("    [Sentiment LLM] Skipped (--skip-llm).")
                continue

            if not mentions:
                print("    [Sentiment LLM] No live Reddit threads found — skipping Gemini call.")
                continue

            cached_aspects = (
                None
                if args.force_llm
                else storage.get_cached_sentiment_by_hash(inst_id, subj, corpus_hash)
            )
            if cached_aspects:
                print(f"    [Sentiment cache hit] Corpus hash unchanged ({corpus_hash[:10]}) — skipping Gemini call.")
                storage.log_api_usage(
                    provider="gemini",
                    model_or_endpoint=f"{cached_aspects[0].get('llm_model') or 'cache'} (sentiment-inst)",
                    course_key=usage_key,
                    status="cache_hit",
                )
                storage.save_sentiment_mentions(inst_id, subj, mentions, content_hash=corpus_hash)
                continue

            try:
                print(f"    [Gemini] Extracting 6-aspect whole-institution pulse from {len(mentions)} thread(s)...")
                res = extractor.extract_sentiment_aspects_gemini(
                    institution_name=inst["name"],
                    subject_area=subj,
                    mentions=mentions,
                    data_source=harvested["data_source"],
                )
            except Exception as exc:
                print(f"    [Sentiment LLM ERROR] {exc}")
                res = extractor.empty_sentiment_extraction(f"LLM error: {str(exc)[:100]}")

            usage = res.get("_usage") or {}
            if usage:
                storage.log_api_usage(
                    provider="gemini",
                    model_or_endpoint=f"{usage.get('model', '')} (sentiment-inst)",
                    course_key=usage_key,
                    status="ok",
                    input_tokens=usage.get("input_tokens", 0),
                    output_tokens=usage.get("output_tokens", 0),
                    total_tokens=usage.get("total_tokens", 0),
                    estimated_cost_usd=usage.get("estimated_cost_usd", 0.0),
                    latency_ms=usage.get("latency_ms", 0),
                )

            storage.save_sentiment_mentions(
                inst_id,
                subj,
                mentions,
                per_mention_sentiments=res.get("per_mention_sentiments"),
                content_hash=corpus_hash,
            )
            if res.get("llm_model"):
                storage.save_sentiment_aspects(inst_id, subj, res, content_hash=corpus_hash)
                print(
                    f"      ↳ Overall: {res.get('overall_label')} ({res.get('overall_sentiment_score')}) | "
                    f"Questions: {len(res.get('top_applicant_questions') or [])}"
                )
        return

    # Legacy per-subject mode when --subject is explicitly passed
    all_subjects: list[str] = []
    for c in config.get("courses", []):
        s = c.get("subject_area", "").strip()
        if s and s not in all_subjects:
            all_subjects.append(s)

    target_subjects = [
        s for s in all_subjects if s.lower() == subject_filter
    ]
    if not target_subjects:
        print(f"  [ERROR] No configured courses match --subject '{args.subject}'. Available: {', '.join(all_subjects)}")
        return

    print(f"\n=== Layer 3 (Beta): Applicant Sentiment & NSS Pulse ({', '.join(target_subjects)}) ===")

    for subj in target_subjects:
        subj_courses = [
            c for c in config.get("courses", [])
            if c.get("subject_area", "").strip() == subj
            and (not only_set or c["institution_id"].lower() in only_set)
        ]
        # Deduplicate institutions per subject while preserving course title context
        seen_insts: set[str] = set()
        print(f"\n--- Subject: {subj} ({len(subj_courses)} institution(s)) ---")

        for course in subj_courses:
            inst_id = course["institution_id"]
            if inst_id in seen_insts:
                continue
            seen_insts.add(inst_id)
            inst = inst_map.get(inst_id)
            if not inst:
                continue

            subj_slug = subj.lower().replace(" ", "-")
            usage_key = f"{inst_id}-{subj_slug}"
            print(f"\n>>> [{inst['name']} × {subj}] (UKPRN: {inst.get('ukprn') or 'n/a'})")

            # A. Harvest live applicant discussions (Reddit r/UniUK + TSR with graceful WAF skip)
            max_age_months = getattr(
                args, "sentiment_max_age_months", sentiment_harvester.DEFAULT_MAX_AGE_MONTHS
            )
            harvested = sentiment_harvester.harvest_institution_sentiment(
                inst, subj, force_refresh=args.force_refresh, max_age_months=max_age_months
            )
            mentions = harvested["mentions"]
            corpus_hash = harvested["content_hash"]
            tsr_msg = "WAF skipped" if harvested["tsr_waf_blocked"] else harvested["tsr_status"]
            cache_tag = " [24h cache]" if harvested["reddit_from_cache"] else ""
            window_tag = f"last {max_age_months}m" if max_age_months and max_age_months > 0 else "all-time"
            print(
                f"    [Harvest ({window_tag})] Reddit={harvested['reddit_status']} "
                f"({len([m for m in mentions if m['source_platform'] == 'reddit'])} posts){cache_tag} | "
                f"TSR={tsr_msg}"
            )

            # B. Hash-gated Gemini 6-aspect sentiment extraction (with Search Grounding fallback)
            if args.skip_llm:
                storage.save_sentiment_mentions(inst_id, subj, mentions, content_hash=corpus_hash)
                print("    [Sentiment LLM] Skipped (--skip-llm).")
            else:
                use_grounded = len(mentions) < 2
                effective_hash = (
                    corpus_hash
                    if not use_grounded
                    else harvester.compute_content_hash(f"grounded::{inst_id}::{subj}")
                )
                cached_aspects = (
                    None
                    if args.force_llm
                    else storage.get_cached_sentiment_by_hash(inst_id, subj, effective_hash)
                )

                if cached_aspects:
                    print(f"    [Sentiment cache hit] Corpus hash unchanged ({effective_hash[:10]}) — skipping Gemini call.")
                    storage.log_api_usage(
                        provider="gemini",
                        model_or_endpoint=f"{cached_aspects[0].get('llm_model') or 'cache'} (sentiment-l3)",
                        course_key=usage_key,
                        status="cache_hit",
                    )
                    if mentions:
                        storage.save_sentiment_mentions(inst_id, subj, mentions, content_hash=effective_hash)
                else:
                    try:
                        if not use_grounded:
                            print(f"    [Gemini L3] Extracting 6-aspect sentiment from {len(mentions)} live mention(s)...")
                            res = extractor.extract_sentiment_aspects_gemini(
                                institution_name=inst["name"],
                                subject_area=subj,
                                mentions=mentions,
                                data_source=harvested["data_source"],
                            )
                        else:
                            print("    [Gemini L3 Grounded] Live forum hits sparse (<2) — running Google Search Grounding fallback...")
                            res = extractor.extract_sentiment_grounded_gemini(
                                institution_name=inst["name"],
                                subject_area=subj,
                                aliases=inst.get("search_aliases") or [inst["name"]],
                            )
                    except Exception as exc:
                        print(f"    [Sentiment LLM ERROR] {exc}")
                        res = extractor.empty_sentiment_extraction(f"LLM error: {str(exc)[:100]}")

                    usage = res.get("_usage") or {}
                    if usage:
                        mode_tag = "sentiment-l3-grounded" if use_grounded else "sentiment-l3"
                        storage.log_api_usage(
                            provider="gemini",
                            model_or_endpoint=f"{usage.get('model', '')} ({mode_tag})",
                            course_key=usage_key,
                            status="ok",
                            input_tokens=usage.get("input_tokens", 0),
                            output_tokens=usage.get("output_tokens", 0),
                            total_tokens=usage.get("total_tokens", 0),
                            estimated_cost_usd=usage.get("estimated_cost_usd", 0.0),
                            latency_ms=usage.get("latency_ms", 0),
                        )

                    if mentions:
                        storage.save_sentiment_mentions(
                            inst_id,
                            subj,
                            mentions,
                            per_mention_sentiments=res.get("per_mention_sentiments"),
                            content_hash=effective_hash,
                        )
                    if res.get("llm_model"):
                        storage.save_sentiment_aspects(inst_id, subj, res, content_hash=effective_hash)
                        print(
                            f"      ↳ Overall: {res.get('overall_label')} ({res.get('overall_sentiment_score')}) | "
                            f"Source: {res.get('data_source')}"
                        )

            # C. NSS Benchmark (prefer official OfS CSV; otherwise grounded Discover Uni / NSS fallback)
            existing_ofs = storage.get_latest_nss_metric(inst_id, subj, source_type="ofs_csv")
            if existing_ofs:
                print(
                    f"    [NSS] Using official OfS CSV record: Overall={existing_ofs.get('overall_positivity_pct')}% "
                    f"| Teaching={existing_ofs.get('teaching_pct')}% ({existing_ofs.get('survey_year')})"
                )
            elif not args.skip_llm:
                existing_grounded = (
                    None
                    if args.force_llm
                    else storage.get_latest_nss_metric(inst_id, subj, source_type="discover_uni_grounded")
                )
                if existing_grounded:
                    print(
                        f"    [NSS cache hit] Discover Uni grounded record already stored "
                        f"(Overall={existing_grounded.get('overall_positivity_pct')}%) — skipping Gemini call."
                    )
                    storage.log_api_usage(
                        provider="gemini",
                        model_or_endpoint=f"{existing_grounded.get('llm_model') or 'cache'} (nss-l3)",
                        course_key=usage_key,
                        status="cache_hit",
                    )
                else:
                    print("    [Gemini NSS Fallback] Querying Discover Uni / OfS NSS via Search Grounding...")
                    nss_res = extractor.extract_nss_grounded_gemini(
                        institution_name=inst["name"],
                        subject_area=subj,
                        ukprn=str(inst.get("ukprn") or ""),
                        course_title=course.get("course_title", ""),
                    )
                    n_usage = nss_res.get("_usage") or {}
                    if n_usage:
                        storage.log_api_usage(
                            provider="gemini",
                            model_or_endpoint=f"{n_usage.get('model', '')} (nss-l3-grounded)",
                            course_key=usage_key,
                            status="ok",
                            input_tokens=n_usage.get("input_tokens", 0),
                            output_tokens=n_usage.get("output_tokens", 0),
                            total_tokens=n_usage.get("total_tokens", 0),
                            estimated_cost_usd=n_usage.get("estimated_cost_usd", 0.0),
                            latency_ms=n_usage.get("latency_ms", 0),
                        )
                    has_any_nss = any(
                        nss_res.get(k) is not None
                        for k in (
                            "overall_positivity_pct",
                            "teaching_pct",
                            "learning_opps_pct",
                            "assessment_feedback_pct",
                            "academic_support_pct",
                            "organisation_mgmt_pct",
                            "learning_resources_pct",
                            "student_voice_pct",
                        )
                    )
                    if has_any_nss:
                        nss_rec = {
                            "snapshot_date": storage.utc_now_iso(),
                            "institution_id": inst_id,
                            "ukprn": str(inst.get("ukprn") or ""),
                            "subject_area": subj,
                            **{k: v for k, v in nss_res.items() if k != "_usage"},
                        }
                        storage.save_nss_metric(nss_rec)
                        print(
                            f"      ↳ Discover Uni NSS ({nss_rec['survey_year']}, {nss_rec['subject_level']}): "
                            f"Overall={nss_rec['overall_positivity_pct']}% | Teaching={nss_rec['teaching_pct']}%"
                        )
                    else:
                        print(f"      ↳ [NSS] No verifiable Discover Uni scores returned ({nss_res.get('notes', '')}).")

            time.sleep(0.8)


def run_open_data_enrichment(config: dict[str, Any], args: argparse.Namespace) -> None:
    """
    Phase 2: Open Data Enrichment runner covering Workstreams 2A, 2C, and 2D
    for both Business Management and Law (filterable with --subject and --only).
    """
    only_set = {x.strip().lower() for x in (args.only or "").split(",") if x.strip()}
    all_cfg_subjects: list[str] = []
    for c in config.get("courses", []):
        s = (c.get("subject_area") or "").strip()
        if s and s not in all_cfg_subjects:
            all_cfg_subjects.append(s)
    if (args.subject or "").strip():
        target_subjects = [args.subject.strip()]
    else:
        target_subjects = all_cfg_subjects or ["Business Management", "Law"]

    run_all = bool(getattr(args, "open_data", False))

    # 2A — Graduate Outcomes & Continuation (Discover Uni / OfS CSV or grounded fallback)
    outcomes_csv = getattr(args, "outcomes_csv", "") or ""
    if outcomes_csv or run_all:
        print(f"\n=== Phase 2A: Graduate Outcomes & Continuation ({', '.join(target_subjects)}) ===")
        rows, usage_events = open_data_ingester.ingest_graduate_outcomes(
            config,
            csv_path=outcomes_csv or None,
            subjects=target_subjects,
            only_inst_ids=only_set or None,
            skip_llm=bool(args.skip_llm),
        )
        for u in usage_events:
            storage.log_api_usage(
                provider="gemini",
                model_or_endpoint=f"{u.get('model', '')} (outcomes-grounded)",
                course_key=u.get("course_key", ""),
                status="ok",
                input_tokens=u.get("input_tokens", 0),
                output_tokens=u.get("output_tokens", 0),
                total_tokens=u.get("total_tokens", 0),
                estimated_cost_usd=u.get("estimated_cost_usd", 0.0),
                latency_ms=u.get("latency_ms", 0),
            )
        for rec in rows:
            storage.save_graduate_outcome(rec)
            print(
                f"  [Outcomes] {rec['institution_id']:18} | {rec['subject_area']:19} | "
                f"Salary=£{rec.get('median_salary_15m_gbp') or '—'} | "
                f"Skilled={rec.get('highly_skilled_pct')}% | Cont={rec.get('continuation_pct')}% ({rec['data_source']})"
            )
        if not rows:
            print("  [Outcomes] No local Discover Uni CSV found and LLM fallback skipped/returned no rows.")

    # 2C — HESA Domicile Enrolments
    hesa_csv = getattr(args, "hesa_csv", "") or ""
    if hesa_csv or (run_all and open_data_ingester.DEFAULT_HESA_CSV.exists()):
        src = hesa_csv or str(open_data_ingester.DEFAULT_HESA_CSV)
        print(f"\n=== Phase 2C: HESA Domicile Enrolments ({src}) ===")
        enrol_rows = open_data_ingester.load_hesa_domicile_csv(src, config)
        if only_set:
            enrol_rows = [r for r in enrol_rows if r["institution_id"].lower() in only_set]
        saved = storage.save_intl_enrolments(enrol_rows)
        print(f"  [HESA] Saved {saved} institution x market enrolment record(s).")

    # 2C — Home Office UKVI Visa Trends
    ukvi_csv = getattr(args, "ukvi_csv", "") or ""
    if ukvi_csv or (run_all and open_data_ingester.DEFAULT_UKVI_CSV.exists()):
        src = ukvi_csv or str(open_data_ingester.DEFAULT_UKVI_CSV)
        print(f"\n=== Phase 2C: Home Office UKVI Student Visa Trends ({src}) ===")
        visa_rows = open_data_ingester.load_ukvi_visas_csv(src, config)
        saved = storage.save_ukvi_visa_trends(visa_rows)
        print(f"  [UKVI] Saved {saved} quarterly student visa trend record(s).")

    # 2D — ONS City Cost of Living / Private Rents (PIPR)
    ons_csv = getattr(args, "ons_csv", "") or ""
    if ons_csv or run_all:
        print("\n=== Phase 2D: ONS City Cost of Living (Private Rents / PIPR) ===")
        try:
            if ons_csv:
                aff_rows = open_data_ingester.load_ons_rents_file(ons_csv, config)
            elif open_data_ingester.DEFAULT_ONS_CSV.exists():
                aff_rows = open_data_ingester.load_ons_rents_file(open_data_ingester.DEFAULT_ONS_CSV, config)
            else:
                aff_rows = open_data_ingester.fetch_ons_rents_live(config, force_refresh=args.force_refresh)
            if only_set:
                aff_rows = [r for r in aff_rows if r["institution_id"].lower() in only_set]
            saved = storage.save_city_affordability(aff_rows)
            for ar in sorted(aff_rows, key=lambda x: x.get("affordability_rank_in_cohort") or 99):
                print(
                    f"  [ONS] #{ar.get('affordability_rank_in_cohort') or '—':<2} | {ar['institution_id']:18} | "
                    f"{ar['city']:20} | Median=£{ar.get('median_monthly_rent_gbp')}/mo | "
                    f"1-Bed=£{ar.get('one_bed_rent_gbp')}/mo | YoY={ar.get('rent_yoy_pct')}% ({ar.get('reference_period')})"
                )
            print(f"  [ONS] Saved {saved} city affordability record(s).")
        except Exception as exc:
            print(f"  [ONS WARNING] Could not load ONS rental data: {exc}")

    # 2D — OpenAlex Live Research Momentum
    if run_all or getattr(args, "research_pulse", False):
        print(f"\n=== Phase 2D: OpenAlex Research Momentum ({', '.join(target_subjects)}) ===")
        inst_map = {i["institution_id"]: i for i in config["institutions"]}
        pairs: list[tuple[str, str]] = []
        seen_pairs: set[tuple[str, str]] = set()
        for c in config["courses"]:
            iid = c["institution_id"]
            subj = c.get("subject_area", "")
            if subj not in target_subjects:
                continue
            if only_set and iid.lower() not in only_set:
                continue
            if (iid, subj) not in seen_pairs:
                seen_pairs.add((iid, subj))
                pairs.append((iid, subj))

        saved_res = 0
        for iid, subj in pairs:
            inst = inst_map[iid]
            res = open_data_ingester.fetch_openalex_research_metrics(
                inst, subj, window_years=3, force_refresh=args.force_refresh
            )
            if res.get("status") == "ok":
                storage.save_research_metric(res)
                saved_res += 1
                cache_tag = "cache" if res.get("from_cache") else "live"
                print(
                    f"  [OpenAlex:{cache_tag}] {iid:18} | {subj:19} | "
                    f"Works={res['works_count_3yr']} | Cites/Work={res['citations_per_work']} | OA={res.get('open_access_pct')}%"
                )
            else:
                print(f"  [OpenAlex:{res.get('status')}] {iid:18} | {subj:19} | {res.get('note', '')}")
            if not res.get("from_cache"):
                time.sleep(0.25)
        print(f"  [OpenAlex] Saved {saved_res} research momentum record(s).")


def run_discover_uni_assessment_audit(config: dict[str, Any], args: argparse.Namespace) -> None:
    """
    Fetch official Discover Uni course profiles (statutory ASSURL, NSS Assessment,
    Entry Qualification Mix, Continuation, Graduate Perceptions, 15m/3yr/5yr Earnings)
    plus live Assessment Methods & Universal Accordion Audit across all configured courses.
    Explicitly flags every 'No Results Found' and WAF-blocked result.
    """
    inst_map = {i["institution_id"]: i for i in config["institutions"]}
    only_set = {x.strip().lower() for x in (args.only or "").split(",") if x.strip()}
    subject_filter = (args.subject or "").strip().lower()

    print("\n=== Discover Uni Statutory Profiles & Live Assessment Methods Audit ===")
    docs_snapshots: dict[str, Any] = {}
    docs_json_path = BASE_DIR / "docs" / "data.json"
    if docs_json_path.exists():
        try:
            docs_snapshots = json.loads(docs_json_path.read_text(encoding="utf-8")).get("latest_snapshots") or {}
        except Exception:
            docs_snapshots = {}

    flagged: list[dict[str, Any]] = []
    processed = 0

    for course in config.get("courses", []):
        if (course.get("study_level") or "UG").strip().upper() == "PG":
            continue
        iid = course["institution_id"]
        if only_set and iid.lower() not in only_set:
            continue
        if subject_filter and course.get("subject_area", "").strip().lower() != subject_filter:
            continue

        ck = course["course_key"]
        inst = inst_map[iid]
        existing_snap = storage.get_latest_snapshot(ck, is_wayback=False) or docs_snapshots.get(ck)

        rec, usage = discover_uni_ingester.fetch_and_parse_assessment_profile(
            course=course,
            institution=inst,
            existing_snapshot=existing_snap,
            force_refresh=bool(args.force_refresh),
            skip_llm=bool(args.skip_llm),
            playwright_fallback=bool(getattr(args, "playwright_fallback", False)),
        )
        storage.save_discover_uni_assessment(rec)
        if usage:
            storage.log_api_usage(
                provider="gemini",
                model_or_endpoint=f"{usage.get('model', '')} (du-assessment)",
                course_key=ck,
                status="ok",
                input_tokens=usage.get("input_tokens", 0),
                output_tokens=usage.get("output_tokens", 0),
                total_tokens=usage.get("total_tokens", 0),
                estimated_cost_usd=usage.get("estimated_cost_usd", 0.0),
                latency_ms=usage.get("latency_ms", 0),
            )

        # Upgrade any snapshot that previously showed "Not stated on page" for assessments
        if rec.get("evidence_level") != "No Results Found" and rec.get("assessment_summary"):
            patched = storage.patch_snapshot_assessments(ck, rec["assessment_summary"])
            if patched:
                print(f"  [Snapshot Upgraded] {ck}: replaced 'Not stated on page' with recovered assessment text.")

        pct_str = (
            f"CW {rec['coursework_pct']}% / Ex {rec['exam_pct']}% / Pr {rec['practical_pct']}%"
            if rec.get("coursework_pct") is not None
            else rec["evidence_level"]
        )
        print(
            f"  [DU+Assess] {ck:24} | DU={rec['discover_uni_status']:9} | "
            f"Style={rec['assessment_style']:32} | {pct_str:24} | "
            f"Acc=[{rec['accordion_types']}] (hidden={rec['hidden_snippets_recovered']})"
        )
        if rec.get("missing_flag"):
            flagged.append(rec)
            print(f"    ⚠️ [FLAG: NO RESULTS FOUND / MISSING DATA] {ck}: {rec['missing_reason']}")

        processed += 1
        time.sleep(0.25)

    print(f"\n  [Summary] Processed {processed} course(s); {len(flagged)} course(s) flagged with missing/blocked results.")
    if flagged:
        print("  === FLAGGED COURSES (NO RESULTS FOUND / WAF / MISSING DATA) ===")
        for f in flagged:
            print(f"    - {f['course_key']:24} ({f['subject_area']}): {f['missing_reason']}")


def run_ux_visual_audit(config: dict[str, Any], args: argparse.Namespace) -> None:
    """
    Run Layer A (Deterministic DOM/CMA/Scannability/Broken-Anchor/Mobile-Fold) +
    Layer B (Playwright Desktop+Mobile Screenshots + Anchored Gemini Vision Rubric)
    across configured courses. Respects WAF/maintenance gates and flags them loudly.
    """
    inst_map = {i["institution_id"]: i for i in config["institutions"]}
    only_set = {x.strip().lower() for x in (args.only or "").split(",") if x.strip()}
    subject_filter = (args.subject or "").strip().lower()

    docs_payload: dict[str, Any] = {}
    docs_json_path = BASE_DIR / "docs" / "data.json"
    if docs_json_path.exists():
        try:
            docs_payload = json.loads(docs_json_path.read_text(encoding="utf-8"))
        except Exception:
            docs_payload = {}

    docs_snapshots = docs_payload.get("latest_snapshots") or {}
    docs_du_map = {r["course_key"]: r for r in (docs_payload.get("latest_discover_uni_assessment") or [])}
    docs_seo_map = docs_payload.get("latest_seo") or {}

    print("\n=== Visual UX, Scannability & Screenshot Scorecard Audit (Layer A + Layer B) ===")
    flagged: list[dict[str, Any]] = []
    processed = 0

    for course in config.get("courses", []):
        if (course.get("study_level") or "UG").strip().upper() == "PG":
            continue
        iid = course["institution_id"]
        if only_set and iid.lower() not in only_set:
            continue
        if subject_filter and course.get("subject_area", "").strip().lower() != subject_filter:
            continue

        ck = course["course_key"]
        inst = inst_map[iid]
        snap = storage.get_latest_snapshot(ck, is_wayback=False) or docs_snapshots.get(ck)
        du_rec = docs_du_map.get(ck)
        seo_mob = (docs_seo_map.get(ck) or {}).get("mobile")

        rec, usage = ux_auditor.audit_course_ux(
            course=course,
            institution=inst,
            existing_snapshot=snap,
            du_record=du_rec,
            seo_mobile=seo_mob,
            skip_llm=bool(args.skip_llm),
        )
        storage.save_ux_visual_audit(rec)
        if usage:
            storage.log_api_usage(
                provider="gemini",
                model_or_endpoint=f"{usage.get('model', '')} (ux-vision)",
                course_key=ck,
                status="ok",
                input_tokens=usage.get("input_tokens", 0),
                output_tokens=usage.get("output_tokens", 0),
                total_tokens=usage.get("total_tokens", 0),
                estimated_cost_usd=usage.get("estimated_cost_usd", 0.0),
                latency_ms=usage.get("latency_ms", 0),
            )

        if rec.get("ux_status") == "ok":
            print(
                f"  [UX] {ck:24} | Overall={rec['overall_ux_score']:>3} | "
                f"Det(A)={rec['deterministic_ux_score']:>3} | Vis(B)={str(rec['visual_ux_score']):>4} | "
                f"Verdict={rec.get('visual_verdict', '')[:34]}"
            )
        else:
            flagged.append(rec)
            print(f"  [UX] {ck:24} | STATUS={rec['ux_status']}")
            print(f"    ⚠️ [FLAG: NO RESULTS FOUND / BLOCKED] {ck}: {rec['missing_reason']}")

        processed += 1
        time.sleep(0.3)

    print(f"\n  [UX Summary] Processed {processed} course(s); {len(flagged)} blocked/offline.")
    if flagged:
        print("  === FLAGGED UX AUDITS (BLOCKED / MAINTENANCE / NO RESULTS FOUND) ===")
        for f in flagged:
            print(f"    - {f['course_key']:24} ({f['subject_area']}): {f['missing_reason']}")


def _export_and_maybe_serve(args: argparse.Namespace) -> None:
    print("\n=== Exporting MS Fabric Star Schema & Local Dashboard ===")
    fabric_summary = storage.export_fabric_star_schema()
    print(f"  Format: {fabric_summary['format'].upper()} → {fabric_summary['export_dir']}")
    for t in fabric_summary["tables"]:
        print(f"    - {t['table']:28} | {t['rows']:4} rows | {t['size_bytes']:,} bytes")
    dash_json = storage.export_dashboard_json(fabric_summary=fabric_summary)
    print(f"  Dashboard data updated: {dash_json}")
    if args.serve:
        cmd_serve(args.port)


def main() -> None:
    load_dotenv_simple(BASE_DIR / ".env")

    parser = argparse.ArgumentParser(
        description="University of Hull HE Competitor & Web/SEO Intelligence Radar"
    )
    parser.add_argument("--verify-urls", action="store_true", help="Check that all configured URLs resolve HTTP 200")
    parser.add_argument("--only", type=str, default="", help="Comma-separated institution_ids to run (e.g. hull,lincoln)")
    parser.add_argument("--subject", type=str, default="", help="Filter by subject_area (e.g. 'Law' or 'Business Management')")
    parser.add_argument("--skip-llm", action="store_true", help="Skip Gemini extraction (run DOM/SEO/Talking Heads only)")
    parser.add_argument("--force-llm", action="store_true", help="Ignore content-hash cache and re-run Gemini extraction")
    parser.add_argument("--skip-seo", action="store_true", help="Skip Google PageSpeed Insights API calls")
    parser.add_argument("--skip-wayback", action="store_true", help="Skip Wayback Machine 12-month baseline fetch")
    parser.add_argument("--force-refresh", action="store_true", help="Bypass the 24h local HTML cache and re-fetch live pages")
    parser.add_argument("--intl-countries", action="store_true", help="Run Layer 2 priority international country equivalencies audit")
    parser.add_argument(
        "--sentiment-pulse",
        action="store_true",
        help="Run Layer 3 (Beta): HE Applicant Sentiment & NSS Pulse (both Law & Business Management by default, or filterable with --subject)",
    )
    parser.add_argument(
        "--sentiment-max-age-months",
        type=int,
        default=sentiment_harvester.DEFAULT_MAX_AGE_MONTHS,
        help="Rolling freshness cutoff in months for Layer 3 forum posts (default: 24; 0 disables cutoff)",
    )
    parser.add_argument(
        "--nss-csv",
        type=str,
        default="",
        help="Path to official OfS / Discover Uni NSS CSV file (joined on UKPRN into fact_nss_metrics)",
    )
    parser.add_argument(
        "--open-data",
        action="store_true",
        help="Run Phase 2 Open Data Enrichment (Discover Uni Outcomes, HESA, UKVI, ONS Rents, OpenAlex Research)",
    )
    parser.add_argument("--outcomes-csv", type=str, default="", help="Path to Discover Uni / OfS Graduate Outcomes CSV")
    parser.add_argument("--hesa-csv", type=str, default="", help="Path to HESA provider-by-domicile enrolments CSV")
    parser.add_argument("--ukvi-csv", type=str, default="", help="Path to Home Office UKVI quarterly student visas CSV")
    parser.add_argument("--ons-csv", type=str, default="", help="Path to ONS Private Rental Market / PIPR CSV or XLSX")
    parser.add_argument("--research-pulse", action="store_true", help="Run OpenAlex 3-year Research Momentum benchmark standalone")
    parser.add_argument(
        "--discover-uni-assessment",
        action="store_true",
        help="Run Discover Uni Statutory Profiles & Live Assessment Methods + Universal Accordion Audit across courses",
    )
    parser.add_argument(
        "--playwright-fallback",
        action="store_true",
        help="With --discover-uni-assessment, also try standard headless Chromium expansion when static HTTP returns no assessment text (respects WAF/bot gates)",
    )
    parser.add_argument(
        "--ux-audit",
        action="store_true",
        help="Run Layer A (Deterministic UX/Scannability/Mobile-Fold) + Layer B (Playwright Desktop/Mobile Screenshots + Gemini Vision Rubric) audit",
    )
    parser.add_argument(
        "--accommodation",
        action="store_true",
        help="Run Official University Halls & Student Accommodation weekly rent benchmark across all configured institutions",
    )
    parser.add_argument(
        "--institution-profile",
        action="store_true",
        help="Run Whole-Institution Profile audit (Campus, Student Community & Living/Working) across all configured institutions",
    )
    parser.add_argument(
        "--institution-extras",
        action="store_true",
        help="Run Area 2 Extras audit: TEF 3-way split, HESA scale, Green League, UG Bursaries & Open Day Clash Radar",
    )
    parser.add_argument("--export-only", action="store_true", help="Regenerate Fabric Parquet exports & dashboard JSON only")
    parser.add_argument("--serve", action="store_true", help="Serve the local HTML dashboard after running")
    parser.add_argument("--port", type=int, default=8765, help="Port for --serve (default 8765)")
    args = parser.parse_args()

    config = load_config()

    if args.verify_urls:
        cmd_verify_urls(config)
        return

    storage.init_db()
    storage.backfill_usage_if_empty()
    storage.sync_config_to_db(config)

    if args.intl_countries:
        run_intl_countries_audit(config, args)
        _export_and_maybe_serve(args)
        return

    if args.sentiment_pulse:
        run_sentiment_pulse_audit(config, args)
        _export_and_maybe_serve(args)
        return

    if args.nss_csv:
        subj_list = [args.subject.strip()] if args.subject.strip() else None
        ingest_nss_csv(args.nss_csv, config, subjects=subj_list)
        _export_and_maybe_serve(args)
        return

    if args.discover_uni_assessment:
        run_discover_uni_assessment_audit(config, args)
        _export_and_maybe_serve(args)
        return

    if args.ux_audit:
        run_ux_visual_audit(config, args)
        _export_and_maybe_serve(args)
        return

    if args.accommodation:
        import accommodation_harvester
        accommodation_harvester.run_accommodation_audit(
            config,
            only=args.only or None,
            force_refresh=args.force_refresh,
            force_llm=args.force_llm,
            skip_llm=args.skip_llm,
        )
        _export_and_maybe_serve(args)
        return

    if args.institution_profile:
        import institution_harvester
        institution_harvester.run_institution_profile_audit(
            config,
            only=args.only or None,
            force_refresh=args.force_refresh,
            force_llm=args.force_llm,
        )
        _export_and_maybe_serve(args)
        return

    if args.institution_extras:
        import institution_extras_harvester
        institution_extras_harvester.run_institution_extras_audit(
            config,
            only=args.only or None,
            force_refresh=args.force_refresh,
        )
        _export_and_maybe_serve(args)
        return

    if any(
        [
            args.open_data,
            args.outcomes_csv,
            args.hesa_csv,
            args.ukvi_csv,
            args.ons_csv,
            args.research_pulse,
        ]
    ):
        run_open_data_enrichment(config, args)
        _export_and_maybe_serve(args)
        return

    if not args.export_only:
        inst_map = {i["institution_id"]: i for i in config["institutions"]}
        only_set = {x.strip().lower() for x in args.only.split(",") if x.strip()}
        subject_filter = args.subject.strip().lower()

        for course in config["courses"]:
            inst_id = course["institution_id"]
            if only_set and inst_id.lower() not in only_set:
                continue
            if subject_filter and course.get("subject_area", "").strip().lower() != subject_filter:
                continue

            inst = inst_map[inst_id]
            ck = course["course_key"]
            url = course["url"]
            print(f"\n>>> [{inst['name']}] {course['course_title']}")
            print(f"    URL: {url}")

            # 1. Harvest Live Page (uses 24h local cache unless --force-refresh is passed)
            try:
                harvest_data = harvester.harvest_page_playwright(url, force_refresh=args.force_refresh)
            except Exception as exc:
                print(f"    [ERROR] Failed to harvest {url}: {exc}")
                continue

            http_status = harvest_data.get("http_status", 0)
            resolved_url = harvest_data.get("resolved_url", url)
            seo_dom = harvest_data["seo"]
            engine_label = harvest_data.get("engine", "playwright")
            if harvest_data.get("waf_blocked"):
                print(
                    f"    [WAF BLOCKED] Security/WAF block page detected on {resolved_url} "
                    f"(title='{seo_dom.get('title_tag', '')}'). Preserving previous good snapshot!"
                )
                continue

            storage.update_course_http_info(ck, resolved_url, http_status, seo_dom.get("cms_platform"))
            print(
                f"    [Harvest:{engine_label}] HTTP {http_status} | {harvest_data['word_count']} words | "
                f"Videos: {harvest_data['talking_heads_count']} | CMS: {seo_dom['cms_platform']} | "
                f"Schema: {seo_dom['schema_types'] or 'None'}"
            )

            scrape_status = "ok"
            scrape_notes = ""
            if http_status >= 400 or harvest_data["word_count"] < 150:
                scrape_status = "warning"
                scrape_notes = f"Low word count ({harvest_data['word_count']}) or HTTP {http_status}"
                print(f"    [WARNING] {scrape_notes}")

            # 2. Extract Course Audit Fields (Hash-Gated Gemini)
            prev_live = storage.get_latest_snapshot(ck, is_wayback=False)
            try:
                extracted = extract_with_hash_cache(
                    ck, inst["name"], course["course_title"], harvest_data, args.skip_llm, args.force_llm
                )
            except Exception as exc:
                print(f"    [LLM ERROR] {exc}")
                extracted = extractor.empty_extraction(f"LLM error: {str(exc)[:100]}")

            # 2b. UCAS / Search-Grounded Fallback if course marketing page omitted Year 1/2/3 modules
            m1 = (extracted.get("modules_yr1") or "").strip().lower()
            if not args.skip_llm and (not m1 or m1.startswith("not stated")):
                print("    [UCAS Fallback] Modules missing on course page — querying Gemini Search Grounding (UCAS / Programme Spec)...")
                ucas_mods = extractor.extract_ucas_modules_grounded_gemini(
                    inst["name"], course["course_title"], course.get("ucas_code", "")
                )
                u_usage = ucas_mods.get("_usage") or {}
                if u_usage:
                    storage.log_api_usage(
                        provider="gemini",
                        model_or_endpoint=f"{u_usage.get('model', '')} (ucas-grounded)",
                        course_key=ck,
                        status="ok",
                        input_tokens=u_usage.get("input_tokens", 0),
                        output_tokens=u_usage.get("output_tokens", 0),
                        total_tokens=u_usage.get("total_tokens", 0),
                        estimated_cost_usd=u_usage.get("estimated_cost_usd", 0.0),
                        latency_ms=u_usage.get("latency_ms", 0),
                    )
                if ucas_mods.get("modules_yr1") and not ucas_mods["modules_yr1"].lower().startswith("not stated"):
                    extracted["modules_yr1"] = ucas_mods["modules_yr1"]
                    extracted["modules_yr2"] = ucas_mods.get("modules_yr2") or extracted.get("modules_yr2")
                    extracted["modules_yr3"] = ucas_mods.get("modules_yr3") or extracted.get("modules_yr3")
                    if (extracted.get("assessments") or "").lower().startswith("not stated") and ucas_mods.get("assessments"):
                        extracted["assessments"] = ucas_mods["assessments"]
                    extracted["module_source"] = "ucas_fallback"
                    ev = extracted.get("evidence_quotes") or {}
                    ev["ucas_fallback_url"] = ucas_mods.get("source_url", "")
                    ev["ucas_fallback_label"] = ucas_mods.get("source_label", "UCAS")
                    extracted["evidence_quotes"] = ev
                    print(f"    [UCAS Fallback] Populated & flagged as 'ucas_fallback' ({ev['ucas_fallback_label']})!")
                elif course.get("ucas_fallback_modules"):
                    cfg_fb = course["ucas_fallback_modules"]
                    extracted["modules_yr1"] = cfg_fb.get("modules_yr1") or extracted.get("modules_yr1")
                    extracted["modules_yr2"] = cfg_fb.get("modules_yr2") or extracted.get("modules_yr2")
                    extracted["modules_yr3"] = cfg_fb.get("modules_yr3") or extracted.get("modules_yr3")
                    extracted["module_source"] = "ucas_fallback"
                    ev = extracted.get("evidence_quotes") or {}
                    ev["ucas_fallback_label"] = cfg_fb.get("source_label", "UCAS")
                    extracted["evidence_quotes"] = ev
                    print(f"    [UCAS Fallback] Loaded verified UCAS modules from config.json & flagged as 'ucas_fallback' ({ev['ucas_fallback_label']})!")
                else:
                    print("    [UCAS Fallback] No verified module list returned.")
                    extracted["module_source"] = "not_found"
            else:
                extracted["module_source"] = extracted.get("module_source") or "course_page"

            # Never overwrite an existing real Gemini snapshot with a "Skipped (--skip-llm)" placeholder
            # or a severely truncated partial JS load (>75% word drop with missing entry requirements)
            prev_wc = int((prev_live or {}).get("word_count") or 0)
            cur_wc = int(harvest_data.get("word_count") or 0)
            is_partial_truncation = (
                bool(prev_live)
                and prev_wc >= 2500
                and cur_wc < prev_wc * 0.25
                and str(extracted.get("entry_requirements") or "").lower().startswith("not stated")
            )
            if args.skip_llm and prev_live:
                print("    [Snapshot] Preserving existing LLM course snapshot (--skip-llm SEO-only run).")
            elif is_partial_truncation:
                print(f"    [Snapshot] Partial JS load detected ({cur_wc}w vs previous {prev_wc}w) — preserving previous full snapshot.")
            else:
                live_snap = build_snapshot_record(
                    ck, resolved_url, harvest_data, extracted,
                    is_wayback=False, scrape_status=scrape_status, scrape_notes=scrape_notes,
                )
                live_id = storage.save_snapshot(live_snap)

                # 3. Live Diff vs Previous Run
                if prev_live and prev_live.get("content_hash") != live_snap["content_hash"]:
                    diffs = storage.compute_and_save_diffs(
                        ck, prev_live, live_snap, prev_live["snapshot_id"], live_id, comparison_type="live_diff"
                    )
                    print(f"    [Diff] {len(diffs)} field change(s) detected since previous run.")

            # 4. Optional Wayback Machine 12-Month Baseline (only if not already captured)
            if not args.skip_wayback:
                existing_wb = storage.get_latest_snapshot(ck, is_wayback=True)
                if not existing_wb:
                    print("    [Wayback] Looking up ~12-month-old archive snapshot...")
                    wb_harvest = harvester.fetch_wayback_baseline(resolved_url, months_ago=12)
                    if wb_harvest and wb_harvest["word_count"] >= 150:
                        wb_ts = wb_harvest["wayback_timestamp"]
                        print(f"    [Wayback] Found snapshot from {wb_ts[:4]}-{wb_ts[4:6]}-{wb_ts[6:8]} ({wb_harvest['word_count']} words)")
                        try:
                            wb_extracted = extract_with_hash_cache(
                                ck, inst["name"], course["course_title"], wb_harvest, args.skip_llm, args.force_llm
                            )
                            wb_snap = build_snapshot_record(
                                ck, wb_harvest["archive_url"], wb_harvest, wb_extracted,
                                is_wayback=True, wayback_ts=wb_ts,
                            )
                            wb_id = storage.save_snapshot(wb_snap)
                            wb_diffs = storage.compute_and_save_diffs(
                                ck, wb_snap, live_snap, wb_id, live_id, comparison_type="wayback_12m"
                            )
                            print(f"    [Wayback 12m Diff] {len(wb_diffs)} change(s) vs. 12 months ago.")
                        except Exception as exc:
                            print(f"    [Wayback LLM Error] {exc}")
                    else:
                        print("    [Wayback] No usable 12-month snapshot found.")

            # 5. Web, Accessibility & SEO Benchmarking (Mobile + Desktop: Lighthouse Lab + CrUX Real-User Field)
            if not args.skip_seo:
                for device in ("mobile", "desktop"):
                    print(f"    [PageSpeed] Auditing {device}...")
                    psi = seo_auditor.run_pagespeed_audit(resolved_url, strategy=device)
                    storage.log_api_usage(
                        provider="pagespeed",
                        model_or_endpoint=f"psi-{device}",
                        course_key=ck,
                        status=psi.get("psi_status", "ok"),
                        latency_ms=psi.get("latency_ms", 0),
                    )
                    ff = "PHONE" if device == "mobile" else "DESKTOP"
                    crux = seo_auditor.fetch_crux_metrics(resolved_url, form_factor=ff)
                    if crux.get("crux_status") != "skipped_no_key":
                        storage.log_api_usage(
                            provider="crux",
                            model_or_endpoint=f"crux-{ff.lower()}",
                            course_key=ck,
                            status=crux.get("crux_status", "ok"),
                            latency_ms=crux.get("latency_ms", 0),
                        )
                    print(
                        f"      ↳ {device}: Perf={psi.get('perf_score')} | "
                        f"A11y={psi.get('accessibility_score')} | "
                        f"SEO={psi.get('seo_score')} | "
                        f"CrUX({crux.get('crux_scope')}) LCP={crux.get('crux_lcp_p75_ms')}ms | "
                        f"status={psi.get('psi_status')}"
                    )
                    time.sleep(1.0)

                    metric_row = {
                        "audit_date": storage.utc_now_iso(),
                        "course_key": ck,
                        "url": resolved_url,
                        "device": device,
                        "perf_score": psi.get("perf_score"),
                        "accessibility_score": psi.get("accessibility_score"),
                        "best_practices_score": psi.get("best_practices_score"),
                        "seo_score": psi.get("seo_score"),
                        "lcp_ms": psi.get("lcp_ms"),
                        "cls": psi.get("cls"),
                        "inp_ms": psi.get("inp_ms"),
                        "crux_lcp_p75_ms": crux.get("crux_lcp_p75_ms"),
                        "crux_inp_p75_ms": crux.get("crux_inp_p75_ms"),
                        "crux_cls_p75": crux.get("crux_cls_p75"),
                        "crux_scope": crux.get("crux_scope"),
                        **seo_dom,
                        "psi_status": psi.get("psi_status", "ok"),
                    }
                    storage.save_web_seo_metric(metric_row)

            # Polite pause between universities
            time.sleep(1.5)

    # 6. Export MS Fabric Parquet Star Schema + Local Dashboard JSON
    print("\n=== Exporting MS Fabric Star Schema & Local Dashboard ===")
    fabric_summary = storage.export_fabric_star_schema()
    print(f"  Format: {fabric_summary['format'].upper()} → {fabric_summary['export_dir']}")
    for t in fabric_summary["tables"]:
        print(f"    - {t['table']:28} | {t['rows']:4} rows | {t['size_bytes']:,} bytes")

    dash_json = storage.export_dashboard_json(fabric_summary=fabric_summary)
    print(f"  Dashboard data updated: {dash_json}")

    if args.serve:
        cmd_serve(args.port)


if __name__ == "__main__":
    main()
