"""
Hash-gated Gemini API structured extractor for all course-audit categories.
Uses the Gemini REST API directly (zero SDK dependency friction) with strict
JSON output and verbatim quote grounding to prevent hallucination.
"""

from __future__ import annotations

import json
import os
import time
from typing import Any

import requests

DEFAULT_GEMINI_MODEL = "gemini-3.1-flash-lite"
FALLBACK_MODELS = [
    "gemini-3.1-flash-lite",
    "gemini-3.5-flash-lite",
    "gemini-flash-lite-latest",
    "gemini-3-flash-preview",
    "gemini-3.6-flash",
]

EXTRACTION_SYSTEM_PROMPT = """You are a Higher Education competitive intelligence analyst working for the University of Hull.
Your task is to extract structured course-audit data from a UK university undergraduate course webpage.

STRICT RULES:
1. Extract ONLY facts explicitly stated in the provided webpage text or accreditation badge hints.
2. NEVER guess, extrapolate, or use outside knowledge. If a category is not mentioned on the page, return "Not stated on page".
3. Keep each field concise, clear, and comparable across universities (suitable for an executive table and Power BI dashboard).
4. For `ucas_tariff_min` and `ucas_tariff_max`, return integers if UCAS tariff points are stated (e.g. 112), or null if only A-level grades (e.g. AAA) are given without a numeric tariff.
5. For `fee_home_gbp` and `fee_intl_gbp`, return the annual full-time GBP tuition fee as a plain integer (e.g. 9535 or 17500), or null if not stated.
6. For normalised international entry requirements:
   - `ielts_overall`: numeric float (e.g. 6.0 or 6.5) if IELTS Academic overall score is stated, else null.
   - `ielts_min_component`: numeric float (e.g. 5.5 or 6.0) for the minimum sub-score in each skill, else null.
   - `ib_points`: plain integer (e.g. 28, 32, 35) for International Baccalaureate Diploma total points if stated, else null.
   - `english_alt_tests`: comma-separated list of alternative English tests/waivers explicitly mentioned (e.g. 'PTE, TOEFL, Duolingo, Pre-sessional English'), or 'Not stated on page'.
   - `intl_foundation_pathway`: any named international foundation/pathway provider or route (e.g. 'ONCAMPUS Hull', 'Kaplan', 'INTO', 'International Foundation Year'), or 'Not stated on page'.
   - `intl_entry_summary`: concise 1-sentence summary of international academic & English requirements stated on the page.
7. In `evidence_quotes`, include short verbatim quotes (max 25 words each) from the page proving the key extracted claims for `entry_requirements`, `intl_entry`, `fees`, `usps`, `authentic_learning`, `accreditations`, and `employability_outcomes`.

Return a single valid JSON object with EXACTLY these keys:
{
  "entry_requirements": "string (e.g. '112 UCAS points (BBC at A-level); GCSE Maths & English grade 4/C')",
  "ucas_tariff_min": integer or null,
  "ucas_tariff_max": integer or null,
  "ielts_overall": float or null,
  "ielts_min_component": float or null,
  "ib_points": integer or null,
  "english_alt_tests": "string",
  "intl_foundation_pathway": "string",
  "intl_entry_summary": "string",
  "fees_home": "string (e.g. '£9,535 per year (UK full-time, 2026/27)' or 'Not stated on page')",
  "fee_home_gbp": integer or null,
  "fees_international": "string (e.g. '£17,500 per year (International full-time, 2026/27)' or 'Not stated on page')",
  "fee_intl_gbp": integer or null,
  "international_opportunities": "string (study abroad, exchange partners, international year)",
  "modules_yr1": "string (comma-separated list of Year 1 core/optional modules, or 'Not stated on page')",
  "modules_yr2": "string (comma-separated list of Year 2 core/optional modules, or 'Not stated on page')",
  "modules_yr3": "string (comma-separated list of Year 3/Final Year modules, or 'Not stated on page')",
  "assessments": "string (e.g. 'Coursework, exams, group presentations, consultancy report, dissertation')",
  "usps": "string (top 3-5 headline differentiators claimed on the page, separated by semicolons)",
  "equipment_facilities": "string (named labs, trading rooms, Bloomberg suites, enterprise hubs, software)",
  "authentic_learning": "string (placements, year in industry, live client briefs, named business partners)",
  "employability_outcomes": "string (graduate stats, career roles, named graduate employers)",
  "accreditations": "string (e.g. 'AACSB, AMBA, CMI, CIMA exemptions' or 'Not stated on page')",
  "subject_ranking_claimed": "string (any subject ranking/NSS/TEF boast explicitly made on this course page)",
  "other_programmes": "string (foundation year, placement year, joint honours, or specialist pathways listed on page)",
  "evidence_quotes": {
    "entry_requirements": "short verbatim quote or ''",
    "intl_entry": "short verbatim quote or ''",
    "fees": "short verbatim quote or ''",
    "usps": "short verbatim quote or ''",
    "authentic_learning": "short verbatim quote or ''",
    "accreditations": "short verbatim quote or ''",
    "employability_outcomes": "short verbatim quote or ''"
  }
}
"""


def empty_extraction(note: str = "LLM extraction skipped") -> dict[str, Any]:
    return {
        "entry_requirements": note,
        "ucas_tariff_min": None,
        "ucas_tariff_max": None,
        "ielts_overall": None,
        "ielts_min_component": None,
        "ib_points": None,
        "english_alt_tests": note,
        "intl_foundation_pathway": note,
        "intl_entry_summary": note,
        "fees_home": note,
        "fee_home_gbp": None,
        "fees_international": note,
        "fee_intl_gbp": None,
        "international_opportunities": note,
        "modules_yr1": note,
        "modules_yr2": note,
        "modules_yr3": note,
        "assessments": note,
        "usps": note,
        "equipment_facilities": note,
        "authentic_learning": note,
        "employability_outcomes": note,
        "accreditations": note,
        "subject_ranking_claimed": note,
        "other_programmes": note,
        "evidence_quotes": {},
        "llm_model": "",
    }


