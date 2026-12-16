"""
Phase 2: Open Data Enrichment Ingester for Hull HE Competitor Radar.

Workstreams covered:
- 2A: Graduate Outcomes & Continuation (Discover Uni / OfS CSV + optional grounded Gemini fallback)
- 2C: International Enrolment Share (HESA domicile CSV) & UKVI Quarterly Student Visa Trends (Home Office CSV)
- 2D (ONS): City Cost of Living — Official ONS Price Index of Private Rents (CSV or live ONS PIPR XLSX)
- 2D (OpenAlex): Live Research Momentum via free OpenAlex Works API (polite mailto UA + 24h cache)
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import time
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

import requests

import extractor

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
OPEN_DATA_CACHE_DIR = BASE_DIR / "cache" / "open_data"

DEFAULT_OUTCOMES_CSV = DATA_DIR / "discover_uni_outcomes.csv"
DEFAULT_HESA_CSV = DATA_DIR / "hesa_domicile.csv"
DEFAULT_UKVI_CSV = DATA_DIR / "ukvi_visas.csv"
DEFAULT_ONS_CSV = DATA_DIR / "ons_rents.csv"

ONS_PIPR_DATASET_DATA_URL = (
    "https://www.ons.gov.uk/economy/inflationandpriceindices/datasets/"
    "priceindexofprivaterentsukmonthlypricestatistics/data"
)
OPENALEX_WORKS_URL = "https://api.openalex.org/works"
OPENALEX_MAILTO_DEFAULT = "intel@hull.ac.uk"

# Subject matchers for Discover Uni / OfS Graduate Outcomes CSVs
OUTCOMES_SUBJECT_MATCHERS: dict[str, list[str]] = {
    "Business Management": [
        "business and management",
        "business management",
        "management studies",
        "business studies",
        "cah17-01-01",
        "cah17-01",
        "cah17",
    ],
    "Law": [
        "law",
        "law by area",
        "law by topic",
        "cah16-01-01",
        "cah16-01",
        "cah16",
    ],
    "Computer Science": [
        "computer science",
        "computing",
        "software engineering",
        "cah11-01-01",
        "cah11-01",
        "cah11",
    ],
    "Psychology": [
        "psychology",
        "psychology (non-specific)",
        "applied psychology",
        "cah04-01-01",
        "cah04-01",
        "cah04",
    ],
    "Nursing (Adult)": [
        "adult nursing",
        "nursing (adult)",
        "nursing and midwifery",
        "nursing",
        "cah02-04-02",
        "cah02-04",
        "cah02",
    ],
    "Criminology": [
        "criminology",
        "criminal justice",
        "cah15-01-02",
        "cah15-01",
        "cah15",
    ],
}

# OpenAlex field / concept filter per configured subject area
OPENALEX_SUBJECT_FILTERS: dict[str, str] = {
    "Business Management": "primary_topic.field.id:fields/14",
    "Law": "primary_topic.subfield.id:subfields/3308",
    "Computer Science": "primary_topic.field.id:fields/17",
    "Psychology": "primary_topic.field.id:fields/32",
    "Nursing (Adult)": "primary_topic.field.id:fields/29",
    "Criminology": "primary_topic.subfield.id:subfields/3312",
}

# Country alias normalisation for HESA / UKVI CSVs
COUNTRY_ALIASES: dict[str, str] = {
    "india": "India",
    "nigeria": "Nigeria",
    "china": "China",
    "china (prc)": "China",
    "people's republic of china": "China",
    "china, people's republic of": "China",
    "pakistan": "Pakistan",
    "ghana": "Ghana",
    "bangladesh": "Bangladesh",
}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _cache_path(cache_key: str, suffix: str = ".json") -> Path:
    OPEN_DATA_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(cache_key.encode("utf-8")).hexdigest()[:24]
    return OPEN_DATA_CACHE_DIR / f"{digest}{suffix}"


def _load_fresh_json_cache(cache_key: str, max_age_hours: float = 24.0) -> dict[str, Any] | None:
    p = _cache_path(cache_key, ".json")
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        ts = data.get("_cached_at")
        if not ts:
            return None
        cached_dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if datetime.now(timezone.utc) - cached_dt <= timedelta(hours=max_age_hours):
            return data
    except Exception:
        return None
    return None


def _save_json_cache(cache_key: str, payload: dict[str, Any]) -> None:
    p = _cache_path(cache_key, ".json")
    p.write_text(
        json.dumps({**payload, "_cached_at": _utc_now_iso()}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _clean_ukprn(raw: Any) -> str:
    digits = re.sub(r"\D+", "", str(raw or "").strip())
    return digits[:8] if len(digits) >= 8 else digits


def _parse_float(raw: Any) -> float | None:
    if raw is None:
        return None
    s = str(raw).strip().replace("%", "").replace("£", "").replace(",", "")
    if not s or s.lower() in ("n/a", "na", "null", "none", "[x]", "[z]", "[c]", "..", "-", "—", "suppressed"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _parse_int(raw: Any) -> int | None:
    f = _parse_float(raw)
    if f is None:
        return None
    return int(round(f))


def _norm_header_map(fieldnames: list[str] | None) -> dict[str, str]:
    """Map normalised lowercase alphanumeric header names back to exact CSV keys."""
    out: dict[str, str] = {}
    for fn in fieldnames or []:
        if not fn:
            continue
        norm = re.sub(r"[^a-z0-9]+", "_", fn.strip().lower()).strip("_")
        out[norm] = fn
    return out


def _pick_col(hmap: dict[str, str], candidates: list[str]) -> str | None:
    for cand in candidates:
        if cand in hmap:
            return hmap[cand]
    for cand in candidates:
        for k, orig in hmap.items():
            if cand in k:
                return orig
    return None


def _match_subject_area(raw_subj: str, raw_cah: str, subjects: list[str]) -> str | None:
    s_low = (raw_subj or "").strip().lower()
    c_low = (raw_cah or "").strip().lower()
    for subj in subjects:
        if s_low == subj.lower():
            return subj
        matchers = OUTCOMES_SUBJECT_MATCHERS.get(subj, [subj.lower()])
        for m in matchers:
            if c_low and (c_low == m or c_low.startswith(m)):
                return subj
            if s_low and (s_low == m or m in s_low):
                return subj
    return None


def _normalise_country(raw: str, allowed_markets: set[str]) -> str | None:
    s = (raw or "").strip()
    if not s:
        return None
    low = s.lower()
    canonical = COUNTRY_ALIASES.get(low)
    if canonical and canonical in allowed_markets:
        return canonical
    for m in allowed_markets:
        if low == m.lower():
            return m
    return None


def _iter_csv_rows(file_path: Path) -> tuple[list[str], Any]:
    """Return (fieldnames, row_iterator) for either a plain .csv or a .zip containing a .csv."""
    if file_path.suffix.lower() == ".zip":
        zf = zipfile.ZipFile(file_path, "r")
        csv_members = [n for n in zf.namelist() if n.lower().endswith(".csv") and not n.startswith("__MACOSX")]
        if not csv_members:
            zf.close()
            raise ValueError(f"No CSV file found inside ZIP archive {file_path}")
        raw_stream = zf.open(csv_members[0], "r")
        text_stream = io.TextIOWrapper(raw_stream, encoding="utf-8-sig", errors="replace", newline="")
        reader = csv.DictReader(text_stream)

        def _gen():
            try:
                for row in reader:
                    yield row
            finally:
                text_stream.close()
                zf.close()

        return list(reader.fieldnames or []), _gen()

    fh = file_path.open("r", encoding="utf-8-sig", errors="replace", newline="")
    reader = csv.DictReader(fh)

    def _gen_plain():
        try:
            for row in reader:
                yield row
        finally:
            fh.close()

    return list(reader.fieldnames or []), _gen_plain()


# =============================================================================
# Workstream 2A — Graduate Outcomes & Continuation (Discover Uni / OfS)
# =============================================================================


def load_discover_uni_outcomes_csv(
    csv_path: str | Path,
    config: dict[str, Any],
    subjects: list[str] | None = None,
) -> list[dict[str, Any]]:
    """
    Parse official Discover Uni / OfS Graduate Outcomes & Continuation CSV
    matching configured institutions on `ukprn` + `subject_area`.
    """
    path = Path(csv_path)
    if not path.exists():
        raise FileNotFoundError(f"Discover Uni outcomes CSV not found: {path}")

    target_subjects = subjects or ["Business Management", "Law"]
    ukprn_to_inst: dict[str, dict[str, Any]] = {}
    for inst in config.get("institutions", []):
        u = _clean_ukprn(inst.get("ukprn"))
        if u:
            ukprn_to_inst[u] = inst

    fieldnames, row_iter = _iter_csv_rows(path)
    hmap = _norm_header_map(fieldnames)

    col_ukprn = _pick_col(hmap, ["ukprn", "pubukprn", "provider_ukprn"])
    col_subj = _pick_col(hmap, ["subject_area", "subject", "cah_name", "cah_label", "sbj_name", "course_subject"])
    col_cah = _pick_col(hmap, ["cah_code", "cah", "sbj_code", "subject_code"])
    col_year = _pick_col(hmap, ["survey_year", "academic_year", "year", "cohort_year", "go_year"])
    col_sal = _pick_col(hmap, ["median_salary_15m_gbp", "median_salary", "med_salary", "salary_15m", "go_salary", "med"])
    col_hs = _pick_col(hmap, ["highly_skilled_pct", "highly_skilled", "go_high_skilled", "skilled_pct", "pro_man"])
    col_ws = _pick_col(hmap, ["in_work_or_study_pct", "in_work_or_study", "work_or_study_pct", "go_work_study", "workstudy"])
    col_cont = _pick_col(hmap, ["continuation_pct", "continuation", "cont_pct", "continue_pct"])
    col_comp = _pick_col(hmap, ["completion_pct", "completion", "comp_pct"])
    col_deg = _pick_col(hmap, ["first_or_21_pct", "first_21_pct", "good_honours_pct", "upper_class_pct", "first_or_upper_second"])
    col_src = _pick_col(hmap, ["data_source", "source"])
    col_url = _pick_col(hmap, ["source_url", "discover_uni_url", "url"])

    if not col_ukprn:
        raise ValueError(f"Could not locate UKPRN column in {path.name}; found headers: {fieldnames[:12]}")

    now = _utc_now_iso()
    records_by_key: dict[tuple[str, str], dict[str, Any]] = {}

    for row in row_iter:
        ukprn = _clean_ukprn(row.get(col_ukprn))
        inst = ukprn_to_inst.get(ukprn)
        if not inst:
            continue

        raw_subj = str(row.get(col_subj) or "") if col_subj else ""
        raw_cah = str(row.get(col_cah) or "") if col_cah else ""
        matched_subj = _match_subject_area(raw_subj, raw_cah, target_subjects)
        if not matched_subj:
            continue

        sal = _parse_int(row.get(col_sal)) if col_sal else None
        hs = _parse_float(row.get(col_hs)) if col_hs else None
        ws = _parse_float(row.get(col_ws)) if col_ws else None
        cont = _parse_float(row.get(col_cont)) if col_cont else None
        comp = _parse_float(row.get(col_comp)) if col_comp else None
        deg = _parse_float(row.get(col_deg)) if col_deg else None

        if all(v is None for v in (sal, hs, ws, cont, comp, deg)):
            continue

        def _round1(v: float | None) -> float | None:
            return round(v, 1) if v is not None else None

        survey_year = str(row.get(col_year) or "").strip() if col_year else ""
        src_url = str(row.get(col_url) or "").strip() if col_url else ""
        if not src_url:
            src_url = f"https://discoveruni.gov.uk/course-finder/results/?institutions={ukprn}"
        data_source = str(row.get(col_src) or "").strip() if col_src else ""
        if not data_source:
            data_source = "discover_uni_csv"

        key = (inst["institution_id"], matched_subj)
        existing = records_by_key.get(key)
        # Prefer newer survey year if multiple rows appear for the same institution x subject
        if existing and existing.get("survey_year", "") > survey_year:
            continue

        records_by_key[key] = {
            "snapshot_date": now,
            "institution_id": inst["institution_id"],
            "ukprn": ukprn,
            "subject_area": matched_subj,
            "survey_year": survey_year or "2023/24",
            "median_salary_15m_gbp": sal,
            "highly_skilled_pct": _round1(hs),
            "in_work_or_study_pct": _round1(ws),
            "continuation_pct": _round1(cont),
            "completion_pct": _round1(comp),
            "first_or_21_pct": _round1(deg),
            "data_source": data_source,
            "source_url": src_url,
        }

    return list(records_by_key.values())


def ingest_graduate_outcomes(
    config: dict[str, Any],
    csv_path: str | Path | None = None,
    subjects: list[str] | None = None,
    only_inst_ids: set[str] | None = None,
    skip_llm: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """
    Load Graduate Outcomes & Continuation from local CSV (explicit --outcomes-csv or
    data/discover_uni_outcomes.csv). When no local CSV is present, optionally run
    grounded Discover Uni Gemini fallback unless skip_llm=True.
    Returns (records, usage_events).
    """
    target_subjects = subjects or ["Business Management", "Law"]
    candidate_csv = Path(csv_path) if csv_path else DEFAULT_OUTCOMES_CSV

    if candidate_csv.exists():
        rows = load_discover_uni_outcomes_csv(candidate_csv, config, subjects=target_subjects)
        if only_inst_ids:
            rows = [r for r in rows if r["institution_id"].lower() in only_inst_ids]
        return rows, []

    if skip_llm:
        return [], []

    # Grounded Discover Uni fallback for configured institution x subject pairs
    inst_map = {i["institution_id"]: i for i in config.get("institutions", [])}
    pairs: list[tuple[str, str, str]] = []
    seen: set[tuple[str, str]] = set()
    for c in config.get("courses", []):
        iid = c["institution_id"]
        subj = c.get("subject_area", "")
        if subj not in target_subjects:
            continue
        if only_inst_ids and iid.lower() not in only_inst_ids:
            continue
        if (iid, subj) not in seen:
            seen.add((iid, subj))
            pairs.append((iid, subj, c.get("course_title", "")))

    records: list[dict[str, Any]] = []
    usage_events: list[dict[str, Any]] = []
    now = _utc_now_iso()

    for iid, subj, ctitle in pairs:
        inst = inst_map[iid]
        res = extractor.extract_graduate_outcomes_grounded_gemini(
            institution_name=inst["name"],
            subject_area=subj,
            ukprn=str(inst.get("ukprn") or ""),
            course_title=ctitle,
        )
        usage = res.get("_usage")
        if usage:
            usage_events.append({**usage, "course_key": f"{iid}:{subj}"})

        has_any = any(
            res.get(k) is not None
            for k in (
                "median_salary_15m_gbp",
                "highly_skilled_pct",
                "in_work_or_study_pct",
                "continuation_pct",
                "first_or_21_pct",
            )
        )
        if has_any:
            records.append(
                {
                    "snapshot_date": now,
                    "institution_id": iid,
                    "ukprn": str(inst.get("ukprn") or ""),
                    "subject_area": subj,
                    "survey_year": res.get("survey_year") or "",
                    "median_salary_15m_gbp": res.get("median_salary_15m_gbp"),
                    "highly_skilled_pct": res.get("highly_skilled_pct"),
                    "in_work_or_study_pct": res.get("in_work_or_study_pct"),
                    "continuation_pct": res.get("continuation_pct"),
                    "first_or_21_pct": res.get("first_or_21_pct"),
                    "data_source": "discover_uni_grounded",
                    "source_url": res.get("source_url") or "https://discoveruni.gov.uk/",
                }
            )
        time.sleep(0.5)

    return records, usage_events


# =============================================================================
# Workstream 2C — HESA Domicile Enrolments & Home Office UKVI Visa Trends
# =============================================================================


def load_hesa_domicile_csv(
    csv_path: str | Path,
    config: dict[str, Any],
) -> list[dict[str, Any]]:
    """
    Parse HESA provider-by-domicile enrolment CSV filtered to our 16 configured UKPRNs
    and 6 priority_intl_markets (India, Nigeria, China, Pakistan, Ghana, Bangladesh).
    Supports both tidy wide CSVs (ug_enrolments, pg_enrolments, total_enrolments) and
    HESA long-format exports (Level of study + Number).
    """
    path = Path(csv_path)
    if not path.exists():
        raise FileNotFoundError(f"HESA domicile CSV not found: {path}")

    ukprn_to_inst: dict[str, dict[str, Any]] = {
        _clean_ukprn(i.get("ukprn")): i
        for i in config.get("institutions", [])
        if _clean_ukprn(i.get("ukprn"))
    }
    allowed_markets = set(
        config.get("priority_intl_markets")
        or ["India", "Nigeria", "China", "Pakistan", "Ghana", "Bangladesh"]
    )

    # HESA downloads sometimes have metadata header lines before the true header row
    raw_lines = path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    header_idx = 0
    for idx, line in enumerate(raw_lines[:25]):
        low = line.lower()
        if "ukprn" in low and ("country" in low or "domicile" in low or "permanent" in low):
            header_idx = idx
            break

    reader = csv.DictReader(raw_lines[header_idx:])
    hmap = _norm_header_map(list(reader.fieldnames or []))

    col_ukprn = _pick_col(hmap, ["ukprn", "provider_ukprn"])
    col_year = _pick_col(hmap, ["academic_year", "year", "session"])
    col_country = _pick_col(
        hmap,
        ["country", "country_of_permanent_address", "domicile", "country_of_domicile", "nationality"],
    )
    col_ug = _pick_col(hmap, ["ug_enrolments", "undergraduate", "ug_count", "ug"])
    col_pg = _pick_col(hmap, ["pg_enrolments", "postgraduate", "pg_count", "pg"])
    col_total = _pick_col(hmap, ["total_enrolments", "total", "number", "enrolments", "headcount", "count"])
    col_level = _pick_col(hmap, ["level_of_study", "study_level", "level"])
    col_mode = _pick_col(hmap, ["mode_of_study", "mode"])
    col_marker = _pick_col(hmap, ["category_marker", "first_year_marker"])

    if not col_ukprn or not col_country:
        raise ValueError(f"HESA CSV missing required UKPRN/country columns; headers: {reader.fieldnames}")

    grouped: dict[tuple[str, str, str], dict[str, Any]] = {}
    now = _utc_now_iso()

    for row in reader:
        ukprn = _clean_ukprn(row.get(col_ukprn))
        inst = ukprn_to_inst.get(ukprn)
        if not inst:
            continue

        country = _normalise_country(str(row.get(col_country) or ""), allowed_markets)
        if not country:
            continue

        # In official HESA exports, filter to "All" mode / "All" first-year marker if present to avoid double-counting
        if col_mode:
            mv = str(row.get(col_mode) or "").strip().lower()
            if mv and mv not in ("all", "all modes", "total", "full-time and part-time"):
                continue
        if col_marker:
            mk = str(row.get(col_marker) or "").strip().lower()
            if mk and mk not in ("all", "total", "all students"):
                continue

        acad_year = str(row.get(col_year) or "2024/25").strip() if col_year else "2024/25"
        key = (inst["institution_id"], acad_year, country)
        rec = grouped.setdefault(
            key,
            {
                "snapshot_date": now,
                "institution_id": inst["institution_id"],
                "ukprn": ukprn,
                "academic_year": acad_year,
                "country": country,
                "ug_enrolments": 0,
                "pg_enrolments": 0,
                "total_enrolments": 0,
                "data_source": "hesa_csv",
            },
        )

        # Wide format (explicit UG / PG columns)
        if col_ug or col_pg:
            ug_v = _parse_int(row.get(col_ug)) if col_ug else None
            pg_v = _parse_int(row.get(col_pg)) if col_pg else None
            tot_v = _parse_int(row.get(col_total)) if col_total else None
            if ug_v is not None:
                rec["ug_enrolments"] = ug_v
            if pg_v is not None:
                rec["pg_enrolments"] = pg_v
            if tot_v is not None:
                rec["total_enrolments"] = tot_v
            else:
                rec["total_enrolments"] = rec["ug_enrolments"] + rec["pg_enrolments"]
        else:
            # Long format (Level of study + Number)
            val = _parse_int(row.get(col_total)) if col_total else None
            if val is None:
                continue
            lvl = str(row.get(col_level) or "all").strip().lower() if col_level else "all"
            if "undergraduate" in lvl or lvl in ("ug", "first degree", "all undergraduate"):
                rec["ug_enrolments"] += val
            elif "postgraduate" in lvl or lvl in ("pg", "pgt", "pgr", "all postgraduate"):
                rec["pg_enrolments"] += val
            elif lvl in ("all", "total", "all levels"):
                rec["total_enrolments"] = val

    out: list[dict[str, Any]] = []
    for rec in grouped.values():
        if rec["total_enrolments"] == 0 and (rec["ug_enrolments"] > 0 or rec["pg_enrolments"] > 0):
            rec["total_enrolments"] = rec["ug_enrolments"] + rec["pg_enrolments"]
        out.append(rec)

    out.sort(key=lambda r: (r["academic_year"], r["country"], r["institution_id"]))
    return out


def _normalise_quarter(raw_quarter: str, raw_year: str = "") -> tuple[str, tuple[int, int] | None]:
    """Normalise quarter labels like '2025 Q4', 'Q4 2025', '2025-Q4', or separate year+quarter -> ('2025 Q4', (2025, 4))."""
    q_str = (raw_quarter or "").strip()
    y_str = (raw_year or "").strip()

    m = re.search(r"(20\d{2})\s*[-_/]?\s*Q([1-4])", q_str, re.I)
    if m:
        yr, qn = int(m.group(1)), int(m.group(2))
        return f"{yr} Q{qn}", (yr, qn)

    m = re.search(r"Q([1-4])\s*[-_/]?\s*(20\d{2})", q_str, re.I)
    if m:
        qn, yr = int(m.group(1)), int(m.group(2))
        return f"{yr} Q{qn}", (yr, qn)

    if y_str:
        ym = re.search(r"(20\d{2})", y_str)
        qm = re.search(r"Q?([1-4])", q_str, re.I)
        if ym and qm:
            yr, qn = int(ym.group(1)), int(qm.group(1))
            return f"{yr} Q{qn}", (yr, qn)

    return q_str or y_str, None


def load_ukvi_visas_csv(
    csv_path: str | Path,
    config: dict[str, Any],
) -> list[dict[str, Any]]:
    """
    Parse Home Office UKVI quarterly student visa grants CSV for our 6 priority markets
    and compute YoY % change (same quarter previous year) when not already supplied.
    """
    path = Path(csv_path)
    if not path.exists():
        raise FileNotFoundError(f"UKVI visas CSV not found: {path}")

    allowed_markets = set(
        config.get("priority_intl_markets")
        or ["India", "Nigeria", "China", "Pakistan", "Ghana", "Bangladesh"]
    )
    fieldnames, row_iter = _iter_csv_rows(path)
    hmap = _norm_header_map(fieldnames)

    col_quarter = _pick_col(hmap, ["quarter", "time_period", "period", "year_quarter"])
    col_year = _pick_col(hmap, ["year"])
    col_country = _pick_col(hmap, ["country", "nationality", "country_of_nationality"])
    col_grants = _pick_col(
        hmap,
        ["student_visas_granted", "visas_granted", "grants", "visas", "decisions", "count"],
    )
    col_yoy = _pick_col(hmap, ["yoy_change_pct", "yoy_pct", "annual_change_pct", "yoy"])
    col_route = _pick_col(hmap, ["visa_type", "visa_type_group", "route", "applicant_type"])

    if not col_country or not col_grants or (not col_quarter and not col_year):
        raise ValueError(f"UKVI CSV missing required quarter/country/grants columns; headers: {fieldnames}")

    agg: dict[tuple[str, str], dict[str, Any]] = {}
    parsed_keys: dict[tuple[str, str], tuple[int, int] | None] = {}
    now = _utc_now_iso()

    for row in row_iter:
        country = _normalise_country(str(row.get(col_country) or ""), allowed_markets)
        if not country:
            continue

        # If a multi-route Home Office CSV is supplied, keep Sponsored Study / Student rows only
        if col_route:
            rv = str(row.get(col_route) or "").strip().lower()
            if rv and not any(k in rv for k in ("study", "student", "tier 4", "all")):
                continue

        grants = _parse_int(row.get(col_grants))
        if grants is None:
            continue

        q_label, q_tuple = _normalise_quarter(
            str(row.get(col_quarter) or "") if col_quarter else "",
            str(row.get(col_year) or "") if col_year else "",
        )
        if not q_label:
            continue

        supplied_yoy = _parse_float(row.get(col_yoy)) if col_yoy else None
        key = (q_label, country)
        if key not in agg:
            agg[key] = {
                "snapshot_date": now,
                "quarter": q_label,
                "country": country,
                "student_visas_granted": grants,
                "yoy_change_pct": round(supplied_yoy, 1) if supplied_yoy is not None else None,
                "data_source": "ukvi_csv",
            }
            parsed_keys[key] = q_tuple
        else:
            agg[key]["student_visas_granted"] += grants

    # Compute YoY % change from same quarter one year earlier whenever not pre-populated
    lookup_by_tuple: dict[tuple[int, int, str], int] = {}
    for key, rec in agg.items():
        qt = parsed_keys.get(key)
        if qt:
            lookup_by_tuple[(qt[0], qt[1], rec["country"])] = rec["student_visas_granted"]

    for key, rec in agg.items():
        if rec["yoy_change_pct"] is not None:
            continue
        qt = parsed_keys.get(key)
        if not qt:
            continue
        prev_grants = lookup_by_tuple.get((qt[0] - 1, qt[1], rec["country"]))
        if prev_grants and prev_grants > 0:
            rec["yoy_change_pct"] = round(
                ((rec["student_visas_granted"] - prev_grants) / prev_grants) * 100.0, 1
            )

    rows = list(agg.values())
    rows.sort(key=lambda r: (r["quarter"], r["country"]))
    return rows


# =============================================================================
# Workstream 2D (Part 1) — ONS City Cost of Living / Private Rents (PIPR)
# =============================================================================


def _excel_serial_to_ym(val: Any) -> str:
    """Convert Excel date serial (e.g. 46296) or date string to YYYY-MM."""
    s = str(val or "").strip()
    if not s:
        return ""
    if re.match(r"^20\d{2}[-/]\d{2}", s):
        return s[:7].replace("/", "-")
    # Match "Oct 2026" or "October 2026"
    for fmt in ("%b %Y", "%B %Y", "%b-%Y", "%Y %b"):
        try:
            dt = datetime.strptime(s, fmt)
            return dt.strftime("%Y-%m")
        except ValueError:
            pass
    try:
        serial = float(s)
        if 35000 <= serial <= 65000:
            base = datetime(1899, 12, 30)
            dt = base + timedelta(days=int(round(serial)))
            return dt.strftime("%Y-%m")
    except ValueError:
        pass
    return s


def _xlsx_col_idx(cell_ref: str) -> int:
    c = 0
    for ch in cell_ref:
        if ch.isalpha():
            c = c * 26 + (ord(ch.upper()) - 64)
        else:
            break
    return max(0, c - 1)


def _parse_ons_pipr_xlsx(
    xlsx_path: Path,
    target_codes: set[str],
) -> dict[str, dict[str, Any]]:
    """
    Stream official ONS PIPR monthly Excel workbook (Table 1) using Python stdlib only
    (zipfile + xml.etree.ElementTree), returning the latest row per ONS area code.
    """
    latest_by_code: dict[str, dict[str, Any]] = {}

    with zipfile.ZipFile(xlsx_path, "r") as zf:
        # 1. Load shared strings
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            with zf.open("xl/sharedStrings.xml") as ssf:
                for _, elem in ET.iterparse(ssf, events=("end",)):
                    if elem.tag.endswith("}si"):
                        shared_strings.append("".join(elem.itertext()))
                        elem.clear()

        # 2. Locate "Table 1" worksheet path via workbook.xml + rels
        ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
        wb = ET.fromstring(zf.read("xl/workbook.xml"))
        rels = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
        rel_map = {el.attrib["Id"]: el.attrib["Target"] for el in rels}
        r_attr = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"

        sheet_target = None
        for sh in wb.findall(".//m:sheet", ns):
            sname = (sh.attrib.get("name") or "").strip().lower()
            if sname == "table 1" or "table 1" in sname:
                sheet_target = rel_map.get(sh.attrib.get(r_attr, ""))
                break
        if not sheet_target:
            # Fallback to last worksheet
            all_sheets = wb.findall(".//m:sheet", ns)
            if all_sheets:
                sheet_target = rel_map.get(all_sheets[-1].attrib.get(r_attr, ""))
        if not sheet_target:
            raise ValueError(f"Could not locate Table 1 sheet in {xlsx_path.name}")

        sheet_zip_path = sheet_target if sheet_target.startswith("xl/") else f"xl/{sheet_target.lstrip('/')}"

        # 3. Stream worksheet rows
        header_map: dict[str, int] | None = None
        idx_time = idx_code = idx_rent = idx_one_bed = idx_yoy = None

        with zf.open(sheet_zip_path) as sf:
            for _, elem in ET.iterparse(sf, events=("end",)):
                if not elem.tag.endswith("}row"):
                    continue

                row_vals: dict[int, Any] = {}
                for cell in elem:
                    ref = cell.attrib.get("r", "")
                    ctype = cell.attrib.get("t", "")
                    val = None
                    for child in cell:
                        if child.tag.endswith("}v"):
                            val = child.text
                        elif child.tag.endswith("}is"):
                            val = "".join(child.itertext())
                    if ctype == "s" and val is not None:
                        try:
                            val = shared_strings[int(val)]
                        except (ValueError, IndexError):
                            pass
                    if ref:
                        row_vals[_xlsx_col_idx(ref)] = val
                elem.clear()

                if header_map is None:
                    # Detect header row containing 'Area code' and 'Rental price'
                    vals_low = {k: str(v or "").strip().lower() for k, v in row_vals.items()}
                    if any("area code" in v for v in vals_low.values()) and any(
                        "rental price" in v for v in vals_low.values()
                    ):
                        header_map = {
                            re.sub(r"[^a-z0-9]+", "_", v).strip("_"): k
                            for k, v in vals_low.items()
                            if v
                        }
                        idx_time = header_map.get("time_period", 0)
                        idx_code = header_map.get("area_code", 1)
                        idx_rent = header_map.get("rental_price")
                        idx_one_bed = header_map.get("rental_price_one_bed")
                        idx_yoy = header_map.get("annual_change")
                    continue

                code = str(row_vals.get(idx_code, "") or "").strip()
                if code not in target_codes:
                    continue

                period = _excel_serial_to_ym(row_vals.get(idx_time))
                rent = _parse_int(row_vals.get(idx_rent)) if idx_rent is not None else None
                one_bed = _parse_int(row_vals.get(idx_one_bed)) if idx_one_bed is not None else None
                yoy = _parse_float(row_vals.get(idx_yoy)) if idx_yoy is not None else None

                if rent is None and one_bed is None:
                    continue

                prev = latest_by_code.get(code)
                if prev is None or period >= prev["reference_period"]:
                    latest_by_code[code] = {
                        "reference_period": period,
                        "median_monthly_rent_gbp": rent,
                        "one_bed_rent_gbp": one_bed,
                        "rent_yoy_pct": round(yoy, 1) if yoy is not None else None,
                    }

    return latest_by_code


def _rank_affordability(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Compute affordability_rank_in_cohort (1 = cheapest monthly rent; shared cities share rank)."""
    scored = [r for r in records if r.get("median_monthly_rent_gbp") is not None]
    unique_rents = sorted({int(r["median_monthly_rent_gbp"]) for r in scored})
    rent_to_rank: dict[int, int] = {}
    # Standard competition ranking across institutions
    ordered = sorted(scored, key=lambda r: int(r["median_monthly_rent_gbp"]))
    for pos, r in enumerate(ordered, start=1):
        val = int(r["median_monthly_rent_gbp"])
        if val not in rent_to_rank:
            rent_to_rank[val] = pos
    for r in records:
        val = r.get("median_monthly_rent_gbp")
        r["affordability_rank_in_cohort"] = rent_to_rank.get(int(val)) if val is not None else None
    return records


