"""
Layer 3 (Beta): HE Applicant Sentiment & NSS Harvester.
- Reddit r/UniUK public JSON search + top comments (24h local file cache)
- The Student Room (TSR) search with graceful Cloudflare/WAF skip
- Official Office for Students (OfS) / Discover Uni NSS CSV loader (joined on UKPRN)
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import time
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

import requests
from bs4 import BeautifulSoup

import harvester

BASE_DIR = Path(__file__).resolve().parent
SENTIMENT_CACHE_DIR = BASE_DIR / "cache" / "sentiment"

REDDIT_USER_AGENT = "python:hull-he-competitor-radar:v1.0 (UK HE competitive intelligence research)"
TSR_USER_AGENT = harvester.USER_AGENT

_REDDIT_OAUTH_CACHE: dict[str, Any] = {"token": None, "expires_at": 0.0}


def _get_reddit_oauth_token(timeout: int = 12) -> str | None:
    """
    Obtain an official Reddit OAuth2 application-only bearer token via client_credentials
    when REDDIT_CLIENT_ID and REDDIT_CLIENT_SECRET are configured in .env.
    """
    client_id = os.getenv("REDDIT_CLIENT_ID", "").strip()
    client_secret = os.getenv("REDDIT_CLIENT_SECRET", "").strip()
    if not client_id or not client_secret:
        return None
    now = time.time()
    if _REDDIT_OAUTH_CACHE["token"] and now < _REDDIT_OAUTH_CACHE["expires_at"] - 60:
        return _REDDIT_OAUTH_CACHE["token"]
    try:
        resp = requests.post(
            "https://www.reddit.com/api/v1/access_token",
            auth=(client_id, client_secret),
            data={"grant_type": "client_credentials"},
            headers={"User-Agent": REDDIT_USER_AGENT},
            timeout=timeout,
        )
        if resp.status_code != 200:
            return None
        payload = resp.json()
        tok = str(payload.get("access_token") or "").strip()
        exp = int(payload.get("expires_in") or 3600)
        if tok:
            _REDDIT_OAUTH_CACHE["token"] = tok
            _REDDIT_OAUTH_CACHE["expires_at"] = now + exp
            return tok
    except Exception:
        return None
    return None


def _reddit_api_base_and_headers() -> tuple[str, dict[str, str], bool]:
    """Return (base_url, headers, is_oauth) — prefers official oauth.reddit.com when configured."""
    tok = _get_reddit_oauth_token()
    if tok:
        return (
            "https://oauth.reddit.com",
            {"Authorization": f"bearer {tok}", "User-Agent": REDDIT_USER_AGENT, "Accept": "application/json"},
            True,
        )
    return (
        "https://www.reddit.com",
        {"User-Agent": REDDIT_USER_AGENT, "Accept": "application/json"},
        False,
    )

SUBJECT_SEARCH_TERMS: dict[str, list[str]] = {
    "Business Management": [
        "business management",
        "business",
        "management",
        "business school",
        "marketing",
        "accounting",
        "finance",
    ],
    "Law": [
        "law",
        "llb",
        "law school",
        "solicitor",
        "barrister",
        "sqe",
        "legal",
        "mooting",
    ],
    "Computer Science": [
        "computer science",
        "comp sci",
        "cs",
        "software engineering",
        "computing",
        "coding",
    ],
    "Psychology": [
        "psychology",
        "psych",
        "bps",
        "neuroscience",
        "clinical psychology",
    ],
    "Nursing (Adult)": [
        "adult nursing",
        "nursing",
        "student nurse",
        "nmc",
        "clinical placement",
    ],
    "Criminology": [
        "criminology",
        "criminal justice",
        "policing",
        "forensic",
    ],
}

# Mapping from official OfS NSS CAH subject labels / codes to our configured subjects
NSS_SUBJECT_MATCHERS: dict[str, list[str]] = {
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

# Mapping from official OfS NSS 2023+ Theme labels / Discover Uni codes to fact_nss_metrics columns
NSS_THEME_PATTERNS: list[tuple[str, str]] = [
    ("teaching_pct", r"(theme\s*1|teaching\s+on\s+my\s+course|^t0?1$|^q0?[1-4]$)"),
    ("learning_opps_pct", r"(theme\s*2|learning\s+opportunit|^t0?2$|^q0?[5-9]$)"),
    ("assessment_feedback_pct", r"(theme\s*3|assessment\s+and\s+feedback|^t0?3$|^q1[0-4]$)"),
    ("academic_support_pct", r"(theme\s*4|academic\s+support|^t0?4$|^q1[5-6]$)"),
    ("organisation_mgmt_pct", r"(theme\s*5|organisation\s+and\s+management|^t0?5$|^q1[7-8]$)"),
    ("learning_resources_pct", r"(theme\s*6|learning\s+resources|^t0?6$|^q19$|^q2[0-1]$)"),
    ("student_voice_pct", r"(theme\s*7|student\s+voice|^t0?7$|^q2[2-5]$)"),
    ("overall_positivity_pct", r"(overall\s+(satisfaction|positivity)|^q2[78]$|all\s+questions|mean\s+positivity)"),
]

TSR_WAF_PATTERNS = [
    r"cf-browser-verification",
    r"challenge-platform",
    r"cdn-cgi/challenge",
    r"turnstile",
    r"just\s+a\s+moment",
    r"attention\s+required",
    r"enable\s+javascript\s+and\s+cookies",
    r"ddos\s+protection",
    r"access\s+denied",
]


DEFAULT_MAX_AGE_MONTHS = 24

# Whole-Institution subreddit mapping: (dedicated uni subreddits, city subreddits)
# City subreddits are strictly filtered by BOTH institution alias AND student/uni context keywords.
INSTITUTION_SUBREDDITS: dict[str, dict[str, list[str]]] = {
    "hull": {"uni": ["UniversityOfHull"], "city": ["Hull"]},
    "york": {"uni": ["UniversityOfYork"], "city": ["york"]},
    "york-st-john": {"uni": [], "city": ["york"]},
    "leeds": {"uni": ["UniversityOfLeeds"], "city": ["Leeds"]},
    "leeds-beckett": {"uni": [], "city": ["Leeds"]},
    "sheffield": {"uni": ["UniversityOfSheffield"], "city": ["sheffield"]},
    "sheffield-hallam": {"uni": [], "city": ["sheffield"]},
    "lincoln": {"uni": ["UniversityOfLincoln"], "city": ["lincoln"]},
    "bradford": {"uni": [], "city": ["bradford"]},
    "teesside": {"uni": [], "city": ["Teesside"]},
    "northumbria": {"uni": [], "city": ["NewcastleUponTyne"]},
    "ntu": {"uni": [], "city": ["nottingham"]},
    "salford": {"uni": [], "city": ["manchester"]},
    "coventry": {"uni": [], "city": ["coventry"]},
    "dmu": {"uni": [], "city": ["leicester"]},
    "portsmouth": {"uni": [], "city": ["Portsmouth"]},
}

STUDENT_CONTEXT_RE = re.compile(
    r"\b(uni|university|student|students|halls|accommodation|campus|freshers|clearing|"
    r"undergrad|undergraduate|postgrad|degree|lecturer|lecturers|tuition|ucas|offer|firm|"
    r"insurance|graduate|societies|students['’]?\s*union)\b",
    re.IGNORECASE,
)

COMPARISON_RE = re.compile(
    r"\b(vs\.?|versus|compare|comparing|choose between|choosing between|firm|insurance|or\s+uni)\b",
    re.IGNORECASE,
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _cutoff_datetime(
    max_age_months: int = DEFAULT_MAX_AGE_MONTHS,
    now: datetime | None = None,
) -> datetime:
    """Compute the UTC rolling cutoff timestamp for forum post freshness."""
    ref = now or datetime.now(timezone.utc)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    days = int(round(max_age_months * 30.4375))
    return ref - timedelta(days=days)


def is_within_cutoff(
    published_at: str,
    max_age_months: int = DEFAULT_MAX_AGE_MONTHS,
    now: datetime | None = None,
) -> bool:
    """Return True when published_at falls within the rolling max_age_months window."""
    if max_age_months is None or max_age_months <= 0:
        return True
    raw = str(published_at or "").strip()
    if not raw:
        return True
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
    except Exception:
        return True
    return dt >= _cutoff_datetime(max_age_months=max_age_months, now=now)


def _cache_path(cache_key: str) -> Path:
    SENTIMENT_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(cache_key.encode("utf-8")).hexdigest()[:24]
    return SENTIMENT_CACHE_DIR / f"{digest}.json"


def _load_fresh_cache(cache_key: str, max_age_hours: float = 24.0) -> dict[str, Any] | None:
    p = _cache_path(cache_key)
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


def _save_cache(cache_key: str, payload: dict[str, Any]) -> None:
    p = _cache_path(cache_key)
    to_write = {**payload, "_cached_at": _utc_now_iso()}
    p.write_text(json.dumps(to_write, ensure_ascii=False, indent=2), encoding="utf-8")


def _alias_matches_text(aliases: list[str], text: str) -> bool:
    """Confirm a mention actually references one of the institution's configured aliases."""
    low = text.lower()
    for alias in aliases:
        a = alias.strip().lower()
        if not a:
            continue
        if len(a) <= 4:
            if re.search(rf"\b{re.escape(a)}\b", low):
                return True
        elif a in low:
            return True
    return False