def extract_course_fields_gemini(
    institution_name: str,
    course_title: str,
    clean_text: str,
    accreditation_badges: list[str] | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    """Call Gemini REST API with JSON mode to extract all structured audit fields."""
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key or api_key == "your_gemini_api_key_here":
        return empty_extraction("GEMINI_API_KEY not configured")

    chosen_model = (model or os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL)).strip()
    candidate_models = [chosen_model] + [m for m in FALLBACK_MODELS if m != chosen_model]

    # Cap page text at ~120k chars so long course pages (e.g. SHU) never lose bottom module sections
    trimmed_text = clean_text[:120000]
    badges_str = ", ".join(accreditation_badges or []) or "None detected"

    user_prompt = (
        f"Institution: {institution_name}\n"
        f"Course: {course_title}\n"
        f"Accreditation badge image alt-texts detected in DOM: {badges_str}\n\n"
        f"--- WEBPAGE TEXT START ---\n{trimmed_text}\n--- WEBPAGE TEXT END ---"
    )

    payload = {
        "system_instruction": {"parts": [{"text": EXTRACTION_SYSTEM_PROMPT}]},
        "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
        "generationConfig": {
            "temperature": 0.1,
            "responseMimeType": "application/json",
        },
    }

    last_err = ""
    for m in candidate_models:
        endpoint = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{m}:generateContent?key={api_key}"
        )
        t0 = time.monotonic()
        try:
            resp = requests.post(endpoint, json=payload, timeout=45)
        except Exception as exc:
            last_err = f"{m}: {exc}"
            continue
        latency_ms = int((time.monotonic() - t0) * 1000)

        if resp.status_code in (404, 429, 500, 503):
            last_err = f"{m} HTTP {resp.status_code}"
            time.sleep(1.0)
            continue
        if resp.status_code != 200:
            raise RuntimeError(f"Gemini API HTTP {resp.status_code}: {resp.text[:300]}")

        data = resp.json()
        try:
            raw_text = data["candidates"][0]["content"]["parts"][0]["text"]
        except (KeyError, IndexError) as exc:
            last_err = f"{m} unexpected response: {str(data)[:200]}"
            continue

        usage_meta = data.get("usageMetadata") or {}
        in_tok = int(usage_meta.get("promptTokenCount") or 0)
        out_tok = int(usage_meta.get("candidatesTokenCount") or 0)
        tot_tok = int(usage_meta.get("totalTokenCount") or (in_tok + out_tok))
        # Flash-tier approximate pricing ($0.15 / 1M input, $0.60 / 1M output)
        est_cost = round((in_tok / 1_000_000) * 0.15 + (out_tok / 1_000_000) * 0.60, 6)

        parsed = json.loads(raw_text)
        parsed["llm_model"] = m
        parsed["_usage"] = {
            "model": m,
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "total_tokens": tot_tok,
            "estimated_cost_usd": est_cost,
            "latency_ms": latency_ms,
        }
        return parsed

    raise RuntimeError(f"All Gemini models failed ({last_err})")


UCAS_GROUNDED_PROMPT = """You are a UK Higher Education competitive intelligence analyst.
The university's main marketing course page did not list Year 1, Year 2, and Year 3 modules.
Use Google Search to find the official UCAS course listing or official university programme specification for this exact undergraduate course and extract the Year 1, Year 2, and Year 3 modules and assessment methods.

STRICT RULES:
1. Rely ONLY on official UCAS or official university pages returned by search.
2. If you cannot verify a year's modules from search results, return "Not stated on page".
3. Return ONLY a valid JSON object (no markdown fences, no commentary) with EXACTLY these keys:
{
  "modules_yr1": "comma-separated list of Year 1 modules (Core/Optional if stated)",
  "modules_yr2": "comma-separated list of Year 2 modules",
  "modules_yr3": "comma-separated list of Year 3 / Final Year modules",
  "assessments": "concise summary of assessment methods if stated, else 'Not stated on page'",
  "source_label": "short label e.g. 'UCAS (NND2)' or 'University Programme Spec'"
}
"""


def extract_ucas_modules_grounded_gemini(
    institution_name: str,
    course_title: str,
    ucas_code: str = "",
    model: str | None = None,
) -> dict[str, Any]:
    """
    Sanctioned fallback: uses Gemini with Google Search Grounding to look up
    official UCAS / programme spec Year 1-3 modules when the course page omits them.
    """
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key or api_key == "your_gemini_api_key_here":
        return {"modules_yr1": "Not stated on page", "modules_yr2": "Not stated on page", "modules_yr3": "Not stated on page", "assessments": "Not stated on page"}

    chosen_model = (model or os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL)).strip()
    candidate_models = [chosen_model] + [m for m in FALLBACK_MODELS if m != chosen_model]

    query_text = (
        f"Find the official UCAS course listing (or official university programme specification) "
        f"for {institution_name} undergraduate {course_title} (UCAS code: {ucas_code or 'unknown'}). "
        f"Extract the Year 1, Year 2, and Year 3 modules and assessment methods as JSON."
    )
    payload = {
        "system_instruction": {"parts": [{"text": UCAS_GROUNDED_PROMPT}]},
        "contents": [{"role": "user", "parts": [{"text": query_text}]}],
        "tools": [{"google_search": {}}],
        "generationConfig": {"temperature": 0.1},
    }

    for m in candidate_models:
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent?key={api_key}"
        t0 = time.monotonic()
        try:
            resp = requests.post(endpoint, json=payload, timeout=50)
        except Exception:
            continue
        latency_ms = int((time.monotonic() - t0) * 1000)
        if resp.status_code in (404, 429, 500, 503):
            time.sleep(1.0)
            continue
        if resp.status_code != 200:
            continue

        data = resp.json()
        try:
            raw_text = data["candidates"][0]["content"]["parts"][0]["text"].strip()
            # Strip optional markdown code fences if present
            if raw_text.startswith("```"):
                raw_text = raw_text.split("```", 2)[1]
                if raw_text.lower().startswith("json"):
                    raw_text = raw_text[4:]
                raw_text = raw_text.strip()
            parsed = json.loads(raw_text)
        except Exception:
            continue

        # Capture verified grounding source URL if present
        chunks = (data["candidates"][0].get("groundingMetadata") or {}).get("groundingChunks") or []
        source_urls = [
            (ch.get("web") or {}).get("uri", "")
            for ch in chunks
            if (ch.get("web") or {}).get("uri")
        ]
        parsed["source_url"] = source_urls[0] if source_urls else ""

        usage_meta = data.get("usageMetadata") or {}
        in_tok = int(usage_meta.get("promptTokenCount") or 0)
        out_tok = int(usage_meta.get("candidatesTokenCount") or 0)
        est_cost = round((in_tok / 1_000_000) * 0.15 + (out_tok / 1_000_000) * 0.60, 6)
        parsed["_usage"] = {
            "model": m,
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "total_tokens": in_tok + out_tok,
            "estimated_cost_usd": est_cost,
            "latency_ms": latency_ms,
        }
        return parsed

    return {"modules_yr1": "Not stated on page", "modules_yr2": "Not stated on page", "modules_yr3": "Not stated on page", "assessments": "Not stated on page"}