def load_ons_rents_file(
    file_path: str | Path,
    config: dict[str, Any],
    data_source: str = "ons_pipr_csv",
) -> list[dict[str, Any]]:
    """
    Parse ONS Private Rental Market / PIPR data from a local .csv or official .xlsx
    keyed by each institution's verified `ons_area_code`.
    """
    path = Path(file_path)
    if not path.exists():
        raise FileNotFoundError(f"ONS rents file not found: {path}")

    insts = config.get("institutions", [])
    target_codes = {str(i.get("ons_area_code") or "").strip() for i in insts if i.get("ons_area_code")}

    if path.suffix.lower() == ".xlsx":
        by_code = _parse_ons_pipr_xlsx(path, target_codes)
        if data_source == "ons_pipr_csv":
            data_source = "ons_pipr_xlsx"
    else:
        fieldnames, row_iter = _iter_csv_rows(path)
        hmap = _norm_header_map(fieldnames)
        col_code = _pick_col(hmap, ["ons_area_code", "area_code", "lad_code", "geography_code", "la_code"])
        col_period = _pick_col(hmap, ["reference_period", "time_period", "period", "month", "date"])
        col_rent = _pick_col(
            hmap,
            ["median_monthly_rent_gbp", "rental_price", "average_rent", "median_rent", "monthly_rent"],
        )
        col_one_bed = _pick_col(
            hmap,
            ["one_bed_rent_gbp", "rental_price_one_bed", "one_bed_rent", "1_bed_rent"],
        )
        col_yoy = _pick_col(hmap, ["rent_yoy_pct", "annual_change", "yoy_pct", "annual_change_pct"])

        if not col_code or not col_rent:
            raise ValueError(f"ONS CSV missing area_code / rental_price columns; headers: {fieldnames}")

        by_code = {}
        for row in row_iter:
            code = str(row.get(col_code) or "").strip()
            if code not in target_codes:
                continue
            period = _excel_serial_to_ym(row.get(col_period)) if col_period else ""
            rent = _parse_int(row.get(col_rent))
            one_bed = _parse_int(row.get(col_one_bed)) if col_one_bed else None
            yoy = _parse_float(row.get(col_yoy)) if col_yoy else None
            if rent is None and one_bed is None:
                continue
            prev = by_code.get(code)
            if prev is None or period >= prev["reference_period"]:
                by_code[code] = {
                    "reference_period": period or "2026",
                    "median_monthly_rent_gbp": rent,
                    "one_bed_rent_gbp": one_bed,
                    "rent_yoy_pct": round(yoy, 1) if yoy is not None else None,
                }

    now = _utc_now_iso()
    records: list[dict[str, Any]] = []
    for inst in insts:
        code = str(inst.get("ons_area_code") or "").strip()
        metrics = by_code.get(code)
        if not metrics:
            continue
        records.append(
            {
                "snapshot_date": now,
                "institution_id": inst["institution_id"],
                "city": inst.get("city") or "",
                "ons_area_code": code,
                "reference_period": metrics["reference_period"],
                "median_monthly_rent_gbp": metrics["median_monthly_rent_gbp"],
                "one_bed_rent_gbp": metrics["one_bed_rent_gbp"],
                "rent_yoy_pct": metrics["rent_yoy_pct"],
                "affordability_rank_in_cohort": None,
                "data_source": data_source,
            }
        )

    return _rank_affordability(records)


