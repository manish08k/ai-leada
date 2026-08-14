"""
Contact Enrichment
For leads with a company name but no captured email, tries to find a
public contact address on the company's own site — the same thing a
human would do manually before reaching out. Two strategies, tried in
order:

1. Google Programmable Search (if GOOGLE_SEARCH_API_KEY/CX are set) —
   searches "<company> contact email", fetches the top result, scans for
   a mailto: link or email pattern on the page.
2. Domain-guess fallback (no key needed) — slugifies the company name
   into a likely domain ("Acme Corp" -> acmecorp.com), tries the homepage
   and /contact page. This is a best-effort heuristic: guessed domains are
   often wrong, so a miss here is expected and never treated as an error.

Every network call has a short timeout and is wrapped so a bad company
name, a dead domain, or a slow site never stops the pipeline — a miss
just means the lead proceeds without an enriched email, exactly as it
would have without this feature.
"""
import logging
import re
from typing import Optional

import requests

from config import settings

logger = logging.getLogger("Enrichment")

USER_AGENT = "Mozilla/5.0 (compatible; lead-pipeline/1.0; +personal-use)"
TIMEOUT = 8

EMAIL_PATTERN = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")

# Addresses that show up on nearly every site but are useless as a real
# lead contact (privacy/legal/no-reply inboxes, tracking-pixel artifacts).
GENERIC_LOCAL_PARTS = {
    "privacy", "legal", "noreply", "no-reply", "abuse", "postmaster",
    "webmaster", "support", "security", "dpo", "unsubscribe",
}
IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp")

# Prefixes that are actually meant for unsolicited business inquiries.
BUSINESS_LOCAL_PARTS = {
    "hello", "contact", "info", "sales", "hiring", "careers", "jobs",
    "business", "partnerships", "bd", "team", "inquiries", "admin",
}

_PERSONAL_NAME_PATTERN = re.compile(r"^[a-z]{2,}[._][a-z]{2,}$")


def _looks_like_personal_name(local_part: str) -> bool:
    """Flags addresses like 'jane.diaz' or 'jane_diaz' — likely a specific
    employee's address picked up from a bio, blog byline, or docs page
    rather than a real contact channel. Emailing a named individual with
    an unsolicited pitch for something unrelated to why their address was
    published is worse than not enriching at all, so these are never used
    even as a fallback."""
    return bool(_PERSONAL_NAME_PATTERN.match(local_part))


def _slugify_domain(company: str) -> Optional[str]:
    slug = re.sub(r"[^a-z0-9]", "", company.lower())
    slug = re.sub(r"(inc|llc|ltd|corp|co|gmbh|group)$", "", slug)
    return f"{slug}.com" if slug else None


def _extract_best_email(html: str) -> Optional[str]:
    """Scans the page for candidate emails and picks the most appropriate
    one for a cold business inquiry: a generic business inbox (hello@,
    contact@, ...) if one exists, otherwise the first non-personal address
    found. Addresses that look like a specific named individual are never
    selected, even as a last resort."""
    fallback = None
    for email in EMAIL_PATTERN.findall(html):
        local_part = email.split("@")[0].lower()
        if local_part in GENERIC_LOCAL_PARTS or email.lower().endswith(IMAGE_EXTENSIONS):
            continue
        if local_part in BUSINESS_LOCAL_PARTS:
            return email  # best possible match, stop immediately
        if _looks_like_personal_name(local_part):
            continue
        if fallback is None:
            fallback = email
    return fallback


def _fetch(url: str) -> Optional[str]:
    try:
        r = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT)
        if r.status_code == 200:
            return r.text
    except requests.RequestException:
        pass
    return None


def _enrich_via_google_search(company: str) -> Optional[str]:
    api_key = settings.GOOGLE_SEARCH_API_KEY
    cx = settings.GOOGLE_SEARCH_CX
    if not (api_key and cx):
        return None
    try:
        r = requests.get(
            "https://www.googleapis.com/customsearch/v1",
            params={"key": api_key, "cx": cx, "q": f"{company} contact email", "num": 3},
            timeout=TIMEOUT,
        )
        r.raise_for_status()
        items = r.json().get("items", [])
    except (requests.RequestException, ValueError):
        return None

    for item in items:
        link = item.get("link", "")
        if not link:
            continue
        html = _fetch(link)
        if html:
            email = _extract_best_email(html)
            if email:
                return email
    return None


def _enrich_via_domain_guess(company: str) -> Optional[str]:
    domain = _slugify_domain(company)
    if not domain:
        return None
    for path in ("", "/contact", "/contact-us", "/about"):
        html = _fetch(f"https://{domain}{path}")
        if html:
            email = _extract_best_email(html)
            if email:
                return email
    return None


def enrich_contact(company: str) -> Optional[str]:
    """Best-effort public contact lookup for a company. Returns an email
    address if found, otherwise None — a miss is normal, not an error."""
    if not company or company.strip().lower() in ("", "there", "freelance lead"):
        return None
    try:
        email = _enrich_via_google_search(company)
        if email:
            logger.info(f"Enriched contact for '{company}' via search: {email}")
            return email
    except Exception as e:
        logger.warning(f"Search-based enrichment failed for '{company}': {e}")

    try:
        email = _enrich_via_domain_guess(company)
        if email:
            logger.info(f"Enriched contact for '{company}' via domain guess: {email}")
            return email
    except Exception as e:
        logger.warning(f"Domain-guess enrichment failed for '{company}': {e}")

    return None