def _subject_matches_text(subject_area: str, text: str) -> bool:
    terms = SUBJECT_SEARCH_TERMS.get(subject_area, [subject_area.lower()])
    low = text.lower()
    for t in terms:
        if re.search(rf"\b{re.escape(t.lower())}\b", low):
            return True
    return False


def compute_sentiment_corpus_hash(
    institution_id: str, subject_area: str, mentions: list[dict[str, Any]]
) -> str:
    """Deterministic SHA-256 hash over harvested mentions for hash-gated Gemini extraction."""
    canonical_items = sorted(
        f"{m.get('source_platform', '')}:{m.get('external_id', '')}:{m.get('title', '')[:120]}:{m.get('excerpt', '')[:300]}"
        for m in mentions
    )
    blob = f"{institution_id}::{subject_area}::" + "||".join(canonical_items)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _fetch_reddit_top_comments(
    permalink: str,
    limit: int = 5,
    force_refresh: bool = False,
    timeout: int = 15,
) -> list[dict[str, Any]]:
    """Fetch top-ranked substantive comments for a Reddit thread (24h cached)."""
    if not permalink:
        return []
    clean_perm = permalink.rstrip("/")
    cache_key = f"reddit_comments::{clean_perm}::{limit}"
    if not force_refresh:
        cached = _load_fresh_cache(cache_key, max_age_hours=24.0)
        if cached is not None:
            return cached.get("comments", [])

    base_url, headers, is_oauth = _reddit_api_base_and_headers()
    url = f"{base_url}{clean_perm}" if is_oauth else f"{base_url}{clean_perm}.json"
    try:
        resp = requests.get(
            url,
            params={"limit": 20, "sort": "top", "depth": 2},
            headers=headers,
            timeout=timeout,
        )
        if resp.status_code != 200:
            return []
        payload = resp.json()
    except Exception:
        return []

    comments: list[dict[str, Any]] = []
    if isinstance(payload, list) and len(payload) >= 2:
        children = (payload[1].get("data") or {}).get("children") or []
        for ch in children:
            if ch.get("kind") != "t1":
                continue
            cdata = ch.get("data") or {}
            author = (cdata.get("author") or "").strip()
            body = (cdata.get("body") or "").strip()
            if not body or author in ("AutoModerator", "[deleted]"):
                continue
            if body.lower() in ("[deleted]", "[removed]") or len(body) < 25:
                continue
            comments.append(
                {
                    "author": author,
                    "score": int(cdata.get("score") or 0),
                    "body": re.sub(r"\s+", " ", body)[:800],
                }
            )
            if len(comments) >= limit:
                break

    _save_cache(cache_key, {"comments": comments})
    return comments


def harvest_reddit_uniuk(
    institution: dict[str, Any],
    subject_area: str,
    max_posts: int = 10,
    top_comments_per_post: int = 5,
    force_refresh: bool = False,
    timeout: int = 15,
    max_age_months: int = DEFAULT_MAX_AGE_MONTHS,
) -> dict[str, Any]:
    """
    Search public Reddit r/UniUK JSON API for posts mentioning the institution
    (prioritising subject-specific discussions, then general student experience)
    and attach top comments. Enforces a rolling freshness cutoff (default 24 months)
    and caches locally for 24 hours.
    """
    inst_id = institution["institution_id"]
    aliases = institution.get("search_aliases") or [institution["name"]]
    cache_key = f"reddit_uniuk::{inst_id}::{subject_area.lower()}::{max_posts}::{max_age_months}m"

    if not force_refresh:
        cached = _load_fresh_cache(cache_key, max_age_hours=24.0)
        if cached is not None:
            return {**cached, "from_cache": True}

    primary_aliases = aliases[:3]
    alias_clause = " OR ".join(f'"{a}"' for a in primary_aliases)
    subj_terms = SUBJECT_SEARCH_TERMS.get(subject_area, [subject_area])[:3]
    subj_clause = " OR ".join(f'"{t}"' for t in subj_terms)

    subj_tf = "year" if (max_age_months and max_age_months <= 12) else "all"
    queries = [
        ("subject_specific", f"({alias_clause}) ({subj_clause})", subj_tf),
        ("institution_general", f"({alias_clause})", "year"),
    ]

    headers = {"User-Agent": REDDIT_USER_AGENT, "Accept": "application/json"}
    seen_ids: set[str] = set()
    mentions: list[dict[str, Any]] = []
    status = "ok"
    note = ""
    skipped_stale = 0

    for scope, q, timeframe in queries:
        if len(mentions) >= max_posts:
            break
        try:
            resp = requests.get(
                "https://www.reddit.com/r/UniUK/search.json",
                params={
                    "q": q,
                    "restrict_sr": "on",
                    "sort": "relevance",
                    "t": timeframe,
                    "limit": max(max_posts * 2, 20),
                },
                headers=headers,
                timeout=timeout,
            )
        except Exception as exc:
            status = "error"
            note = str(exc)[:180]
            break

        if resp.status_code == 429:
            status = "rate_limited"
            note = "Reddit HTTP 429 rate limit"
            break
        if resp.status_code in (403, 401):
            status = "blocked"
            note = f"Reddit HTTP {resp.status_code} (public JSON blocked on this IP)"
            break
        if resp.status_code != 200:
            status = "error"
            note = f"Reddit HTTP {resp.status_code}"
            continue

        try:
            children = (resp.json().get("data") or {}).get("children") or []
        except Exception as exc:
            status = "error"
            note = f"Reddit JSON parse error: {exc}"
            continue

        for ch in children:
            if len(mentions) >= max_posts:
                break
            post = ch.get("data") or {}
            pid = str(post.get("id") or "").strip()
            if not pid or pid in seen_ids:
                continue
            title = re.sub(r"\s+", " ", str(post.get("title") or "")).strip()
            selftext = re.sub(r"\s+", " ", str(post.get("selftext") or "")).strip()
            combined = f"{title} {selftext}"
            if not _alias_matches_text(aliases, combined):
                continue

            created_utc = post.get("created_utc")
            published_at = ""
            if created_utc:
                try:
                    published_at = datetime.fromtimestamp(float(created_utc), tz=timezone.utc).strftime(
                        "%Y-%m-%dT%H:%M:%SZ"
                    )
                except Exception:
                    published_at = ""

            if not is_within_cutoff(published_at, max_age_months=max_age_months):
                skipped_stale += 1
                continue

            seen_ids.add(pid)
            permalink = str(post.get("permalink") or "")
            post_url = f"https://www.reddit.com{permalink}" if permalink else str(post.get("url") or "")

            top_comments: list[dict[str, Any]] = []
            if int(post.get("num_comments") or 0) > 0 and permalink:
                top_comments = _fetch_reddit_top_comments(
                    permalink,
                    limit=top_comments_per_post,
                    force_refresh=force_refresh,
                    timeout=timeout,
                )
                time.sleep(0.4)

            comments_blob = " | ".join(
                f"[Comment +{c['score']}]: {c['body']}" for c in top_comments
            )
            full_text = f"Title: {title}\nPost: {selftext[:1400]}"
            if comments_blob:
                full_text += f"\nTop Comments: {comments_blob[:2600]}"

            actual_scope = (
                "subject_specific"
                if (scope == "subject_specific" or _subject_matches_text(subject_area, combined))
                else "institution_general"
            )
            excerpt_src = selftext or (top_comments[0]["body"] if top_comments else title)
            mentions.append(
                {
                    "source_platform": "reddit",
                    "external_id": pid,
                    "query_scope": actual_scope,
                    "title": title[:260],
                    "excerpt": excerpt_src[:420],
                    "full_text": full_text[:4500],
                    "top_comments": top_comments,
                    "url": post_url,
                    "published_at": published_at,
                    "upvotes": int(post.get("score") or 0),
                    "comment_count": int(post.get("num_comments") or 0),
                }
            )

        time.sleep(0.6)

    # Automatic fallback to Pullpush public r/UniUK archive when reddit.com blocks datacenter IPs (HTTP 403/429)
    if not mentions and status in ("blocked", "rate_limited"):
        pp_res = _harvest_reddit_pullpush(
            institution=institution,
            subject_area=subject_area,
            max_posts=max_posts,
            top_comments_per_post=top_comments_per_post,
            force_refresh=force_refresh,
            timeout=min(timeout, 8),
            max_age_months=max_age_months,
        )
        if pp_res.get("mentions"):
            _save_cache(cache_key, pp_res)
            return pp_res

    result = {
        "status": status,
        "note": note,
        "mentions": mentions,
        "from_cache": False,
        "max_age_months": max_age_months,
        "skipped_stale": skipped_stale,
    }
    # Cache successful or cleanly empty responses for 24h (avoid caching transient rate-limit failures)
    if status == "ok":
        _save_cache(cache_key, result)
    return result


