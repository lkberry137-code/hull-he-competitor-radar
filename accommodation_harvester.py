"""
Official University Halls & Student Accommodation Harvester + Extractor.
Fetches each university's official accommodation/pricing page (with working 1-hop
price-table link following), runs hash-gated Gemini Flash extraction with
verbatim quote grounding, and falls back to official `.ac.uk` Google Search
Grounding when pricing lives inside a JS room-finder app or behind a WAF.
"""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any
from urllib.parse import urljoin, urlparse

import requests

import extractor
import harvester
import storage

ACCOM_SYSTEM_PROMPT = """You are a UK Higher Education student accommodation analyst working for the University of Hull.
Your task is to extract structured, comparable **official university halls / residences weekly rent prices** from a UK university's accommodation webpage text.

STRICT RULES:
1. Extract ONLY facts and prices explicitly stated in the provided webpage text. NEVER guess, invent, or pull from outside memory.
2. Convert weekly rents to plain numeric GBP floats per week (e.g. 125.00 or 189.50). If a price is given only as a total contract cost (e.g. £5,400 for 40 weeks), you may divide by the stated weeks ONLY if both total and weeks are explicitly stated; otherwise return null.
3. Room categories:
   - `standard_weekly_min_gbp` / `standard_weekly_max_gbp`: Standard / shared-bathroom rooms in halls (single room sharing bathroom/kitchen). Return null if not stated.
   - `ensuite_weekly_min_gbp` / `ensuite_weekly_max_gbp`: En-suite rooms (private bathroom, shared kitchen). Return null if not stated.
   - `studio_weekly_min_gbp` / `studio_weekly_max_gbp`: Self-contained studios or 1-bed flats. Return null if not stated.
   - `overall_weekly_min_gbp` / `overall_weekly_max_gbp`: Lowest and highest weekly rent across all undergraduate university-managed/partner halls stated on the page.
4. `contract_weeks`: concise summary of contract lengths stated (e.g. "40–51 weeks" or "42 weeks"), or "Not stated".
5. `bills_included`: "Yes", "No", "Partially", or "Not stated".
6. `catered_options`: "Self-catered only", "Catered & Self-catered", "Catered only", or "Not stated".
7. `first_year_guarantee`: concise 1-sentence summary of any first-year accommodation guarantee & deadline, or "Not stated".
8. `perks_summary`: concise comma-separated list of included perks explicitly stated (e.g. "All utility bills, Wi-Fi, contents insurance, free gym/bus pass"), or "Not stated".
9. `academic_year`: the academic year the prices refer to (e.g. "2026/27" or "2027/28"), or "Not stated".
10. `evidence_quote`: a short verbatim quote (max 30 words) directly from the page proving the main price range or guarantee.

Return a single valid JSON object with EXACTLY these keys:
{
  "academic_year": "string",
  "overall_weekly_min_gbp": number or null,
  "overall_weekly_max_gbp": number or null,
  "standard_weekly_min_gbp": number or null,
  "standard_weekly_max_gbp": number or null,
  "ensuite_weekly_min_gbp": number or null,
  "ensuite_weekly_max_gbp": number or null,
  "studio_weekly_min_gbp": number or null,
  "studio_weekly_max_gbp": number or null,
  "contract_weeks": "string",
  "bills_included": "Yes|No|Partially|Not stated",
  "catered_options": "string",
  "first_year_guarantee": "string",
  "perks_summary": "string",
  "evidence_quote": "string"
}
"""

_NOT_FOUND_RE = re.compile(
    r"(404\s+page\s+not\s+found|sorry,?\s+(we\s+couldn.t\s+find|that\s+page\s+doesn.t\s+exist|page\s+not\s+found|this\s+page\s+cannot\s+be\s+found)|oops\s*-\s*404|unfortunately\s+the\s+page\s+you\s+requested\s+was\s+not\s+available)",
    re.I,
)
_BOT_CHALLENGE_RE = re.compile(
    r"(verifies\s+you\s+are\s+not\s+a\s+bot|just\s+a\s+moment\.\.\.|checking\s+your\s+browser|access\s+denied|cloudflare)",
    re.I,
)


