"""
Google PageSpeed Insights v5 auditor for Mobile and Desktop Lighthouse scores
(Performance, Accessibility, Best Practices, SEO) and Core Web Vitals (LCP, CLS, INP).
"""

from __future__ import annotations

import os
import time
from typing import Any
from urllib.parse import urlparse

import requests

PSI_ENDPOINT = "https://www.googleapis.com/pagespeedonline/v5/runPagespeed"
CRUX_ENDPOINT = "https://chromeuxreport.googleapis.com/v1/records:queryRecord"


def _score_100(categories: dict[str, Any], key: str) -> int | None:
    val = (categories.get(key) or {}).get("score")
    if val is None:
        return None
    return int(round(float(val) * 100))


def _audit_num(audits: dict[str, Any], key: str) -> float | None:
    val = (audits.get(key) or {}).get("numericValue")
    if val is None:
        return None
    return round(float(val), 3)


def _normalise_crux_form_factor(form_factor: str) -> str:
    ff = (form_factor or "PHONE").strip().upper()
    if ff in ("MOBILE", "PHONE"):
        return "PHONE"
    if ff in ("DESKTOP", "PC"):
        return "DESKTOP"
    if ff == "TABLET":
        return "TABLET"
    return "PHONE"


def _extract_crux_p75(metrics: dict[str, Any], key: str, as_float: bool = False) -> float | None:
    raw = ((metrics.get(key) or {}).get("percentiles") or {}).get("p75")
    if raw is None or raw == "":
        return None
    try:
        val = float(raw)
        return round(val, 3) if as_float else round(val, 1)
    except (TypeError, ValueError):
        return None


def fetch_crux_metrics(
    url: str,
    form_factor: str = "PHONE",
    timeout: int = 20,
) -> dict[str, Any]:
    """
    Query Google Chrome UX Report (CrUX) API for 28-day real-user Core Web Vitals
    (p75 LCP, p75 INP, p75 CLS) using PAGESPEED_API_KEY.
    Attempts exact URL lookup first; on HTTP 404 (insufficient traffic), falls back
    to the university's origin and sets crux_scope='origin' (else 'url' or 'none').
    """
    empty: dict[str, Any] = {
        "crux_lcp_p75_ms": None,
        "crux_inp_p75_ms": None,
        "crux_cls_p75": None,
        "crux_scope": "none",
        "crux_status": "skipped_no_key",
        "latency_ms": 0,
    }
    api_key = os.getenv("PAGESPEED_API_KEY", "").strip()
    if not api_key:
        return empty

    ff = _normalise_crux_form_factor(form_factor)
    parsed = urlparse(url)
    origin = f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else ""

    attempts: list[tuple[str, dict[str, Any]]] = [
        ("url", {"url": url, "formFactor": ff}),
    ]
    if origin:
        attempts.append(("origin", {"origin": origin, "formFactor": ff}))

    t0 = time.monotonic()
    last_status = "not_found"
    for scope, body in attempts:
        try:
            resp = requests.post(
                CRUX_ENDPOINT,
                params={"key": api_key},
                json=body,
                headers={"Content-Type": "application/json"},
                timeout=timeout,
            )
            latency_ms = int((time.monotonic() - t0) * 1000)
            if resp.status_code == 404:
                last_status = "not_found"
                continue
            if resp.status_code == 429:
                return {**empty, "crux_status": "rate_limited", "latency_ms": latency_ms}
            if resp.status_code != 200:
                last_status = f"http_{resp.status_code}"
                continue

            record = (resp.json() or {}).get("record") or {}
            metrics = record.get("metrics") or {}
            lcp = _extract_crux_p75(metrics, "largest_contentful_paint", as_float=False)
            inp = _extract_crux_p75(metrics, "interaction_to_next_paint", as_float=False)
            cls = _extract_crux_p75(metrics, "cumulative_layout_shift", as_float=True)

            if lcp is None and inp is None and cls is None:
                last_status = "empty_record"
                continue

            return {
                "crux_lcp_p75_ms": lcp,
                "crux_inp_p75_ms": inp,
                "crux_cls_p75": cls,
                "crux_scope": scope,
                "crux_status": "ok",
                "latency_ms": latency_ms,
            }
        except Exception as exc:
            last_status = f"error: {str(exc)[:80]}"

    return {
        **empty,
        "crux_status": last_status,
        "latency_ms": int((time.monotonic() - t0) * 1000),
    }


def run_pagespeed_audit(url: str, strategy: str = "mobile", timeout: int = 90) -> dict[str, Any]:
    """Run Google PageSpeed Insights for a single URL and device strategy ('mobile' or 'desktop')."""
    params: list[tuple[str, str]] = [
        ("url", url),
        ("strategy", strategy),
        ("category", "performance"),
        ("category", "accessibility"),
        ("category", "best-practices"),
        ("category", "seo"),
    ]
    api_key = os.getenv("PAGESPEED_API_KEY", "").strip()
    if api_key:
        params.append(("key", api_key))

    last_err = ""
    for attempt in range(2):
        t0 = time.monotonic()
        try:
            resp = requests.get(PSI_ENDPOINT, params=params, timeout=timeout)
            latency_ms = int((time.monotonic() - t0) * 1000)
            if resp.status_code == 429:
                return {"psi_status": "rate_limited", "latency_ms": latency_ms}
            if resp.status_code != 200:
                last_err = f"http_{resp.status_code}"
                continue

            data = resp.json()
            lh = data.get("lighthouseResult") or {}
            cats = lh.get("categories") or {}
            audits = lh.get("audits") or {}

            # INP from CrUX field data if present, else fallback to TBT lab proxy
            loading_exp = (data.get("loadingExperience") or {}).get("metrics") or {}
            inp_ms = (loading_exp.get("INTERACTION_TO_NEXT_PAINT") or {}).get("percentile")
            if inp_ms is None:
                inp_ms = _audit_num(audits, "total-blocking-time")

            return {
                "perf_score": _score_100(cats, "performance"),
                "accessibility_score": _score_100(cats, "accessibility"),
                "best_practices_score": _score_100(cats, "best-practices"),
                "seo_score": _score_100(cats, "seo"),
                "lcp_ms": _audit_num(audits, "largest-contentful-paint"),
                "cls": _audit_num(audits, "cumulative-layout-shift"),
                "inp_ms": float(inp_ms) if inp_ms is not None else None,
                "psi_status": "ok",
                "latency_ms": latency_ms,
            }
        except Exception as exc:
            last_err = f"error: {str(exc)[:80]}"
    return {"psi_status": last_err or "error", "latency_ms": 0}