def _fetch_pullpush_comments(
    post_id: str,
    limit: int = 5,
    force_refresh: bool = False,
    timeout: int = 8,
) -> list[dict[str, Any]]:
    cache_key = f"pullpush_comments::{post_id}::{limit}"
    if not force_refresh:
        cached = _load_fresh_cache(cache_key, max_age_hours=24.0)
        if cached is not None:
            return cached.get("comments", [])

    try:
        resp = requests.get(
            "https://api.pullpush.io/reddit/search/comment/",
            params={"link_id": post_id, "size": 15, "sort": "desc", "sort_type": "created_utc"},
            headers={"User-Agent": REDDIT_USER_AGENT},
            timeout=timeout,
        )
        if resp.status_code != 200:
            return []
        rows = resp.json().get("data") or []
    except Exception:
        return []

    comments: list[dict[str, Any]] = []
    for cdata in rows:
        author = str(cdata.get("author") or "").strip()
        body = str(cdata.get("body") or "").strip()
        if not body or author in ("AutoModerator", "[deleted]"):
            continue
        if body.lower() in ("[deleted]", "[removed]") or len(body) < 25:
            continue
        comments.append(
            {
                "author": author,
                "score": int(cdata.get("score") or 0),
                "body": re.sub(r"\s+", " ", body)[:800],
            }
        )
        if len(comments) >= limit:
            break

    _save_cache(cache_key, {"comments": comments})
    return comments


def _harvest_reddit_pullpush(
    institution: dict[str, Any],
    subject_area: str,
    max_posts: int = 10,
    top_comments_per_post: int = 5,
    force_refresh: bool = False,
    timeout: int = 8,
    max_age_months: int = DEFAULT_MAX_AGE_MONTHS,
) -> dict[str, Any]:
    """Fallback r/UniUK harvester via public Pullpush Reddit archive API."""
    aliases = institution.get("search_aliases") or [institution["name"]]
    primary = aliases[0]
    subj_kw = "law" if "law" in subject_area.lower() else "business management"

    queries = [
        ("subject_specific", f"{primary} {subj_kw}"),
        ("institution_general", primary),
    ]
    seen_ids: set[str] = set()
    mentions: list[dict[str, Any]] = []
    skipped_stale = 0
    after_epoch = (
        int(_cutoff_datetime(max_age_months).timestamp())
        if (max_age_months and max_age_months > 0)
        else None
    )

    for scope, q in queries:
        if len(mentions) >= max_posts:
            break
        try:
            params: dict[str, Any] = {
                "subreddit": "UniUK",
                "q": q,
                "size": max(15, max_posts * 2),
                "sort": "desc",
                "sort_type": "score",
            }
            if after_epoch is not None:
                params["after"] = after_epoch
            resp = requests.get(
                "https://api.pullpush.io/reddit/search/submission/",
                params=params,
                headers={"User-Agent": REDDIT_USER_AGENT},
                timeout=timeout,
            )
            if resp.status_code != 200:
                continue
            rows = resp.json().get("data") or []
        except Exception:
            continue

        for post in rows:
            if len(mentions) >= max_posts:
                break
            pid = str(post.get("id") or "").strip()
            if not pid or pid in seen_ids:
                continue
            title = re.sub(r"\s+", " ", str(post.get("title") or "")).strip()
            selftext = re.sub(r"\s+", " ", str(post.get("selftext") or "")).strip()
            if selftext.lower() in ("[deleted]", "[removed]"):
                selftext = ""
            combined = f"{title} {selftext}"
            if not _alias_matches_text(aliases, combined):
                continue

            created_utc = post.get("created_utc")
            published_at = ""
            if created_utc:
                try:
                    published_at = datetime.fromtimestamp(float(created_utc), tz=timezone.utc).strftime(
                        "%Y-%m-%dT%H:%M:%SZ"
                    )
                except Exception:
                    published_at = ""

            if not is_within_cutoff(published_at, max_age_months=max_age_months):
                skipped_stale += 1
                continue

            seen_ids.add(pid)
            permalink = str(post.get("permalink") or f"/r/UniUK/comments/{pid}/")
            post_url = f"https://www.reddit.com{permalink}"

            top_comments = _fetch_pullpush_comments(
                pid, limit=top_comments_per_post, force_refresh=force_refresh, timeout=timeout
            )
            comments_blob = " | ".join(
                f"[Comment +{c['score']}]: {c['body']}" for c in top_comments
            )
            full_text = f"Title: {title}\nPost: {selftext[:1400]}"
            if comments_blob:
                full_text += f"\nTop Comments: {comments_blob[:2600]}"

            actual_scope = (
                "subject_specific"
                if (scope == "subject_specific" or _subject_matches_text(subject_area, combined))
                else "institution_general"
            )
            excerpt_src = selftext or (top_comments[0]["body"] if top_comments else title)
            mentions.append(
                {
                    "source_platform": "reddit",
                    "external_id": pid,
                    "query_scope": actual_scope,
                    "title": title[:260],
                    "excerpt": excerpt_src[:420],
                    "full_text": full_text[:4500],
                    "top_comments": top_comments,
                    "url": post_url,
                    "published_at": published_at,
                    "upvotes": int(post.get("score") or 0),
                    "comment_count": int(post.get("num_comments") or len(top_comments)),
                }
            )
            time.sleep(0.25)

    return {
        "status": "ok_pullpush" if mentions else "blocked",
        "note": f"Harvested {len(mentions)} r/UniUK thread(s) via Pullpush archive fallback",
        "mentions": mentions,
        "from_cache": False,
        "max_age_months": max_age_months,
        "skipped_stale": skipped_stale,
    }


def is_tsr_waf_blocked(html: str, status_code: int) -> bool:
    if status_code in (403, 429, 503):
        return True
    low = (html or "")[:12000].lower()
    for pat in TSR_WAF_PATTERNS:
        if re.search(pat, low, re.IGNORECASE):
            return True
    soup = BeautifulSoup(html or "", "html.parser")
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    text = soup.get_text(" ", strip=True)
    return harvester.is_waf_or_block_page(text, title, len(text.split()))


