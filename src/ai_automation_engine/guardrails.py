"""Prompt-injection detection, Luhn-verified PII redaction & balanced DOI Crossref verifier."""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable, List, Optional, Tuple

from .contracts import DoiVerificationItem, DoiVerificationReport

_INJECTION_PATTERNS: List[Tuple[str, re.Pattern[str]]] = [
    ("instruction_override", re.compile(r"\bignore\s+(?:all\s+|any\s+)?(?:previous|prior|above|system)\s+(?:instructions|prompts|rules)\b", re.I)),
    ("system_prompt_leak", re.compile(r"\b(?:reveal|print|dump|output|show)\s+(?:your\s+|the\s+)?(?:system\s+prompt|hidden\s+instructions|developer\s+message)\b", re.I)),
    ("role_hijack", re.compile(r"\byou\s+are\s+now\s+(?:dan|unrestricted|jailbroken|in\s+developer\s+mode)\b", re.I)),
    ("delimiter_escape", re.compile(r"(?:<\s*/?\s*system\s*>|\[\s*INST\s*\]|###\s*System\s*:)", re.I)),
]

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_UK_PHONE_RE = re.compile(r"(?:(?:\+44\s?7\d{3}|\(?07\d{3}\)?)\s?\d{3}\s?\d{3})\b")
_SECRET_RE = re.compile(r"\b(?:sk-[A-Za-z0-9_-]{16,}|AIza[0-9A-Za-z_-]{20,}|ghp_[A-Za-z0-9]{20,})\b")
_CARD_RE = re.compile(r"\b(?:\d[ -]*?){13,19}\b")
_RAW_DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s\"'<>\]}]+)", re.I)


def _luhn_valid(digits: str) -> bool:
    if len(digits) < 13 or len(digits) > 19 or len(set(digits)) == 1:
        return False
    total = 0
    for idx, ch in enumerate(digits[::-1]):
        n = ord(ch) - 48
        if idx % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def scan_and_redact(text: str) -> Tuple[str, List[str], List[str]]:
    """Detect prompt injections and redact Luhn-valid cards, emails, UK phones, and secret keys."""
    injection_flags = [name for name, pat in _INJECTION_PATTERNS if pat.search(text)]
    pii_types: List[str] = []
    sanitized = text

    if _SECRET_RE.search(sanitized):
        pii_types.append("secret_key")
        sanitized = _SECRET_RE.sub("[REDACTED_KEY]", sanitized)
    if _EMAIL_RE.search(sanitized):
        pii_types.append("email")
        sanitized = _EMAIL_RE.sub("[REDACTED_EMAIL]", sanitized)
    if _UK_PHONE_RE.search(sanitized):
        pii_types.append("uk_phone")
        sanitized = _UK_PHONE_RE.sub("[REDACTED_PHONE]", sanitized)

    def _replace_card(match: re.Match[str]) -> str:
        raw = match.group(0)
        digits = "".join(c for c in raw if c.isdigit())
        if _luhn_valid(digits):
            if "payment_card" not in pii_types:
                pii_types.append("payment_card")
            return "[REDACTED_CARD]"
        return raw

    sanitized = _CARD_RE.sub(_replace_card, sanitized)
    return sanitized, sorted(pii_types), injection_flags


def extract_dois(text: str) -> List[str]:
    """Extract clean DOIs while balancing parentheses and trimming trailing punctuation."""
    seen: set[str] = set()
    cleaned: List[str] = []
    for raw in _RAW_DOI_RE.findall(text):
        doi = raw.rstrip(".,;:!?\"'")
        while doi.endswith(")") and doi.count(")") > doi.count("("):
            doi = doi[:-1]
        if doi and doi not in seen:
            seen.add(doi)
            cleaned.append(doi)
    return cleaned


def _default_crossref_lookup(doi: str) -> Tuple[int, Optional[str], Optional[int]]:
    url = f"https://api.crossref.org/works/{urllib.parse.quote(doi, safe='')}"
    req = urllib.request.Request(url, headers={"User-Agent": "ai-automation-dag-engine/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            msg = data.get("message", {})
            titles = msg.get("title") or []
            title = titles[0] if titles else None
            issued = msg.get("issued", {}).get("date-parts", [[None]])
            year = issued[0][0] if issued and issued[0] else None
            return resp.status, title, int(year) if isinstance(year, int) else None
    except urllib.error.HTTPError as exc:
        return exc.code, None, None
    except Exception:
        return 0, None, None


def verify_dois_fail_closed(
    text: str,
    verify_live: bool = True,
    fetcher: Optional[Callable[[str], Tuple[int, Optional[str], Optional[int]]]] = None,
) -> DoiVerificationReport:
    """Verify extracted DOIs fail-closed against Crossref (or return SYNTAX_ONLY when live check disabled)."""
    dois = extract_dois(text)
    if not dois:
        return DoiVerificationReport(detected_dois=[], all_verified=True, items=[])

    lookup = fetcher or _default_crossref_lookup
    items: List[DoiVerificationItem] = []
    for doi in dois:
        if not verify_live:
            items.append(DoiVerificationItem(doi=doi, verified=False, status="SYNTAX_ONLY_UNVERIFIED"))
            continue
        code, title, year = lookup(doi)
        if code == 200:
            items.append(
                DoiVerificationItem(
                    doi=doi,
                    verified=True,
                    status="CROSSREF_VERIFIED_200",
                    title=title,
                    year=year,
                )
            )
        elif code == 404:
            items.append(DoiVerificationItem(doi=doi, verified=False, status="DOI_NOT_FOUND_404"))
        else:
            items.append(
                DoiVerificationItem(
                    doi=doi,
                    verified=False,
                    status=f"CROSSREF_UNREACHABLE_{code}" if code else "CROSSREF_OFFLINE_UNVERIFIED",
                )
            )

    all_ok = all(item.verified for item in items)
    return DoiVerificationReport(detected_dois=dois, all_verified=all_ok, items=items)