INTL_COUNTRY_PROMPT = """You are a UK Higher Education international recruitment analyst working for the University of Hull.
Extract normalised UNDERGRADUATE (Bachelor's) entry requirements for the specified country from this university webpage text.

STRICT RULES:
1. Focus ONLY on UNDERGRADUATE (Year 1 / Direct Entry / Foundation) requirements — ignore Postgraduate/Masters unless needed to clarify a 2-year degree route into UG.
2. NEVER guess or use outside knowledge. If not stated on the page, return "Not stated".
3. Normalise `direct_entry_ug` strictly to one of: "Yes", "Conditional", "Foundation Required", "Not stated".
   - Use "Yes" if standard national school-leaving certificate (e.g. CBSE/ISC Class XII, Gaokao) grants direct Year 1 entry.
   - Use "Foundation Required" if school-leaving certificate (e.g. WAEC/WASSCE/HSC/HSSC) requires an International Foundation Year or 1 year of university study for Year 1 entry.
   - Use "Conditional" if direct entry is allowed only for specific boards/high grades or with an extra year/diploma.
4. Normalise `normalised_pct_min` to a plain integer (e.g. 65, 70, 75) if a minimum overall percentage is stated for standard UG entry (e.g. 65% in CBSE Class XII or 75% in Gaokao), else null.
5. Normalise `english_waiver_accepted` strictly to one of: "Yes", "No", "Not stated" (e.g. "Yes" if CBSE/ISC English 70%+, WAEC/WASSCE C6, or Medium of Instruction waives IELTS).

Return a single valid JSON object with EXACTLY these keys:
{
  "primary_qualification": "string (e.g. 'CBSE / ISC / State Board Standard XII' or 'WAEC / NECO Senior School Certificate')",
  "direct_entry_ug": "Yes | Conditional | Foundation Required | Not stated",
  "required_score_summary": "concise 1-2 sentence summary of UG academic grade/percentage requirements",
  "normalised_pct_min": integer or null,
  "english_waiver_accepted": "Yes | No | Not stated",
  "english_waiver_details": "string (e.g. 'CBSE/CISCE Standard XII English 70%+' or 'WAEC/WASSCE English Grade C6' or 'Not stated')",
  "foundation_or_pathway_notes": "string (foundation year / pathway college / 1-yr university study route, or 'Not stated')",
  "evidence_quote": "short verbatim quote (max 25 words) from the page supporting the UG entry requirement"
}
"""


def extract_intl_country_req_gemini(
    institution_name: str,
    country: str,
    clean_text: str,
    model: str | None = None,
) -> dict[str, Any]:
    """Hash-gated Gemini extractor for normalised Layer 2 country entry requirements."""
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key or api_key == "your_gemini_api_key_here":
        return {"primary_qualification": "GEMINI_API_KEY not configured", "direct_entry_ug": "Not stated", "llm_model": ""}

    chosen_model = (model or os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL)).strip()
    candidate_models = [chosen_model] + [m for m in FALLBACK_MODELS if m != chosen_model]

    user_prompt = (
        f"Institution: {institution_name}\n"
        f"Target Country: {country}\n\n"
        f"--- WEBPAGE TEXT START ---\n{clean_text[:60000]}\n--- WEBPAGE TEXT END ---"
    )
    payload = {
        "system_instruction": {"parts": [{"text": INTL_COUNTRY_PROMPT}]},
        "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
        "generationConfig": {"temperature": 0.1, "responseMimeType": "application/json"},
    }

    last_err = ""
    for m in candidate_models:
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent?key={api_key}"
        t0 = time.monotonic()
        try:
            resp = requests.post(endpoint, json=payload, timeout=45)
        except Exception as exc:
            last_err = f"{m}: {exc}"
            continue
        latency_ms = int((time.monotonic() - t0) * 1000)
        if resp.status_code in (404, 429, 500, 503):
            last_err = f"{m} HTTP {resp.status_code}"
            time.sleep(1.0)
            continue
        if resp.status_code != 200:
            raise RuntimeError(f"Gemini API HTTP {resp.status_code}: {resp.text[:250]}")

        data = resp.json()
        try:
            raw_text = data["candidates"][0]["content"]["parts"][0]["text"]
            parsed = json.loads(raw_text)
        except Exception as exc:
            last_err = f"{m} parse error: {exc}"
            continue

        usage_meta = data.get("usageMetadata") or {}
        in_tok = int(usage_meta.get("promptTokenCount") or 0)
        out_tok = int(usage_meta.get("candidatesTokenCount") or 0)
        est_cost = round((in_tok / 1_000_000) * 0.15 + (out_tok / 1_000_000) * 0.60, 6)
        parsed["llm_model"] = m
        parsed["_usage"] = {
            "model": m,
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "total_tokens": in_tok + out_tok,
            "estimated_cost_usd": est_cost,
            "latency_ms": latency_ms,
        }
        return parsed

    raise RuntimeError(f"All Gemini models failed for {institution_name}/{country} ({last_err})")


# =============================================================================
# Layer 3 (Beta): 6-Aspect Applicant Sentiment & Grounded Discover Uni / NSS
# =============================================================================

SENTIMENT_ASPECTS: list[tuple[str, str]] = [
    ("teaching_and_course", "Teaching & Course Quality"),
    ("accommodation", "Accommodation & Campus"),
    ("city_and_student_life", "City & Student Life"),
    ("value_and_cost_of_living", "Value & Cost of Living"),
    ("employability_and_reputation", "Employability & Reputation"),
    ("support_and_admin", "Support & Admin"),
]

SENTIMENT_ASPECT_LABEL_MAP: dict[str, str] = dict(SENTIMENT_ASPECTS)