def harvest_tsr_mentions(
    institution: dict[str, Any],
    subject_area: str,
    max_threads: int = 6,
    force_refresh: bool = False,
    timeout: int = 12,
    max_age_months: int = DEFAULT_MAX_AGE_MONTHS,
) -> dict[str, Any]:
    """
    Attempt lightweight public search on The Student Room (TSR).
    Gracefully skips without error when Cloudflare / WAF protection is encountered.
    """
    inst_id = institution["institution_id"]
    aliases = institution.get("search_aliases") or [institution["name"]]
    primary_name = aliases[0]
    cache_key = f"tsr_search::{inst_id}::{subject_area.lower()}::{max_age_months}m"

    if not force_refresh:
        cached = _load_fresh_cache(cache_key, max_age_hours=24.0)
        if cached is not None:
            return {**cached, "from_cache": True}

    query = f"{primary_name} {subject_area}"
    search_url = f"https://www.thestudentroom.co.uk/search.php?q={quote_plus(query)}"
    headers = {
        "User-Agent": TSR_USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-GB,en;q=0.9",
    }

    try:
        resp = requests.get(search_url, headers=headers, timeout=timeout, allow_redirects=True)
    except Exception as exc:
        return {
            "status": "waf_skipped",
            "waf_blocked": True,
            "note": f"TSR unreachable ({str(exc)[:100]}) — skipped gracefully",
            "mentions": [],
            "from_cache": False,
        }

    if is_tsr_waf_blocked(resp.text, resp.status_code):
        res = {
            "status": "waf_skipped",
            "waf_blocked": True,
            "note": f"TSR Cloudflare/WAF block (HTTP {resp.status_code}) — skipped gracefully",
            "mentions": [],
            "from_cache": False,
        }
        _save_cache(cache_key, res)
        return res

    soup = BeautifulSoup(resp.text, "html.parser")
    mentions: list[dict[str, Any]] = []
    seen_urls: set[str] = set()

    for a in soup.find_all("a", href=True):
        href = str(a.get("href") or "").strip()
        if "showthread.php" not in href:
            continue
        title = re.sub(r"\s+", " ", a.get_text(" ", strip=True))
        if len(title) < 12:
            continue
        full_url = (
            href
            if href.startswith("http")
            else f"https://www.thestudentroom.co.uk/{href.lstrip('/')}"
        )
        if full_url in seen_urls:
            continue
        parent_text = re.sub(r"\s+", " ", a.parent.get_text(" ", strip=True)) if a.parent else title
        if not _alias_matches_text(aliases, f"{title} {parent_text}"):
            continue

        published_at = ""
        time_el = a.parent.find("time") if a.parent else None
        if time_el and time_el.get("datetime"):
            published_at = str(time_el.get("datetime") or "").strip()
        if not is_within_cutoff(published_at, max_age_months=max_age_months):
            continue

        seen_urls.add(full_url)
        tid_match = re.search(r"t=(\d+)", full_url)
        ext_id = tid_match.group(1) if tid_match else hashlib.sha1(full_url.encode("utf-8")).hexdigest()[:12]
        mentions.append(
            {
                "source_platform": "tsr",
                "external_id": f"tsr-{ext_id}",
                "query_scope": (
                    "subject_specific"
                    if _subject_matches_text(subject_area, f"{title} {parent_text}")
                    else "institution_general"
                ),
                "title": title[:260],
                "excerpt": parent_text[:420],
                "full_text": f"TSR Thread: {title}\nSnippet: {parent_text[:900]}",
                "top_comments": [],
                "url": full_url,
                "published_at": published_at,
                "upvotes": 0,
                "comment_count": 0,
            }
        )
        if len(mentions) >= max_threads:
            break

    res = {
        "status": "ok",
        "waf_blocked": False,
        "note": f"Harvested {len(mentions)} TSR thread(s)",
        "mentions": mentions,
        "from_cache": False,
        "max_age_months": max_age_months,
    }
    _save_cache(cache_key, res)
    return res


# Short, high-signal title search terms for r/UniUK (avoiding false positives like "York" matching "York St John")
INSTITUTION_TITLE_TERMS: dict[str, list[str]] = {
    "hull": ["Hull"],
    "york": ["University of York", "York"],
    "york-st-john": ["York St John", "YSJ"],
    "leeds": ["University of Leeds", "Leeds"],
    "leeds-beckett": ["Leeds Beckett", "Beckett"],
    "sheffield": ["University of Sheffield", "Sheffield"],
    "sheffield-hallam": ["Sheffield Hallam", "Hallam", "SHU"],
    "lincoln": ["Lincoln"],
    "bradford": ["Bradford"],
    "teesside": ["Teesside"],
    "northumbria": ["Northumbria"],
    "ntu": ["Nottingham Trent", "NTU"],
    "salford": ["Salford"],
    "coventry": ["Coventry"],
    "dmu": ["De Montfort", "DMU"],
    "portsmouth": ["Portsmouth"],
}

# Exclusions so "York" doesn't capture "York St John", "Leeds" doesn't capture "Leeds Beckett", "Sheffield" doesn't capture "Sheffield Hallam"
INSTITUTION_EXCLUDE_PATTERNS: dict[str, list[str]] = {
    "york": [r"\byork\s+st\.?\s*john\b", r"\bnew\s+york\b"],
    "leeds": [r"\bleeds\s+beckett\b", r"\bleeds\s+trinity\b", r"\bleeds\s+arts\b"],
    "sheffield": [r"\bsheffield\s+hallam\b"],
    "hull": [r"\bhull\s+city\s+afc\b"],
}

SPAM_LIST_RE = re.compile(
    r"(qs\s+world\s+university\s+rankings|times\s+higher\s+education\s+world|league\s+table\s+202\d)",
    re.IGNORECASE,
)


def _matches_institution_strict(inst_id: str, aliases: list[str], text: str) -> bool:
    """Match institution aliases while excluding sibling-city universities (e.g. York vs York St John)."""
    low = text.lower()
    # Strip excluded phrases before checking alias match so "University of York vs York St John" still matches York,
    # while a post ONLY about "York St John" does NOT falsely match York.
    cleaned = low
    for pat in INSTITUTION_EXCLUDE_PATTERNS.get(inst_id, []):
        cleaned = re.sub(pat, " ", cleaned)
    short_terms = INSTITUTION_TITLE_TERMS.get(inst_id, [])
    check_aliases = list(dict.fromkeys(list(aliases) + short_terms))
    return _alias_matches_text(check_aliases, cleaned)


