"""
Competitor CRM & Nurture Email "Mystery Shopper" Ingester (Area 2).
Connects read-only to a dedicated Gmail inbox via IMAP (App Password in .env),
matches incoming university CRM emails automatically by sender domain/display name
(no suspicious +alias required), detects CRM platform from headers, redacts the
mystery-shopper persona before storage, and runs hash-gated Gemini tagging for
funnel stage, personalisation (1-5), key hook, and urgency tactics.
"""

from __future__ import annotations

import email
import hashlib
import imaplib
import json
import os
import re
import time
from datetime import datetime, timezone
from email.header import decode_header
from email.utils import parseaddr, parsedate_to_datetime
from pathlib import Path
from typing import Any

import requests
from bs4 import BeautifulSoup
from dotenv import load_dotenv

import extractor
import storage

BASE_DIR = Path(__file__).resolve().parent
SIGNUPS_FILE = BASE_DIR / "data" / "mystery_signups.json"

# Institution matching rules: (institution_id, sender/body domain hints, brand name hints)
INST_MATCH_RULES: list[tuple[str, list[str], list[str]]] = [
    ("hull", ["hull.ac.uk"], ["university of hull", "hull university"]),
    ("leeds-beckett", ["leedsbeckett.ac.uk"], ["leeds beckett"]),
    ("york-st-john", ["yorksj.ac.uk"], ["york st john"]),
    ("lincoln", ["lincoln.ac.uk"], ["university of lincoln"]),
    ("sheffield-hallam", ["shu.ac.uk"], ["sheffield hallam"]),
    ("bradford", ["bradford.ac.uk"], ["university of bradford"]),
    ("northumbria", ["northumbria.ac.uk"], ["northumbria university"]),
    ("teesside", ["tees.ac.uk"], ["teesside university"]),
    ("york", ["york.ac.uk"], ["university of york"]),
    ("leeds", ["leeds.ac.uk"], ["university of leeds"]),
    ("sheffield", ["sheffield.ac.uk"], ["university of sheffield"]),
    ("ntu", ["ntu.ac.uk"], ["nottingham trent"]),
    ("portsmouth", ["port.ac.uk"], ["university of portsmouth"]),
    ("coventry", ["coventry.ac.uk"], ["coventry university"]),
    ("dmu", ["dmu.ac.uk"], ["de montfort"]),
    ("salford", ["salford.ac.uk"], ["university of salford"]),
]

CRM_HEADER_PATTERNS: list[tuple[str, str]] = [
    ("Salesforce / Marketing Cloud", r"(exacttarget|salesforce|pardot|mc\.s\d+\.)"),
    ("Dotdigital", r"(dotdigital|dotmailer|dmtrk\.net|r1-mailer)"),
    ("GeckoEngage", r"(geckoform|geckoengage|geckolabs)"),
    ("HubSpot", r"(hubspot|hs-email|hubspotemail)"),
    ("Mailchimp", r"(mailchimp|mcsv\.net|mandrillapp)"),
    ("Microsoft Dynamics / ClickDimensions", r"(dynamics\.com|clickdimensions|mkt\.dynamics)"),
    ("SendGrid", r"(sendgrid\.net)"),
    ("Amazon SES", r"(amazonses\.com)"),
    ("Campaign Monitor", r"(cmail\d+\.com|createsend)"),
]

EMAIL_CLASSIFY_PROMPT = """You are a UK Higher Education CRM & Recruitment analyst for the University of Hull.
Classify this real university prospective-student nurture email into structured JSON.

Return ONLY valid JSON:
{
  "funnel_stage": "Auto-Responder | Welcome | Open Day Push | Accommodation & City | Student Story | Bursary & Finance | Application / UCAS | Clearing | General Nurture",
  "personalisation_score": integer 1 to 5 (1=generic mass blast, 3=mentions name or study level, 5=tailored to subject + stage + personal hook),
  "key_hook": "1 concise sentence describing the main selling angle and primary CTA",
  "urgency_tactic": "Deadline countdown | Limited places | Social proof / Ranking | Financial incentive | Event invite | None"
}
"""


def _decode_hdr(val: str | None) -> str:
    if not val:
        return ""
    parts = decode_header(val)
    out = []
    for chunk, enc in parts:
        if isinstance(chunk, bytes):
            out.append(chunk.decode(enc or "utf-8", errors="ignore"))
        else:
            out.append(str(chunk))
    return re.sub(r"\s+", " ", "".join(out)).strip()


def _detect_crm_platform(raw_headers: str) -> str:
    low = raw_headers.lower()
    for name, pat in CRM_HEADER_PATTERNS:
        if re.search(pat, low):
            return name
    return "In-House / Unidentified"