SENTIMENT_LIVE_PROMPT = """You are a UK Higher Education student-insight analyst working for the University of Hull.
Analyse the provided real applicant and student forum posts/comments (Reddit r/UniUK and/or The Student Room) for the specified UK university and subject area.

STRICT RULES:
1. Base EVERY score, theme, and quote STRICTLY on the provided forum posts/comments. NEVER fabricate quotes or invent opinions not present in the source text.
2. Score EACH of the EXACT 6 aspects below:
   - `teaching_and_course` (lecturers, modules, contact hours, course quality, exams/assessments)
   - `accommodation` (halls, private student housing, campus quality, facilities)
   - `city_and_student_life` (nightlife, safety, campus vibe, societies, social life, transport)
   - `value_and_cost_of_living` (rent affordability, cost of living, bursaries, value for tuition)
   - `employability_and_reputation` (graduate prospects, placements, employer links, prestige/perception)
   - `support_and_admin` (student wellbeing, mental health, personal tutors, timetabling, university admin)
3. For each aspect:
   - `sentiment_score`: float from -1.0 (strongly negative) to +1.0 (strongly positive), or null if NOT discussed in the provided mentions.
   - `sentiment_label`: strictly one of "Positive", "Mixed", "Negative", or "Not Discussed".
   - `mention_count`: integer count of provided posts/comments touching this aspect (0 if not discussed).
   - `verbatim_quote`: exact short verbatim quote (max 30 words) copied word-for-word from the provided posts/comments, or "" if not discussed.
   - `quote_source_url`: the exact URL of the post that `verbatim_quote` came from, or "".
4. Also provide `per_mention_sentiments` mapping each provided `external_id` to its concise sentiment (`sentiment_score`, `sentiment_label`, `primary_aspect`).

Return ONLY a valid JSON object with EXACTLY this structure:
{
  "overall_sentiment_score": float (-1.0 to 1.0) or null,
  "overall_label": "Positive | Mixed | Negative | Insufficient Data",
  "executive_summary": "2-sentence plain-English synthesis for HE Marketing & Recruitment",
  "top_applicant_questions": ["question or comparison 1", "question or comparison 2"],
  "aspects": [
    {
      "aspect_key": "teaching_and_course",
      "sentiment_score": float or null,
      "sentiment_label": "Positive | Mixed | Negative | Not Discussed",
      "mention_count": integer,
      "key_themes": "concise 1-sentence theme summary or 'Not discussed in sampled posts'",
      "praise_points": "short semicolon-separated positives or ''",
      "friction_points": "short semicolon-separated concerns or ''",
      "verbatim_quote": "short exact quote from provided posts or ''",
      "quote_source_url": "exact URL from provided posts or ''"
    }
  ],
  "per_mention_sentiments": {
    "external_id_here": {
      "sentiment_score": float,
      "sentiment_label": "Positive | Mixed | Negative",
      "primary_aspect": "one of the 6 aspect_key values"
    }
  }
}
"""

INSTITUTION_SENTIMENT_PROMPT = """You are a UK Higher Education student-insight analyst working for the University of Hull Marketing & Recruitment team.
Analyse the provided real student and applicant Reddit posts/comments (from r/UniUK and university/city subreddits) for the specified UK university as a WHOLE INSTITUTION (not a single course).

STRICT RULES:
1. Base EVERY score, theme, question, and quote STRICTLY on the provided posts/comments. NEVER fabricate quotes or invent opinions not present in the source text.
2. Score EACH of the EXACT 6 institutional aspects below:
   - `accommodation` (Campus & Halls Experience: halls quality, en-suite/catered, private student housing, campus feel & facilities)
   - `city_and_student_life` (City, Nightlife & Safety: student social life, societies, SU, nightlife, city vibe, safety, transport)
   - `value_and_cost_of_living` (Cost of Living & Value: rent affordability, bills, food/drinks, bursaries, perceived value for money)
   - `support_and_admin` (Support, Admin & Clearing: admissions/clearing comms, student wellbeing, mental health, timetabling, university admin)
   - `employability_and_reputation` (Reputation & Graduate Vibe: overall perception, pride, graduate prospects, employer links, "is it a good uni?")
   - `teaching_and_course` (Overall Academic Rep: general perception of teaching quality, lecturers, contact hours, academic standards)
3. For each aspect:
   - `sentiment_score`: float from -1.0 (strongly negative) to +1.0 (strongly positive), or null if NOT discussed in the provided mentions.
   - `sentiment_label`: strictly one of "Positive", "Mixed", "Negative", or "Not Discussed".
   - `mention_count`: integer count of provided posts/comments touching this aspect (0 if not discussed).
   - `verbatim_quote`: exact short verbatim quote (max 30 words) copied word-for-word from the provided posts/comments, or "" if not discussed.
   - `quote_source_url`: the exact URL of the post that `verbatim_quote` came from, or "".
4. Provide 3-4 crisp `top_applicant_questions` capturing the real recurring questions, doubts, or myths prospective students are asking about this university (actionable for Open Days, Unibuddy, and web FAQs).
5. Also provide `per_mention_sentiments` mapping each provided `external_id` to its concise sentiment (`sentiment_score`, `sentiment_label`, `primary_aspect`).

Return ONLY a valid JSON object with EXACTLY this structure:
{
  "overall_sentiment_score": float (-1.0 to 1.0) or null,
  "overall_label": "Positive | Mixed | Negative | Insufficient Data",
  "executive_summary": "2-sentence plain-English institutional synthesis for HE Marketing & Recruitment",
  "top_applicant_questions": ["question 1", "question 2", "question 3"],
  "aspects": [
    {
      "aspect_key": "accommodation",
      "sentiment_score": float or null,
      "sentiment_label": "Positive | Mixed | Negative | Not Discussed",
      "mention_count": integer,
      "key_themes": "concise 1-sentence theme summary or 'Not discussed in sampled posts'",
      "praise_points": "short semicolon-separated positives or ''",
      "friction_points": "short semicolon-separated concerns or ''",
      "verbatim_quote": "short exact quote from provided posts or ''",
      "quote_source_url": "exact URL from provided posts or ''"
    }
  ],
  "per_mention_sentiments": {
    "external_id_here": {
      "sentiment_score": float,
      "sentiment_label": "Positive | Mixed | Negative",
      "primary_aspect": "one of the 6 aspect_key values"
    }
  }
}
"""