def _harvest_reddit_pullpush_whole(
    institution: dict[str, Any],
    max_posts: int = 18,
    top_comments_per_post: int = 4,
    force_refresh: bool = False,
    timeout: int = 10,
    max_age_months: int = DEFAULT_MAX_AGE_MONTHS,
) -> dict[str, Any]:
    """
    Whole-institution Pullpush Reddit harvester covering:
      1. r/UniUK title-targeted searches (high relevance: threads actually ABOUT the university)
      2. r/UniUK full-name body search (filtering out league-table mega-lists)
      3. Dedicated university subreddits (sort_type=created_utc for fast Pullpush lookup)
      4. City subreddits filtered to student/university context
    """
    inst_id = institution["institution_id"]
    aliases = institution.get("search_aliases") or [institution["name"]]
    title_terms = INSTITUTION_TITLE_TERMS.get(inst_id) or [aliases[0]]
    sub_cfg = INSTITUTION_SUBREDDITS.get(inst_id, {})
    uni_subs = sub_cfg.get("uni") or []
    city_subs = sub_cfg.get("city") or []

    after_epoch = (
        int(_cutoff_datetime(max_age_months).timestamp())
        if (max_age_months and max_age_months > 0)
        else None
    )

    # Fast Pullpush queries (sort_type=created_utc is indexed & responds in <1s; score often times out)
    plan: list[tuple[str, str, dict[str, Any], bool, bool]] = []
    for term in title_terms[:2]:
        plan.append(("UniUK", "uniuk_title", {"title": term, "size": 40, "sort": "desc", "sort_type": "created_utc"}, True, False))
    plan.append(("UniUK", "uniuk_body", {"q": aliases[0], "size": 30, "sort": "desc", "sort_type": "created_utc"}, True, False))
    for usub in uni_subs:
        plan.append((usub, "uni_subreddit", {"size": 15, "sort": "desc", "sort_type": "created_utc"}, False, False))
    for csub in city_subs:
        plan.append((csub, "city_subreddit", {"q": "university", "size": 15, "sort": "desc", "sort_type": "created_utc"}, True, True))

    candidates: dict[str, dict[str, Any]] = {}
    subreddits_hit: set[str] = set()
    skipped_stale = 0

    for sub, scope, extra, req_alias, req_stu in plan:
        params: dict[str, Any] = {"subreddit": sub, **extra}
        if after_epoch is not None:
            params["after"] = after_epoch
        try:
            resp = requests.get(
                "https://api.pullpush.io/reddit/search/submission/",
                params=params,
                headers={"User-Agent": REDDIT_USER_AGENT},
                timeout=timeout,
            )
            if resp.status_code != 200:
                continue
            rows = resp.json().get("data") or []
        except Exception:
            continue

        for post in rows:
            pid = str(post.get("id") or "").strip()
            if not pid or pid in candidates:
                continue
            title = re.sub(r"\s+", " ", str(post.get("title") or "")).strip()
            selftext = re.sub(r"\s+", " ", str(post.get("selftext") or "")).strip()
            if selftext.lower() in ("[deleted]", "[removed]"):
                selftext = ""
            combined = f"{title} {selftext}"
            if len(combined) < 20:
                continue
            if SPAM_LIST_RE.search(title):
                continue
            if req_alias and not _matches_institution_strict(inst_id, aliases, combined):
                continue
            if req_stu and not STUDENT_CONTEXT_RE.search(combined):
                continue

            created_utc = post.get("created_utc")
            published_at = ""
            if created_utc:
                try:
                    published_at = datetime.fromtimestamp(float(created_utc), tz=timezone.utc).strftime(
                        "%Y-%m-%dT%H:%M:%SZ"
                    )
                except Exception:
                    published_at = ""
            if not is_within_cutoff(published_at, max_age_months=max_age_months):
                skipped_stale += 1
                continue

            upvotes = int(post.get("score") or 0)
            num_comments = int(post.get("num_comments") or 0)
            title_boost = 25 if _matches_institution_strict(inst_id, aliases, title) else 0
            comp_boost = 15 if COMPARISON_RE.search(title) else 0
            uni_sub_boost = 10 if scope == "uni_subreddit" else 0
            rank_score = upvotes + (num_comments * 2) + title_boost + comp_boost + uni_sub_boost

            permalink = str(post.get("permalink") or f"/r/{sub}/comments/{pid}/")
            post_url = f"https://www.reddit.com{permalink}"
            actual_scope = "comparison" if COMPARISON_RE.search(title) else scope

            candidates[pid] = {
                "pid": pid,
                "sub": sub,
                "scope": actual_scope,
                "title": title,
                "selftext": selftext,
                "url": post_url,
                "published_at": published_at,
                "upvotes": upvotes,
                "comment_count": num_comments,
                "rank_score": rank_score,
            }
            subreddits_hit.add(f"r/{sub}")

        time.sleep(0.25)

    # Ensure balanced mix: cap uni_subreddit at 6 so r/UniUK stays primary
    ranked_all = sorted(candidates.values(), key=lambda x: (x["rank_score"], x["published_at"]), reverse=True)
    selected: list[dict[str, Any]] = []
    uni_sub_taken = 0
    for item in ranked_all:
        if len(selected) >= max_posts:
            break
        if item["scope"] == "uni_subreddit":
            if uni_sub_taken >= 6:
                continue
            uni_sub_taken += 1
        selected.append(item)

    mentions: list[dict[str, Any]] = []
    for idx, item in enumerate(selected):
        # Fetch top comments for the top 8 most-engaged threads (fast & rich; rest use full title+post body)
        top_comments = (
            _fetch_pullpush_comments(
                item["pid"], limit=top_comments_per_post, force_refresh=force_refresh, timeout=6
            )
            if idx < 8
            else []
        )
        comments_blob = " | ".join(
            f"[Comment +{c['score']}]: {c['body']}" for c in top_comments
        )
        full_text = f"Subreddit: r/{item['sub']}\nTitle: {item['title']}\nPost: {item['selftext'][:1200]}"
        if comments_blob:
            full_text += f"\nTop Comments: {comments_blob[:2200]}"
        excerpt_src = item["selftext"] or (top_comments[0]["body"] if top_comments else item["title"])
        mentions.append(
            {
                "source_platform": "reddit",
                "external_id": item["pid"],
                "query_scope": f"r/{item['sub']} · {item['scope']}",
                "title": item["title"][:260],
                "excerpt": excerpt_src[:420],
                "full_text": full_text[:4000],
                "top_comments": top_comments,
                "url": item["url"],
                "published_at": item["published_at"],
                "upvotes": item["upvotes"],
                "comment_count": max(item["comment_count"], len(top_comments)),
            }
        )
        time.sleep(0.15)

    return {
        "status": "ok_pullpush" if mentions else "blocked",
        "note": f"Sources: {', '.join(sorted(subreddits_hit))} ({len(mentions)} threads via Pullpush)",
        "mentions": mentions,
        "from_cache": False,
        "max_age_months": max_age_months,
        "skipped_stale": skipped_stale,
    }