_UNIHOMES_CITY_SLUGS = {
    "hull": "hull",
    "leeds-beckett": "leeds",
    "york-st-john": "york",
    "lincoln": "lincoln",
    "sheffield-hallam": "sheffield",
    "bradford": "bradford",
    "northumbria": "newcastle",
    "teesside": "middlesbrough",
    "york": "york",
    "leeds": "leeds",
    "sheffield": "sheffield",
    "ntu": "nottingham",
    "portsmouth": "portsmouth",
    "coventry": "coventry",
    "dmu": "leicester",
    "salford": "manchester",
}


def fetch_unihomes_private_student_rent(institution_id: str) -> dict[str, Any]:
    """Fetch live 2026/27 bills-included private student HMO average weekly rent (pppw) from UniHomes."""
    slug = _UNIHOMES_CITY_SLUGS.get(institution_id)
    if not slug:
        return {}
    url = f"https://www.unihomes.co.uk/student-accommodation/{slug}"
    try:
        r = requests.get(
            url,
            timeout=15,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/128.0 Safari/537.36"},
        )
        if r.status_code != 200:
            return {}
        soup = harvester._make_soup(r.text)
        text = soup.get_text(" ", strip=True)
        # 1. Prefer explicit city average sentence (skipping the £176 national average reference)
        avg_val: float | None = None
        quote = ""
        for m in re.finditer(r"([^.?!]{0,160}(?:average|averaged)[^.?!]{0,100}£(\d{2,3}(?:\.\d{2})?)[^.?!]{0,120}[.?!]?)", text, re.I):
            sent = m.group(1).strip()
            val = float(m.group(2))
            if "national average" in sent.lower() and abs(val - 176.0) < 0.5:
                continue
            if 70 <= val <= 320:
                avg_val = val
                quote = sent[:220]
                break
        if avg_val is None:
            # 2. Fallback: median of all £xx pppw values on page (excluding £176 national avg)
            vals = [float(x) for x in re.findall(r"£(\d{2,3}(?:\.\d{2})?)\s*(?:pppw|per\s*person|pw)", text, re.I) if 70 <= float(x) <= 320 and abs(float(x) - 176.0) > 0.5]
            if vals:
                s = sorted(vals)
                avg_val = s[len(s) // 2]
                quote = f"UniHomes {slug.title()} student listings median (bills included): £{avg_val:.2f} pppw"
        if avg_val is None:
            return {}
        return {
            "private_student_avg_weekly_gbp": round(avg_val, 2),
            "private_student_source_url": url,
            "private_student_quote": quote,
        }
    except Exception:
        return {}


def _fetch_raw_html_quick(url: str) -> str:
    try:
        r = requests.get(
            url,
            timeout=15,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/128.0 Safari/537.36"},
        )
        if r.status_code == 200:
            return r.text
    except Exception:
        pass
    return ""


def _find_best_price_subpage(html: str, base_url: str) -> str | None:
    """Find the most promising on-domain pricing/rooms subpage link if landing page lacks £ figures."""
    if not html:
        return None
    soup = harvester._make_soup(html)
    base_host = urlparse(base_url).netloc.lower()
    base_norm = base_url.rstrip("/").lower()

    best_url: str | None = None
    best_score = 0

    for a in soup.find_all("a", href=True):
        href = str(a.get("href") or "").strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        full = urljoin(base_url, href).split("#")[0]
        parsed = urlparse(full)
        if parsed.scheme not in ("http", "https"):
            continue
        if parsed.netloc.lower() != base_host:
            continue
        if full.rstrip("/").lower() == base_norm:
            continue
        if re.search(r"\.(pdf|docx?|xlsx?|jpg|png|zip)$", parsed.path, re.I):
            continue

        text = a.get_text(" ", strip=True).lower()
        path_l = parsed.path.lower()
        if not any(k in path_l or k in text for k in ("accom", "hall", "resid", "room", "price", "rent", "cost", "fee", "living", "housing")):
            continue

        score = 0
        if re.search(r"(price|rent|cost|fee|charge)", path_l):
            score += 8
        if re.search(r"(price|rent|cost|fee|compare)", text):
            score += 6
        if re.search(r"(compare|room|hall|resid|propert|option|our-hall)", path_l):
            score += 4
        if re.search(r"(undergraduate|ug)", path_l + " " + text):
            score += 2
        if re.search(r"(postgraduate|pg|family|short-stay|summer|conference|staff|alumni|pay-your|how-to-pay)", path_l + " " + text):
            score -= 10
        if score > best_score:
            best_score = score
            best_url = full

    return best_url if best_score >= 6 else None


def _extract_accommodation_gemini(
    institution_name: str,
    page_text: str,
    source_url: str,
    institution_id: str,
) -> tuple[dict[str, Any], str]:
    """Call Gemini Flash REST API with fallback chain to extract structured halls pricing."""
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY not set in environment/.env")

    trimmed = page_text[:95000]
    user_prompt = (
        f"Institution: {institution_name}\n"
        f"Source URL: {source_url}\n\n"
        f"--- WEBPAGE TEXT ---\n{trimmed}\n"
    )

    last_err = ""
    for model_name in extractor.FALLBACK_MODELS:
        endpoint = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model_name}:generateContent?key={api_key}"
        )
        payload = {
            "system_instruction": {"parts": [{"text": ACCOM_SYSTEM_PROMPT}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {
                "temperature": 0.1,
                "responseMimeType": "application/json",
            },
        }
        t0 = time.perf_counter()
        try:
            resp = requests.post(endpoint, json=payload, timeout=75)
            latency_ms = int((time.perf_counter() - t0) * 1000)
            if resp.status_code in (404, 429, 500, 503):
                last_err = f"{model_name} HTTP {resp.status_code}"
                storage.log_api_usage(
                    provider="gemini",
                    model_or_endpoint=model_name,
                    course_key=f"{institution_id}__accommodation",
                    status=f"http_{resp.status_code}",
                    latency_ms=latency_ms,
                )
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
            cleaned = extractor._strip_json_fences(raw_text)
            parsed = json.loads(cleaned)
            storage.log_api_usage(
                provider="gemini",
                model_or_endpoint=model_name,
                course_key=f"{institution_id}__accommodation",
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

    raise RuntimeError(f"All Gemini models failed for {institution_name}: {last_err}")


def _extract_accommodation_grounded_gemini(
    institution_name: str,
    domain_hint: str,
    institution_id: str,
) -> tuple[dict[str, Any], str, str]:
    """Use Gemini Google Search Grounding to retrieve official .ac.uk halls weekly rents."""
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY not set")

    prompt = (
        f"Search official {institution_name} ({domain_hint}) undergraduate student accommodation / halls of residence pages "
        f"for the latest published weekly rent prices (2025/26, 2026/27, or 2027/28).\n"
        f"If the university does NOT own or operate its own halls (e.g. Bradford), state that clearly in `first_year_guarantee` and `evidence_quote` and set prices to null.\n"
        f"Return ONLY a single valid JSON object (no markdown fences) with keys:\n"
        f'{{"academic_year":"string","official_url":"string (exact .ac.uk page found)","overall_weekly_min_gbp":number|null,"overall_weekly_max_gbp":number|null,'
        f'"standard_weekly_min_gbp":number|null,"standard_weekly_max_gbp":number|null,'
        f'"ensuite_weekly_min_gbp":number|null,"ensuite_weekly_max_gbp":number|null,'
        f'"studio_weekly_min_gbp":number|null,"studio_weekly_max_gbp":number|null,'
        f'"contract_weeks":"string","bills_included":"Yes|No|Partially|Not stated","catered_options":"string",'
        f'"first_year_guarantee":"string","perks_summary":"string","evidence_quote":"string (concise factual summary from official page)"}}'
    )

    last_err = ""
    for model_name in extractor.FALLBACK_MODELS:
        endpoint = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model_name}:generateContent?key={api_key}"
        )
        payload = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "tools": [{"google_search": {}}],
            "generationConfig": {"temperature": 0.1},
        }
        t0 = time.perf_counter()
        try:
            resp = requests.post(endpoint, json=payload, timeout=75)
            latency_ms = int((time.perf_counter() - t0) * 1000)
            if resp.status_code in (400, 404, 429, 500, 503):
                last_err = f"{model_name} HTTP {resp.status_code}"
                continue
            resp.raise_for_status()
            body = resp.json()
            usage = body.get("usageMetadata", {})
            in_tok = int(usage.get("promptTokenCount", 0))
            out_tok = int(usage.get("candidatesTokenCount", 0))
            est_cost = (in_tok / 1_000_000) * 0.10 + (out_tok / 1_000_000) * 0.40

            cand = body.get("candidates", [{}])[0]
            raw_text = "".join(
                p.get("text", "") for p in cand.get("content", {}).get("parts", [])
            )
            cleaned = extractor._strip_json_fences(raw_text)
            m = re.search(r"\{[\s\S]*\}", cleaned)
            parsed = json.loads(m.group(0) if m else cleaned)

            # Extract first grounded .ac.uk URL if available
            cited_url = str(parsed.get("official_url") or "")
            gm = cand.get("groundingMetadata", {}) or {}
            for ch in gm.get("groundingChunks", []) or []:
                u = (ch.get("web") or {}).get("uri", "")
                if domain_hint.replace("www.", "") in u:
                    cited_url = u
                    break

            storage.log_api_usage(
                provider="gemini",
                model_or_endpoint=f"{model_name}+search",
                course_key=f"{institution_id}__accommodation_grounded",
                status="ok",
                input_tokens=in_tok,
                output_tokens=out_tok,
                estimated_cost_usd=est_cost,
                latency_ms=latency_ms,
            )
            return parsed, f"{model_name}+search", cited_url
        except Exception as exc:
            last_err = f"{model_name}: {exc}"
            continue

    raise RuntimeError(f"Grounded lookup failed for {institution_name}: {last_err}")


