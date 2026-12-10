"""
Discover Uni Statutory Course Profile & Assessment Methods Ingester.

Fetches official course-level statutory records directly from discoveruni.gov.uk
(zero WAF, zero API key) plus follows each course's statutory ASSURL (Assessment
URL — including Programme Specification PDFs and live course pages decoded with
harvester's Universal Accordion & Hydration Decoder).

Strictly enforces data integrity:
- Detects Discover Uni homepage redirects (`load_error=true` / "Thinking about your
  uni choices?") as `discover_uni_status = "not_found"` rather than silent empty data.
- Never fabricates numeric % coursework / % exam / % practical splits — only records
  numeric percentages when explicitly published in a verified source.
- Explicitly sets `missing_flag = 1` and human-readable `missing_reason` whenever any
  `No Results Found` or WAF-block condition occurs.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests
from bs4 import BeautifulSoup

import harvester

BASE_DIR = Path(__file__).resolve().parent
CACHE_DIR = BASE_DIR / "cache" / "discover_uni"
LLM_CACHE_DIR = BASE_DIR / "cache" / "discover_uni_llm"
CACHE_TTL_SECONDS = 24 * 3600

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/125.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/pdf,*/*;q=0.8",
    "Accept-Language": "en-GB,en;q=0.9",
}

ASSESSMENT_FORMAT_CATALOG: list[tuple[str, str]] = [
    ("Written Exams", r"(?<!no\s)(?<!do\s)(?<!without\s)\b(?:written\s+exam(?:ination)?s?|unseen\s+exam(?:ination)?s?|formal\s+exam(?:ination)?s?|timed\s+exam(?:ination)?s?|seen\s+exam(?:ination)?s?|examinations?|exams?)\b"),
    ("Open-Book / Online Exams", r"\b(?:open[- ]book\s+exam|online\s+(?:exam|test)|multiple[- ]choice|mcq|time[- ]constrained\s+assessment|tca|in[- ]class\s+test)\b"),
    ("Coursework & Essays", r"\b(?:coursework|essays?|written\s+assignments?|critical\s+reviews?|literature\s+reviews?)\b"),
    ("Reports & Case Studies", r"\b(?:business\s+reports?|consultancy\s+reports?|reports?|case\s+stud(?:y|ies)|policy\s+briefs?|legal\s+opinions?|problem\s+questions?)\b"),
    ("Presentations & Pitches", r"\b(?:presentations?|pitches?|oral\s+assessments?|vivas?|posters?)\b"),
    ("Group / Team Projects", r"\b(?:group\s+(?:projects?|work|presentations?|assessments?)|team\s+(?:projects?|work))\b"),
    ("Live Client / Authentic Projects", r"\b(?:live\s+(?:projects?|briefs?|client)|authentic\s+(?:business|assessment)|real[- ]world\s+(?:projects?|briefs?|business)|consultancy\s+projects?|simulations?)\b"),
    ("Portfolios & Reflective Logs", r"\b(?:portfolios?|e[- ]?portfolios?|reflective\s+(?:logs?|journals?|essays?|diaries?)|blogs?|vlogs?|podcasts?)\b"),
    ("Mooting / Advocacy / Mock Trials", r"\b(?:mooting|moot\s+court|mock\s+trials?|advocacy|client\s+interviewing|negotiation|legal\s+advice\s+centre|law\s+clinic)\b"),
    ("Dissertation / Capstone Project", r"\b(?:dissertations?|capstone|independent\s+research\s+project|final[- ]year\s+project|honours\s+project)\b"),
]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean_text(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "")).strip()


def _safe_int(val: Any) -> int | None:
    if val is None:
        return None
    m = re.search(r"-?\d+", str(val).replace(",", ""))
    return int(m.group(0)) if m else None


def _safe_float(val: Any) -> float | None:
    if val is None:
        return None
    m = re.search(r"-?\d+(?:\.\d+)?", str(val).replace(",", ""))
    return float(m.group(0)) if m else None


def _cache_path(key: str, suffix: str = ".html", root: Path = CACHE_DIR) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]
    return root / f"{digest}{suffix}"


def _read_cache(path: Path, force_refresh: bool = False) -> bytes | None:
    if force_refresh or not path.exists():
        return None
    age = time.time() - path.stat().st_mtime
    if age > CACHE_TTL_SECONDS:
        return None
    try:
        return path.read_bytes()
    except Exception:
        return None


def _parse_gbp(text: str) -> int | None:
    m = re.search(r"£\s*([\d,]{4,7})", text or "")
    if not m:
        return None
    try:
        val = int(m.group(1).replace(",", ""))
        return val if 5000 <= val <= 250000 else None
    except ValueError:
        return None


def parse_discover_uni_course_html(html: str, url: str) -> dict[str, Any]:
    """
    Parse a live discoveruni.gov.uk course-details HTML page into a structured dict.
    Detects Discover Uni's silent homepage redirect (`Thinking about your uni choices?`
    or missing course heading) and returns `discover_uni_status = "not_found"`.
    """
    result: dict[str, Any] = {
        "discover_uni_url": url,
        "discover_uni_status": "ok",
        "course_title_official": "",
        "assurl": "",
        "lturl": "",
        "employurl": "",
        "accreditations_statutory": "",
        "nss_assessment_pct": None,
        "nss_teaching_pct": None,
        "entry_alevel_pct": None,
        "entry_other_he_pct": None,
        "entry_access_pct": None,
        "entry_foundation_pct": None,
        "entry_other_pct": None,
        "continuation_pct": None,
        "go_in_work_study_pct": None,
        "go_highly_skilled_pct": None,
        "go_useful_pct": None,
        "go_meaningful_pct": None,
        "go_future_pct": None,
        "salary_15m_gbp": None,
        "salary_3yr_gbp": None,
        "salary_5yr_gbp": None,
    }

    if not html or len(html) < 500:
        result["discover_uni_status"] = "not_found"
        return result

    soup = BeautifulSoup(html, "html.parser")
    h1 = soup.find("h1")
    h1_text = _clean_text(h1.get_text(" ", strip=True)) if h1 else ""
    lower_h1 = h1_text.lower()
    if (
        not h1_text
        or "thinking about your uni choices" in lower_h1
        or "page not found" in lower_h1
        or "find official student data" in lower_h1
    ):
        result["discover_uni_status"] = "not_found"
        return result

    result["course_title_official"] = h1_text

    # 1. Official statutory outbound links ("Information on the uni website")
    for a in soup.find_all("a", href=True):
        label = _clean_text(a.get_text(" ", strip=True)).lower()
        href = (a.get("href") or "").strip()
        if not href.startswith("http") or "discoveruni.gov.uk" in href.lower():
            continue
        if "how the course is assessed" in label and not result["assurl"]:
            result["assurl"] = href
        elif ("course page" in label or "learning and teaching" in label) and not result["lturl"]:
            result["lturl"] = href
        elif "employment information" in label and not result["employurl"]:
            result["employurl"] = href

    # 2. NSS Teaching & Assessment/Feedback positivity scores
    for heading_kw, field in [
        ("assessment and feedback", "nss_assessment_pct"),
        ("the teaching on my course", "nss_teaching_pct"),
    ]:
        h = soup.find(["h2", "h3"], string=lambda s, kw=heading_kw: bool(s and kw in s.lower()))
        if h and h.parent:
            sec_txt = _clean_text(h.parent.get_text(" ", strip=True))
            m = re.search(r"(\d{1,3})\s*%\s*(?:were positive)?", sec_txt)
            if m:
                val = int(m.group(1))
                if 0 <= val <= 100:
                    result[field] = val

    # 3. Structured discover-uni-chart attributes (entry quals, continuation, employment)
    chart_vals: dict[str, int] = {}
    for el in soup.select("[data-label][data-value]"):
        lbl = (el.get("data-label") or "").strip()
        val = _safe_int(el.get("data-value"))
        if lbl and val is not None and lbl not in chart_vals:
            chart_vals[lbl] = val

    if "entry-a_level" in chart_vals:
        result["entry_alevel_pct"] = chart_vals["entry-a_level"]
    if "entry-other_higher_qualifications" in chart_vals:
        result["entry_other_he_pct"] = chart_vals["entry-other_higher_qualifications"]
    if "entry-access_course" in chart_vals:
        result["entry_access_pct"] = chart_vals["entry-access_course"]
    if "entry-foundation_course" in chart_vals:
        result["entry_foundation_pct"] = chart_vals["entry-foundation_course"]

    other_keys = ["entry-degree", "entry-baccalaureate", "entry-no_qualifications", "entry-other"]
    if any(k in chart_vals for k in other_keys):
        result["entry_other_pct"] = sum(chart_vals.get(k, 0) for k in other_keys)

    if "after-one-year-still_on_course" in chart_vals or "after-one-year-completed_course" in chart_vals:
        cont = chart_vals.get("after-one-year-still_on_course", 0) + chart_vals.get(
            "after-one-year-completed_course", 0
        )
        result["continuation_pct"] = min(100, cont)

    emp_keys = [
        "employment-after-course-now_working",
        "employment-after-course-doing_further_study",
        "employment-after-course-study_and_working",
    ]
    if any(k in chart_vals for k in emp_keys):
        result["go_in_work_study_pct"] = min(100, sum(chart_vals.get(k, 0) for k in emp_keys))

    # 4. Highly skilled work & Graduate perceptions (Usefulness / Meaningfulness / Future)
    full_text = _clean_text(soup.get_text(" ", strip=True))
    m_hs = re.search(r"(\d{1,3})\s*%\s+In highly skilled work", full_text, re.I)
    if m_hs:
        result["go_highly_skilled_pct"] = int(m_hs.group(1))

    for kw, field in [
        ("Usefulness", "go_useful_pct"),
        ("Meaningfulness", "go_meaningful_pct"),
        ("Future", "go_future_pct"),
    ]:
        m_p = re.search(rf"(\d{{1,3}})\s*%\s+{kw}\b", full_text)
        if m_p:
            result[field] = int(m_p.group(1))

    # 5. Institution/Course-level Earnings (STRICTLY from the 'Median earnings' block before national benchmark)
    # Note: 'Earnings after the course' also appears in the top nav menu, so anchor on 'Median earnings'.
    earnings_block = ""
    m_earn = re.search(
        r"(?:Median earnings for all full-time|Earnings after the course\s+Median earnings)(.*?)(?:View for all full-time|Employment 15 months after the course|$)",
        full_text,
        re.I,
    )
    if m_earn:
        earnings_block = m_earn.group(1)
    else:
        # Fallback: take the LAST occurrence of 'Earnings after the course' (the actual section, not top nav)
        matches = list(re.finditer(r"Earnings after the course", full_text, re.I))
        if matches:
            tail = full_text[matches[-1].start() :]
            m_sub = re.search(r"(.*?)(?:View for all full-time|Employment 15 months after the course|$)", tail, re.I)
            if m_sub:
                earnings_block = m_sub.group(1)
    if earnings_block:
        for marker, field in [
            (r"After 15 months\s+(£\s*[\d,]{4,7})", "salary_15m_gbp"),
            (r"After 3 years\s+(£\s*[\d,]{4,7})", "salary_3yr_gbp"),
            (r"After 5 years\s+(£\s*[\d,]{4,7})", "salary_5yr_gbp"),
        ]:
            mm = re.search(marker, earnings_block, re.I)
            if mm:
                result[field] = _parse_gbp(mm.group(1))

    # 6. Statutory Professional Accreditations
    acc_h = soup.find(["h2", "h3"], string=lambda s: bool(s and "professional accreditation" in s.lower()))
    if acc_h:
        acc_box = acc_h.find_parent(["section", "div"])
        # Walk up if immediate parent only contains the heading
        if acc_box and len(acc_box.get_text(" ", strip=True)) < 80 and acc_box.parent:
            acc_box = acc_box.parent
        if acc_box:
            bodies: list[str] = []
            # Look for accreditation titles / body names inside the box
            for el in acc_box.find_all(["h3", "h4", "li", "p", "a"]):
                t = _clean_text(el.get_text(" ", strip=True))
                tl = t.lower()
                if not t or len(t) < 4 or len(t) > 180:
                    continue
                if any(
                    skip in tl
                    for skip in [
                        "what you need to know",
                        "read more about",
                        "a professionally accredited course",
                        "professional benchmarks",
                        "accredited by:",
                        "find out more",
                        "not required",
                        "recognised for",
                        "depending on",
                    ]
                ):
                    continue
                if el.name in ("h3", "h4") or (
                    el.name == "a" and "discoveruni.gov.uk" not in (el.get("href") or "").lower()
                ):
                    if t not in bodies:
                        bodies.append(t)
            if not bodies:
                # Fallback regex for "Accredited by <Body>"
                box_txt = _clean_text(acc_box.get_text(" ", strip=True))
                for m_acc in re.finditer(r"Accredited by\s+([A-Z][A-Za-z0-9 &()\-/,]{3,110}?)(?:\s+(?:Read|Visit|Students|For|Accredited|Depending|$))", box_txt):
                    b = m_acc.group(1).strip(" .;,:")
                    if b and b not in bodies:
                        bodies.append(b)
            if bodies:
                result["accreditations_statutory"] = "; ".join(bodies[:6])

    return result


def fetch_discover_uni_course(url: str, force_refresh: bool = False) -> dict[str, Any]:
    """Fetch and parse a live discoveruni.gov.uk course page with 24h local file cache."""
    if not url or not url.strip():
        return {
            "discover_uni_url": "",
            "discover_uni_status": "not_found",
            "course_title_official": "",
            "assurl": "",
            "lturl": "",
            "employurl": "",
            "accreditations_statutory": "",
            "nss_assessment_pct": None,
            "nss_teaching_pct": None,
            "entry_alevel_pct": None,
            "entry_other_he_pct": None,
            "entry_access_pct": None,
            "entry_foundation_pct": None,
            "entry_other_pct": None,
            "continuation_pct": None,
            "go_in_work_study_pct": None,
            "go_highly_skilled_pct": None,
            "go_useful_pct": None,
            "go_meaningful_pct": None,
            "go_future_pct": None,
            "salary_15m_gbp": None,
            "salary_3yr_gbp": None,
            "salary_5yr_gbp": None,
        }

    cpath = _cache_path(url, ".html")
    cached = _read_cache(cpath, force_refresh=force_refresh)
    if cached is not None:
        html = cached.decode("utf-8", errors="ignore")
        return parse_discover_uni_course_html(html, url)

    try:
        resp = requests.get(url, headers=DEFAULT_HEADERS, timeout=20, allow_redirects=True)
        final_url = resp.url or url
        if resp.status_code != 200 or "load_error=true" in final_url:
            rec = parse_discover_uni_course_html("", url)
            rec["discover_uni_status"] = "not_found"
            return rec
        html = resp.text
        cpath.write_bytes(html.encode("utf-8", errors="ignore"))
        return parse_discover_uni_course_html(html, url)
    except Exception:
        rec = parse_discover_uni_course_html("", url)
        rec["discover_uni_status"] = "error"
        return rec


def _extract_pdf_text(raw_bytes: bytes) -> str:
    """Extract clean text from a Programme Specification PDF using pypdf."""
    try:
        from pypdf import PdfReader  # type: ignore

        reader = PdfReader(io.BytesIO(raw_bytes))
        pages = []
        for p in reader.pages[:40]:
            try:
                pages.append(p.extract_text() or "")
            except Exception:
                continue
        return "\n".join(pages)
    except Exception:
        return ""


def _fetch_url_cached(url: str, force_refresh: bool = False) -> dict[str, Any]:
    """Fetch HTML or PDF from a course/ASSURL page with 24h cache and clean HTTP status reporting."""
    cpath = _cache_path(f"spec::{url}", ".bin")
    meta_path = _cache_path(f"spec::{url}", ".meta.json")
    cached_bytes = _read_cache(cpath, force_refresh=force_refresh)
    if cached_bytes is not None and meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            return {**meta, "content": cached_bytes}
        except Exception:
            pass

    try:
        resp = requests.get(url, headers=DEFAULT_HEADERS, timeout=22, allow_redirects=True)
        ct = (resp.headers.get("content-type") or "").lower()
        is_pdf = ("pdf" in ct) or url.lower().endswith(".pdf") or resp.content[:4] == b"%PDF"
        meta = {
            "url": url,
            "resolved_url": resp.url or url,
            "http_status": resp.status_code,
            "content_type": ct,
            "is_pdf": is_pdf,
            "error": "",
        }
        if resp.status_code == 200 and resp.content:
            cpath.write_bytes(resp.content)
            meta_path.write_text(json.dumps(meta), encoding="utf-8")
        return {**meta, "content": resp.content if resp.status_code == 200 else b""}
    except Exception as exc:
        return {
            "url": url,
            "resolved_url": url,
            "http_status": 0,
            "content_type": "",
            "is_pdf": False,
            "error": str(exc)[:180],
            "content": b"",
        }


def _extract_relevant_assessment_window(text: str, max_chars: int = 9000) -> str:
    """
    Pull focused assessment/teaching/study-hours passages out of a long course page or PDF.
    Scores passages by assessment-method density so genuine 'How you are assessed' /
    'Assessment methods' / 'no exams' / 'mooting' sections ALWAYS appear first and are
    never crowded out by navigation menus or long module descriptions.
    """
    if not text:
        return ""
    hidden_marker = "[HIDDEN / COLLAPSED ACCORDION CONTENT]"
    hidden_part = ""
    main_body = text
    if hidden_marker in text:
        idx = text.find(hidden_marker)
        main_body = text[:idx]
        hidden_part = text[idx + len(hidden_marker) :]

    strong_pat = re.compile(
        r"\b(how\s+you(?:'ll\s+be|\s+are|\s+will\s+be)\s+assessed|assessment\s+methods?|assessment\s+strategy|"
        r"you\s+(?:will\s+be|are)\s+assessed|assessed\s+(?:by|through|via|using)|"
        r"don['’]t\s+do\s+exams|no\s+(?:formal\s+|written\s+)?exams?|exam[- ]free|"
        r"coursework\s*\(\s*\d{1,3}\s*%\s*\)|practical\s*\(\s*\d{1,3}\s*%\s*\)|exam\s*\(\s*\d{1,3}\s*%\s*\)|"
        r"written\s+exam(?:ination)?s?|unseen\s+exam|open[- ]book\s+exam|timed\s+exam|"
        r"mock\s+trials?|mooting|advocacy|e[- ]?portfolios?|authentic\s+business\s+learning|"
        r"live\s+(?:projects?|briefs?)|dissertations?|formative\s+and\s+summative)\b",
        re.I,
    )
    med_pat = re.compile(
        r"\b(assess(?:ment|ed|ing)?|exam(?:ination)?s?|coursework|practical|portfolio|"
        r"presentation|essays?|reports?|case\s+stud(?:y|ies)|study\s+hours|contact\s+hours|"
        r"teaching\s+and\s+assessment|independent\s+study)\b",
        re.I,
    )

    scored_blocks: list[tuple[int, int, str]] = []
    seen: set[str] = set()
    seq = 0

    for is_hidden, chunk in ((True, hidden_part), (False, main_body)):
        if not chunk:
            continue
        lines = [ln.strip() for ln in chunk.splitlines() if ln.strip()]
        for idx, ln in enumerate(lines):
            strong_hits = len(strong_pat.findall(ln))
            med_hits = len(med_pat.findall(ln))
            if strong_hits == 0 and med_hits == 0:
                continue
            if is_hidden:
                block = ln
            else:
                start = max(0, idx - 1)
                end = min(len(lines), idx + 4)
                block = " ".join(lines[start:end])
            key = block[:120].lower()
            if key in seen:
                continue
            seen.add(key)
            # Re-score the full block
            score = (len(strong_pat.findall(block)) * 10) + len(med_pat.findall(block))
            if is_hidden and strong_hits > 0:
                score += 20
            if re.search(r"(?i)(don['’]t\s+do\s+exams|no\s+(?:formal\s+|written\s+)?exams?|exam[- ]free|real[- ]world\s+assessment)", block):
                score += 50
            # Penalise boilerplate nav/header blocks
            bl = block.lower()
            if "skip to main content" in bl or "cookie" in bl[:80]:
                score -= 5
            scored_blocks.append((score, seq, block))
            seq += 1

    # Sort by highest assessment relevance first, keeping original order on ties
    scored_blocks.sort(key=lambda t: (-t[0], t[1]))
    out_parts: list[str] = []
    total_len = 0
    for _score, _seq, blk in scored_blocks:
        if total_len + len(blk) + 1 > max_chars:
            if total_len == 0:
                out_parts.append(blk[:max_chars])
            break
        out_parts.append(blk)
        total_len += len(blk) + 1
    return "\n".join(out_parts)


def _extract_verified_numeric_pcts(text: str) -> tuple[int | None, int | None, int | None, str]:
    """
    Extract verified numeric % Coursework / % Exam / % Practical ONLY when explicitly
    stated as assessment weightings (never pass marks like '50% pass mark').
    Handles:
      - Per-module assessment tables (e.g. Sheffield Hallam's 'Coursework ( 80% ) , Practical ( 20% )')
      - Explicit programme-level splits (e.g. '70% coursework and 30% examination',
        'Coursework: 60%, Exams: 30%, Practical: 10%', '100% coursework').
    Returns (coursework_pct, exam_pct, practical_pct, detail_note).
    """
    if not text:
        return None, None, None, ""

    cw_vals: list[int] = []
    ex_vals: list[int] = []
    pr_vals: list[int] = []
    # Match "Coursework ( 100% )", "Coursework: 80%", "Written Exam (40%)", "Practical ( 20% )"
    for m in re.finditer(
        r"(?i)\b(coursework|written\s+exam(?:ination)?s?|exams?|practical)\s*(?:[:\-–]|\(\s*)\s*(\d{1,3})\s*%\s*\)?",
        text,
    ):
        kind = m.group(1).lower()
        val = int(m.group(2))
        if not (0 <= val <= 100):
            continue
        ctx = text[max(0, m.start() - 55) : min(len(text), m.end() + 55)].lower()
        if any(bad in ctx for bad in ["pass mark", "pass rate", "threshold", "minimum", "awarded at", "credit for", "nss", "satisfied", "positive about"]):
            continue
        if "coursework" in kind:
            cw_vals.append(val)
        elif "exam" in kind:
            ex_vals.append(val)
        elif "practical" in kind:
            pr_vals.append(val)

    # Also match "XX% coursework", "XX% written exam(ination)", "XX% practical"
    for m in re.finditer(
        r"(?i)(\d{1,3})\s*%\s+(coursework|written\s+exam(?:ination)?s?|exams?|practical\s*(?:assessments?|exams?)?)\b",
        text,
    ):
        val = int(m.group(1))
        kind = m.group(2).lower()
        if not (0 <= val <= 100):
            continue
        ctx = text[max(0, m.start() - 55) : min(len(text), m.end() + 55)].lower()
        if any(bad in ctx for bad in ["pass mark", "pass rate", "threshold", "minimum", "awarded at", "credit for", "nss", "satisfied", "or more exam"]):
            continue
        if "coursework" in kind:
            cw_vals.append(val)
        elif "exam" in kind:
            ex_vals.append(val)
        elif "practical" in kind:
            pr_vals.append(val)

    # Case 1: Multiple published module weightings (e.g. Sheffield Hallam 2027 module table)
    # Sum all module weightings -> exact weighted proportion across all published modules!
    total_hits = len(cw_vals) + len(ex_vals) + len(pr_vals)
    sum_cw = sum(cw_vals)
    sum_ex = sum(ex_vals)
    sum_pr = sum(pr_vals)
    grand_sum = sum_cw + sum_ex + sum_pr
    if total_hits >= 4 and grand_sum >= 300:
        cw = round(100.0 * sum_cw / grand_sum)
        ex = round(100.0 * sum_ex / grand_sum)
        pr = max(0, 100 - cw - ex) if sum_pr > 0 else 0
        if pr == 0 and (cw + ex) != 100:
            cw = 100 - ex
        n_est = max(1, round(grand_sum / 100.0))
        return cw, ex, pr, f"Averaged across ~{n_est} published module assessment weightings"

    # Case 2: Explicit "100% coursework" with no exams or practicals
    if re.search(r"(?i)\b100\s*%\s*coursework\b|\bcoursework\s*(?:[:\-]|\(\s*)\s*100\s*%", text) and not ex_vals and not pr_vals:
        return 100, 0, 0, "Explicit 100% coursework stated"

    # Case 3: Single clear programme-level split summing near 100%
    if cw_vals or ex_vals or pr_vals:
        c0 = cw_vals[0] if cw_vals else 0
        e0 = ex_vals[0] if ex_vals else 0
        p0 = pr_vals[0] if pr_vals else 0
        if 95 <= (c0 + e0 + p0) <= 105:
            return c0, e0, p0, "Explicit programme-level % weighting stated"

    return None, None, None, ""


def _detect_spec_cycle(text: str, url: str = "") -> str:
    """Detect academic entry cycle (e.g. '2027/28', '2026/27', '2025/26') from text or URL."""
    combined = f"{url}\n{text[:4000]}"
    for m in re.finditer(r"\b(202[5-8])[/\-](2[6-9])\b", combined):
        return f"{m.group(1)}/{m.group(2)}"
    for m in re.finditer(r"(?i)(?:entry|start|september|courses?)[/ =:?]+(202[5-8])\b", combined):
        yr = int(m.group(1))
        return f"{yr}/{str(yr + 1)[-2:]}"
    return ""


def _detect_assessment_formats(text: str) -> list[str]:
    if not text:
        return []
    found: list[str] = []
    for label, pat in ASSESSMENT_FORMAT_CATALOG:
        if re.search(pat, text, re.I):
            found.append(label)
    return found


def _classify_style_deterministic(
    text: str,
    cw_pct: int | None,
    ex_pct: int | None,
    pr_pct: int | None,
    formats: list[str],
) -> str:
    low = (text or "").lower()
    if not text or len(text.strip()) < 25:
        return "No Results Found"
    if re.search(
        r"(you don['’]t do exams at work|no\s+(?:formal\s+|written\s+)?exams?|exam[- ]free|zero\s+exams?|without\s+(?:traditional\s+)?exams?|100\s*%\s*coursework)",
        low,
    ):
        return "Exam-Free / Coursework & Applied"
    if cw_pct is not None and ex_pct is not None:
        if ex_pct == 0:
            return "Exam-Free / Coursework & Applied"
        if cw_pct + (pr_pct or 0) >= 65:
            return "Coursework-Led"
        if ex_pct >= 60:
            return "Exam-Heavy"
        return "Balanced"
    has_exam = "Written Exams" in formats or "Open-Book / Online Exams" in formats
    has_cw = any(
        f in formats
        for f in [
            "Coursework & Essays",
            "Reports & Case Studies",
            "Live Client / Authentic Projects",
            "Portfolios & Reflective Logs",
            "Presentations & Pitches",
        ]
    )
    if has_cw and not has_exam:
        return "Coursework-Led"
    if has_exam and has_cw:
        return "Balanced"
    if has_exam:
        return "Exam-Heavy"
    if formats:
        return "Coursework-Led"
    return "No Results Found"


def _summarize_assessment_with_gemini(
    course_title: str,
    inst_name: str,
    subject_area: str,
    evidence_text: str,
    source_url: str,
) -> dict[str, Any] | None:
    """
    Optional hash-cached Gemini extraction over verbatim fetched assessment text.
    Uses resilient model fallback chain (gemini-flash-lite-latest -> gemini-3.1-flash-lite).
    Strictly instructed NEVER to guess or fabricate numeric % splits.
    """
    api_key = (os.getenv("GEMINI_L3_KEY") or os.getenv("GEMINI_API_KEY") or "").strip()
    if not api_key or not evidence_text or len(evidence_text.strip()) < 60:
        return None

    primary = os.getenv("GEMINI_L3_MODEL", "gemini-flash-lite-latest").strip() or "gemini-flash-lite-latest"
    model_chain = []
    for m in [primary, "gemini-flash-lite-latest", "gemini-3.1-flash-lite", "gemini-3-flash-preview"]:
        if m and m not in model_chain:
            model_chain.append(m)

    content_hash = hashlib.sha256(f"v3|{course_title}|{evidence_text[:8000]}".encode("utf-8")).hexdigest()[:20]
    cache_file = _cache_path(content_hash, ".json", root=LLM_CACHE_DIR)
    if cache_file.exists():
        try:
            return json.loads(cache_file.read_text(encoding="utf-8"))
        except Exception:
            pass

    prompt = (
        f"You are analysing official UK university course & programme specification text for "
        f"{inst_name} — {course_title} ({subject_area}).\n"
        f"Source URL: {source_url}\n\n"
        "STRICT RULES:\n"
        "1. Rely ONLY on the verbatim text provided below. Never invent facts or percentages.\n"
        "2. Set coursework_pct, exam_pct, practical_pct to integers (0-100) ONLY if the text explicitly "
        "states numeric assessment weightings for the course/modules. If no numeric assessment split is "
        "explicitly published, set ALL THREE to null (do NOT guess!). Do NOT confuse pass marks (e.g. '50% pass') with weightings.\n"
        "3. Choose assessment_style from EXACTLY one of: "
        "'Exam-Free / Coursework & Applied', 'Coursework-Led', 'Balanced', 'Exam-Heavy', 'No Results Found'.\n"
        "4. If the text says no formal exams / exam-free / 'you don't do exams at work', choose 'Exam-Free / Coursework & Applied'.\n"
        "5. If the text contains NO real information about how the course is assessed, set assessment_style='No Results Found', "
        "assessment_formats='', assessment_summary='No Results Found'.\n"
        "6. Return ONLY valid JSON with keys:\n"
        "   assessment_style (string),\n"
        "   coursework_pct (int or null),\n"
        "   exam_pct (int or null),\n"
        "   practical_pct (int or null),\n"
        "   assessment_formats (comma-separated concise list of methods found, e.g. 'Live Business Projects, Reports, Presentations, Coursework'),\n"
        "   assessment_summary (concise 1-2 sentence factual summary grounded in the text, max 260 chars),\n"
        "   spec_cycle (string like '2027/28' or '2026/27' if explicitly stated, else '').\n\n"
        f"VERBATIM TEXT:\n{evidence_text[:8500]}"
    )

    for model in model_chain:
        t0 = time.time()
        try:
            endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
            resp = requests.post(
                endpoint,
                json={
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"temperature": 0.1, "responseMimeType": "application/json"},
                },
                timeout=30,
            )
            if resp.status_code != 200:
                continue
            data = resp.json()
            raw = data["candidates"][0]["content"]["parts"][0]["text"]
            parsed = json.loads(raw)
            um = data.get("usageMetadata") or {}
            in_tok = int(um.get("promptTokenCount") or 0)
            out_tok = int(um.get("candidatesTokenCount") or 0)
            parsed["_usage"] = {
                "model": model,
                "input_tokens": in_tok,
                "output_tokens": out_tok,
                "total_tokens": in_tok + out_tok,
                "estimated_cost_usd": round((in_tok / 1_000_000) * 0.075 + (out_tok / 1_000_000) * 0.30, 6),
                "latency_ms": int((time.time() - t0) * 1000),
            }
            cache_file.write_text(json.dumps(parsed, ensure_ascii=False), encoding="utf-8")
            return parsed
        except Exception:
            continue
    return None


GENERIC_BOILERPLATE_PATTERNS: list[str] = [
    r"\bdepending\s+on\s+your\s+course\s+subject\b",
    r"\bsome\s+(?:of\s+our\s+)?courses\s+(?:may|will)\b",
    r"\bmany\s+of\s+our\s+courses\s+(?:encourage|use|offer)\b",
    r"\bthis\s+might\s+(?:look\s+like|include)\b",
    r"\bthese\s+could\s+include\b",
    r"\bassessments?\s+will\s+depend\s+on\s+the\s+modules\s+(?:that\s+)?you\s+(?:take|choose)\b",
    r"\bvaries?\s+depending\s+on\s+the\s+modules\s+you\s+(?:choose|select|take)\b",
    r"\bstudy\s+hours\s+and\s+assessment\s*\(general\)\b",
    r"\bnon[- ]committal\s+university[- ]wide\s+template\b",
]


def is_generic_boilerplate_assessment(evidence_text: str, summary: str = "") -> tuple[bool, list[str]]:
    """
    Detect non-committal, university-wide boilerplate assessment copy (e.g. 'some of our courses may...',
    'depending on your course subject', 'this might include...') that makes no concrete promise
    specific to the course being audited.
    Returns (is_boilerplate, matched_phrases).
    """
    blob = f"{evidence_text or ''}\n{summary or ''}"
    if not blob.strip():
        return False, []

    hits: list[str] = []
    for pat in GENERIC_BOILERPLATE_PATTERNS:
        m = re.search(pat, blob, re.I)
        if m:
            phrase = _clean_text(m.group(0))
            if phrase not in hits:
                hits.append(phrase)

    if not hits:
        return False, []

    # If the page ALSO makes concrete course-specific commitments (e.g. Hull BM's Authentic Business
    # Learning / exam-free promise, Hull Law's mock trials/mooting/Legal Advice Centre, or explicit
    # programme-spec assessment details), do NOT downgrade it to boilerplate!
    has_course_specific_commitment = bool(
        re.search(
            r"(?i)(authentic\s+business\s+learning|don['’]t\s+do\s+exams|exam[- ]free|no\s+(?:formal\s+|written\s+)?exams?|"
            r"mock\s+trials?|mooting|legal\s+advice\s+centre|law\s+clinic|client\s+interviewing|"
            r"programme\s+specification|sqe|solicitors\s+qualifying|bar\s+standards)",
            blob,
        )
    )
    # Require >= 2 boilerplate hedging phrases (or explicit general-template marker) if no specific commitment
    if has_course_specific_commitment and len(hits) < 3:
        return False, hits
    if len(hits) >= 2 or any("general" in h.lower() or "non-committal" in h.lower() for h in hits):
        return True, hits
    return False, hits


def fetch_and_parse_assessment_profile(
    course: dict[str, Any],
    institution: dict[str, Any],
    existing_snapshot: dict[str, Any] | None = None,
    force_refresh: bool = False,
    skip_llm: bool = False,
    playwright_fallback: bool = False,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """
    Build a complete Discover Uni + Assessment Methods + Accordion + Missing-Flag record
    for a single course.
    Returns (record_dict, optional_gemini_usage_dict).
    """
    ck = course["course_key"]
    du_url = (course.get("discover_uni_url") or "").strip()
    du = fetch_discover_uni_course(du_url, force_refresh=force_refresh)

    course_url = (course.get("url") or "").strip()
    assurl = (du.get("assurl") or "").strip()

    accordion_types: list[str] = []
    hidden_snippets_recovered = 0
    evidence_chunks: list[str] = []
    assessment_source_type = "not_found"
    assessment_source_url = assurl or course_url
    waf_blocked = False
    site_maintenance = False
    http_notes: list[str] = []
    spec_cycle = ""

    # 1. Fetch primary course page with Universal Accordion & Hydration Decoder
    c_fetch = _fetch_url_cached(course_url, force_refresh=force_refresh)
    c_status = int(c_fetch.get("http_status") or 0)
    if c_status == 503:
        site_maintenance = True
        http_notes.append("Live course page returned HTTP 503 (site maintenance / temporarily unavailable)")
    elif c_status == 403:
        waf_blocked = True
        http_notes.append("Live course page returned HTTP 403 WAF")
    elif c_status == 200 and c_fetch.get("content"):
        if c_fetch.get("is_pdf"):
            pdf_txt = _extract_pdf_text(c_fetch["content"])
            if pdf_txt:
                evidence_chunks.append(_extract_relevant_assessment_window(pdf_txt))
                assessment_source_type = "programme_spec_pdf"
                assessment_source_url = c_fetch["resolved_url"]
                spec_cycle = spec_cycle or _detect_spec_cycle(pdf_txt, c_fetch["resolved_url"])
        else:
            html_str = c_fetch["content"].decode("utf-8", errors="ignore")
            parsed_sig = harvester.parse_html_signals(html_str, c_fetch["resolved_url"])
            accordion_types = parsed_sig.get("accordion_types") or []
            hidden_snippets_recovered = int(parsed_sig.get("hidden_snippets_count") or 0)
            win = _extract_relevant_assessment_window(parsed_sig.get("clean_text", ""))
            if win:
                evidence_chunks.append(win)
                assessment_source_type = (
                    "course_page_accordion" if hidden_snippets_recovered > 0 else "course_page_html"
                )
                assessment_source_url = c_fetch["resolved_url"]
            spec_cycle = spec_cycle or _detect_spec_cycle(parsed_sig.get("clean_text", ""), c_fetch["resolved_url"])

            # Special check for Sheffield Hallam / year-qualified module pages (e.g. /Full-time/2027)
            if "shu.ac.uk" in course_url.lower() and "/202" not in course_url:
                for yr_suffix in ("/2027", "/2026"):
                    yr_url = course_url.rstrip("/") + yr_suffix
                    yr_fetch = _fetch_url_cached(yr_url, force_refresh=force_refresh)
                    if yr_fetch.get("http_status") == 200 and yr_fetch.get("content"):
                        yr_html = yr_fetch["content"].decode("utf-8", errors="ignore")
                        yr_sig = harvester.parse_html_signals(yr_html, yr_url)
                        yr_win = _extract_relevant_assessment_window(yr_sig.get("clean_text", ""))
                        if yr_win:
                            evidence_chunks.insert(0, yr_win)
                            assessment_source_url = yr_url
                            spec_cycle = _detect_spec_cycle(yr_sig.get("clean_text", ""), yr_url) or f"{yr_suffix[1:]}/{str(int(yr_suffix[1:])+1)[-2:]}"
                        break
    elif c_status != 200:
        http_notes.append(f"Live course page HTTP {c_status or 'ERR'}")

    # 2. Follow statutory Discover Uni ASSURL if distinct from course_url (especially Programme Spec PDFs!)
    norm_course = course_url.split("#")[0].split("?")[0].rstrip("/").lower()
    norm_ass = assurl.split("#")[0].split("?")[0].rstrip("/").lower()
    if assurl and norm_ass != norm_course:
        a_fetch = _fetch_url_cached(assurl, force_refresh=force_refresh)
        a_status = int(a_fetch.get("http_status") or 0)
        if a_status == 200 and a_fetch.get("content"):
            if a_fetch.get("is_pdf"):
                pdf_txt = _extract_pdf_text(a_fetch["content"])
                if pdf_txt:
                    pdf_win = _extract_relevant_assessment_window(pdf_txt)
                    if pdf_win:
                        evidence_chunks.insert(0, pdf_win)
                        assessment_source_type = "programme_spec_pdf"
                        assessment_source_url = a_fetch["resolved_url"]
                    spec_cycle = _detect_spec_cycle(pdf_txt, a_fetch["resolved_url"]) or spec_cycle
            else:
                a_html = a_fetch["content"].decode("utf-8", errors="ignore")
                a_sig = harvester.parse_html_signals(a_html, a_fetch["resolved_url"])
                for at in a_sig.get("accordion_types") or []:
                    if at not in accordion_types:
                        accordion_types.append(at)
                hidden_snippets_recovered += int(a_sig.get("hidden_snippets_count") or 0)
                a_win = _extract_relevant_assessment_window(a_sig.get("clean_text", ""))
                if a_win:
                    evidence_chunks.append(a_win)
                    if assessment_source_type == "not_found":
                        assessment_source_type = (
                            "course_page_accordion" if hidden_snippets_recovered > 0 else "course_page_html"
                        )
                        assessment_source_url = a_fetch["resolved_url"]
                spec_cycle = spec_cycle or _detect_spec_cycle(a_sig.get("clean_text", ""), a_fetch["resolved_url"])
        elif a_status == 503:
            site_maintenance = True
            http_notes.append("Discover Uni ASSURL returned HTTP 503 (site maintenance)")
        elif a_status == 403:
            waf_blocked = True
            http_notes.append("Discover Uni ASSURL returned HTTP 403 WAF")

    # 2b. Optional standard Playwright browser pass when static HTTP was blocked or found no assessment section
    # Never attempts to solve/bypass CAPTCHAs or bot challenges — stops immediately if waf_blocked is True.
    if playwright_fallback and (not evidence_chunks or waf_blocked or site_maintenance):
        try:
            pw_res = harvester.harvest_page_playwright(course_url, force_refresh=force_refresh)
            pw_status = int(pw_res.get("http_status") or 0)
            pw_waf = bool(pw_res.get("waf_blocked")) or pw_status in (403, 503)
            if pw_status == 503:
                site_maintenance = True
                http_notes.append("Playwright also saw HTTP 503 (site maintenance)")
            elif pw_waf:
                waf_blocked = True
                http_notes.append(f"Playwright also hit WAF/bot gate (HTTP {pw_status})")
            elif pw_status == 200 and pw_res.get("clean_text"):
                for at in pw_res.get("accordion_types") or []:
                    if at not in accordion_types:
                        accordion_types.append(at)
                hidden_snippets_recovered += int(pw_res.get("hidden_snippets_count") or 0)
                pw_win = _extract_relevant_assessment_window(pw_res.get("clean_text", ""))
                if pw_win:
                    evidence_chunks.insert(0, pw_win)
                    assessment_source_type = "playwright_accordion"
                    assessment_source_url = pw_res.get("resolved_url") or course_url
                    waf_blocked = False
                    site_maintenance = False
                    http_notes = []
                spec_cycle = spec_cycle or _detect_spec_cycle(pw_res.get("clean_text", ""), assessment_source_url)
        except Exception as exc:
            http_notes.append(f"Playwright fallback error: {str(exc)[:100]}")

    # 3. Fallback to previously harvested Playwright snapshot if live fetch was WAF-blocked or empty
    snap_assess = _clean_text((existing_snapshot or {}).get("assessments") or "")
    snap_has_real_assess = bool(
        snap_assess
        and not snap_assess.lower().startswith("not stated")
        and not snap_assess.lower().startswith("skipped")
        and "no results found" not in snap_assess.lower()
    )
    if not evidence_chunks and snap_has_real_assess:
        evidence_chunks.append(snap_assess)
        assessment_source_type = "existing_snapshot_waf_fallback" if waf_blocked else "existing_snapshot"
        assessment_source_url = (existing_snapshot or {}).get("source_url") or course_url

    combined_evidence = "\n\n".join(c for c in evidence_chunks if c).strip()

    # 4. Extract verified numeric % splits + formats + style
    cw_pct, ex_pct, pr_pct, pct_note = _extract_verified_numeric_pcts(combined_evidence)
    formats = _detect_assessment_formats(combined_evidence)
    style = _classify_style_deterministic(combined_evidence, cw_pct, ex_pct, pr_pct, formats)
    summary = ""
    usage_event: dict[str, Any] | None = None

    if not skip_llm and combined_evidence:
        llm_res = _summarize_assessment_with_gemini(
            course_title=course.get("course_title", ""),
            inst_name=institution.get("name", ""),
            subject_area=course.get("subject_area", ""),
            evidence_text=combined_evidence,
            source_url=assessment_source_url,
        )
        if llm_res:
            usage_event = llm_res.get("_usage")
            llm_style = (llm_res.get("assessment_style") or "").strip()
            valid_styles = {
                "Exam-Free / Coursework & Applied",
                "Coursework-Led",
                "Balanced",
                "Exam-Heavy",
                "Non-Committal / Generic",
                "No Results Found",
            }
            if llm_style in valid_styles:
                style = llm_style
            llm_fmts = _clean_text(llm_res.get("assessment_formats") or "")
            if llm_fmts and llm_fmts.lower() != "no results found":
                formats = [x.strip() for x in llm_fmts.split(",") if x.strip()]
            llm_sum = _clean_text(llm_res.get("assessment_summary") or "")
            if llm_sum:
                summary = llm_sum[:320]
            if not spec_cycle and llm_res.get("spec_cycle"):
                spec_cycle = _clean_text(str(llm_res["spec_cycle"]))
            # Only accept LLM numeric % if deterministic didn't find one, all present sum near 100,
            # AND the summary does not qualify it as a single year only (e.g. "100% in the first year")
            single_year_only = bool(re.search(r"(?i)\b(?:in\s+the\s+first\s+year|in\s+year\s+1|first[- ]year\s+only)\b", llm_sum))
            if cw_pct is None and ex_pct is None and pr_pct is None and not single_year_only:
                lc = _safe_int(llm_res.get("coursework_pct"))
                le = _safe_int(llm_res.get("exam_pct"))
                lp = _safe_int(llm_res.get("practical_pct"))
                if any(v is not None for v in (lc, le, lp)):
                    tot = (lc or 0) + (le or 0) + (lp or 0)
                    if 95 <= tot <= 105:
                        cw_pct = lc or 0
                        ex_pct = le or 0
                        pr_pct = lp or 0

    # If static HTML had no assessment details (e.g. client-side JS tab) but our Playwright
    # snapshot previously captured real assessment methods, recover from that verified snapshot!
    if (style == "No Results Found" or not summary or summary.lower() == "no results found") and snap_has_real_assess:
        combined_evidence = snap_assess
        formats = _detect_assessment_formats(snap_assess)
        style = _classify_style_deterministic(snap_assess, cw_pct, ex_pct, pr_pct, formats)
        if style == "No Results Found":
            style = "Balanced" if "exam" in snap_assess.lower() else "Coursework-Led"
        summary = snap_assess[:320]
        assessment_source_type = "existing_snapshot_waf_fallback" if waf_blocked else "existing_snapshot"
        assessment_source_url = (existing_snapshot or {}).get("source_url") or course_url

    # 4b. Auditable Manual Browser Audit override from config.json (used when live automated fetch
    # is WAF-blocked or returned No Results Found, e.g. Portsmouth vertical-tabbed course page)
    manual_ov = course.get("manual_assessment_override") or {}
    manual_used = False
    if manual_ov and (style == "No Results Found" or not combined_evidence):
        manual_used = True
        style = manual_ov.get("assessment_style") or "Non-Committal / Generic"
        summary = manual_ov.get("assessment_summary") or ""
        ov_fmts = manual_ov.get("assessment_formats") or ""
        formats = [x.strip() for x in ov_fmts.split(",") if x.strip()] if ov_fmts else []
        spec_cycle = manual_ov.get("spec_cycle") or spec_cycle
        if manual_ov.get("coursework_pct") is not None:
            cw_pct = _safe_int(manual_ov.get("coursework_pct"))
            ex_pct = _safe_int(manual_ov.get("exam_pct")) or 0
            pr_pct = _safe_int(manual_ov.get("practical_pct")) or 0
        assessment_source_type = "manual_browser_audit"
        assessment_source_url = manual_ov.get("source_url") or course_url
        combined_evidence = summary
        if manual_ov.get("accordion_types"):
            accordion_types = [manual_ov["accordion_types"]]

    # Deterministic Exam-Free guard: if verbatim text explicitly states exam-free / no exams
    # or verified module weightings show 0% exams, keep "Exam-Free / Coursework & Applied"
    if style not in ("No Results Found", "Non-Committal / Generic") and (
        (ex_pct == 0 and cw_pct is not None)
        or re.search(
            r"(?i)(you don['’]t do exams at work|no\s+(?:formal\s+|written\s+)?exams?|exam[- ]free|zero\s+exams?|100\s*%\s*coursework)",
            combined_evidence,
        )
    ):
        style = "Exam-Free / Coursework & Applied"

    if not summary:
        if combined_evidence and style != "No Results Found":
            sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", combined_evidence) if len(s.strip()) > 25]
            summary = " ".join(sents[:2])[:280] if sents else combined_evidence[:260]
        else:
            summary = "No Results Found"

    # 4-Tier Assessment Evidence & Specificity Ladder:
    #   1. Verified % Split
    #   2. Course-Specific Qualitative
    #   3. Generic / Boilerplate Only
    #   4. No Results Found
    has_pct = any(v is not None for v in (cw_pct, ex_pct, pr_pct))
    is_boilerplate, bp_hits = is_generic_boilerplate_assessment(combined_evidence, summary)
    if manual_used and manual_ov.get("evidence_level"):
        evidence_level = manual_ov["evidence_level"]
    elif style == "No Results Found" or not combined_evidence:
        evidence_level = "No Results Found"
        assessment_source_type = "not_found"
    elif has_pct:
        evidence_level = "Verified % Split"
    elif is_boilerplate:
        evidence_level = "Generic / Boilerplate Only"
        style = "Non-Committal / Generic"
    else:
        evidence_level = "Course-Specific Qualitative"

    # 5. Explicit Missing-Data / Boilerplate / Maintenance / WAF Flags (ALWAYS transparent!)
    missing_reasons: list[str] = []
    if du["discover_uni_status"] != "ok":
        note = course.get("discover_uni_note") or "No live Discover Uni course record found"
        missing_reasons.append(f"Discover Uni: No Results Found ({note})")
    if evidence_level == "No Results Found":
        missing_reasons.append("Assessment Methods: No Results Found on course page or Discover Uni ASSURL")
    elif evidence_level == "Generic / Boilerplate Only":
        bp_note = f" ({'; '.join(bp_hits[:3])})" if bp_hits else ""
        ver_bit = f" [Manual browser audit {manual_ov.get('verified_date')}]" if manual_used and manual_ov.get("verified_date") else ""
        missing_reasons.append(
            f"Assessment Copy: Generic / Boilerplate Only — non-committal institutional template with no course-specific assessment promise{bp_note}{ver_bit}"
        )
    if site_maintenance:
        missing_reasons.append("; ".join(http_notes) or "Live site offline for maintenance (HTTP 503)")
    elif waf_blocked:
        missing_reasons.append("; ".join(http_notes) or "Live course site WAF-blocked (HTTP 403)")
    elif http_notes and evidence_level == "No Results Found":
        missing_reasons.extend(http_notes)

    missing_flag = 1 if missing_reasons else 0
    missing_reason = " | ".join(missing_reasons)

    if accordion_types:
        acc_str = ", ".join(accordion_types)
    elif site_maintenance:
        acc_str = "Site Maintenance (HTTP 503)"
    elif waf_blocked:
        acc_str = "WAF Blocked (HTTP 403)"
    else:
        acc_str = "None Detected"

    record = {
        "snapshot_date": _utc_now_iso(),
        "course_key": ck,
        "institution_id": course["institution_id"],
        "ukprn": str(institution.get("ukprn") or ""),
        "subject_area": course.get("subject_area", ""),
        "discover_uni_url": du["discover_uni_url"],
        "discover_uni_status": du["discover_uni_status"],
        "course_title_official": du["course_title_official"],
        "assurl": du["assurl"],
        "lturl": du["lturl"],
        "employurl": du["employurl"],
        "accreditations_statutory": du["accreditations_statutory"],
        "nss_assessment_pct": du["nss_assessment_pct"],
        "nss_teaching_pct": du["nss_teaching_pct"],
        "entry_alevel_pct": du["entry_alevel_pct"],
        "entry_other_he_pct": du["entry_other_he_pct"],
        "entry_access_pct": du["entry_access_pct"],
        "entry_foundation_pct": du["entry_foundation_pct"],
        "entry_other_pct": du["entry_other_pct"],
        "continuation_pct": du["continuation_pct"],
        "go_in_work_study_pct": du["go_in_work_study_pct"],
        "go_highly_skilled_pct": du["go_highly_skilled_pct"],
        "go_useful_pct": du["go_useful_pct"],
        "go_meaningful_pct": du["go_meaningful_pct"],
        "go_future_pct": du["go_future_pct"],
        "salary_15m_gbp": du["salary_15m_gbp"],
        "salary_3yr_gbp": du["salary_3yr_gbp"],
        "salary_5yr_gbp": du["salary_5yr_gbp"],
        "accordion_types": acc_str,
        "hidden_snippets_recovered": hidden_snippets_recovered,
        "assessment_style": style,
        "evidence_level": evidence_level,
        "coursework_pct": cw_pct,
        "exam_pct": ex_pct,
        "practical_pct": pr_pct,
        "assessment_formats": ", ".join(formats),
        "assessment_summary": summary,
        "spec_cycle": spec_cycle,
        "assessment_source_type": assessment_source_type,
        "assessment_source_url": assessment_source_url,
        "missing_flag": missing_flag,
        "missing_reason": missing_reason,
    }
    return record, usage_event
