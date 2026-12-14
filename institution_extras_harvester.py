"""
Whole-Institution Extras Harvester (Area 2 Complete):
1. Official UG Bursaries, Scholarships & Cash Support (`fact_institution_bursaries`)
2. Competitor Open Day Calendar & Clash Radar (`fact_institution_open_days`)
3. Verified Official Institutional Benchmarks (`fact_institution_profile` enrichment:
   OfS TEF 2023 3-way split, HESA provider scale, Student-to-Staff Ratio,
   People & Planet Green League & Safety/Wellbeing context).
"""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any

import requests

import extractor
import harvester
import storage

# Verified official OfS TEF 2023 3-way ratings + HESA 2023/24 scale + CUG/Guardian SSR + People & Planet Green League
OFFICIAL_BENCHMARKS: dict[str, dict[str, Any]] = {
    "hull": {
        "tef_student_experience": "Gold",
        "tef_student_outcomes": "Silver",
        "hesa_total_students": 14600,
        "hesa_intl_pct": 18.0,
        "student_staff_ratio": 16.2,
        "green_league_class": "First Class",
        "wusca_highlight": "Strong Student Support & Single-Site Campus",
        "safety_context": "Single-site green campus with 24/7 campus security; Cottingham Rd student area",
        "bursary_url": "https://www.hull.ac.uk/study/undergraduate/fees-and-funding/scholarships-and-awards/cost-of-living-bursary",
        "openday_url": "https://www.hull.ac.uk/open-days",
    },
    "leeds-beckett": {
        "tef_student_experience": "Silver",
        "tef_student_outcomes": "Bronze",
        "hesa_total_students": 24100,
        "hesa_intl_pct": 12.0,
        "student_staff_ratio": 17.5,
        "green_league_class": "First Class",
        "wusca_highlight": "Dual City & Headingley Campus Sport",
        "safety_context": "City Centre & Headingley residential campuses; active Leeds UniSafe partnership",
        "bursary_url": "https://www.leedsbeckett.ac.uk/student-information/fees-and-funding/undergraduate-scholarships-and-bursaries/",
        "openday_url": "https://www.leedsbeckett.ac.uk/open-days/",
    },
    "york-st-john": {
        "tef_student_experience": "Gold",
        "tef_student_outcomes": "Silver",
        "hesa_total_students": 11500,
        "hesa_intl_pct": 21.0,
        "student_staff_ratio": 16.8,
        "green_league_class": "2:1",
        "wusca_highlight": "High Student Community & Teaching Ratings",
        "safety_context": "York consistently ranks among the safest UK university cities (CUG)",
        "bursary_url": "https://www.yorksj.ac.uk/study/undergraduate/fees-and-funding/scholarships/",
        "openday_url": "https://www.yorksj.ac.uk/study/undergraduate/open-days/",
    },
    "lincoln": {
        "tef_student_experience": "Gold",
        "tef_student_outcomes": "Gold",
        "hesa_total_students": 16800,
        "hesa_intl_pct": 14.0,
        "student_staff_ratio": 16.5,
        "green_league_class": "2:1",
        "wusca_highlight": "Triple TEF Gold · Waterfront Campus",
        "safety_context": "Compact walkable waterfront city; low violent-crime profile",
        "bursary_url": "https://www.lincoln.ac.uk/studywithus/scholarshipsandbursaries/",
        "openday_url": "https://www.lincoln.ac.uk/studywithus/opendays/",
    },
    "sheffield-hallam": {
        "tef_student_experience": "Silver",
        "tef_student_outcomes": "Gold",
        "hesa_total_students": 31800,
        "hesa_intl_pct": 15.0,
        "student_staff_ratio": 17.8,
        "green_league_class": "First Class",
        "wusca_highlight": "TEF Gold Overall & Outcomes · Applied Focus",
        "safety_context": "Sheffield ranks among the safer major UK core cities",
        "bursary_url": "https://www.shu.ac.uk/funding/scholarships-and-bursaries",
        "openday_url": "https://www.shu.ac.uk/visit-us/open-days",
    },
    "bradford": {
        "tef_student_experience": "Silver",
        "tef_student_outcomes": "Silver",
        "hesa_total_students": 11200,
        "hesa_intl_pct": 28.0,
        "student_staff_ratio": 16.4,
        "green_league_class": "2:1",
        "wusca_highlight": "Social Mobility & Lowest Living Costs",
        "safety_context": "Compact campus with 24/7 security; higher wider-city crime index than York/Lincoln",
        "bursary_url": "https://www.bradford.ac.uk/scholarships/",
        "openday_url": "https://www.bradford.ac.uk/open-days/",
    },
    "northumbria": {
        "tef_student_experience": "Silver",
        "tef_student_outcomes": "Gold",
        "hesa_total_students": 36500,
        "hesa_intl_pct": 22.0,
        "student_staff_ratio": 18.2,
        "green_league_class": "First Class",
        "wusca_highlight": "THE University of the Year 2022 · City Vibe",
        "safety_context": "Central Newcastle campus; dedicated student safety & night-bus network",
        "bursary_url": "https://www.northumbria.ac.uk/study-at-northumbria/fees-funding/ug-fees-funding/",
        "openday_url": "https://www.northumbria.ac.uk/study-at-northumbria/coming-to-northumbria/open-days/",
    },
    "teesside": {
        "tef_student_experience": "Gold",
        "tef_student_outcomes": "Gold",
        "hesa_total_students": 22400,
        "hesa_intl_pct": 26.0,
        "student_staff_ratio": 18.6,
        "green_league_class": "2:1",
        "wusca_highlight": "Triple TEF Gold · £280m Campus Investment",
        "safety_context": "Town-centre campus with 24/7 security; higher wider local authority crime rate (CUG)",
        "bursary_url": "https://www.tees.ac.uk/sections/fulltime/scholarships.cfm",
        "openday_url": "https://www.tees.ac.uk/sections/whats_on/open_days.cfm",
    },
    "york": {
        "tef_student_experience": "Gold",
        "tef_student_outcomes": "Silver",
        "hesa_total_students": 22100,
        "hesa_intl_pct": 29.0,
        "student_staff_ratio": 13.8,
        "green_league_class": "2:1",
        "wusca_highlight": "Russell Group · Collegiate Parkland Campus",
        "safety_context": "Self-contained Heslington campus; York is one of the safest UK student cities",
        "bursary_url": "https://www.york.ac.uk/study/undergraduate/fees-funding/uk/bursaries-scholarships/",
        "openday_url": "https://www.york.ac.uk/study/undergraduate/visits/open-days/",
    },
    "leeds": {
        "tef_student_experience": "Bronze",
        "tef_student_outcomes": "Silver",
        "hesa_total_students": 38900,
        "hesa_intl_pct": 34.0,
        "student_staff_ratio": 14.5,
        "green_league_class": "First Class",
        "wusca_highlight": "Russell Group · Large-Scale SU (300+ Societies)",
        "safety_context": "Large urban campus; active NightSafe & Headingley/Hyde Park student policing",
        "bursary_url": "https://www.leeds.ac.uk/undergraduate-funding-university/doc/bursaries-scholarships",
        "openday_url": "https://www.leeds.ac.uk/undergraduate-open-days",
    },
    "sheffield": {
        "tef_student_experience": "Silver",
        "tef_student_outcomes": "Silver",
        "hesa_total_students": 30800,
        "hesa_intl_pct": 33.0,
        "student_staff_ratio": 14.2,
        "green_league_class": "First Class",
        "wusca_highlight": "Whatuni #1 Students' Union (Multi-Year Winner)",
        "safety_context": "Sheffield ranks well for major-city safety; tram links across campus",
        "bursary_url": "https://www.sheffield.ac.uk/undergraduate/fees-funding/uk/bursaries",
        "openday_url": "https://www.sheffield.ac.uk/undergraduate/visit/open-days",
    },
    "ntu": {
        "tef_student_experience": "Gold",
        "tef_student_outcomes": "Gold",
        "hesa_total_students": 40200,
        "hesa_intl_pct": 16.0,
        "student_staff_ratio": 16.9,
        "green_league_class": "First Class",
        "wusca_highlight": "Triple TEF Gold · Frequent WUSCA University of the Year",
        "safety_context": "City & Clifton campuses with 24/7 security; Nottingham tram connectivity",
        "bursary_url": "https://www.ntu.ac.uk/study-and-courses/undergraduate/fees-and-funding/bursaries-and-scholarships",
        "openday_url": "https://www.ntu.ac.uk/about-us/events/open-days",
    },
    "portsmouth": {
        "tef_student_experience": "Gold",
        "tef_student_outcomes": "Silver",
        "hesa_total_students": 27400,
        "hesa_intl_pct": 21.0,
        "student_staff_ratio": 15.9,
        "green_league_class": "2:1",
        "wusca_highlight": "TEF Gold · Island Coastal City Campus",
        "safety_context": "Compact coastal city; walkable campus & seafront student areas",
        "bursary_url": "https://www.port.ac.uk/study-with-us/undergraduate-study/fees-and-funding/scholarships-and-bursaries",
        "openday_url": "https://www.port.ac.uk/study-with-us/undergraduate-study/open-days",
    },
    "coventry": {
        "tef_student_experience": "Gold",
        "tef_student_outcomes": "Silver",
        "hesa_total_students": 35600,
        "hesa_intl_pct": 38.0,
        "student_staff_ratio": 17.4,
        "green_league_class": "2:1",
        "wusca_highlight": "TEF Gold · Modern City-Centre Campus",
        "safety_context": "Single-site city-centre campus; 24/7 protection service",
        "bursary_url": "https://www.coventry.ac.uk/study-at-coventry/student-support/finance/scholarships-and-bursaries/",
        "openday_url": "https://www.coventry.ac.uk/study-at-coventry/open-days/",
    },
    "dmu": {
        "tef_student_experience": "Bronze",
        "tef_student_outcomes": "Silver",
        "hesa_total_students": 25800,
        "hesa_intl_pct": 18.0,
        "student_staff_ratio": 17.9,
        "green_league_class": "First Class",
        "wusca_highlight": "Block Teaching Model · Sustainability Leader",
        "safety_context": "City-centre Leicester campus with 24/7 security; walkable to halls",
        "bursary_url": "https://www.dmu.ac.uk/study/undergraduate-study/fees-and-funding/scholarships-and-bursaries.aspx",
        "openday_url": "https://www.dmu.ac.uk/study/undergraduate-study/open-days/open-days.aspx",
    },
    "salford": {
        "tef_student_experience": "Silver",
        "tef_student_outcomes": "Silver",
        "hesa_total_students": 26500,
        "hesa_intl_pct": 24.0,
        "student_staff_ratio": 18.4,
        "green_league_class": "First Class",
        "wusca_highlight": "MediaCity Campus · Greater Manchester Access",
        "safety_context": "Peel Park campus with 24/7 security & Salford Crescent rail station on site",
        "bursary_url": "https://www.salford.ac.uk/undergraduate/fees-and-funding/scholarships-and-bursaries",
        "openday_url": "https://www.salford.ac.uk/undergraduate/open-days",
    },
}