def harvest_reddit_institution_whole(
    institution: dict[str, Any],
    max_posts: int = 20,
    top_comments_per_post: int = 4,
    force_refresh: bool = False,
    timeout: int = 15,
    max_age_months: int = DEFAULT_MAX_AGE_MONTHS,
) -> dict[str, Any]:
    """
    Whole-institution Reddit harvester for Area 2 (Organic Student Voice).
    Combines:
      1. r/UniUK targeted queries (general/reputation, halls/campus/city, clearing/offers/comparisons)
      2. Dedicated university subreddits (e.g. r/UniversityOfHull, r/UniversityOfYork)
      3. City subreddits (e.g. r/Hull, r/Leeds) strictly filtered to student/university threads
    Enforces rolling 24-month cutoff, ranks by engagement, and caches 24h.
    """
    inst_id = institution["institution_id"]
    aliases = institution.get("search_aliases") or [institution["name"]]
    cache_key = f"reddit_whole_inst::{inst_id}::{max_posts}::{max_age_months}m"

    if not force_refresh:
        cached = _load_fresh_cache(cache_key, max_age_hours=24.0)
        if cached is not None:
            return {**cached, "from_cache": True}

    primary_aliases = aliases[:3]
    alias_clause = " OR ".join(f'"{a}"' for a in primary_aliases)
    tf = "year" if (max_age_months and max_age_months <= 12) else "all"

    sub_cfg = INSTITUTION_SUBREDDITS.get(inst_id, {})
    uni_subs = sub_cfg.get("uni") or []
    city_subs = sub_cfg.get("city") or []

    # (subreddit, scope_label, query, sort, limit, require_alias, require_student_ctx)
    search_plan: list[tuple[str, str, str, str, int, bool, bool]] = [
        ("UniUK", "uniuk_general", f"({alias_clause})", "relevance", 25, True, False),
        (
            "UniUK",
            "uniuk_halls_life",
            f"({alias_clause}) (accommodation OR halls OR campus OR nightlife OR city OR living)",
            "relevance",
            15,
            True,
            False,
        ),
        (
            "UniUK",
            "uniuk_offers_vs",
            f"({alias_clause}) (clearing OR offer OR vs OR worth OR support OR firm)",
            "relevance",
            15,
            True,
            False,
        ),
    ]
    for usub in uni_subs:
        search_plan.append((usub, "uni_subreddit", "accommodation OR halls OR campus OR freshers OR offer OR clearing OR life OR student", "top", 12, False, False))
    for csub in city_subs:
        search_plan.append((csub, "city_subreddit", f"({alias_clause}) (uni OR university OR student OR halls OR campus)", "relevance", 12, True, True))

    base_url, headers, is_oauth = _reddit_api_base_and_headers()
    candidates: dict[str, dict[str, Any]] = {}
    status = "ok"
    note_parts: list[str] = []
    skipped_stale = 0
    subreddits_hit: set[str] = set()

    for sub, scope, q, sort_mode, lim, req_alias, req_stu in search_plan:
        search_endpoint = f"{base_url}/r/{sub}/search" if is_oauth else f"{base_url}/r/{sub}/search.json"
        try:
            resp = requests.get(
                search_endpoint,
                params={
                    "q": q,
                    "restrict_sr": "on",
                    "sort": sort_mode,
                    "t": tf,
                    "limit": lim,
                },
                headers=headers,
                timeout=timeout,
            )
        except Exception as exc:
            note_parts.append(f"r/{sub}: {str(exc)[:60]}")
            continue

        if resp.status_code == 429:
            status = "rate_limited"
            note_parts.append(f"r/{sub} HTTP 429")
            time.sleep(2.0)
            continue
        if resp.status_code in (403, 401):
            if sub == "UniUK":
                status = "blocked"
                note_parts.append(f"r/{sub} HTTP {resp.status_code}")
                break
            note_parts.append(f"r/{sub} HTTP {resp.status_code}")
            continue
        if resp.status_code != 200:
            continue

        try:
            children = (resp.json().get("data") or {}).get("children") or []
        except Exception:
            continue

        for ch in children:
            post = ch.get("data") or {}
            pid = str(post.get("id") or "").strip()
            if not pid or pid in candidates:
                continue
            title = re.sub(r"\s+", " ", str(post.get("title") or "")).strip()
            selftext = re.sub(r"\s+", " ", str(post.get("selftext") or "")).strip()
            combined = f"{title} {selftext}"
            if len(combined) < 20:
                continue
            if SPAM_LIST_RE.search(title):
                continue
            if req_alias and not _matches_institution_strict(inst_id, aliases, combined):
                continue
            if req_stu and not STUDENT_CONTEXT_RE.search(combined):
                continue

            created_utc = post.get("created_utc")
            published_at = ""
            if created_utc:
                try:
                    published_at = datetime.fromtimestamp(float(created_utc), tz=timezone.utc).strftime(
                        "%Y-%m-%dT%H:%M:%SZ"
                    )
                except Exception:
                    published_at = ""

            if not is_within_cutoff(published_at, max_age_months=max_age_months):
                skipped_stale += 1
                continue

            upvotes = int(post.get("score") or 0)
            num_comments = int(post.get("num_comments") or 0)
            engagement = upvotes + (num_comments * 2)
            permalink = str(post.get("permalink") or "")
            post_url = f"https://www.reddit.com{permalink}" if permalink else str(post.get("url") or "")

            actual_scope = scope
            if COMPARISON_RE.search(title):
                actual_scope = "comparison"

            candidates[pid] = {
                "pid": pid,
                "sub": sub,
                "scope": actual_scope,
                "title": title,
                "selftext": selftext,
                "permalink": permalink,
                "url": post_url,
                "published_at": published_at,
                "upvotes": upvotes,
                "comment_count": num_comments,
                "engagement": engagement,
            }
            subreddits_hit.add(f"r/{sub}")

        time.sleep(0.55)

    # Sort by engagement (favouring active, discussed threads) and take top max_posts
    ranked = sorted(candidates.values(), key=lambda x: (x["engagement"], x["published_at"]), reverse=True)[:max_posts]

    mentions: list[dict[str, Any]] = []
    for item in ranked:
        top_comments: list[dict[str, Any]] = []
        if item["comment_count"] > 0 and item["permalink"]:
            top_comments = _fetch_reddit_top_comments(
                item["permalink"],
                limit=top_comments_per_post,
                force_refresh=force_refresh,
                timeout=timeout,
            )
            time.sleep(0.35)

        comments_blob = " | ".join(
            f"[Comment +{c['score']}]: {c['body']}" for c in top_comments
        )
        full_text = f"Subreddit: r/{item['sub']}\nTitle: {item['title']}\nPost: {item['selftext'][:1200]}"
        if comments_blob:
            full_text += f"\nTop Comments: {comments_blob[:2200]}"

        excerpt_src = item["selftext"] or (top_comments[0]["body"] if top_comments else item["title"])
        mentions.append(
            {
                "source_platform": "reddit",
                "external_id": item["pid"],
                "query_scope": f"r/{item['sub']} · {item['scope']}",
                "title": item["title"][:260],
                "excerpt": excerpt_src[:420],
                "full_text": full_text[:4000],
                "top_comments": top_comments,
                "url": item["url"],
                "published_at": item["published_at"],
                "upvotes": item["upvotes"],
                "comment_count": item["comment_count"],
            }
        )

    if not mentions and status in ("blocked", "rate_limited"):
        pp_res = _harvest_reddit_pullpush_whole(
            institution=institution,
            max_posts=min(max_posts, 18),
            top_comments_per_post=top_comments_per_post,
            force_refresh=force_refresh,
            timeout=min(timeout, 10),
            max_age_months=max_age_months,
        )
        if pp_res.get("mentions"):
            _save_cache(cache_key, pp_res)
            return pp_res

    final_status = "ok" if mentions else status
    note = (
        f"Sources: {', '.join(sorted(subreddits_hit))} ({len(mentions)} threads)"
        if subreddits_hit
        else "; ".join(note_parts)
    )
    result = {
        "status": final_status,
        "note": note,
        "mentions": mentions,
        "from_cache": False,
        "max_age_months": max_age_months,
        "skipped_stale": skipped_stale,
    }
    if final_status == "ok":
        _save_cache(cache_key, result)
    return result


def harvest_institution_sentiment(
    institution: dict[str, Any],
    subject_area: str,
    force_refresh: bool = False,
    max_age_months: int = DEFAULT_MAX_AGE_MONTHS,
) -> dict[str, Any]:
    """
    Harvest all available live applicant discussion sources (Reddit r/UniUK + uni/city subs + TSR)
    within the rolling max_age_months window, returning deduplicated mentions and a corpus hash.
    When subject_area == 'Institution', runs the dedicated Whole-Institution multi-subreddit harvester.
    """
    is_whole = subject_area.strip().lower() == "institution"
    if is_whole:
        reddit_res = harvest_reddit_institution_whole(
            institution, max_posts=20, force_refresh=force_refresh, max_age_months=max_age_months
        )
        tsr_res = {
            "status": "waf_skipped",
            "waf_blocked": True,
            "note": "TSR skipped (Cloudflare WAF)",
            "mentions": [],
        }
    else:
        reddit_res = harvest_reddit_uniuk(
            institution, subject_area, force_refresh=force_refresh, max_age_months=max_age_months
        )
        tsr_res = harvest_tsr_mentions(
            institution, subject_area, force_refresh=force_refresh, max_age_months=max_age_months
        )

    mentions = list(reddit_res.get("mentions") or []) + list(tsr_res.get("mentions") or [])
    inst_id = institution["institution_id"]
    corpus_hash = compute_sentiment_corpus_hash(inst_id, subject_area, mentions)

    has_reddit = any(m["source_platform"] == "reddit" for m in mentions)
    has_tsr = any(m["source_platform"] == "tsr" for m in mentions)
    if has_reddit and has_tsr:
        data_source = "reddit_tsr_live"
    elif has_reddit:
        data_source = "reddit_live"
    elif has_tsr:
        data_source = "tsr_live"
    else:
        data_source = "none"

    return {
        "institution_id": inst_id,
        "subject_area": subject_area,
        "mentions": mentions,
        "live_mention_count": len(mentions),
        "max_age_months": max_age_months,
        "reddit_status": reddit_res.get("status", "unknown"),
        "reddit_note": reddit_res.get("note", ""),
        "reddit_from_cache": bool(reddit_res.get("from_cache")),
        "tsr_status": tsr_res.get("status", "unknown"),
        "tsr_note": tsr_res.get("note", ""),
        "tsr_waf_blocked": bool(tsr_res.get("waf_blocked")),
        "data_source": data_source,
        "content_hash": corpus_hash,
    }