SENTIMENT_GROUNDED_PROMPT = """You are a UK Higher Education student-insight analyst working for the University of Hull.
Live forum scraping returned few or no direct posts for this university/subject.
Use Google Search to inspect recent public UK student & applicant discussions (Reddit r/UniUK, The Student Room, Whatuni, StudentCrowd, Discover Uni) for the specified university and undergraduate subject area.

STRICT RULES:
1. Rely ONLY on real student/applicant reviews and discussions returned by Google Search. Do not fabricate quotes.
2. Score EACH of the EXACT 6 aspects:
   - `teaching_and_course`
   - `accommodation`
   - `city_and_student_life`
   - `value_and_cost_of_living`
   - `employability_and_reputation`
   - `support_and_admin`
3. For each aspect, provide `sentiment_score` (-1.0 to +1.0, or null if no evidence found), `sentiment_label` ("Positive" | "Mixed" | "Negative" | "Not Discussed"), `mention_count` (estimated distinct threads/reviews consulted, >= 0), `key_themes`, `praise_points`, `friction_points`, `verbatim_quote` (exact short quote from a search result if available, else ""), and `quote_source_url` (URL if available, else "").
4. Return ONLY a valid JSON object (no markdown fences, no commentary) with keys:
{
  "overall_sentiment_score": float (-1.0 to 1.0) or null,
  "overall_label": "Positive | Mixed | Negative | Insufficient Data",
  "executive_summary": "2-sentence plain-English synthesis grounded in search results",
  "top_applicant_questions": ["common applicant question 1", "common applicant question 2"],
  "aspects": [
    {
      "aspect_key": "teaching_and_course",
      "sentiment_score": float or null,
      "sentiment_label": "Positive | Mixed | Negative | Not Discussed",
      "mention_count": integer,
      "key_themes": "concise 1-sentence summary",
      "praise_points": "concise positives or ''",
      "friction_points": "concise concerns or ''",
      "verbatim_quote": "short verbatim quote from search results or ''",
      "quote_source_url": "source URL or ''"
    }
  ]
}
"""

NSS_GROUNDED_PROMPT = """You are a UK Higher Education official-data analyst.
Use Google Search to look up the most recent published National Student Survey (NSS) positivity scores from Discover Uni (discoveruni.gov.uk), the Office for Students (officeforstudents.org.uk), or the university's official NSS/Discover Uni course listing for the specified UK university (UKPRN provided) and undergraduate subject area.

STRICT RULES:
1. Return ONLY verified NSS percentage scores (0 to 100) found in search results. NEVER invent or guess numbers — return null for any theme you cannot verify.
2. Prefer subject-level NSS scores (e.g. Law or Business and Management); if only provider-wide/institution-level NSS scores are publicly verifiable, set `subject_level` to "institution" and explain briefly in `notes`.
3. Return ONLY a valid JSON object (no markdown fences, no commentary) with EXACTLY these keys:
{
  "survey_year": "string e.g. '2025' or '2024'",
  "subject_level": "subject | institution",
  "overall_positivity_pct": float (0-100) or null,
  "teaching_pct": float (0-100) or null,
  "learning_opps_pct": float (0-100) or null,
  "assessment_feedback_pct": float (0-100) or null,
  "academic_support_pct": float (0-100) or null,
  "organisation_mgmt_pct": float (0-100) or null,
  "learning_resources_pct": float (0-100) or null,
  "student_voice_pct": float (0-100) or null,
  "response_rate_pct": float (0-100) or null,
  "respondents_count": integer or null,
  "benchmark_delta_pct": float or null,
  "notes": "short 1-sentence provenance note (e.g. Discover Uni / OfS NSS 2025)"
}
"""


def _strip_json_fences(raw_text: str) -> str:
    txt = (raw_text or "").strip()
    if txt.startswith("```"):
        parts = txt.split("```")
        if len(parts) >= 2:
            txt = parts[1].strip()
            if txt.lower().startswith("json"):
                txt = txt[4:].strip()
    # Extract outermost JSON object if extra prose wraps it
    if not txt.startswith("{"):
        start = txt.find("{")
        end = txt.rfind("}")
        if start >= 0 and end > start:
            txt = txt[start : end + 1]
    return txt


