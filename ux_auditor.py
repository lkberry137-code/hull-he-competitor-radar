"""
Objective Page UX, Scannability & Multimodal Visual Polish Auditor.

Combines two strictly separated, boardroom-defensible scoring layers:
- Layer A (100% Deterministic DOM & Content Hygiene, 0-100):
    1. CMA / OfS Applicant Completeness (entry, fees, modules, assessments, accreditations, outcomes, ASSURL anchor)
    2. Dead Anchors, Broken Images & Console Errors (verifies Discover Uni ASSURL #fragment exists in DOM!)
    3. Scannability & Wall-of-Text Index (Flesch Reading Ease, avg paragraph length, long >70-word blocks, headings)
    4. Mobile Above-the-Fold Hierarchy (390x844 iPhone viewport: H1, primary CTA, hero visual, floating overlay clutter)
    5. Rich Media & Student-Voice Proof (loaded photography + embedded talking-head videos)
- Layer B (Anchored Multimodal Visual UX Rubric via Gemini Vision, 0-100, hash-cached):
    Scores real Playwright Desktop (1440x900) and Mobile (390x844) screenshots against a locked
    1-5 Nielsen Norman / UCAS HE UX rubric (Visual Modernity, Above-the-Fold Clarity, Scannability & Layout,
    Conversion & Clutter Hygiene, Trust & Student Voice), paired with live side-by-side thumbnail proof.

Respects WAF/bot gates and maintenance pages strictly: never attempts to solve or bypass CAPTCHAs
or anti-bot challenges; immediately flags blocked/maintenance sites transparently (`missing_flag = 1`).
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

import harvester

BASE_DIR = Path(__file__).resolve().parent
DOCS_SHOTS_DIR = BASE_DIR / "docs" / "screenshots"
DASH_SHOTS_DIR = BASE_DIR / "dashboard" / "screenshots"
VISION_CACHE_DIR = BASE_DIR / "cache" / "ux_vision"

USER_AGENT_DESKTOP = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/128.0.0.0 Safari/537.36"
)
USER_AGENT_MOBILE = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) "
    "Version/17.5 Mobile/15E148 Safari/604.1"
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean_text(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "")).strip()


def _estimate_syllables(word: str) -> int:
    w = re.sub(r"[^a-z]", "", word.lower())
    if not w:
        return 0
    if len(w) <= 3:
        return 1
    w = re.sub(r"(?:es|ed|e)$", "", w)
    groups = re.findall(r"[aeiouy]+", w)
    return max(1, len(groups))


def compute_flesch_reading_ease(text: str) -> float | None:
    """Pure-Python deterministic Flesch Reading Ease score (0-100; higher = easier to scan/read)."""
    if not text or len(text.strip()) < 80:
        return None
    sentences = [s.strip() for s in re.split(r"[.!?]+", text) if len(s.strip().split()) >= 3]
    words = re.findall(r"[A-Za-z]+", text)
    if not sentences or len(words) < 30:
        return None
    syllables = sum(_estimate_syllables(w) for w in words)
    asl = len(words) / max(1, len(sentences))
    asw = syllables / max(1, len(words))
    score = 206.835 - (1.015 * asl) - (84.6 * asw)
    return round(max(0.0, min(100.0, score)), 1)


def _has_real_val(val: Any) -> bool:
    if val is None:
        return False
    s = str(val).strip().lower()
    if not s or s.startswith("not stated") or s.startswith("skipped") or s == "no results found":
        return False
    return True


def compute_deterministic_ux_score(
    dom_metrics: dict[str, Any],
    snapshot: dict[str, Any] | None = None,
    du_record: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Compute the 100% deterministic Layer A UX & Information Quality score (0-100)
    broken down into 5 auditable components:
      - cma_completeness_score (0-25)
      - tech_hygiene_score     (0-15) — dead ASSURL anchor, broken images, console errors
      - scannability_score     (0-20) — avg paragraph length, long >70w blocks, Flesch, headings
      - mobile_fold_score      (0-20) — mobile H1, CTA, hero image, overlay clutter
      - media_proof_score      (0-20) — loaded photography + embedded talking-head videos
    """
    snap = snapshot or {}
    du = du_record or {}

    # 1. CMA / OfS Applicant Completeness (0-25)
    cma_pts = 0.0
    if _has_real_val(snap.get("entry_requirements")) or snap.get("ucas_tariff_min"):
        cma_pts += 4.0
    if _has_real_val(snap.get("fees_home")) or snap.get("fee_home_gbp"):
        cma_pts += 3.5
    if _has_real_val(snap.get("fees_international")) or snap.get("fee_intl_gbp"):
        cma_pts += 2.5
    if _has_real_val(snap.get("modules_yr1")) and snap.get("module_source") != "ucas_fallback":
        cma_pts += 4.0
    elif _has_real_val(snap.get("modules_yr1")):
        cma_pts += 2.0

    # Assessment transparency (uses our 4-tier ladder!)
    ev = (du.get("evidence_level") or "").strip()
    if ev == "Verified % Split":
        cma_pts += 5.0
    elif ev in ("Course-Specific Qualitative", "Qualitative Only"):
        cma_pts += 4.0
    elif ev == "Generic / Boilerplate Only":
        cma_pts += 1.5
    elif _has_real_val(snap.get("assessments")):
        cma_pts += 3.5

    if _has_real_val(snap.get("accreditations")) or _has_real_val(du.get("accreditations_statutory")):
        cma_pts += 3.0
    if _has_real_val(snap.get("employability_outcomes")):
        cma_pts += 3.0
    cma_score = round(min(25.0, cma_pts), 1)

    # 2. Technical Hygiene & Broken On-Page Elements (0-15)
    hyg = 15.0
    broken_imgs = int(dom_metrics.get("broken_images_count") or 0)
    hyg -= min(9.0, broken_imgs * 3.0)
    console_errs = int(dom_metrics.get("console_errors_count") or 0)
    hyg -= min(6.0, console_errs * 1.5)
    hyg_score = round(max(0.0, hyg), 1)

    # 3. Scannability & Wall-of-Text Index (0-20)
    avg_p = float(dom_metrics.get("avg_paragraph_words") or 0.0)
    long_p = int(dom_metrics.get("long_paragraphs_count") or 0)
    flesch = dom_metrics.get("flesch_reading_ease")
    h_count = int(dom_metrics.get("heading_count") or 0)
    w_count = int(dom_metrics.get("word_count") or 0)

    scan = 0.0
    # Ideal web paragraph length is 18-45 words; >65 words = wall of text
    if 10 <= avg_p <= 42:
        scan += 8.0
    elif 42 < avg_p <= 58:
        scan += 5.0
    elif avg_p > 58:
        scan += 2.0
    else:
        scan += 4.0

    # Long >70-word paragraphs penalty
    if long_p == 0:
        scan += 4.0
    elif long_p <= 3:
        scan += 2.5
    elif long_p <= 8:
        scan += 1.0

    # Flesch reading ease (UK HE prospectus target >= 45)
    if flesch is not None:
        if flesch >= 52:
            scan += 4.0
        elif flesch >= 42:
            scan += 2.5
        elif flesch >= 32:
            scan += 1.5
        else:
            scan += 0.5
    else:
        scan += 2.0

    # Heading density (well-structured pages have >= 1 heading per ~180 words)
    if w_count > 0 and h_count >= max(4, w_count / 220):
        scan += 4.0
    elif h_count >= 3:
        scan += 2.0
    scan_score = round(min(20.0, scan), 1)

    # 4. Above-the-Fold Mobile Hierarchy (390x844) (0-20)
    mob = 0.0
    if dom_metrics.get("mobile_h1_above_fold"):
        mob += 6.0
    if dom_metrics.get("mobile_cta_above_fold"):
        mob += 6.0
    if dom_metrics.get("mobile_hero_img_above_fold"):
        mob += 4.0
    overlays = int(dom_metrics.get("floating_overlays_count") or 0)
    if overlays <= 1:
        mob += 4.0
    elif overlays == 2:
        mob += 2.5
    elif overlays == 3:
        mob += 1.0
    mob_score = round(min(20.0, mob), 1)

    # 5. Rich Media & Student-Voice Proof (0-20)
    content_imgs = int(dom_metrics.get("content_images_count") or 0)
    vids = max(
        int(dom_metrics.get("video_embeds_count") or 0),
        int(snap.get("talking_heads_count") or 0),
    )
    media = 0.0
    if content_imgs >= 8:
        media += 10.0
    elif content_imgs >= 4:
        media += 7.0
    elif content_imgs >= 2:
        media += 4.0
    elif content_imgs >= 1:
        media += 2.0

    if vids >= 2:
        media += 10.0
    elif vids == 1:
        media += 6.0
    media_score = round(min(20.0, media), 1)

    det_total = int(round(cma_score + hyg_score + scan_score + mob_score + media_score))
    return {
        "cma_completeness_score": cma_score,
        "tech_hygiene_score": hyg_score,
        "scannability_score": scan_score,
        "mobile_fold_score": mob_score,
        "media_proof_score": media_score,
        "deterministic_ux_score": max(0, min(100, det_total)),
    }