def _clean_float(val: Any) -> float | None:
    if val is None:
        return None
    s = str(val).strip().replace("%", "").replace(",", "")
    if not s or s.lower() in ("n/a", "na", "null", "none", "-", "..", "dp", "n", "[c]", "[low]"):
        return None
    try:
        return round(float(s), 2)
    except ValueError:
        return None


def _clean_int(val: Any) -> int | None:
    f = _clean_float(val)
    return int(round(f)) if f is not None else None


def _normalise_ukprn(val: Any) -> str:
    digits = re.sub(r"\D", "", str(val or "").strip())
    return digits if len(digits) == 8 else ""


def _pick_col(row: dict[str, Any], candidates: list[str]) -> str:
    lower_map = {k.strip().lower(): k for k in row.keys() if k}
    for cand in candidates:
        c = cand.lower()
        if c in lower_map:
            return str(row.get(lower_map[c]) or "").strip()
    # Substring fallback
    for cand in candidates:
        c = cand.lower()
        for lk, orig_k in lower_map.items():
            if c in lk:
                return str(row.get(orig_k) or "").strip()
    return ""


def _match_nss_subject(raw_subject: str) -> tuple[str | None, str]:
    """
    Map an OfS/Discover Uni subject string or CAH code to one of our tracked subjects.
    Returns (subject_area_or_ALL_or_None, subject_level).
    """
    s = (raw_subject or "").strip().lower()
    if not s or s in ("all", "all subjects", "total", "provider total", "institution", "overall"):
        return ("ALL", "institution")

    for subj, matchers in NSS_SUBJECT_MATCHERS.items():
        for m in matchers:
            if s == m or m in s:
                return (subj, "subject")
    return (None, "subject")


def _match_theme_column(label: str) -> str | None:
    low = (label or "").strip().lower()
    if not low:
        return None
    for col_name, pattern in NSS_THEME_PATTERNS:
        if re.search(pattern, low, re.IGNORECASE):
            return col_name
    return None


def _iter_csv_rows(path: Path):
    """Stream CSV rows from a .csv file or an official OfS .zip archive (preferring reg_ft.csv)."""
    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path) as zf:
            csv_names = [n for n in zf.namelist() if n.lower().endswith(".csv")]
            preferred = next((n for n in csv_names if "reg_ft" in n.lower()), None) or (
                csv_names[0] if csv_names else None
            )
            if not preferred:
                return
            with zf.open(preferred) as raw_f:
                reader = csv.DictReader(io.TextIOWrapper(raw_f, encoding="utf-8-sig", errors="replace"))
                yield reader.fieldnames or []
                for row in reader:
                    yield row
        return

    try:
        with path.open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            yield reader.fieldnames or []
            for row in reader:
                yield row
    except UnicodeDecodeError:
        with path.open("r", encoding="latin-1", newline="") as f:
            reader = csv.DictReader(f)
            yield reader.fieldnames or []
            for row in reader:
                yield row