def _clamp_score(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        f = float(val)
        return round(max(-1.0, min(1.0, f)), 3)
    except (TypeError, ValueError):
        return None


def _clamp_pct(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        s = str(val).strip().replace("%", "")
        f = float(s)
        if 0.0 <= f <= 100.0:
            return round(f, 1)
        return None
    except (TypeError, ValueError):
        return None


def empty_sentiment_extraction(note: str = "LLM extraction skipped") -> dict[str, Any]:
    return {
        "overall_sentiment_score": None,
        "overall_label": "Insufficient Data",
        "executive_summary": note,
        "top_applicant_questions": [],
        "aspects": [
            {
                "aspect_key": k,
                "aspect_label": lbl,
                "sentiment_score": None,
                "sentiment_label": "Not Discussed",
                "mention_count": 0,
                "key_themes": note,
                "praise_points": "",
                "friction_points": "",
                "verbatim_quote": "",
                "quote_source_url": "",
            }
            for k, lbl in SENTIMENT_ASPECTS
        ],
        "per_mention_sentiments": {},
        "data_source": "skipped",
        "llm_model": "",
    }


def _normalise_sentiment_payload(
    parsed: dict[str, Any],
    data_source: str,
    model_name: str,
    fallback_urls: list[str] | None = None,
) -> dict[str, Any]:
    raw_aspects = parsed.get("aspects") or []
    by_key: dict[str, dict[str, Any]] = {}
    if isinstance(raw_aspects, list):
        for item in raw_aspects:
            if isinstance(item, dict) and item.get("aspect_key"):
                by_key[str(item["aspect_key"]).strip()] = item
    elif isinstance(raw_aspects, dict):
        for k, item in raw_aspects.items():
            if isinstance(item, dict):
                by_key[str(k).strip()] = item

    norm_aspects: list[dict[str, Any]] = []
    valid_scores: list[float] = []
    default_url = (fallback_urls or [""])[0]

    for key, label in SENTIMENT_ASPECTS:
        src = by_key.get(key) or {}
        score = _clamp_score(src.get("sentiment_score"))
        raw_lbl = str(src.get("sentiment_label") or "").strip()
        if raw_lbl not in ("Positive", "Mixed", "Negative", "Not Discussed"):
            if score is None:
                raw_lbl = "Not Discussed"
            elif score >= 0.2:
                raw_lbl = "Positive"
            elif score <= -0.2:
                raw_lbl = "Negative"
            else:
                raw_lbl = "Mixed"
        if score is not None:
            valid_scores.append(score)
        quote = str(src.get("verbatim_quote") or "").strip()
        q_url = str(src.get("quote_source_url") or "").strip()
        if quote and not q_url and default_url:
            q_url = default_url
        try:
            m_cnt = max(0, int(src.get("mention_count") or 0))
        except (TypeError, ValueError):
            m_cnt = 0
        norm_aspects.append(
            {
                "aspect_key": key,
                "aspect_label": label,
                "sentiment_score": score,
                "sentiment_label": raw_lbl,
                "mention_count": m_cnt,
                "key_themes": str(src.get("key_themes") or "Not discussed in sampled posts").strip(),
                "praise_points": str(src.get("praise_points") or "").strip(),
                "friction_points": str(src.get("friction_points") or "").strip(),
                "verbatim_quote": quote,
                "quote_source_url": q_url,
            }
        )

    overall_score = _clamp_score(parsed.get("overall_sentiment_score"))
    if overall_score is None and valid_scores:
        overall_score = round(sum(valid_scores) / len(valid_scores), 3)

    overall_label = str(parsed.get("overall_label") or "").strip()
    if overall_label not in ("Positive", "Mixed", "Negative", "Insufficient Data"):
        if overall_score is None:
            overall_label = "Insufficient Data"
        elif overall_score >= 0.2:
            overall_label = "Positive"
        elif overall_score <= -0.2:
            overall_label = "Negative"
        else:
            overall_label = "Mixed"

    top_qs = parsed.get("top_applicant_questions") or []
    if isinstance(top_qs, str):
        top_qs = [q.strip() for q in top_qs.split(";") if q.strip()]
    elif not isinstance(top_qs, list):
        top_qs = []

    return {
        "overall_sentiment_score": overall_score,
        "overall_label": overall_label,
        "executive_summary": str(parsed.get("executive_summary") or "").strip(),
        "top_applicant_questions": [str(q).strip() for q in top_qs if str(q).strip()][:6],
        "aspects": norm_aspects,
        "per_mention_sentiments": parsed.get("per_mention_sentiments")
        if isinstance(parsed.get("per_mention_sentiments"), dict)
        else {},
        "data_source": data_source,
        "llm_model": model_name,
    }


def extract_sentiment_aspects_gemini(
    institution_name: str,
    subject_area: str,
    mentions: list[dict[str, Any]],
    data_source: str = "reddit_live",
    model: str | None = None,
) -> dict[str, Any]:
    """
    Hash-gated Gemini 6-aspect sentiment extractor operating strictly over harvested
    live forum mentions (Reddit r/UniUK and/or TSR) with verbatim quote grounding.
    """
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key or api_key == "your_gemini_api_key_here":
        return empty_sentiment_extraction("GEMINI_API_KEY not configured")
    if not mentions:
        return empty_sentiment_extraction("No live mentions provided")

    chosen_model = (model or os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL)).strip()
    candidate_models = [chosen_model] + [m for m in FALLBACK_MODELS if m != chosen_model]

    is_whole_inst = subject_area.strip().lower() == "institution"
    max_mentions_in_prompt = 22 if is_whole_inst else 14
    blocks: list[str] = []
    for idx, m in enumerate(mentions[:max_mentions_in_prompt], start=1):
        blocks.append(
            f"[Mention {idx}] external_id={m.get('external_id')} | platform={m.get('source_platform')} | "
            f"scope={m.get('query_scope')} | upvotes={m.get('upvotes', 0)} | date={m.get('published_at', '')}\n"
            f"URL: {m.get('url', '')}\n"
            f"{str(m.get('full_text') or m.get('excerpt') or '')[:2600]}"
        )
    corpus = "\n\n---\n\n".join(blocks)[:110000]

    scope_line = (
        "Scope: Whole Institution (Campus, Halls, City Life, Cost of Living, Support/Clearing, Overall Reputation)"
        if is_whole_inst
        else f"Subject Area: {subject_area}"
    )
    user_prompt = (
        f"Institution: {institution_name}\n"
        f"{scope_line}\n"
        f"Sampled Mentions Count: {len(mentions)}\n\n"
        f"--- FORUM MENTIONS START ---\n{corpus}\n--- FORUM MENTIONS END ---"
    )
    sys_prompt = INSTITUTION_SENTIMENT_PROMPT if is_whole_inst else SENTIMENT_LIVE_PROMPT
    payload = {
        "system_instruction": {"parts": [{"text": sys_prompt}]},
        "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
        "generationConfig": {"temperature": 0.1, "responseMimeType": "application/json"},
    }

    last_err = ""
    headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}
    for m in candidate_models:
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent"
        t0 = time.monotonic()
        try:
            resp = requests.post(endpoint, headers=headers, json=payload, timeout=50)
        except Exception as exc:
            last_err = f"{m}: {exc}"
            continue
        latency_ms = int((time.monotonic() - t0) * 1000)

        if resp.status_code in (404, 429, 500, 503):
            last_err = f"{m} HTTP {resp.status_code}"
            time.sleep(1.0)
            continue
        if resp.status_code != 200:
            raise RuntimeError(f"Gemini API HTTP {resp.status_code}: {resp.text[:250]}")

        data = resp.json()
        try:
            raw_text = data["candidates"][0]["content"]["parts"][0]["text"]
            parsed = json.loads(_strip_json_fences(raw_text))
        except Exception as exc:
            last_err = f"{m} parse error: {exc}"
            continue

        usage_meta = data.get("usageMetadata") or {}
        in_tok = int(usage_meta.get("promptTokenCount") or 0)
        out_tok = int(usage_meta.get("candidatesTokenCount") or 0)
        est_cost = round((in_tok / 1_000_000) * 0.15 + (out_tok / 1_000_000) * 0.60, 6)

        norm = _normalise_sentiment_payload(parsed, data_source=data_source, model_name=m)
        norm["_usage"] = {
            "model": m,
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "total_tokens": in_tok + out_tok,
            "estimated_cost_usd": est_cost,
            "latency_ms": latency_ms,
        }
        return norm

    raise RuntimeError(f"All Gemini models failed for sentiment extraction ({last_err})")


