"""
Whole-Institution Profile Harvester & Extractor (Area 2: Pillars 1–3).
Captures Campus, Student Community (SU/Societies), and Living & Working
signals across all 16 UK universities, combining live Student Life / Campus
page scraping (Playwright + Gemini Flash) with verified UK geography & rail
connectivity reference facts. Persists to `fact_institution_profile`.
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

# Verified UK university Student Life / Campus pages + objective campus geography & National Rail facts
INSTITUTION_REFERENCE: dict[str, dict[str, str]] = {
    "hull": {
        "url": "https://www.hull.ac.uk/life-at-hull",
        "campus_type": "Single-site green campus",
        "campus_to_city_distance": "15 min bus / 25 min walk to city centre (Cottingham Rd)",
        "london_rail_time": "2h 30m direct (London King's Cross)",
    },
    "leeds-beckett": {
        "url": "https://www.leedsbeckett.ac.uk/student-experience/",
        "campus_type": "Dual campus (City Centre & Headingley parkland)",
        "campus_to_city_distance": "City centre (0 min) & Headingley (15 min bus)",
        "london_rail_time": "2h 15m direct (London King's Cross)",
    },
    "york-st-john": {
        "url": "https://www.yorksj.ac.uk/student-life/",
        "campus_type": "Compact single-site city-edge campus",
        "campus_to_city_distance": "5 min walk to York city centre & Minster",
        "london_rail_time": "1h 50m direct (London King's Cross)",
    },
    "lincoln": {
        "url": "https://www.lincoln.ac.uk/studentlife/",
        "campus_type": "Single-site waterfront city campus (Brayford Pool)",
        "campus_to_city_distance": "5 min walk to city centre & station",
        "london_rail_time": "1h 55m direct (London King's Cross)",
    },
    "sheffield-hallam": {
        "url": "https://www.shu.ac.uk/study-here/student-life",
        "campus_type": "Dual campus (City Centre & Collegiate Crescent)",
        "campus_to_city_distance": "City centre (2 min from station) & 20 min walk (Collegiate)",
        "london_rail_time": "2h 05m direct (London St Pancras)",
    },
    "bradford": {
        "url": "https://www.bradford.ac.uk/student-life/",
        "campus_type": "Single-site city-edge campus",
        "campus_to_city_distance": "10 min walk to Bradford city centre",
        "london_rail_time": "2h 45m direct (London King's Cross)",
    },
    "northumbria": {
        "url": "https://www.northumbria.ac.uk/study-at-northumbria/student-life/",
        "campus_type": "City-centre campus (+ Coach Lane)",
        "campus_to_city_distance": "5 min walk to Newcastle city centre",
        "london_rail_time": "2h 50m direct (London King's Cross)",
    },
    "teesside": {
        "url": "https://www.tees.ac.uk/sections/studying/student_life.cfm",
        "campus_type": "Single-site town-centre campus",
        "campus_to_city_distance": "5 min walk to Middlesbrough centre",
        "london_rail_time": "2h 55m direct (London King's Cross)",
    },
    "york": {
        "url": "https://www.york.ac.uk/study/student-life/",
        "campus_type": "Collegiate parkland campus (Campus West & East)",
        "campus_to_city_distance": "15 min bus / 30 min walk to York centre",
        "london_rail_time": "1h 50m direct (London King's Cross)",
    },
    "leeds": {
        "url": "https://www.leeds.ac.uk/student-life",
        "campus_type": "Single-site city-edge campus",
        "campus_to_city_distance": "10 min walk to Leeds city centre",
        "london_rail_time": "2h 15m direct (London King's Cross)",
    },
    "sheffield": {
        "url": "https://www.sheffield.ac.uk/undergraduate/student-life",
        "campus_type": "Integrated city campus (open urban precinct)",
        "campus_to_city_distance": "10–15 min walk to city centre (tram on campus)",
        "london_rail_time": "2h 05m direct (London St Pancras)",
    },
    "ntu": {
        "url": "https://www.ntu.ac.uk/student-life",
        "campus_type": "Multi-campus (City Centre, Clifton & Brackenhurst)",
        "campus_to_city_distance": "City centre (0 min) / Clifton (20 min tram)",
        "london_rail_time": "1h 45m direct (London St Pancras)",
    },
    "portsmouth": {
        "url": "https://www.port.ac.uk/student-life",
        "campus_type": "Integrated island city-centre campus",
        "campus_to_city_distance": "City centre & seafront (5–10 min walk)",
        "london_rail_time": "1h 35m direct (London Waterloo)",
    },
    "coventry": {
        "url": "https://www.coventry.ac.uk/life-on-campus/",
        "campus_type": "Single-site city-centre campus",
        "campus_to_city_distance": "City centre (5 min walk to cathedral/shops)",
        "london_rail_time": "1h 00m direct (London Euston)",
    },
    "dmu": {
        "url": "https://www.dmu.ac.uk/campus/index.aspx",
        "campus_type": "Single-site city-centre campus",
        "campus_to_city_distance": "5 min walk to Leicester city centre",
        "london_rail_time": "1h 05m direct (London St Pancras)",
    },
    "salford": {
        "url": "https://www.salford.ac.uk/student-life",
        "campus_type": "Parkland campus (Peel Park) + MediaCity",
        "campus_to_city_distance": "5 min train / 20 min walk to Manchester centre",
        "london_rail_time": "2h 05m direct (London Euston via Manchester)",
    },
}

PROFILE_SYSTEM_PROMPT = """You are a UK Higher Education student-experience analyst working for the University of Hull.
Extract concise, comparable **whole-institution Campus, Student Community & Living** facts from a UK university's Student Life / Campus webpage.