def _match_institution(sender_addr: str, sender_name: str, subject: str, body_text: str) -> str | None:
    addr_low = sender_addr.lower()
    # 1. Exact sender domain match (most reliable)
    for iid, domains, _ in INST_MATCH_RULES:
        if any(dom in addr_low for dom in domains):
            return iid
    # 2. Display name + subject match
    hdr_blob = f"{sender_name} {subject}".lower()
    for iid, domains, brands in INST_MATCH_RULES:
        if any(b in hdr_blob for b in brands) or any(dom in hdr_blob for dom in domains):
            return iid
    # 3. Body/footer match (for third-party CRM senders)
    body_low = body_text[:3000].lower()
    for iid, domains, brands in INST_MATCH_RULES:
        if any(b in body_low for b in brands) or any(dom in body_low for dom in domains):
            return iid
    return None


def _redact_persona(text: str, mailbox: str, persona_name: str = "Ricky Lambert") -> str:
    """Strip personal mailbox and persona name before saving/exporting to public GitHub JSON."""
    out = text or ""
    if mailbox:
        out = re.sub(re.escape(mailbox), "[redacted-email]", out, flags=re.I)
    if persona_name:
        for tok in [persona_name, persona_name.split()[0]]:
            if len(tok) >= 4:
                out = re.sub(rf"\b{re.escape(tok)}\b", "[Applicant]", out, flags=re.I)
    return out


def _extract_body_and_links(msg: email.message.Message) -> tuple[str, int]:
    plain_parts: list[str] = []
    html_parts: list[str] = []
    if msg.is_multipart():
        for part in msg.walk():
            ctype = (part.get_content_type() or "").lower()
            disp = str(part.get("Content-Disposition") or "").lower()
            if "attachment" in disp:
                continue
            try:
                raw = part.get_payload(decode=True)
                if not raw:
                    continue
                charset = part.get_content_charset() or "utf-8"
                decoded = raw.decode(charset, errors="ignore")
            except Exception:
                continue
            if ctype == "text/plain":
                plain_parts.append(decoded)
            elif ctype == "text/html":
                html_parts.append(decoded)
    else:
        try:
            raw = msg.get_payload(decode=True) or b""
            decoded = raw.decode(msg.get_content_charset() or "utf-8", errors="ignore")
            if (msg.get_content_type() or "").lower() == "text/html":
                html_parts.append(decoded)
            else:
                plain_parts.append(decoded)
        except Exception:
            pass

    cta_count = 0
    if html_parts:
        soup = BeautifulSoup("\n".join(html_parts), "html.parser")
        cta_count = len({a.get("href", "") for a in soup.find_all("a", href=True) if str(a.get("href", "")).startswith("http")})
        html_text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
    else:
        html_text = ""

    plain_text = re.sub(r"\s+", " ", " ".join(plain_parts)).strip()
    body = plain_text if len(plain_text) >= 80 else html_text
    return body[:5000], cta_count


def _classify_email_gemini(inst_id: str, subject: str, body: str) -> dict[str, Any]:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key or api_key == "your_gemini_api_key_here":
        return {
            "funnel_stage": "General Nurture",
            "personalisation_score": None,
            "key_hook": subject[:140],
            "urgency_tactic": "None",
            "llm_model": "",
        }
    model = os.getenv("GEMINI_MODEL", extractor.DEFAULT_GEMINI_MODEL).strip()
    candidates = [model] + [m for m in extractor.FALLBACK_MODELS if m != model]
    payload = {
        "system_instruction": {"parts": [{"text": EMAIL_CLASSIFY_PROMPT}]},
        "contents": [{"role": "user", "parts": [{"text": f"University: {inst_id}\nSubject: {subject}\n\nBody:\n{body[:2500]}"}]}],
        "generationConfig": {"temperature": 0.1, "responseMimeType": "application/json"},
    }
    headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}
    for m in candidates:
        try:
            r = requests.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent",
                headers=headers,
                json=payload,
                timeout=30,
            )
            if r.status_code in (404, 429, 500, 503):
                time.sleep(0.8)
                continue
            if r.status_code != 200:
                continue
            txt = r.json()["candidates"][0]["content"]["parts"][0]["text"]
            parsed = json.loads(txt)
            return {
                "funnel_stage": str(parsed.get("funnel_stage") or "General Nurture")[:60],
                "personalisation_score": int(parsed.get("personalisation_score") or 3),
                "key_hook": str(parsed.get("key_hook") or subject)[:260],
                "urgency_tactic": str(parsed.get("urgency_tactic") or "None")[:80],
                "llm_model": m,
            }
        except Exception:
            continue
    return {
        "funnel_stage": "General Nurture",
        "personalisation_score": None,
        "key_hook": subject[:140],
        "urgency_tactic": "None",
        "llm_model": "",
    }


def _load_signup_timestamps() -> dict[str, datetime]:
    if not SIGNUPS_FILE.exists():
        return {}
    try:
        data = json.loads(SIGNUPS_FILE.read_text(encoding="utf-8"))
        out: dict[str, datetime] = {}
        for iid, info in (data.get("signups") or {}).items():
            ts = str((info or {}).get("signed_up_at") or "").strip()
            if ts:
                dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                out[iid] = dt
        return out
    except Exception:
        return {}