def extract_sentiment_grounded_gemini(
    institution_name: str,
    subject_area: str,
    aliases: list[str] | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    """
    Search Grounding fallback for Layer 3 sentiment when live Reddit/TSR mentions
    are sparse or blocked. Queries UK student discussions via Gemini Google Search Grounding.
    """
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key or api_key == "your_gemini_api_key_here":
        return empty_sentiment_extraction("GEMINI_API_KEY not configured")

    chosen_model = (model or os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL)).strip()
    candidate_models = [chosen_model] + [m for m in FALLBACK_MODELS if m != chosen_model]

    alias_hint = f" (also known as {', '.join(aliases[:3])})" if aliases else ""
    query_text = (
        f"Search recent UK student and applicant discussions (Reddit r/UniUK, The Student Room, "
        f"Whatuni, StudentCrowd) about studying undergraduate {subject_area} at {institution_name}{alias_hint}. "
        f"Assess sentiment across the 6 aspects (teaching_and_course, accommodation, city_and_student_life, "
        f"value_and_cost_of_living, employability_and_reputation, support_and_admin) with verbatim quotes and source URLs as JSON."
    )
    payload = {
        "system_instruction": {"parts": [{"text": SENTIMENT_GROUNDED_PROMPT}]},
        "contents": [{"role": "user", "parts": [{"text": query_text}]}],
        "tools": [{"google_search": {}}],
        "generationConfig": {"temperature": 0.1},
    }

    headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}
    for m in candidate_models:
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent"
        t0 = time.monotonic()
        try:
            resp = requests.post(endpoint, headers=headers, json=payload, timeout=55)
        except Exception:
            continue
        latency_ms = int((time.monotonic() - t0) * 1000)

        if resp.status_code in (404, 429, 500, 503):
            time.sleep(1.0)
            continue
        if resp.status_code != 200:
            continue

        data = resp.json()
        try:
            raw_text = data["candidates"][0]["content"]["parts"][0]["text"]
            parsed = json.loads(_strip_json_fences(raw_text))
        except Exception:
            continue

        chunks = (data["candidates"][0].get("groundingMetadata") or {}).get("groundingChunks") or []
        source_urls = [
            (ch.get("web") or {}).get("uri", "")
            for ch in chunks
            if (ch.get("web") or {}).get("uri")
        ]
        norm = _normalise_sentiment_payload(
            parsed,
            data_source="gemini_grounded_fallback",
            model_name=m,
            fallback_urls=source_urls,
        )
        norm["grounding_urls"] = source_urls[:8]

        usage_meta = data.get("usageMetadata") or {}
        in_tok = int(usage_meta.get("promptTokenCount") or 0)
        out_tok = int(usage_meta.get("candidatesTokenCount") or 0)
        est_cost = round((in_tok / 1_000_000) * 0.15 + (out_tok / 1_000_000) * 0.60, 6)
        norm["_usage"] = {
            "model": m,
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "total_tokens": in_tok + out_tok,
            "estimated_cost_usd": est_cost,
            "latency_ms": latency_ms,
        }
        return norm

    return empty_sentiment_extraction("Grounded sentiment search returned no structured result")


def extract_nss_grounded_gemini(
    institution_name: str,
    subject_area: str,
    ukprn: str = "",
    course_title: str = "",
    model: str | None = None,
) -> dict[str, Any]:
    """
    Grounded Discover Uni / OfS NSS fallback using Gemini Google Search Grounding
    when no official --nss-csv row is loaded for this institution x subject.
    """
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    empty = {
        "survey_year": "",
        "subject_level": "subject",
        "overall_positivity_pct": None,
        "teaching_pct": None,
        "learning_opps_pct": None,
        "assessment_feedback_pct": None,
        "academic_support_pct": None,
        "organisation_mgmt_pct": None,
        "learning_resources_pct": None,
        "student_voice_pct": None,
        "response_rate_pct": None,
        "respondents_count": None,
        "benchmark_delta_pct": None,
        "source_type": "discover_uni_grounded",
        "source_url": "",
        "notes": "GEMINI_API_KEY not configured",
        "llm_model": "",
    }
    if not api_key or api_key == "your_gemini_api_key_here":
        return empty

    chosen_model = (model or os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL)).strip()
    candidate_models = [chosen_model] + [m for m in FALLBACK_MODELS if m != chosen_model]

    ukprn_str = f" (UKPRN {ukprn})" if ukprn else ""
    course_str = f" ({course_title})" if course_title else ""
    query_text = (
        f"Find the latest official National Student Survey (NSS) theme positivity scores on Discover Uni "
        f"(discoveruni.gov.uk) or Office for Students for {institution_name}{ukprn_str} undergraduate "
        f"{subject_area}{course_str}. Return the 7 NSS theme percentages and overall positivity as JSON."
    )
    payload = {
        "system_instruction": {"parts": [{"text": NSS_GROUNDED_PROMPT}]},
        "contents": [{"role": "user", "parts": [{"text": query_text}]}],
        "tools": [{"google_search": {}}],
        "generationConfig": {"temperature": 0.1},
    }

    headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}
    for m in candidate_models:
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent"
        t0 = time.monotonic()
        try:
            resp = requests.post(endpoint, headers=headers, json=payload, timeout=50)
        except Exception:
            continue
        latency_ms = int((time.monotonic() - t0) * 1000)

        if resp.status_code in (404, 429, 500, 503):
            time.sleep(1.0)
            continue
        if resp.status_code != 200:
            continue

        data = resp.json()
        try:
            raw_text = data["candidates"][0]["content"]["parts"][0]["text"]
            parsed = json.loads(_strip_json_fences(raw_text))
        except Exception:
            continue

        chunks = (data["candidates"][0].get("groundingMetadata") or {}).get("groundingChunks") or []
        source_urls = [
            (ch.get("web") or {}).get("uri", "")
            for ch in chunks
            if (ch.get("web") or {}).get("uri")
        ]

        theme_vals = {
            "teaching_pct": _clamp_pct(parsed.get("teaching_pct")),
            "learning_opps_pct": _clamp_pct(parsed.get("learning_opps_pct")),
            "assessment_feedback_pct": _clamp_pct(parsed.get("assessment_feedback_pct")),
            "academic_support_pct": _clamp_pct(parsed.get("academic_support_pct")),
            "organisation_mgmt_pct": _clamp_pct(parsed.get("organisation_mgmt_pct")),
            "learning_resources_pct": _clamp_pct(parsed.get("learning_resources_pct")),
            "student_voice_pct": _clamp_pct(parsed.get("student_voice_pct")),
        }
        overall = _clamp_pct(parsed.get("overall_positivity_pct"))
        if overall is None:
            present = [v for v in theme_vals.values() if v is not None]
            if present:
                overall = round(sum(present) / len(present), 1)

        try:
            resp_cnt = int(parsed["respondents_count"]) if parsed.get("respondents_count") is not None else None
        except (TypeError, ValueError):
            resp_cnt = None
        try:
            b_delta = round(float(parsed["benchmark_delta_pct"]), 1) if parsed.get("benchmark_delta_pct") is not None else None
        except (TypeError, ValueError):
            b_delta = None

        subj_lvl = str(parsed.get("subject_level") or "subject").strip().lower()
        if subj_lvl not in ("subject", "institution"):
            subj_lvl = "subject"

        usage_meta = data.get("usageMetadata") or {}
        in_tok = int(usage_meta.get("promptTokenCount") or 0)
        out_tok = int(usage_meta.get("candidatesTokenCount") or 0)
        est_cost = round((in_tok / 1_000_000) * 0.15 + (out_tok / 1_000_000) * 0.60, 6)

        return {
            "survey_year": str(parsed.get("survey_year") or "2025").strip(),
            "subject_level": subj_lvl,
            "overall_positivity_pct": overall,
            **theme_vals,
            "response_rate_pct": _clamp_pct(parsed.get("response_rate_pct")),
            "respondents_count": resp_cnt,
            "benchmark_delta_pct": b_delta,
            "source_type": "discover_uni_grounded",
            "source_url": source_urls[0] if source_urls else "",
            "notes": str(parsed.get("notes") or "Grounded Discover Uni / OfS NSS lookup").strip(),
            "llm_model": m,
            "_usage": {
                "model": m,
                "input_tokens": in_tok,
                "output_tokens": out_tok,
                "total_tokens": in_tok + out_tok,
                "estimated_cost_usd": est_cost,
                "latency_ms": latency_ms,
            },
        }

    empty["notes"] = "Grounded Discover Uni / NSS lookup returned no verifiable data"
    return empty