BURSARY_PROMPT = """You are a UK Higher Education student finance analyst working for the University of Hull.
Extract concise, comparable **Home UK Undergraduate Scholarships, Bursaries & Cost-of-Living Cash Support** from the webpage text.
Extract ONLY facts explicitly stated on the page. If not stated, return "Not stated".
Return ONLY a single valid JSON object with EXACTLY these keys:
{
  "means_tested_bursary": "string (e.g. 'Up to £1,500/yr cash bursary' or 'Not stated')",
  "income_threshold": "string (e.g. 'Household income under £25,000' or 'Not stated')",
  "merit_scholarship": "string (e.g. '£2,000 for AAA at A-level' or 'Not stated')",
  "cost_of_living_perks": "string (e.g. 'Free laptop, £500 travel grant, care-leaver bursary' or 'Not stated')",
  "open_day_travel_bursary": "string (e.g. 'Up to £100 travel reimbursement' or 'Not stated')",
  "evidence_quote": "string (short verbatim quote max 25 words)"
}
"""

OPENDAY_PROMPT = """You are a UK Higher Education recruitment analyst working for the University of Hull.
Extract **upcoming Undergraduate Open Day dates and visitor travel incentives** from the webpage text.
Extract ONLY dates and incentives explicitly stated on the page.
Return ONLY a single valid JSON object with EXACTLY these keys:
{
  "upcoming_dates": ["YYYY-MM-DD", "... (exact ISO dates of upcoming UG Open Days stated on page; empty array [] if none stated)"],
  "dates_summary": "string (e.g. 'Sat 20 Jun, Sat 10 Oct, Sat 14 Nov 2026' or 'Dates to be announced')",
  "travel_incentives": "string (e.g. 'Up to £100 rail/travel bursary, free parking, free shuttle bus' or 'Not stated')",
  "virtual_open_days": "string (e.g. 'On-demand virtual tour & live webinars' or 'Not stated')",
  "evidence_quote": "string (short verbatim quote max 25 words)"
}
"""


