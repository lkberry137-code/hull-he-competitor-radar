"""
Whatuni Verified Student Reviews & WUSCA 2026 Harvester (Area 2: Institution Comparison).
Fetches public Schema.org AggregateRating (overall star rating + verified review count)
and 2026 Whatuni Student Choice Awards category ratings (Halls, City Life, Facilities,
Students' Union, Student Support, Career Prospects) for all 16 tracked universities.
Zero LLM cost, zero WAF bypasses — pure public HTML + JSON-LD extraction.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

import requests
from bs4 import BeautifulSoup

import storage

BASE_DIR = Path(__file__).resolve().parent

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept-Language": "en-GB,en;q=0.9",
}

# Verified Whatuni university profile slugs & numeric IDs (from Whatuni official sitemaps)
WHATUNI_PROFILES: dict[str, tuple[str, str]] = {
    "hull": ("university-of-hull", "3743"),
    "leeds-beckett": ("leeds-beckett-university", "5257"),
    "york-st-john": ("york-st-john-university", "5620"),
    "lincoln": ("university-of-lincoln", "3747"),
    "sheffield-hallam": ("sheffield-hallam-university", "7343"),
    "bradford": ("university-of-bradford", "3730"),
    "northumbria": ("northumbria-university-newcastle", "5363"),
    "teesside": ("teesside-university", "5626"),
    "york": ("university-of-york", "3773"),
    "leeds": ("university-of-leeds", "3745"),
    "sheffield": ("university-of-sheffield", "5236"),
    "ntu": ("nottingham-trent-university", "5490"),
    "portsmouth": ("university-of-portsmouth", "5326"),
    "coventry": ("coventry-university", "3507"),
    "dmu": ("de-montfort-university", "3516"),
    "salford": ("university-of-salford", "3761"),
}


def _extract_category_rating(lines: list[str], labels: list[str]) -> float | None:
    """Find a 0.0–5.0 star rating immediately following one of the category labels."""
    low_labels = [l.lower() for l in labels]
    for i, line in enumerate(lines):
        ll = line.lower().strip()
        if ll in low_labels:
            # Look ahead up to 4 lines for a X.X decimal rating (between 1.0 and 5.0)
            for j in range(i + 1, min(len(lines), i + 5)):
                m = re.match(r"^([1-5]\.\d)$", lines[j].strip())
                if m:
                    return float(m.group(1))
    return None


def harvest_whatuni_for_institution(inst_id: str) -> dict[str, Any]:
    if inst_id not in WHATUNI_PROFILES:
        return {"status": "unmapped"}
    slug, wu_id = WHATUNI_PROFILES[inst_id]
    profile_url = f"https://www.whatuni.com/university-profile/{slug}/{wu_id}/"
    reviews_url = f"https://www.whatuni.com/university-course-reviews/{slug}/{wu_id}/"

    rec: dict[str, Any] = {
        "whatuni_institution_id": wu_id,
        "profile_url": profile_url,
        "reviews_url": reviews_url,
        "overall_rating": None,
        "wusca_overall_rating": None,
        "review_count": None,
        "halls_rating": None,
        "city_life_rating": None,
        "facilities_rating": None,
        "su_rating": None,
        "student_support_rating": None,
        "career_prospects_rating": None,
        "status": "ok",
    }

    try:
        resp = requests.get(profile_url, headers=HEADERS, timeout=18)
        if resp.status_code != 200:
            rec["status"] = f"http_{resp.status_code}"
            return rec
        soup = BeautifulSoup(resp.text, "html.parser")
    except Exception as exc:
        rec["status"] = f"error:{str(exc)[:60]}"
        return rec

    # 1. Schema.org AggregateRating JSON-LD (most reliable overall rating + verified review count)
    for sc in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(sc.get_text() or "{}")
            agg = data.get("aggregateRating") if isinstance(data, dict) else None
            if isinstance(agg, dict):
                rv = agg.get("ratingValue")
                rc = agg.get("reviewCount")
                if rv is not None:
                    rec["overall_rating"] = round(float(rv), 2)
                if rc is not None:
                    rec["review_count"] = int(rc)
                break
        except Exception:
            continue

    # 2. Extract 2026 WUSCA category ratings from visible text lines
    lines = [l.strip() for l in soup.get_text("\n", strip=True).splitlines() if l.strip()]
    rec["wusca_overall_rating"] = _extract_category_rating(lines, ["overall rating"])
    rec["halls_rating"] = _extract_category_rating(lines, ["halls", "halls and student accommodation"])
    rec["city_life_rating"] = _extract_category_rating(lines, ["city life"])
    rec["facilities_rating"] = _extract_category_rating(lines, ["facilities rating", "facilities"])
    rec["su_rating"] = _extract_category_rating(lines, ["students' union", "students’ union"])
    rec["student_support_rating"] = _extract_category_rating(lines, ["student support"])
    rec["career_prospects_rating"] = _extract_category_rating(lines, ["career prospects", "job prospects"])

    # Fallback: if overall_rating was missing in JSON-LD, use WUSCA overall
    if rec["overall_rating"] is None and rec["wusca_overall_rating"] is not None:
        rec["overall_rating"] = rec["wusca_overall_rating"]

    return rec


def run_all() -> None:
    storage.init_db()
    cfg = json.loads((BASE_DIR / "config.json").read_text(encoding="utf-8"))
    storage.sync_config_to_db(cfg)
    insts = cfg.get("institutions", [])
    print(f"=== Harvesting Whatuni Verified Student Reviews ({len(insts)} universities) ===")
    for inst in insts:
        iid = inst["institution_id"]
        rec = harvest_whatuni_for_institution(iid)
        storage.save_whatuni_reviews(iid, rec)
        print(
            f"  {inst['name']:32s} | ★ {str(rec['overall_rating'] or '—'):>4s} "
            f"({str(rec['review_count'] or 0):>4s} reviews) | "
            f"Halls {rec['halls_rating'] or '—'} · City {rec['city_life_rating'] or '—'} · "
            f"Fac {rec['facilities_rating'] or '—'} · SU {rec['su_rating'] or '—'} · "
            f"Supp {rec['student_support_rating'] or '—'} · Car {rec['career_prospects_rating'] or '—'}"
        )
        time.sleep(0.4)

    storage.export_fabric_star_schema()
    storage.export_dashboard_json()
    print("Exported fact_whatuni_reviews to Fabric CSV & dashboard/data.json.")


if __name__ == "__main__":
    run_all()