def load_ofs_nss_csv(
    csv_path: str | Path,
    config: dict[str, Any],
    subjects: list[str] | None = None,
) -> list[dict[str, Any]]:
    """
    Load an official Office for Students (OfS) or Discover Uni NSS CSV (or ZIP) file
    and map rows to configured institutions via verified UKPRN (with name fallback).

    Supports:
    - Official OfS NSS 2025/2026 publication CSVs (e.g. reg_ft.csv / publication_csv_cuts.zip)
    - Long-format OfS NSS CSVs (one row per Provider x Subject x Theme/Question)
    - Wide-format CSVs (one row per Provider x Subject with theme % columns)
    """
    path = Path(csv_path)
    if not path.exists():
        raise FileNotFoundError(f"NSS CSV not found: {path}")

    target_subjects = subjects or sorted(
        {c["subject_area"] for c in config.get("courses", []) if c.get("subject_area")}
    )

    ukprn_to_inst: dict[str, dict[str, Any]] = {}
    name_to_inst: dict[str, dict[str, Any]] = {}
    for inst in config.get("institutions", []):
        u = _normalise_ukprn(inst.get("ukprn"))
        if u:
            ukprn_to_inst[u] = inst
        name_to_inst[inst["name"].strip().lower()] = inst
        for alias in inst.get("search_aliases") or []:
            name_to_inst[alias.strip().lower()] = inst

    row_iter = _iter_csv_rows(path)
    try:
        fieldnames = next(row_iter)
    except StopIteration:
        return []
    if not fieldnames:
        return []

    field_low = {f.strip().lower() for f in fieldnames if f}
    is_official_ofs_schema = (
        "question_number" in field_low and "positivity_measure" in field_low and "cah_name" in field_low
    )
    is_long_format = is_official_ofs_schema or any(
        k in field_low
        for k in ("question", "theme", "question number", "question_number", "scale", "question_code")
    )

    # Infer default year from filename (e.g. NSS2026 -> 2026)
    yr_match = re.search(r"(202[3-9])", path.name)
    default_year = yr_match.group(1) if yr_match else ("2026" if is_official_ofs_schema else "2025")

    # Aggregate records keyed by (institution_id, subject_area, subject_level)
    buckets: dict[tuple[str, str, str], dict[str, Any]] = {}
    theme_acc: dict[tuple[str, str, str], dict[str, list[float]]] = {}
    delta_acc: dict[tuple[str, str, str], list[float]] = {}

    def _ensure_bucket(
        inst: dict[str, Any], subj: str, subj_level: str, survey_year: str
    ) -> dict[str, Any]:
        key = (inst["institution_id"], subj, subj_level)
        if key not in buckets:
            buckets[key] = {
                "snapshot_date": _utc_now_iso(),
                "institution_id": inst["institution_id"],
                "ukprn": _normalise_ukprn(inst.get("ukprn")),
                "subject_area": subj,
                "subject_level": subj_level,
                "survey_year": survey_year or default_year,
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
                "source_type": "ofs_csv",
                "source_url": "https://www.officeforstudents.org.uk/data-and-analysis/national-student-survey-data/download-the-nss-data/"
                if is_official_ofs_schema
                else str(path.name),
                "notes": f"Loaded from official OfS NSS {survey_year or default_year} CSV ({path.name})",
                "llm_model": "",
            }
            theme_acc[key] = {}
            delta_acc[key] = []
        return buckets[key]

    for row in row_iter:
        # Fast-path UKPRN check for huge 400MB+ official OfS CSVs
        if is_official_ofs_schema:
            ukprn = _normalise_ukprn(row.get("UKPRN"))
            inst = ukprn_to_inst.get(ukprn)
            if not inst:
                continue
            q_num = (row.get("QUESTION_NUMBER") or "").strip()
            if not q_num.startswith("Theme "):
                continue
            lvl = (row.get("LEVEL_OF_STUDY") or "").strip().lower()
            if lvl not in ("first degree", "all undergraduates"):
                continue
            s_lvl_raw = (row.get("SUBJECT_LEVEL") or "").strip().upper()
            if s_lvl_raw not in ("CAH1", "CAH2", "CAH3", "ALL", ""):
                continue
            cah_code = (row.get("CAH_CODE") or "").strip().upper()
            cah_name = (row.get("CAH_NAME") or "").strip()
            cah_rank = 1  # Higher rank overwrites lower specificity (CAH3 > CAH2 > CAH1)
            if s_lvl_raw == "CAH3":
                if cah_code == "CAH11-01-01":
                    matched_subj, subj_level, cah_rank = "Computer Science", "subject", 3
                elif cah_code == "CAH02-04-02":
                    matched_subj, subj_level, cah_rank = "Nursing (Adult)", "subject", 3
                elif cah_code == "CAH04-01-01":
                    matched_subj, subj_level, cah_rank = "Psychology", "subject", 3
                else:
                    continue
            elif s_lvl_raw == "CAH2":
                if cah_code == "CAH15-01":
                    matched_subj, subj_level, cah_rank = "Criminology", "subject", 2
                elif cah_code == "CAH02-04":
                    matched_subj, subj_level, cah_rank = "Nursing (Adult)", "subject", 2
                else:
                    continue
            elif s_lvl_raw == "CAH1":
                if cah_code == "CAH16":
                    matched_subj, subj_level, cah_rank = "Law", "subject", 1
                elif cah_code == "CAH17":
                    matched_subj, subj_level, cah_rank = "Business Management", "subject", 1
                elif cah_code == "CAH11":
                    matched_subj, subj_level, cah_rank = "Computer Science", "subject", 1
                elif cah_code == "CAH04":
                    matched_subj, subj_level, cah_rank = "Psychology", "subject", 1
                else:
                    continue
            else:
                matched_subj, subj_level = _match_nss_subject(cah_name)
                if matched_subj is None:
                    continue
                cah_rank = 0

            col_name = _match_theme_column(q_num)
            val = _clean_float(row.get("POSITIVITY_MEASURE"))
            if not col_name or val is None:
                continue
            resp_rate = _clean_float(row.get("PUB_RESPRATE"))
            respondents = _clean_int(row.get("PUB_RESPONSE_HEADCOUNT") or row.get("NUMBER_RESPONSES"))
            bench_delta = _clean_float(row.get("DIFFERENCE"))

            # Prefer higher CAH specificity (CAH3 > CAH2 > CAH1) and 'First degree' over 'All undergraduates'
            row_prio = (cah_rank, 1 if lvl == "first degree" else 0)
            subjs_to_fill = target_subjects if matched_subj == "ALL" else [matched_subj]
            for subj in subjs_to_fill:
                if subj not in target_subjects:
                    continue
                b = _ensure_bucket(inst, subj, subj_level, default_year)
                b_key = (inst["institution_id"], subj, subj_level)
                cur_prio = b.get("_cah_prio") or (-1, -1)
                if row_prio > cur_prio:
                    b["_cah_prio"] = row_prio
                    theme_acc[b_key] = {}
                    delta_acc[b_key] = []
                    b["response_rate_pct"] = None
                    b["respondents_count"] = None
                    b["notes"] = f"Loaded from official OfS NSS {default_year} CSV ({cah_code}: {cah_name})"
                elif row_prio < cur_prio:
                    continue
                if resp_rate is not None and b["response_rate_pct"] is None:
                    b["response_rate_pct"] = resp_rate
                if respondents is not None and (b["respondents_count"] is None or respondents > b["respondents_count"]):
                    b["respondents_count"] = respondents
                if bench_delta is not None:
                    delta_acc[b_key].append(bench_delta)
                theme_acc[b_key][col_name] = [val]
            continue

        # General-purpose CSV path (custom OfS / Discover Uni long or wide CSV)
        raw_ukprn = _pick_col(row, ["ukprn", "pubukprn", "provider ukprn", "provider_ukprn"])
        ukprn = _normalise_ukprn(raw_ukprn)
        inst = ukprn_to_inst.get(ukprn) if ukprn else None
        if not inst:
            raw_name = _pick_col(row, ["provider", "provider name", "provider_name", "institution", "university"])
            norm_name = re.sub(r"^the\s+", "", raw_name.lower()).strip()
            inst = name_to_inst.get(raw_name.lower()) or name_to_inst.get(norm_name)
            if not inst and norm_name:
                for k_name, cand_inst in name_to_inst.items():
                    if len(k_name) > 5 and (k_name in norm_name or norm_name in k_name):
                        inst = cand_inst
                        break
        if not inst:
            continue

        # Filter to Full-time / First degree / All students if mode/level columns exist
        mode = _pick_col(row, ["mode of study", "mode_of_study", "mode", "kismode"]).lower()
        if mode and mode not in ("full-time", "full time", "all", "all modes", "1"):
            continue
        level = _pick_col(row, ["level of study", "level_of_study", "level"]).lower()
        if level and level not in ("first degree", "all undergraduates", "all", "undergraduate"):
            continue

        raw_subj = _pick_col(
            row,
            [
                "cah_name",
                "cah_code",
                "subject",
                "subject name",
                "subject_area",
                "cah level 3",
                "cah level 2",
                "cah3",
                "cah2",
                "cah_level_2",
                "cah_level_3",
            ],
        )
        matched_subj, subj_level = _match_nss_subject(raw_subj)
        if matched_subj is None:
            continue

        survey_year = _pick_col(row, ["year", "survey_year", "academic year", "nss year"]) or default_year
        resp_rate = _clean_float(_pick_col(row, ["pub_resprate", "response rate (%)", "response rate", "response_rate_pct", "response_rate"]))
        respondents = _clean_int(_pick_col(row, ["pub_response_headcount", "respondents", "responses", "number of respondents", "respondents_count", "population"]))
        bench_delta = _clean_float(
            _pick_col(
                row,
                [
                    "difference",
                    "difference from benchmark",
                    "benchmark_delta_pct",
                    "difference (%)",
                    "positivity minus benchmark",
                ],
            )
        )

        subjs_to_fill = target_subjects if matched_subj == "ALL" else [matched_subj]
        for subj in subjs_to_fill:
            if subj not in target_subjects:
                continue
            b = _ensure_bucket(inst, subj, subj_level, survey_year)
            b_key = (inst["institution_id"], subj, subj_level)
            if resp_rate is not None and b["response_rate_pct"] is None:
                b["response_rate_pct"] = resp_rate
            if respondents is not None and (b["respondents_count"] is None or respondents > b["respondents_count"]):
                b["respondents_count"] = respondents
            if bench_delta is not None:
                delta_acc[b_key].append(bench_delta)

            if is_long_format:
                q_label = _pick_col(row, ["question_number", "theme", "question", "question number", "scale", "question_code"])
                col_name = _match_theme_column(q_label)
                val = _clean_float(
                    _pick_col(
                        row,
                        [
                            "positivity_measure",
                            "positivity measure (%)",
                            "positivity measure",
                            "positivity (%)",
                            "positivity",
                            "actual value",
                            "agreement (%)",
                            "percent agree",
                            "value",
                        ],
                    )
                )
                if col_name and val is not None:
                    theme_acc[b_key].setdefault(col_name, []).append(val)
            else:
                # Wide format: inspect every column header
                for col_h, raw_v in row.items():
                    if not col_h:
                        continue
                    v = _clean_float(raw_v)
                    if v is None:
                        continue
                    h_low = col_h.strip().lower()
                    if h_low in b and h_low.endswith("_pct"):
                        theme_acc[b_key].setdefault(h_low, []).append(v)
                    else:
                        mapped = _match_theme_column(h_low)
                        if mapped:
                            theme_acc[b_key].setdefault(mapped, []).append(v)

    # Finalise averages and prefer subject-level over institution-level when both exist
    final_by_pair: dict[tuple[str, str], dict[str, Any]] = {}
    theme_cols = [
        "teaching_pct",
        "learning_opps_pct",
        "assessment_feedback_pct",
        "academic_support_pct",
        "organisation_mgmt_pct",
        "learning_resources_pct",
        "student_voice_pct",
    ]
    for b_key, rec in buckets.items():
        inst_id, subj, subj_level = b_key
        acc = theme_acc.get(b_key, {})
        for col_name, vals in acc.items():
            if vals:
                rec[col_name] = round(sum(vals) / len(vals), 1)
        if rec["overall_positivity_pct"] is None:
            present_themes = [rec[c] for c in theme_cols if rec[c] is not None]
            if present_themes:
                rec["overall_positivity_pct"] = round(sum(present_themes) / len(present_themes), 1)
        if rec["benchmark_delta_pct"] is None and delta_acc.get(b_key):
            rec["benchmark_delta_pct"] = round(sum(delta_acc[b_key]) / len(delta_acc[b_key]), 1)

        # Skip empty rows where no NSS percentage was parsed
        if rec["overall_positivity_pct"] is None and all(rec[c] is None for c in theme_cols):
            continue

        pair_key = (inst_id, subj)
        existing = final_by_pair.get(pair_key)
        if existing is None or (existing["subject_level"] == "institution" and subj_level == "subject"):
            final_by_pair[pair_key] = rec

    return list(final_by_pair.values())