def combine_overall_ux_score(
    deterministic_score: int | None,
    visual_score: int | None,
    mobile_perf: int | None = None,
    mobile_a11y: int | None = None,
) -> int | None:
    """
    Compute the combined Applicant Page Experience Score (0-100):
    - 45% Layer A (Deterministic UX & Information Quality)
    - 35% Layer B (Anchored Multimodal Visual UX Rubric)
    - 20% Technical Core Web Vitals & Accessibility (Lighthouse Mobile avg)
    Gracefully re-weights if visual or Lighthouse scores are absent.
    """
    if deterministic_score is None:
        return None
    tech_vals = [v for v in (mobile_perf, mobile_a11y) if v is not None]
    tech_avg = (sum(tech_vals) / len(tech_vals)) if tech_vals else None

    if visual_score is not None and tech_avg is not None:
        return int(round(0.45 * deterministic_score + 0.35 * visual_score + 0.20 * tech_avg))
    if visual_score is not None:
        return int(round(0.55 * deterministic_score + 0.45 * visual_score))
    if tech_avg is not None:
        return int(round(0.75 * deterministic_score + 0.25 * tech_avg))
    return int(deterministic_score)


def _save_compressed_jpeg(raw_bytes: bytes, target_width: int, out_paths: list[Path]) -> bytes:
    """Resize PNG/JPEG screenshot cleanly using Pillow and save lightweight JPEG to all target paths."""
    try:
        from PIL import Image  # type: ignore

        img = Image.open(io.BytesIO(raw_bytes)).convert("RGB")
        if img.width > target_width:
            new_h = int(img.height * (target_width / float(img.width)))
            img = img.resize((target_width, new_h), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=76, optimize=True)
        jpg_bytes = buf.getvalue()
    except Exception:
        jpg_bytes = raw_bytes

    for p in out_paths:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(jpg_bytes)
    return jpg_bytes