STRICT RULES:
1. Extract ONLY facts explicitly stated in the provided webpage text. NEVER invent or extrapolate. If something is not mentioned, return "Not stated".
2. Keep every field concise (1 short sentence or comma-separated list, suitable for a comparison table).
3. Return a single valid JSON object with EXACTLY these keys:
{
  "campus_facilities": "string (headline library, sports, study spaces, £m investments stated, or 'Not stated')",
  "virtual_tour_live": "Yes|No|Not stated",
  "clubs_societies_count": "string (e.g. '100+ clubs & societies', '150+ societies', or 'Not stated')",
  "su_highlights": "string (Students' Union venues, awards, events, support highlights, or 'Not stated')",
  "part_time_work_support": "string (e.g. 'Unitemps, Careers Hub, campus jobs', or 'Not stated')",
  "city_life_summary": "string (concise 1-sentence summary of student city/living USP stated on page, or 'Not stated')",
  "evidence_quote": "string (short verbatim quote max 25 words from the page)"
}
"""


def _extract_profile_gemini(
    institution_name: str, page_text: str, source_url: str, institution_id: str
) -> tuple[dict[str, Any], str]:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY not set")

    user_prompt = (
        f"Institution: {institution_name}\nSource URL: {source_url}\n\n"
        f"--- WEBPAGE TEXT ---\n{page_text[:80000]}\n"
    )
    last_err = ""
    for model_name in extractor.FALLBACK_MODELS:
        endpoint = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model_name}:generateContent?key={api_key}"
        )
        payload = {
            "system_instruction": {"parts": [{"text": PROFILE_SYSTEM_PROMPT}]},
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
                course_key=f"{institution_id}__profile",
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
    raise RuntimeError(f"Gemini profile extraction failed for {institution_name}: {last_err}")


def audit_institution_profile(
    inst: dict[str, Any],
    force_refresh: bool = False,
    force_llm: bool = False,
) -> dict[str, Any]:
    inst_id = inst["institution_id"]
    name = inst["name"]
    ref = INSTITUTION_REFERENCE.get(inst_id, {})
    url = inst.get("campus_life_url") or ref.get("url") or ""
    if not url:
        return {"institution_id": inst_id, "status": "no_url"}

    print(f"  [Profile] {name}: fetching {url}")
    page: dict[str, Any] = {}
    try:
        page = harvester.harvest_page_playwright(url, force_refresh=force_refresh)
    except Exception as exc:
        print(f"    ! Playwright failed ({exc}), trying requests")
        try:
            page = harvester.harvest_page_requests(url)
        except Exception:
            page = {}

    clean_text = page.get("clean_text") or ""
    title = (page.get("seo") or {}).get("title_tag") or ""
    is_blocked = harvester.is_waf_or_block_page(clean_text, title, page.get("word_count", 0)) or bool(
        re.search(r"verifies you are not a bot|access denied|404 page not found", clean_text[:1200], re.I)
    )

    data: dict[str, Any] = {
        "campus_type": ref.get("campus_type", "Not stated"),
        "campus_to_city_distance": ref.get("campus_to_city_distance", "Not stated"),
        "london_rail_time": ref.get("london_rail_time", "Not stated"),
    }
    model_used = ""
    content_hash = ""
    status = "ok"

    if clean_text and not is_blocked:
        content_hash = harvester.compute_content_hash(clean_text)
        prev = storage.get_latest_institution_profile(inst_id)
        if prev and prev.get("status") == "ok" and prev.get("content_hash") == content_hash and not force_llm:
            print(f"    = Hash unchanged (cache hit) — {prev.get('campus_type')}")
            return {"institution_id": inst_id, "status": "cache_hit"}

        extracted, model_used = _extract_profile_gemini(name, clean_text, url, inst_id)
        data.update(extracted)
        # Deterministic virtual tour boost if mentioned anywhere in text
        if re.search(r"(virtual\s+tour|360[\s°]*tour|campus\s+tour)", clean_text, re.I):
            data["virtual_tour_live"] = "Yes"
    else:
        status = "ref_only"
        data["evidence_quote"] = "Live page blocked/unavailable — showing verified geography & rail profile"

    storage.save_institution_profile(
        institution_id=inst_id,
        source_url=page.get("resolved_url") or url,
        data=data,
        content_hash=content_hash,
        llm_model=model_used,
        status=status,
    )
    print(
        f"    ✓ Saved [{status}]: {data.get('campus_type')} | Clubs: {data.get('clubs_societies_count')} | Tour: {data.get('virtual_tour_live')}"
    )
    return {"institution_id": inst_id, "status": status}


def run_institution_profile_audit(
    config: dict[str, Any],
    only: str | None = None,
    force_refresh: bool = False,
    force_llm: bool = False,
) -> list[dict[str, Any]]:
    insts = config.get("institutions", [])
    if only:
        q = only.strip().lower()
        insts = [i for i in insts if q in i["institution_id"].lower() or q in i["name"].lower()]

    print(f"\n=== Whole-Institution Profile Audit: Campus, Community & Living ({len(insts)} institutions) ===")
    results = []
    for inst in insts:
        try:
            results.append(audit_institution_profile(inst, force_refresh=force_refresh, force_llm=force_llm))
        except Exception as exc:
            print(f"    ✗ Error auditing {inst['name']}: {exc}")
            results.append({"institution_id": inst["institution_id"], "status": "error"})
        time.sleep(0.8)
    return results