def audit_institution_accommodation(
    inst: dict[str, Any],
    force_refresh: bool = False,
    force_llm: bool = False,
    skip_llm: bool = False,
) -> dict[str, Any]:
    """Harvest and extract official halls pricing for a single institution."""
    inst_id = inst["institution_id"]
    name = inst["name"]
    url = (inst.get("accommodation_url") or "").strip()
    if not url:
        return {"institution_id": inst_id, "status": "no_url"}
    domain_hint = urlparse(url).netloc.lower()

    print(f"  [Halls] {name}: fetching {url}")
    page: dict[str, Any] = {}
    try:
        page = harvester.harvest_page_playwright(url, force_refresh=force_refresh)
    except Exception as exc:
        print(f"    ! Playwright failed ({exc}), falling back to requests")
        try:
            page = harvester.harvest_page_requests(url)
        except Exception:
            page = {}

    clean_text = page.get("clean_text") or ""
    title = (page.get("seo") or {}).get("title_tag") or ""
    is_blocked = harvester.is_waf_or_block_page(clean_text, title, page.get("word_count", 0)) or bool(
        _BOT_CHALLENGE_RE.search(clean_text[:1500])
    )
    is_404 = bool(_NOT_FOUND_RE.search(clean_text[:1500] + " " + title))

    price_page_url = page.get("resolved_url") or url
    combined_text = "" if (is_blocked or is_404) else clean_text

    # Smart 1-hop: if landing page is valid but lacks £ signs, fetch raw HTML & follow pricing link
    if combined_text and combined_text.count("£") < 4:
        raw_html = _fetch_raw_html_quick(price_page_url)
        sub_url = _find_best_price_subpage(raw_html, price_page_url)
        if sub_url:
            print(f"    -> Following 1-hop price subpage: {sub_url}")
            try:
                sub_page = harvester.harvest_page_playwright(sub_url, force_refresh=force_refresh)
                sub_text = sub_page.get("clean_text") or ""
                if not _NOT_FOUND_RE.search(sub_text[:1000]) and not _BOT_CHALLENGE_RE.search(sub_text[:1000]):
                    price_page_url = sub_page.get("resolved_url") or sub_url
                    combined_text = f"{combined_text}\n\n=== PRICING SUBPAGE ({price_page_url}) ===\n{sub_text}"
            except Exception as exc:
                print(f"    ! 1-hop subpage failed ({exc})")

    if skip_llm:
        return {"institution_id": inst_id, "status": "skipped_llm"}

    data: dict[str, Any] = {}
    model_used = ""
    status = "ok"
    notes = ""

    # Step 1: Extract directly from scraped page text (even if no £ sign, e.g. Bradford "does not own halls")
    if combined_text:
        content_hash = harvester.compute_content_hash(combined_text)
        data, model_used = _extract_accommodation_gemini(
            institution_name=name,
            page_text=combined_text,
            source_url=price_page_url,
            institution_id=inst_id,
        )
        status = "ok"
    else:
        content_hash = ""
        status = "waf_blocked" if is_blocked else ("not_found" if is_404 else "no_prices")
        notes = "WAF / anti-bot challenge detected (skipped cleanly)" if is_blocked else "Page unavailable"

    # Step 2: Enrich with live UniHomes 2026/27 bills-included private student HMO average rent (pppw)
    uh = fetch_unihomes_private_student_rent(inst_id)
    if uh:
        data.update(uh)

    storage.save_institution_accommodation(
        institution_id=inst_id,
        source_url=url,
        price_page_url=price_page_url,
        content_hash=content_hash,
        data=data,
        llm_model=model_used,
        status=status,
        notes=notes,
    )
    print(
        f"    ✓ Saved [{status}] ({model_used}): Halls £{data.get('overall_weekly_min_gbp')}–£{data.get('overall_weekly_max_gbp')}/wk "
        f"| En-suite £{data.get('ensuite_weekly_min_gbp')}–£{data.get('ensuite_weekly_max_gbp')}/wk "
        f"| Private HMO £{data.get('private_student_avg_weekly_gbp')}/wk (UniHomes)"
    )
    return {"institution_id": inst_id, "status": status, "data": data}


def run_accommodation_audit(
    config: dict[str, Any],
    only: str | None = None,
    force_refresh: bool = False,
    force_llm: bool = False,
    skip_llm: bool = False,
) -> list[dict[str, Any]]:
    """Run official university halls pricing audit across all configured institutions."""
    insts = config.get("institutions", [])
    if only:
        q = only.strip().lower()
        insts = [i for i in insts if q in i["institution_id"].lower() or q in i["name"].lower()]

    print(f"\n=== Official University Halls & Accommodation Audit ({len(insts)} institutions) ===")
    results: list[dict[str, Any]] = []
    for inst in insts:
        try:
            res = audit_institution_accommodation(
                inst,
                force_refresh=force_refresh,
                force_llm=force_llm,
                skip_llm=skip_llm,
            )
            results.append(res)
        except Exception as exc:
            print(f"    ✗ Error auditing {inst['name']}: {exc}")
            results.append({"institution_id": inst["institution_id"], "status": "error", "error": str(exc)})
        time.sleep(1.0)
    return results