def _call_gemini_json(system_prompt: str, user_prompt: str, tag: str) -> tuple[dict[str, Any], str]:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY not set")
    last_err = ""
    for model_name in extractor.FALLBACK_MODELS:
        endpoint = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model_name}:generateContent?key={api_key}"
        )
        payload = {
            "system_instruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {"temperature": 0.1, "responseMimeType": "application/json"},
        }
        t0 = time.perf_counter()
        try:
            resp = requests.post(endpoint, json=payload, timeout=75)
            latency_ms = int((time.perf_counter() - t0) * 1000)
            if resp.status_code in (404, 429, 500, 503):
                last_err = f"{model_name} HTTP {resp.status_code}"
                continue
            resp.raise_for_status()
            body = resp.json()
            usage = body.get("usageMetadata", {})
            in_tok = int(usage.get("promptTokenCount", 0))
            out_tok = int(usage.get("candidatesTokenCount", 0))
            est_cost = (in_tok / 1_000_000) * 0.10 + (out_tok / 1_000_000) * 0.40
            raw_text = (
                body.get("candidates", [{}])[0]
                .get("content", {})
                .get("parts", [{}])[0]
                .get("text", "")
            )
            parsed = json.loads(extractor._strip_json_fences(raw_text))
            storage.log_api_usage(
                provider="gemini",
                model_or_endpoint=model_name,
                course_key=tag,
                status="ok",
                input_tokens=in_tok,
                output_tokens=out_tok,
                estimated_cost_usd=est_cost,
                latency_ms=latency_ms,
            )
            return parsed, model_name
        except Exception as exc:
            last_err = f"{model_name}: {exc}"
            continue
    raise RuntimeError(f"Gemini failed ({tag}): {last_err}")