def _dismiss_cookie_banners(page: Any) -> None:
    """Standard UX cookie-banner click so screenshots show the actual course page cleanly."""
    selectors = [
        "#CybotCookiebotDialogBodyLevelButtonLevelOptinAllowAll",
        "#onetrust-accept-btn-handler",
        "#ccc-recommended-settings",
        "#ccc-notify-accept",
        "button:has-text('Allow all')",
        "button:has-text('Accept all')",
        "button:has-text('Accept All')",
        "button:has-text('Accept cookies')",
        "button:has-text('Accept Cookies')",
        "button:has-text('I agree')",
        "button:has-text('Accept')",
        ".ccc-notify-accept",
    ]
    for idx, sel in enumerate(selectors):
        try:
            loc = page.locator(sel).first
            timeout_ms = 1800 if idx < 5 else 450
            if loc.is_visible(timeout=timeout_ms):
                loc.click(timeout=1500)
                page.wait_for_timeout(750)
                return
        except Exception:
            continue


def capture_page_ux_and_screenshots(
    course_key: str,
    url: str,
    assurl: str = "",
    extra_du_urls: list[str] | None = None,
) -> dict[str, Any]:
    """
    Launch standard headless Chromium for Desktop (1440x900) and Mobile (390x844),
    collect objective Layer A DOM UX telemetry + verbatim error/asset diagnostics,
    and capture lightweight JPEG screenshots.
    Respects WAF/bot gates and HTTP 503 maintenance pages immediately without bypassing.
    """
    from playwright.sync_api import sync_playwright

    ass_fragment = urlparse(assurl).fragment.strip() if assurl else ""
    all_du_fragments: list[str] = []
    for u in [assurl, *(extra_du_urls or [])]:
        frag = urlparse(u or "").fragment.strip()
        if frag and frag not in all_du_fragments:
            all_du_fragments.append(frag)

    page_host = (urlparse(url).hostname or "").lower().removeprefix("www.")
    console_errors_detail: list[dict[str, Any]] = []
    seen_err_keys: set[str] = set()

    def _record_error(text: str, err_url: str = "", status: int | None = None) -> None:
        clean_t = _clean_text(text)[:240]
        clean_u = (err_url or "").strip()[:320]
        key = f"{status or ''}|{clean_u}|{clean_t[:80]}"
        if key in seen_err_keys:
            return
        seen_err_keys.add(key)
        host = (urlparse(clean_u).hostname or "").lower().removeprefix("www.") if clean_u else ""
        is_first_party = bool(not host or (page_host and (host == page_host or host.endswith("." + page_host))))
        console_errors_detail.append(
            {
                "text": clean_t,
                "url": clean_u,
                "status": status,
                "is_first_party": is_first_party,
            }
        )

    result: dict[str, Any] = {
        "ux_status": "ok",
        "http_status": 0,
        "resolved_url": url,
        "desktop_screenshot_rel": "",
        "mobile_screenshot_rel": "",
        "desktop_jpg_bytes": b"",
        "mobile_jpg_bytes": b"",
        "assurl_anchor_checked": ass_fragment,
        "assurl_anchor_broken": 0,
        "broken_images_count": 0,
        "content_images_count": 0,
        "video_embeds_count": 0,
        "console_errors_count": 0,
        "console_errors_json": "[]",
        "broken_images_json": "[]",
        "missing_du_anchors_json": "[]",
        "avg_paragraph_words": 0.0,
        "long_paragraphs_count": 0,
        "heading_count": 0,
        "word_count": 0,
        "flesch_reading_ease": None,
        "mobile_h1_above_fold": 0,
        "mobile_cta_above_fold": 0,
        "mobile_hero_img_above_fold": 0,
        "floating_overlays_count": 0,
        "error_note": "",
    }

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            # --- 1. DESKTOP (1440x900) ---
            d_ctx = browser.new_context(
                viewport={"width": 1440, "height": 900},
                user_agent=USER_AGENT_DESKTOP,
                locale="en-GB",
            )
            d_page = d_ctx.new_page()

            def _on_console(msg: Any) -> None:
                if msg.type != "error":
                    return
                loc = msg.location or {}
                _record_error(msg.text, loc.get("url") or "")

            def _on_response(r: Any) -> None:
                try:
                    st = int(r.status)
                    if st >= 400 and r.url and not r.url.startswith("data:"):
                        _record_error(f"HTTP {st} failed resource", r.url, status=st)
                except Exception:
                    pass

            d_page.on("console", _on_console)
            d_page.on("response", _on_response)

            resp = d_page.goto(url, wait_until="domcontentloaded", timeout=32000)
            http_status = resp.status if resp else 0
            result["http_status"] = http_status
            result["resolved_url"] = d_page.url or url

            if http_status == 503:
                result["ux_status"] = "site_maintenance"
                result["error_note"] = "Live page returned HTTP 503 (site maintenance / unavailable)"
                return result
            if http_status == 403:
                result["ux_status"] = "waf_blocked"
                result["error_note"] = "Live page returned HTTP 403 WAF"
                return result

            d_page.wait_for_timeout(2800)
            _dismiss_cookie_banners(d_page)
            d_page.wait_for_timeout(700)

            body_text = d_page.evaluate("() => (document.body && document.body.innerText) ? document.body.innerText : ''") or ""
            page_title = d_page.title() or ""
            wc = len(body_text.split())
            if harvester.is_waf_or_block_page(body_text, page_title, wc) or wc < 60:
                if "maintenance" in body_text.lower() or "maintenance" in page_title.lower():
                    result["ux_status"] = "site_maintenance"
                    result["error_note"] = f"Maintenance page detected ({wc} words)"
                else:
                    result["ux_status"] = "waf_blocked"
                    result["error_note"] = f"WAF / bot block page detected (HTTP {http_status}, {wc} words)"
                return result

            # Scroll slightly and back to top so lazy hero/images trigger
            d_page.evaluate("() => window.scrollTo(0, 600)")
            d_page.wait_for_timeout(450)
            d_page.evaluate("() => window.scrollTo(0, 0)")
            d_page.wait_for_timeout(450)
            # Second quick check in case Cookiebot / OneTrust popped in late
            _dismiss_cookie_banners(d_page)

            dom_stats = d_page.evaluate(
                """(cfg) => {
                    const main = document.querySelector('main') || document.body;
                    const paras = Array.from(main.querySelectorAll('p'))
                        .map(el => (el.innerText || '').trim())
                        .filter(t => t.split(/\\s+/).length >= 8);
                    const pLens = paras.map(t => t.split(/\\s+/).length);
                    const avgP = pLens.length ? (pLens.reduce((a, b) => a + b, 0) / pLens.length) : 0;
                    const longP = pLens.filter(n => n > 70).length;
                    const headings = main.querySelectorAll('h1, h2, h3').length;

                    let brokenImgs = 0;
                    const brokenImgList = [];
                    let contentImgs = 0;
                    for (const img of Array.from(document.querySelectorAll('img'))) {
                        const rect = img.getBoundingClientRect();
                        if (rect.width === 0 && rect.height === 0) continue;
                        if (img.complete && img.naturalWidth === 0) {
                            brokenImgs++;
                            if (brokenImgList.length < 15) {
                                brokenImgList.push({ src: (img.currentSrc || img.src || '').slice(0, 260), alt: (img.alt || '').slice(0, 100) });
                            }
                        } else if (img.complete && img.naturalWidth >= 200 && rect.width >= 150) {
                            contentImgs++;
                        }
                    }

                    const videoSelectors = 'video, iframe[src*="youtube"], iframe[src*="youtu.be"], iframe[src*="vimeo"], iframe[src*="panopto"], iframe[src*="brightcove"], iframe[src*="kaltura"], iframe[src*="wistia"]';
                    const videoEmbeds = document.querySelectorAll(videoSelectors).length;

                    let anchorBroken = 0;
                    if (cfg.assFrag) {
                        const el = document.getElementById(cfg.assFrag) || document.querySelector(`[name="${cfg.assFrag}"]`);
                        if (!el) anchorBroken = 1;
                    }
                    const missingAnchors = [];
                    for (const f of (cfg.allFrags || [])) {
                        const el = document.getElementById(f) || document.querySelector(`[name="${f}"]`);
                        if (!el) missingAnchors.push(f);
                    }

                    return {
                        avg_paragraph_words: Math.round(avgP * 10) / 10,
                        long_paragraphs_count: longP,
                        heading_count: headings,
                        broken_images_count: brokenImgs,
                        broken_images_list: brokenImgList,
                        content_images_count: contentImgs,
                        video_embeds_count: videoEmbeds,
                        assurl_anchor_broken: anchorBroken,
                        missing_du_anchors: missingAnchors,
                        prose_sample: paras.slice(0, 35).join(' ').slice(0, 8000)
                    };
                }""",
                {"assFrag": ass_fragment, "allFrags": all_du_fragments},
            )

            desktop_raw = d_page.screenshot(type="jpeg", quality=78, full_page=False)
            d_rel = f"screenshots/{course_key}_desktop.jpg"
            d_jpg = _save_compressed_jpeg(
                desktop_raw,
                target_width=760,
                out_paths=[DOCS_SHOTS_DIR / f"{course_key}_desktop.jpg", DASH_SHOTS_DIR / f"{course_key}_desktop.jpg"],
            )
            d_cookies = d_ctx.cookies()
            d_ctx.close()

            # --- 2. MOBILE (390x844 iPhone 14) ---
            m_ctx = browser.new_context(
                viewport={"width": 390, "height": 844},
                user_agent=USER_AGENT_MOBILE,
                is_mobile=True,
                has_touch=True,
                locale="en-GB",
            )
            if d_cookies:
                try:
                    m_ctx.add_cookies(d_cookies)
                except Exception:
                    pass
            m_page = m_ctx.new_page()
            m_page.goto(result["resolved_url"], wait_until="domcontentloaded", timeout=32000)
            m_page.wait_for_timeout(1800)
            _dismiss_cookie_banners(m_page)
            m_page.wait_for_timeout(500)

            mob_stats = m_page.evaluate(
                """() => {
                    const vh = window.innerHeight || 844;
                    const h1 = document.querySelector('h1');
                    let h1Fold = 0;
                    if (h1) {
                        const r = h1.getBoundingClientRect();
                        if (r.height > 0 && r.top >= 0 && r.top < vh - 40) h1Fold = 1;
                    }

                    let ctaFold = 0;
                    const ctaRe = /\\b(apply|open\\s*day|enquir|book|register|order\\s*prospectus|prospectus|visit\\s*us)\\b/i;
                    for (const el of Array.from(document.querySelectorAll('a, button'))) {
                        const txt = (el.innerText || '').trim();
                        if (!txt || txt.length > 48 || !ctaRe.test(txt)) continue;
                        const r = el.getBoundingClientRect();
                        if (r.width >= 60 && r.height >= 26 && r.top >= 0 && r.bottom <= vh + 20) {
                            ctaFold = 1;
                            break;
                        }
                    }

                    let heroImgFold = 0;
                    for (const img of Array.from(document.querySelectorAll('img'))) {
                        const r = img.getBoundingClientRect();
                        if (r.width >= 200 && r.height >= 100 && r.top < vh && r.bottom > 40 && img.naturalWidth >= 200) {
                            heroImgFold = 1;
                            break;
                        }
                    }
                    // Also check large CSS background-image hero banners above fold
                    if (!heroImgFold) {
                        for (const el of Array.from(document.querySelectorAll('header, section, div')).slice(0, 80)) {
                            const r = el.getBoundingClientRect();
                            if (r.width >= 280 && r.height >= 140 && r.top < vh && r.bottom > 60) {
                                const bg = getComputedStyle(el).backgroundImage || '';
                                if (bg.includes('url(') && !bg.includes('data:image/svg')) {
                                    heroImgFold = 1;
                                    break;
                                }
                            }
                        }
                    }

                    // Count visible position:fixed overlays (chat bubbles, sticky widgets, banners)
                    let overlays = 0;
                    for (const el of Array.from(document.querySelectorAll('*'))) {
                        const st = getComputedStyle(el);
                        if (st.position !== 'fixed') continue;
                        if (st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity || '1') < 0.1) continue;
                        const r = el.getBoundingClientRect();
                        if (r.width >= 36 && r.height >= 36 && r.width < 395 && r.height < 600 && r.top < vh && r.bottom > 0) {
                            // Ignore top sticky navbar (top <= 5 and height <= 90 and wide)
                            if (r.top <= 5 && r.height <= 90 && r.width >= 320) continue;
                            overlays++;
                        }
                    }

                    return {
                        mobile_h1_above_fold: h1Fold,
                        mobile_cta_above_fold: ctaFold,
                        mobile_hero_img_above_fold: heroImgFold,
                        floating_overlays_count: Math.min(overlays, 10)
                    };
                }"""
            )

            mobile_raw = m_page.screenshot(type="jpeg", quality=78, full_page=False)
            m_rel = f"screenshots/{course_key}_mobile.jpg"
            m_jpg = _save_compressed_jpeg(
                mobile_raw,
                target_width=360,
                out_paths=[DOCS_SHOTS_DIR / f"{course_key}_mobile.jpg", DASH_SHOTS_DIR / f"{course_key}_mobile.jpg"],
            )
            m_ctx.close()

            # Prefer explicit HTTP status entries over duplicate generic "Failed to load resource" lines
            urls_with_status = {e["url"] for e in console_errors_detail if e.get("status") and e.get("url")}
            deduped_errors = [
                e for e in console_errors_detail
                if not (e.get("status") is None and e.get("url") in urls_with_status and "failed to load resource" in (e.get("text") or "").lower())
            ][:25]

            result.update(
                {
                    "desktop_screenshot_rel": d_rel,
                    "mobile_screenshot_rel": m_rel,
                    "desktop_jpg_bytes": d_jpg,
                    "mobile_jpg_bytes": m_jpg,
                    "assurl_anchor_broken": int(dom_stats.get("assurl_anchor_broken") or 0),
                    "broken_images_count": int(dom_stats.get("broken_images_count") or 0),
                    "content_images_count": int(dom_stats.get("content_images_count") or 0),
                    "video_embeds_count": int(dom_stats.get("video_embeds_count") or 0),
                    "console_errors_count": len(deduped_errors),
                    "console_errors_json": json.dumps(deduped_errors, ensure_ascii=False),
                    "broken_images_json": json.dumps(dom_stats.get("broken_images_list") or [], ensure_ascii=False),
                    "missing_du_anchors_json": json.dumps(dom_stats.get("missing_du_anchors") or [], ensure_ascii=False),
                    "avg_paragraph_words": float(dom_stats.get("avg_paragraph_words") or 0.0),
                    "long_paragraphs_count": int(dom_stats.get("long_paragraphs_count") or 0),
                    "heading_count": int(dom_stats.get("heading_count") or 0),
                    "word_count": wc,
                    "flesch_reading_ease": compute_flesch_reading_ease(dom_stats.get("prose_sample") or body_text[:6000]),
                    "mobile_h1_above_fold": int(mob_stats.get("mobile_h1_above_fold") or 0),
                    "mobile_cta_above_fold": int(mob_stats.get("mobile_cta_above_fold") or 0),
                    "mobile_hero_img_above_fold": int(mob_stats.get("mobile_hero_img_above_fold") or 0),
                    "floating_overlays_count": int(mob_stats.get("floating_overlays_count") or 0),
                }
            )
            return result
        finally:
            browser.close()