def fetch_ons_rents_live(
    config: dict[str, Any],
    force_refresh: bool = False,
    timeout: int = 35,
) -> list[dict[str, Any]]:
    """
    Live ONS open-data fallback: dynamically discovers the latest official ONS PIPR
    monthly dataset release, caches the workbook locally for 24h, and extracts rents
    for all configured local authority codes.
    """
    cache_key = "ons_pipr_latest_records"
    if not force_refresh:
        cached = _load_fresh_json_cache(cache_key, max_age_hours=24.0)
        if cached and cached.get("records"):
            return cached["records"]

    headers = {"User-Agent": "hull-he-competitor-radar/2.0 (UK HE open-data research)"}
    meta_resp = requests.get(ONS_PIPR_DATASET_DATA_URL, headers=headers, timeout=timeout)
    meta_resp.raise_for_status()
    datasets = (meta_resp.json() or {}).get("datasets") or []
    if not datasets:
        raise RuntimeError("ONS PIPR dataset metadata returned no editions")

    latest_uri = datasets[0]["uri"]
    ed_resp = requests.get(f"https://www.ons.gov.uk{latest_uri}/data", headers=headers, timeout=timeout)
    ed_resp.raise_for_status()
    downloads = (ed_resp.json() or {}).get("downloads") or []
    xlsx_file = next((d["file"] for d in downloads if str(d.get("file", "")).lower().endswith(".xlsx")), None)
    if not xlsx_file:
        raise RuntimeError("ONS PIPR latest edition had no .xlsx download")

    dl_url = f"https://www.ons.gov.uk/file?uri={latest_uri}/{xlsx_file}"
    wb_path = _cache_path(f"ons_pipr_wb::{latest_uri}::{xlsx_file}", suffix=".xlsx")
    if force_refresh or not wb_path.exists():
        dl_resp = requests.get(dl_url, headers=headers, timeout=max(timeout, 45))
        dl_resp.raise_for_status()
        wb_path.write_bytes(dl_resp.content)

    records = load_ons_rents_file(wb_path, config, data_source="ons_pipr_live")
    if records:
        _save_json_cache(cache_key, {"records": records, "source_uri": dl_url})
    return records