GRADUATE_OUTCOMES_GROUNDED_PROMPT = """You are a UK Higher Education official-data analyst.
Use Google Search to look up the most recent published Discover Uni / HESA Graduate Outcomes & OfS Continuation figures for the specified UK university (UKPRN provided) and undergraduate subject area.

STRICT RULES:
1. Return ONLY verified official figures found in Discover Uni (discoveruni.gov.uk), Office for Students (officeforstudents.org.uk), or HESA Graduate Outcomes search results. NEVER invent or guess numbers — return null for any metric you cannot verify.
2. `median_salary_15m_gbp` must be an integer in GBP (e.g. 26000) or null.
3. Percentage metrics (`highly_skilled_pct`, `in_work_or_study_pct`, `continuation_pct`, `first_or_21_pct`) must be numeric 0-100 or null.
4. Return ONLY a valid JSON object (no markdown fences, no commentary) with EXACTLY these keys:
{
  "survey_year": "string e.g. '2023/24' or '2024'",
  "median_salary_15m_gbp": integer or null,
  "highly_skilled_pct": float (0-100) or null,
  "in_work_or_study_pct": float (0-100) or null,
  "continuation_pct": float (0-100) or null,
  "first_or_21_pct": float (0-100) or null,
  "notes": "short 1-sentence provenance note (e.g. Discover Uni Graduate Outcomes 2023/24)"
}
"""


def extract_graduate_outcomes_grounded_gemini(
    institution_name: str,
    subject_area: str,
    ukprn: str = "",
    course_title: str = "",
    model: str | None = None,
) -> dict[str, Any]:
    """
    Optional Search Grounding fallback for Discover Uni / OfS Graduate Outcomes
    and Continuation when no local Discover Uni CSV is present.
    """
    empty: dict[str, Any] = {
        "survey_year": "",
        "median_salary_15m_gbp": None,
        "highly_skilled_pct": None,
        "in_work_or_study_pct": None,
        "continuation_pct": None,
        "first_or_21_pct": None,
        "data_source": "discover_uni_grounded",
        "source_url": "",
        "notes": "GEMINI_API_KEY not configured",
        "llm_model": "",
    }
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key or api_key == "your_gemini_api_key_here":
        return empty

    chosen_model = (model or os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL)).strip()
    candidate_models = [chosen_model] + [m for m in FALLBACK_MODELS if m != chosen_model]

    ukprn_hint = f" (UKPRN {ukprn})" if ukprn else ""
    course_hint = f" — specifically {course_title}" if course_title else ""
    user_prompt = (
        f"Find the latest Discover Uni / HESA Graduate Outcomes and OfS Continuation statistics for "
        f"{institution_name}{ukprn_hint} undergraduate {subject_area}{course_hint}. "
        f"Return median salary 15 months after graduation (GBP), % in highly skilled work/study, "
        f"% in work or further study, % continuation after Year 1, and % First/2:1 degrees as JSON."
    )
    payload = {
        "system_instruction": {"parts": [{"text": GRADUATE_OUTCOMES_GROUNDED_PROMPT}]},
        "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
        "tools": [{"google_search": {}}],
        "generationConfig": {"temperature": 0.1},
    }

    headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}
    for m in candidate_models:
        endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent"
        t0 = time.monotonic()
        try:
            resp = requests.post(endpoint, headers=headers, json=payload, timeout=55)
        except Exception:
            continue
        latency_ms = int((time.monotonic() - t0) * 1000)

        if resp.status_code in (404, 429, 500, 503):
            time.sleep(1.0)
            continue
        if resp.status_code != 200:
            continue

        data = resp.json()
        try:
            raw_text = data["candidates"][0]["content"]["parts"][0]["text"]
            parsed = json.loads(_strip_json_fences(raw_text))
        except Exception:
            continue

        chunks = (data["candidates"][0].get("groundingMetadata") or {}).get("groundingChunks") or []
        source_urls = [
            (ch.get("web") or {}).get("uri", "")
            for ch in chunks
            if (ch.get("web") or {}).get("uri")
        ]

        raw_sal = parsed.get("median_salary_15m_gbp")
        salary_gbp: int | None = None
        if raw_sal is not None and raw_sal != "":
            try:
                sal_val = int(round(float(str(raw_sal).replace("£", "").replace(",", "").strip())))
                if 10000 <= sal_val <= 150000:
                    salary_gbp = sal_val
            except (TypeError, ValueError):
                salary_gbp = None

        usage_meta = data.get("usageMetadata") or {}
        in_tok = int(usage_meta.get("promptTokenCount") or 0)
        out_tok = int(usage_meta.get("candidatesTokenCount") or 0)
        est_cost = round((in_tok / 1_000_000) * 0.15 + (out_tok / 1_000_000) * 0.60, 6)

        return {
            "survey_year": str(parsed.get("survey_year") or "").strip(),
            "median_salary_15m_gbp": salary_gbp,
            "highly_skilled_pct": _clamp_pct(parsed.get("highly_skilled_pct")),
            "in_work_or_study_pct": _clamp_pct(parsed.get("in_work_or_study_pct")),
            "continuation_pct": _clamp_pct(parsed.get("continuation_pct")),
            "first_or_21_pct": _clamp_pct(parsed.get("first_or_21_pct")),
            "data_source": "discover_uni_grounded",
            "source_url": source_urls[0] if source_urls else "https://discoveruni.gov.uk/",
            "notes": str(parsed.get("notes") or "Grounded Discover Uni Graduate Outcomes lookup").strip(),
            "llm_model": m,
            "_usage": {
                "model": m,
                "input_tokens": in_tok,
                "output_tokens": out_tok,
                "total_tokens": in_tok + out_tok,
                "estimated_cost_usd": est_cost,
                "latency_ms": latency_ms,
            },
        }

    empty["notes"] = "Grounded Discover Uni outcomes lookup returned no verifiable data"
    return empty