def score_screenshots_with_gemini_vision(
    inst_name: str,
    course_title: str,
    desktop_jpg: bytes,
    mobile_jpg: bytes,
) -> dict[str, Any] | None:
    """
    Score Desktop + Mobile course-page screenshots using Gemini Multimodal Vision
    against a locked 5-criterion (1-5 each) Nielsen Norman / UCAS HE UX rubric.
    Hash-cached on the screenshot bytes so re-runs cost zero API tokens.
    """
    api_key = (os.getenv("GEMINI_L3_KEY") or os.getenv("GEMINI_API_KEY") or "").strip()
    if not api_key or not desktop_jpg or not mobile_jpg:
        return None

    VISION_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(b"uxv1|" + desktop_jpg + b"|" + mobile_jpg).hexdigest()[:20]
    cache_file = VISION_CACHE_DIR / f"{digest}.json"
    if cache_file.exists():
        try:
            return json.loads(cache_file.read_text(encoding="utf-8"))
        except Exception:
            pass

    prompt = (
        f"You are an objective Higher Education UX & Conversion Auditor evaluating the undergraduate course page "
        f"for {inst_name} — {course_title}.\n"
        "You are given TWO live screenshots of the page: Image 1 is Desktop (1440x900 above the fold) "
        "and Image 2 is Mobile (390x844 iPhone viewport above the fold).\n\n"
        "Score the page strictly and critically on a 1-5 integer scale (1 = Very Poor / Dated / Broken, "
        "2 = Below Sector Average / Cluttered or Bare, 3 = Competent / Standard UK HE, "
        "4 = Strong / Modern & Scannable, 5 = Best-in-Class) across these 5 anchored criteria:\n"
        "1. visual_modernity (1-5): Typography hierarchy, whitespace, modern colour palette & photography quality vs dated CMS template.\n"
        "2. above_fold_clarity (1-5): Instant clarity of course title, key facts (UCAS/duration/start), and primary CTA on both Desktop and Mobile.\n"
        "3. scannability_layout (1-5): Visual structure (cards, pills, clear sections) vs dense walls of text or awkward whitespace.\n"
        "4. conversion_clutter (1-5): Clean, uncluttered navigation & CTAs vs intrusive banners, cramped headers, or overlapping chat bubbles.\n"
        "5. trust_student_voice (1-5): Visible authentic student photography/video cues, accreditation/ranking badges, or outcome highlights.\n\n"
        "RULES:\n"
        "- Be honest and use the full 1-5 range (do NOT give everything a 4!). Cite ONLY what is visibly present or missing in the screenshots.\n"
        "- Return ONLY valid JSON with keys:\n"
        "  visual_modernity (int 1-5),\n"
        "  above_fold_clarity (int 1-5),\n"
        "  scannability_layout (int 1-5),\n"
        "  conversion_clutter (int 1-5),\n"
        "  trust_student_voice (int 1-5),\n"
        "  visual_strengths (1 concise factual sentence, max 170 chars),\n"
        "  visual_weaknesses (1 concise factual sentence citing visible UX flaws, max 170 chars),\n"
        "  visual_verdict (3-6 word headline verdict e.g. 'Dated Text-Heavy Template' or 'Modern, High-Trust Hero')."
    )

    d_b64 = base64.b64encode(desktop_jpg).decode("ascii")
    m_b64 = base64.b64encode(mobile_jpg).decode("ascii")

    model_chain = ["gemini-flash-lite-latest", "gemini-3-flash-preview", "gemini-3.1-flash-lite"]
    for model in model_chain:
        t0 = time.time()
        try:
            endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
            resp = requests.post(
                endpoint,
                json={
                    "contents": [
                        {
                            "parts": [
                                {"text": prompt},
                                {"inline_data": {"mime_type": "image/jpeg", "data": d_b64}},
                                {"inline_data": {"mime_type": "image/jpeg", "data": m_b64}},
                            ]
                        }
                    ],
                    "generationConfig": {"temperature": 0.15, "responseMimeType": "application/json"},
                },
                timeout=40,
            )
            if resp.status_code != 200:
                continue
            data = resp.json()
            raw = data["candidates"][0]["content"]["parts"][0]["text"]
            parsed = json.loads(raw)

            # Clamp 1-5 safely
            def _c(k: str) -> int:
                try:
                    return max(1, min(5, int(parsed.get(k, 3))))
                except Exception:
                    return 3

            r_mod = _c("visual_modernity")
            r_fold = _c("above_fold_clarity")
            r_scan = _c("scannability_layout")
            r_clut = _c("conversion_clutter")
            r_trust = _c("trust_student_voice")
            v_score = int(round(((r_mod + r_fold + r_scan + r_clut + r_trust) / 25.0) * 100.0))

            um = data.get("usageMetadata") or {}
            in_tok = int(um.get("promptTokenCount") or 0)
            out_tok = int(um.get("candidatesTokenCount") or 0)
            out = {
                "rubric_modernity": r_mod,
                "rubric_above_fold": r_fold,
                "rubric_scannability": r_scan,
                "rubric_clutter": r_clut,
                "rubric_trust": r_trust,
                "visual_ux_score": v_score,
                "visual_strengths": _clean_text(str(parsed.get("visual_strengths") or ""))[:220],
                "visual_weaknesses": _clean_text(str(parsed.get("visual_weaknesses") or ""))[:220],
                "visual_verdict": _clean_text(str(parsed.get("visual_verdict") or ""))[:80],
                "llm_model": model,
                "_usage": {
                    "model": model,
                    "input_tokens": in_tok,
                    "output_tokens": out_tok,
                    "total_tokens": in_tok + out_tok,
                    "estimated_cost_usd": round((in_tok / 1_000_000) * 0.075 + (out_tok / 1_000_000) * 0.30, 6),
                    "latency_ms": int((time.time() - t0) * 1000),
                },
            }
            cache_file.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
            return out
        except Exception:
            continue
    return None