# =============================================================================
# Workstream 2D (Part 2) — Live Research Momentum (OpenAlex Free API)
# =============================================================================


def _openalex_headers() -> dict[str, str]:
    mailto = os.getenv("OPENALEX_MAILTO", OPENALEX_MAILTO_DEFAULT).strip() or OPENALEX_MAILTO_DEFAULT
    headers = {
        "User-Agent": f"hull-he-competitor-radar/2.0 (mailto:{mailto})",
        "Accept": "application/json",
    }
    api_key = os.getenv("OPENALEX_API_KEY", "").strip()
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    return headers


def fetch_openalex_research_metrics(
    institution: dict[str, Any],
    subject_area: str,
    window_years: int = 3,
    force_refresh: bool = False,
    timeout: int = 20,
) -> dict[str, Any]:
    """
    Query the free OpenAlex Works API for an institution x subject over the trailing
    `window_years` (default 3 years), using polite mailto User-Agent and 24h local cache.
    """
    inst_id = institution["institution_id"]
    ror_id = str(institution.get("ror_id") or "").strip()
    now_dt = datetime.now(timezone.utc)
    from_year = now_dt.year - window_years
    from_date = f"{from_year}-01-01"

    cache_key = f"openalex::{inst_id}::{subject_area.lower()}::{window_years}::{from_year}"
    if not force_refresh:
        cached = _load_fresh_json_cache(cache_key, max_age_hours=24.0)
        if cached and cached.get("record"):
            return {**cached["record"], "from_cache": True, "status": "ok"}

    subj_filter = OPENALEX_SUBJECT_FILTERS.get(subject_area)
    if not subj_filter:
        subj_filter = f"default.search:{subject_area}"

    if not ror_id:
        return {
            "status": "skipped_no_ror",
            "note": f"Missing ror_id for {inst_id}",
            "record": None,
        }

    base_filter = f"authorships.institutions.ror:{ror_id},{subj_filter},from_publication_date:{from_date}"
    oa_web_url = f"https://openalex.org/works?filter={quote(base_filter, safe=':,/-')}"
    headers = _openalex_headers()
    mailto = os.getenv("OPENALEX_MAILTO", OPENALEX_MAILTO_DEFAULT).strip() or OPENALEX_MAILTO_DEFAULT

    def _oa_get(params: dict[str, Any]) -> requests.Response:
        resp = requests.get(OPENALEX_WORKS_URL, params=params, headers=headers, timeout=timeout)
        if resp.status_code == 429:
            time.sleep(2.5)
            resp = requests.get(OPENALEX_WORKS_URL, params=params, headers=headers, timeout=timeout)
        return resp

    # 1. Fetch top-cited works sample + total works_count
    try:
        r_works = _oa_get(
            {
                "filter": base_filter,
                "per-page": 100,
                "sort": "cited_by_count:desc",
                "select": "id,cited_by_count,open_access,primary_topic",
                "mailto": mailto,
            }
        )
        if r_works.status_code == 429:
            return {"status": "rate_limited", "note": "OpenAlex rate limit (set OPENALEX_API_KEY for higher quota)", "record": None}
        if r_works.status_code != 200:
            return {"status": f"http_{r_works.status_code}", "note": r_works.text[:160], "record": None}
        works_payload = r_works.json() or {}
    except Exception as exc:
        return {"status": "error", "note": str(exc)[:140], "record": None}

    meta = works_payload.get("meta") or {}
    works_count = int(meta.get("count") or 0)
    results = works_payload.get("results") or []

    # 2. Fetch exact OA breakdown + top topics via group_by (lightweight single-call aggregations)
    oa_pct: float | None = None
    top_topics: list[str] = []
    try:
        time.sleep(0.25)
        r_oa = _oa_get({"filter": base_filter, "group_by": "open_access.is_oa", "mailto": mailto})
        if r_oa.status_code == 200:
            gb = (r_oa.json() or {}).get("group_by") or []
            oa_true = sum(int(g.get("count") or 0) for g in gb if str(g.get("key", "")).lower() in ("true", "1"))
            oa_total = sum(int(g.get("count") or 0) for g in gb)
            if oa_total > 0:
                oa_pct = round((oa_true / oa_total) * 100.0, 1)
    except Exception:
        pass

    try:
        r_top = requests.get(
            OPENALEX_WORKS_URL,
            params={"filter": base_filter, "group_by": "primary_topic.id", "per-page": 5, "mailto": mailto},
            headers=headers,
            timeout=timeout,
        )
        if r_top.status_code == 200:
            gb_t = (r_top.json() or {}).get("group_by") or []
            for g in gb_t[:4]:
                nm = str(g.get("key_display_name") or "").strip()
                if nm:
                    top_topics.append(nm)
    except Exception:
        pass

    # Fallback calculations from top-100 works sample if group_by was throttled
    cited_sum = sum(int(w.get("cited_by_count") or 0) for w in results)
    if oa_pct is None and results:
        oa_sample_true = sum(1 for w in results if (w.get("open_access") or {}).get("is_oa"))
        oa_pct = round((oa_sample_true / len(results)) * 100.0, 1)
    if not top_topics and results:
        topic_counts: dict[str, int] = {}
        for w in results:
            tn = str((w.get("primary_topic") or {}).get("display_name") or "").strip()
            if tn:
                topic_counts[tn] = topic_counts.get(tn, 0) + 1
        top_topics = [k for k, _ in sorted(topic_counts.items(), key=lambda kv: kv[1], reverse=True)[:4]]

    denom = works_count if works_count > 0 else len(results)
    cites_per_work = round(cited_sum / denom, 2) if denom > 0 else 0.0

    record = {
        "snapshot_date": _utc_now_iso(),
        "institution_id": inst_id,
        "subject_area": subject_area,
        "window_years": int(window_years),
        "works_count_3yr": works_count,
        "cited_by_count_3yr": cited_sum,
        "citations_per_work": cites_per_work,
        "open_access_pct": oa_pct,
        "top_research_topics": "; ".join(top_topics),
        "openalex_url": oa_web_url,
    }
    _save_json_cache(cache_key, {"record": record})
    return {**record, "from_cache": False, "status": "ok"}