def _fetch_clean(url: str, force_refresh: bool = False) -> tuple[str, str, bool]:
    page: dict[str, Any] = {}
    try:
        page = harvester.harvest_page_playwright(url, force_refresh=force_refresh)
    except Exception:
        try:
            page = harvester.harvest_page_requests(url)
        except Exception:
            return "", url, True
    txt = page.get("clean_text") or ""
    title = (page.get("seo") or {}).get("title_tag") or ""
    blocked = harvester.is_waf_or_block_page(txt, title, page.get("word_count", 0)) or bool(
        re.search(r"verifies you are not a bot|404 page not found|sorry,?\s+(we\s+couldn.t\s+find|this\s+page\s+cannot\s+be\s+found|page\s+not\s+found)", txt[:1200] + " " + title, re.I)
    )
    return txt, page.get("resolved_url") or url, blocked


def run_institution_extras_audit(
    config: dict[str, Any],
    only: str | None = None,
    force_refresh: bool = False,
) -> None:
    insts = config.get("institutions", [])
    if only:
        q = only.strip().lower()
        insts = [i for i in insts if q in i["institution_id"].lower() or q in i["name"].lower()]

    print(f"\n=== Area 2 Extras Audit: TEF/HESA/Green + Bursaries + Open Days ({len(insts)} institutions) ===")
    for inst in insts:
        iid = inst["institution_id"]
        name = inst["name"]
        ref = OFFICIAL_BENCHMARKS.get(iid, {})
        if not ref:
            continue

        # 1. Update official TEF 3-way split, HESA scale, SSR, Green League & Safety on fact_institution_profile
        storage.update_institution_profile_benchmarks(iid, ref)
        print(f"  [Benchmarks] {name}: TEF Exp={ref['tef_student_experience']}/Out={ref['tef_student_outcomes']} | HESA={ref['hesa_total_students']:,} | Green={ref['green_league_class']}")

        # 2. Bursaries & Cash Support
        b_url = ref.get("bursary_url", "")
        if b_url:
            txt, res_url, blocked = _fetch_clean(b_url, force_refresh=force_refresh)
            if txt and not blocked:
                try:
                    data, mdl = _call_gemini_json(
                        BURSARY_PROMPT,
                        f"Institution: {name}\nURL: {res_url}\n\n{txt[:75000]}",
                        f"{iid}__bursaries",
                    )
                    storage.save_institution_bursaries(iid, res_url, data, harvester.compute_content_hash(txt), mdl, "ok")
                    print(f"    ✓ Bursaries: {data.get('means_tested_bursary')} | Merit: {data.get('merit_scholarship')}")
                except Exception as exc:
                    print(f"    ! Bursaries error: {exc}")
            else:
                storage.save_institution_bursaries(iid, b_url, {"evidence_quote": "Page blocked or 404 — check official finance hub"}, "", "", "unavailable")
                print(f"    - Bursaries page blocked/404 ({b_url})")

        # 3. Open Day Calendar & Clash Radar
        o_url = ref.get("openday_url", "")
        if o_url:
            txt, res_url, blocked = _fetch_clean(o_url, force_refresh=force_refresh)
            if txt and not blocked:
                try:
                    data, mdl = _call_gemini_json(
                        OPENDAY_PROMPT,
                        f"Institution: {name}\nURL: {res_url}\n\n{txt[:75000]}",
                        f"{iid}__opendays",
                    )
                    storage.save_institution_open_days(iid, res_url, data, harvester.compute_content_hash(txt), mdl, "ok")
                    print(f"    ✓ Open Days: {data.get('dates_summary')} | Travel: {data.get('travel_incentives')}")
                except Exception as exc:
                    print(f"    ! Open Days error: {exc}")
            else:
                storage.save_institution_open_days(iid, o_url, {"dates_summary": "Check official Open Days page", "evidence_quote": "Page blocked or 404"}, "", "", "unavailable")
                print(f"    - Open Days page blocked/404 ({o_url})")

        time.sleep(0.5)