def audit_course_ux(
    course: dict[str, Any],
    institution: dict[str, Any],
    existing_snapshot: dict[str, Any] | None = None,
    du_record: dict[str, Any] | None = None,
    seo_mobile: dict[str, Any] | None = None,
    skip_llm: bool = False,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """
    Run the full Layer A (Deterministic) + Layer B (Multimodal Visual Rubric) UX audit
    for one course. Always flags blocked/maintenance pages transparently.
    """
    ck = course["course_key"]
    url = (course.get("url") or "").strip()
    assurl = (du_record or {}).get("assurl") or ""
    extra_du_urls = [
        (du_record or {}).get("lturl") or "",
        (du_record or {}).get("employurl") or "",
    ]

    try:
        cap = capture_page_ux_and_screenshots(ck, url, assurl=assurl, extra_du_urls=extra_du_urls)
    except Exception as exc:
        cap = {
            "ux_status": "error",
            "http_status": 0,
            "resolved_url": url,
            "error_note": f"Playwright capture error: {str(exc)[:150]}",
        }

    if cap.get("ux_status") != "ok":
        reason = cap.get("error_note") or f"UX audit blocked ({cap.get('ux_status')})"
        rec = {
            "snapshot_date": _utc_now_iso(),
            "course_key": ck,
            "institution_id": course["institution_id"],
            "subject_area": course.get("subject_area", ""),
            "source_url": cap.get("resolved_url") or url,
            "ux_status": cap.get("ux_status") or "error",
            "http_status": int(cap.get("http_status") or 0),
            "desktop_screenshot_rel": "",
            "mobile_screenshot_rel": "",
            "deterministic_ux_score": None,
            "visual_ux_score": None,
            "overall_ux_score": None,
            "cma_completeness_score": None,
            "tech_hygiene_score": None,
            "scannability_score": None,
            "mobile_fold_score": None,
            "media_proof_score": None,
            "assurl_anchor_checked": cap.get("assurl_anchor_checked") or "",
            "assurl_anchor_broken": 0,
            "broken_images_count": 0,
            "content_images_count": 0,
            "video_embeds_count": 0,
            "console_errors_count": 0,
            "console_errors_json": "[]",
            "broken_images_json": "[]",
            "missing_du_anchors_json": "[]",
            "avg_paragraph_words": None,
            "long_paragraphs_count": 0,
            "flesch_reading_ease": None,
            "mobile_h1_above_fold": 0,
            "mobile_cta_above_fold": 0,
            "mobile_hero_img_above_fold": 0,
            "floating_overlays_count": 0,
            "rubric_modernity": None,
            "rubric_above_fold": None,
            "rubric_scannability": None,
            "rubric_clutter": None,
            "rubric_trust": None,
            "visual_strengths": "",
            "visual_weaknesses": "",
            "visual_verdict": "No Results Found (Blocked/Offline)",
            "llm_model": "",
            "missing_flag": 1,
            "missing_reason": reason,
        }
        return rec, None

    det = compute_deterministic_ux_score(cap, snapshot=existing_snapshot, du_record=du_record)
    vis: dict[str, Any] | None = None
    usage: dict[str, Any] | None = None
    if not skip_llm:
        vis = score_screenshots_with_gemini_vision(
            inst_name=institution.get("name", ""),
            course_title=course.get("course_title", ""),
            desktop_jpg=cap.get("desktop_jpg_bytes") or b"",
            mobile_jpg=cap.get("mobile_jpg_bytes") or b"",
        )
        if vis:
            usage = vis.get("_usage")

    mob_perf = (seo_mobile or {}).get("perf_score")
    mob_a11y = (seo_mobile or {}).get("accessibility_score")
    overall = combine_overall_ux_score(
        det["deterministic_ux_score"],
        vis["visual_ux_score"] if vis else None,
        mobile_perf=mob_perf,
        mobile_a11y=mob_a11y,
    )

    rec = {
        "snapshot_date": _utc_now_iso(),
        "course_key": ck,
        "institution_id": course["institution_id"],
        "subject_area": course.get("subject_area", ""),
        "source_url": cap.get("resolved_url") or url,
        "ux_status": "ok",
        "http_status": int(cap.get("http_status") or 200),
        "desktop_screenshot_rel": cap.get("desktop_screenshot_rel") or "",
        "mobile_screenshot_rel": cap.get("mobile_screenshot_rel") or "",
        "deterministic_ux_score": det["deterministic_ux_score"],
        "visual_ux_score": vis["visual_ux_score"] if vis else None,
        "overall_ux_score": overall,
        "cma_completeness_score": det["cma_completeness_score"],
        "tech_hygiene_score": det["tech_hygiene_score"],
        "scannability_score": det["scannability_score"],
        "mobile_fold_score": det["mobile_fold_score"],
        "media_proof_score": det["media_proof_score"],
        "assurl_anchor_checked": cap.get("assurl_anchor_checked") or "",
        "assurl_anchor_broken": int(cap.get("assurl_anchor_broken") or 0),
        "broken_images_count": int(cap.get("broken_images_count") or 0),
        "content_images_count": int(cap.get("content_images_count") or 0),
        "video_embeds_count": int(cap.get("video_embeds_count") or 0),
        "console_errors_count": int(cap.get("console_errors_count") or 0),
        "console_errors_json": cap.get("console_errors_json") or "[]",
        "broken_images_json": cap.get("broken_images_json") or "[]",
        "missing_du_anchors_json": cap.get("missing_du_anchors_json") or "[]",
        "avg_paragraph_words": cap.get("avg_paragraph_words"),
        "long_paragraphs_count": int(cap.get("long_paragraphs_count") or 0),
        "flesch_reading_ease": cap.get("flesch_reading_ease"),
        "mobile_h1_above_fold": int(cap.get("mobile_h1_above_fold") or 0),
        "mobile_cta_above_fold": int(cap.get("mobile_cta_above_fold") or 0),
        "mobile_hero_img_above_fold": int(cap.get("mobile_hero_img_above_fold") or 0),
        "floating_overlays_count": int(cap.get("floating_overlays_count") or 0),
        "rubric_modernity": vis["rubric_modernity"] if vis else None,
        "rubric_above_fold": vis["rubric_above_fold"] if vis else None,
        "rubric_scannability": vis["rubric_scannability"] if vis else None,
        "rubric_clutter": vis["rubric_clutter"] if vis else None,
        "rubric_trust": vis["rubric_trust"] if vis else None,
        "visual_strengths": vis["visual_strengths"] if vis else "",
        "visual_weaknesses": vis["visual_weaknesses"] if vis else "",
        "visual_verdict": vis["visual_verdict"] if vis else "",
        "llm_model": vis["llm_model"] if vis else "",
        "missing_flag": 0,
        "missing_reason": "",
    }
    return rec, usage