def run_email_pulse(skip_llm: bool = False, max_emails: int = 150) -> None:
    load_dotenv(BASE_DIR / ".env")
    storage.init_db()
    cfg_path = BASE_DIR / "config.json"
    if cfg_path.exists():
        storage.sync_config_to_db(json.loads(cfg_path.read_text(encoding="utf-8")))

    mailbox = os.getenv("MYSTERY_EMAIL_ADDRESS", "").strip()
    app_pw = os.getenv("MYSTERY_EMAIL_APP_PASSWORD", "").strip()
    persona = os.getenv("MYSTERY_PERSONA_NAME", "Ricky Lambert").strip()
    imap_host = os.getenv("MYSTERY_IMAP_HOST", "imap.gmail.com").strip()

    if not mailbox or not app_pw:
        print("  [CRM Email Pulse] Set MYSTERY_EMAIL_ADDRESS and MYSTERY_EMAIL_APP_PASSWORD in .env first.")
        print("  See MYSTERY_SHOPPER_SIGNUP_PACK.md for 60-second Gmail App Password setup.")
        return

    signups = _load_signup_timestamps()
    print(f"=== Area 2: Competitor CRM & Nurture Email Pulse ({mailbox}) ===")
    try:
        imap = imaplib.IMAP4_SSL(imap_host)
        imap.login(mailbox, app_pw)
        imap.select("INBOX", readonly=True)
    except Exception as exc:
        print(f"  [IMAP ERROR] Could not connect to {imap_host}: {exc}")
        return

    typ, data = imap.uid("search", None, "ALL")
    if typ != "OK" or not data or not data[0]:
        print("  [CRM Email Pulse] Inbox is empty — no emails found yet.")
        imap.logout()
        return

    uids = data[0].split()[-max_emails:]
    print(f"  Scanning {len(uids)} message(s) in INBOX...")
    inserted = 0
    matched = 0

    for uid_bytes in uids:
        uid = uid_bytes.decode("utf-8", errors="ignore")
        typ, msg_data = imap.uid("fetch", uid, "(RFC822)")
        if typ != "OK" or not msg_data or not isinstance(msg_data[0], tuple):
            continue
        raw_bytes = msg_data[0][1]
        msg = email.message_from_bytes(raw_bytes)

        sender_name, sender_addr = parseaddr(_decode_hdr(msg.get("From")))
        sender_domain = sender_addr.split("@")[-1].lower() if "@" in sender_addr else ""
        subject = _decode_hdr(msg.get("Subject"))
        body_raw, cta_count = _extract_body_and_links(msg)

        inst_id = _match_institution(sender_addr, sender_name, subject, body_raw)
        if not inst_id:
            continue
        matched += 1

        try:
            recv_dt = parsedate_to_datetime(msg.get("Date"))
            if recv_dt.tzinfo is None:
                recv_dt = recv_dt.replace(tzinfo=timezone.utc)
            received_iso = recv_dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        except Exception:
            recv_dt = datetime.now(timezone.utc)
            received_iso = recv_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

        resp_mins = None
        if inst_id in signups:
            delta = (recv_dt - signups[inst_id]).total_seconds() / 60.0
            if delta >= 0:
                resp_mins = int(round(delta))

        header_blob = "\n".join(f"{k}: {v}" for k, v in msg.items())
        crm_hint = _detect_crm_platform(header_blob)
        clean_subject = _redact_persona(subject, mailbox, persona)
        clean_body = _redact_persona(body_raw, mailbox, persona)
        chash = hashlib.sha256(f"{inst_id}:{clean_subject}:{clean_body[:800]}".encode("utf-8")).hexdigest()[:24]

        tag = (
            {"funnel_stage": "General Nurture", "personalisation_score": None, "key_hook": clean_subject[:140], "urgency_tactic": "None", "llm_model": ""}
            if skip_llm
            else _classify_email_gemini(inst_id, clean_subject, clean_body)
        )

        ok = storage.save_competitor_email(
            {
                "message_uid": f"gmail-{uid}",
                "institution_id": inst_id,
                "received_at": received_iso,
                "response_mins": resp_mins,
                "sender_name": sender_name[:120],
                "sender_domain": sender_domain[:120],
                "crm_platform_hint": crm_hint,
                "subject": clean_subject[:260],
                "snippet": clean_body[:380],
                "funnel_stage": tag["funnel_stage"],
                "personalisation_score": tag["personalisation_score"],
                "key_hook": tag["key_hook"],
                "urgency_tactic": tag["urgency_tactic"],
                "cta_count": cta_count,
                "content_hash": chash,
                "llm_model": tag["llm_model"],
            }
        )
        if ok:
            inserted += 1
            print(f"    [+] {inst_id:16s} | {tag['funnel_stage']:20s} | Pers={tag['personalisation_score']}/5 | {clean_subject[:65]}")

    imap.logout()
    print(f"  [CRM Email Pulse] Matched {matched} university email(s); saved {inserted} new record(s).")
    storage.export_fabric_star_schema()
    storage.export_dashboard_json()


if __name__ == "__main__":
    run_email_pulse()
