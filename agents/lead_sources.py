"""
Lead Sources
Pluggable "find me clients" adapters. Each function returns a list of
normalized dicts: {source, source_url, title, snippet, company, contact_email}

IMPORTANT — read before wiring in real credentials:
Freelancer.com, Upwork and Fiverr all prohibit scraping/bot access to their
project feeds in their Terms of Service, and their anti-bot systems will
usually just break a Selenium scraper anyway. The reliable, ToS-safe way to
pull leads from them is their **official APIs** with your own account token.
Where a platform doesn't offer one (Fiverr buyer requests), this module
gives you a CSV-import fallback instead of a scraper.

RemoteOK and We Work Remotely, on the other hand, publish free public
JSON/RSS feeds specifically for this kind of use — no key, no login, no
ToS problem — so those are wired up as real, working scrapers below.
"""
LEAD_SOURCES_VERSION = "2026-07-25-mojibake-fix"

import csv
import json
import logging
import re as _re
import xml.etree.ElementTree as ET
from typing import Dict, List, Optional

import requests

from config import settings

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("LeadSources")

USER_AGENT = "Mozilla/5.0 (compatible; lead-pipeline/1.0; +personal-use)"

_BUDGET_AMOUNT_PATTERN = _re.compile(
    r"\$\s?\d+(?:,\d{3})*(?:\.\d+)?(?:\s?-\s?\$?\s?\d+(?:,\d{3})*(?:\.\d+)?)?"
    r"(?:\s?(?:/|per)\s?(?:hr|hour|day|week|month))?",
    _re.IGNORECASE,
)
_BUDGET_TYPE_PATTERN = _re.compile(r"\b(?:fixed price|hourly)\b", _re.IGNORECASE)


def strip_budget_mentions(text: str) -> str:
    """Removes budget/rate mentions from text, leaving whatever descriptive
    content remains. Used to tell 'this sentence is just the price' apart
    from 'this sentence has real project detail'."""
    if not text:
        return ""
    stripped = _BUDGET_AMOUNT_PATTERN.sub("", text)
    stripped = _BUDGET_TYPE_PATTERN.sub("", stripped)
    return stripped.strip(" |,-")


def extract_budget(text: str) -> str:
    """Pulls a budget/rate mention out of free text so leads can be
    prioritized by pay before you spend time reading each one. Prefers a
    concrete dollar amount ('$500', '$44 - $54') over a generic type label
    ('Fixed Price', 'Hourly') when both appear, since the amount is more
    useful for triage."""
    if not text:
        return ""
    amount = _BUDGET_AMOUNT_PATTERN.search(text)
    if amount:
        return amount.group(0).strip()
    type_label = _BUDGET_TYPE_PATTERN.search(text)
    return type_label.group(0).strip() if type_label else ""


def _fix_mojibake(text: str) -> str:
    """RemoteOK's own feed sometimes double-encodes UTF-8 (e.g. 'Júnior'
    gets served as literal 'JÃºnior' — the raw UTF-8 bytes for ú, mis-read
    as Latin-1 and re-escaped). That's baked into their JSON, not something
    a client-side charset fix can solve. Ã/Â followed by another character
    is the signature of this specific corruption, so only repair when we
    see it — re-interpreting the text as Latin-1 bytes and decoding as
    UTF-8 recovers the original."""
    if not text or ("Ã" not in text and "Â" not in text):
        return text
    try:
        return text.encode("latin-1").decode("utf-8")
    except (UnicodeDecodeError, UnicodeEncodeError):
        return text  # not actually mis-encoded (e.g. real accented text plus a stray Ã) — leave as-is


# ---------------- RemoteOK (free public JSON feed, no key needed) ----------------
def find_leads_remoteok(query: str, limit: int = 20) -> List[Dict]:
    """Pulls straight from https://remoteok.com/api — RemoteOK's own free,
    public, no-auth JSON feed, built for exactly this kind of consumption.
    Per RemoteOK's usage terms we keep a direct, un-redirected link back to
    each listing (done below via source_url)."""
    url = "https://remoteok.com/api"
    try:
        r = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=15)
        r.raise_for_status()
        # requests sometimes mis-detects the charset for this feed and
        # mangles accented characters (e.g. "JÃºnior" instead of "Júnior").
        # The feed is UTF-8, so decode it explicitly rather than trusting
        # requests' auto-detected encoding.
        data = json.loads(r.content.decode("utf-8"))
    except (requests.RequestException, ValueError) as e:
        logger.warning(f"RemoteOK fetch failed: {e}")
        return []

    query_terms = [t for t in query.lower().split() if t]
    scored = []
    for job in data:
        if not isinstance(job, dict) or "position" not in job:
            continue  # first item is a legal/meta notice, not a job
        tags = " ".join(job.get("tags", []) or []).lower()
        haystack = " ".join([
            job.get("position", ""), job.get("company", ""), tags,
            job.get("description", "") or "",
        ]).lower()
        score = sum(1 for term in query_terms if term in haystack)
        if query_terms and score == 0:
            continue
        scored.append((score, job))

    # Prefer listings matching every search word; only fall back to partial
    # matches if nothing hit all of them, so "python automation" doesn't
    # surface unrelated "Legal Automation" postings when better matches exist.
    if query_terms:
        best = max(score for score, _ in scored) if scored else 0
        scored = [(s, j) for s, j in scored if s == best] if best == len(query_terms) else scored
        scored.sort(key=lambda pair: pair[0], reverse=True)

    leads = []
    for score, job in scored:
        leads.append({
            "source": "remoteok",
            "source_url": job.get("url", ""),
            "title": _fix_mojibake(job.get("position", "")),
            "snippet": _fix_mojibake((job.get("description") or "")[:300]),
            "company": _fix_mojibake(job.get("company", "")),
            "contact_email": "",  # apply via the listing's own link
        })
        if len(leads) >= limit:
            break
    return leads


# ---------------- We Work Remotely (free public RSS feed, no key needed) ----------------
WWR_FEEDS = {
    "all": "https://weworkremotely.com/remote-jobs.rss",
    "programming": "https://weworkremotely.com/categories/remote-programming-jobs.rss",
    "design": "https://weworkremotely.com/categories/remote-design-jobs.rss",
    "devops": "https://weworkremotely.com/categories/remote-devops-sysadmin-jobs.rss",
    "sales_marketing": "https://weworkremotely.com/categories/remote-sales-and-marketing-jobs.rss",
    "management_finance": "https://weworkremotely.com/categories/remote-management-and-finance-jobs.rss",
    "customer_support": "https://weworkremotely.com/categories/remote-customer-support-jobs.rss",
}


def find_leads_weworkremotely(query: str, category: str = "all", limit: int = 20) -> List[Dict]:
    """Pulls from We Work Remotely's own public RSS feeds — no key, no login.
    Titles come formatted as 'Company: Job Title', which we split below."""
    url = WWR_FEEDS.get(category, WWR_FEEDS["all"])
    try:
        r = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=15)
        r.raise_for_status()
        # Force UTF-8 rather than trusting requests' auto-detected encoding,
        # which otherwise mangles accented characters in some responses.
        root = ET.fromstring(r.content.decode("utf-8"))
    except (requests.RequestException, ET.ParseError, UnicodeDecodeError) as e:
        logger.warning(f"We Work Remotely fetch failed: {e}")
        return []

    query_terms = [t for t in query.lower().split() if t]
    scored = []
    for item in root.iter("item"):
        raw_title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        description = (item.findtext("description") or "")
        company, _, job_title = raw_title.partition(":")
        job_title = job_title.strip() or raw_title
        company = company.strip()

        haystack = f"{raw_title} {description}".lower()
        score = sum(1 for term in query_terms if term in haystack)
        if query_terms and score == 0:
            continue
        scored.append((score, company, job_title, link, description))

    if query_terms:
        best = max(s for s, *_ in scored) if scored else 0
        if best == len(query_terms):
            scored = [row for row in scored if row[0] == best]
        scored.sort(key=lambda row: row[0], reverse=True)

    leads = []
    for score, company, job_title, link, description in scored:
        leads.append({
            "source": "weworkremotely",
            "source_url": link,
            "title": _fix_mojibake(job_title),
            "snippet": _fix_mojibake(description[:300]),
            "company": _fix_mojibake(company),
            "contact_email": "",
        })
        if len(leads) >= limit:
            break
    return leads


# ---------------- Working Nomads (free public JSON feed, no key needed) ----------------
def _strip_html(html: str) -> str:
    return _re.sub(r"<[^>]+>", " ", html or "").replace("&amp;", "&").strip()


def find_leads_workingnomads(query: str, limit: int = 20) -> List[Dict]:
    """Pulls from https://www.workingnomads.com/api/exposed_jobs/ — Working
    Nomads' own free, public, no-auth JSON feed. Verified live: no key,
    no login, no ToS issue (it's an open endpoint built for this)."""
    url = "https://www.workingnomads.com/api/exposed_jobs/"
    try:
        r = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=15)
        r.raise_for_status()
        data = json.loads(r.content.decode("utf-8"))
    except (requests.RequestException, ValueError) as e:
        logger.warning(f"Working Nomads fetch failed: {e}")
        return []

    query_terms = [t for t in query.lower().split() if t]
    scored = []
    for job in data:
        if not isinstance(job, dict) or "title" not in job:
            continue
        tags = job.get("tags", "") or ""
        plain_desc = _strip_html(job.get("description", ""))
        haystack = " ".join([
            job.get("title", ""), job.get("company_name", ""), tags, plain_desc,
        ]).lower()
        score = sum(1 for term in query_terms if term in haystack)
        if query_terms and score == 0:
            continue
        scored.append((score, job, plain_desc))

    if query_terms:
        best = max(s for s, *_ in scored) if scored else 0
        if best == len(query_terms):
            scored = [row for row in scored if row[0] == best]
        scored.sort(key=lambda row: row[0], reverse=True)

    leads = []
    for score, job, plain_desc in scored:
        leads.append({
            "source": "workingnomads",
            "source_url": job.get("url", ""),
            "title": _fix_mojibake(job.get("title", "")),
            "snippet": _fix_mojibake(plain_desc[:300]),
            "company": _fix_mojibake(job.get("company_name", "")),
            "contact_email": "",
        })
        if len(leads) >= limit:
            break
    return leads


# ---------------- freelancermap.com (public HTML, no key, no login) ----------------
def find_leads_freelancermap(query: str, limit: int = 20) -> List[Dict]:
    """Scrapes https://www.freelancermap.com/projects — a genuine freelance
    IT-project marketplace (not a general job board). Verified public and
    indexable (meta-robots: index,follow), server-rendered plain HTML, no
    login wall to browse. This is a real HTML scrape rather than a JSON/RSS
    API like the other free sources, so it's more fragile if the site
    changes its markup — company-name extraction in particular is a
    best-effort heuristic. Title/URL extraction is solid: every project
    detail link on the site follows the pattern /project/<slug>, which is
    what this targets."""
    from bs4 import BeautifulSoup

    url = "https://www.freelancermap.com/projects"
    try:
        r = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=15)
        r.raise_for_status()
        soup = BeautifulSoup(r.content.decode("utf-8", errors="replace"), "html.parser")
    except requests.RequestException as e:
        logger.warning(f"freelancermap fetch failed: {e}")
        return []

    query_terms = [t for t in query.lower().split() if t]
    scored = []
    seen_urls = set()
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if not _re.match(r"^/project/[^/]+$", href):
            continue
        title = a.get_text(strip=True)
        if not title or href in seen_urls:
            continue
        seen_urls.add(href)

        # Best-effort company name: freelancermap lists the client/agency
        # name as plain text immediately before the project title link.
        company = ""
        prev = a.find_previous(string=True)
        if prev and prev.strip() and not prev.strip().startswith("http"):
            company = prev.strip()

        full_url = "https://www.freelancermap.com" + href
        haystack = f"{title} {company}".lower()
        score = sum(1 for term in query_terms if term in haystack)
        if query_terms and score == 0:
            continue
        scored.append((score, title, company, full_url))

    if query_terms:
        best = max(s for s, *_ in scored) if scored else 0
        if best == len(query_terms):
            scored = [row for row in scored if row[0] == best]
        scored.sort(key=lambda row: row[0], reverse=True)

    leads = []
    for score, title, company, full_url in scored:
        leads.append({
            "source": "freelancermap",
            "source_url": full_url,
            "title": _fix_mojibake(title),
            "snippet": "",
            "company": _fix_mojibake(company),
            "contact_email": "",
        })
        if len(leads) >= limit:
            break
    return leads


# ---------------- Guru.com (public HTML, no key, no login) ----------------
GURU_SKILL_CATEGORIES = {
    "programming": "programming-development",
    "design": "design-art",
    "writing": "writing-translation",
    "admin": "administrative-secretarial",
    "sales": "sales-marketing",
    "business": "business-finance",
    "engineering": "engineering-architecture",
    "all": "all-skills",
}


def find_leads_guru(query: str, category: str = "all", limit: int = 20) -> List[Dict]:
    """Scrapes https://www.guru.com/m/find/freelance-jobs/<category>/ — a
    genuine freelance marketplace, verified public and indexable
    (meta-robots: index,follow), plain server-rendered HTML, no login wall,
    no JS rendering needed. Job links follow the pattern /jobs/<slug>/<id>."""
    from bs4 import BeautifulSoup

    slug = GURU_SKILL_CATEGORIES.get(category, GURU_SKILL_CATEGORIES["all"])
    url = f"https://www.guru.com/m/find/freelance-jobs/{slug}/"
    try:
        r = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=15)
        r.raise_for_status()
        soup = BeautifulSoup(r.content.decode("utf-8", errors="replace"), "html.parser")
    except requests.RequestException as e:
        logger.warning(f"Guru.com fetch failed: {e}")
        return []

    query_terms = [t for t in query.lower().split() if t]
    scored = []
    seen = set()
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if not _re.match(r"^/jobs/[^/]+/\d+$", href) and not _re.match(r"^https://www\.guru\.com/jobs/[^/]+/\d+$", href):
            continue
        title = a.get_text(strip=True)
        if not title or href in seen:
            continue
        seen.add(href)

        # The job's short description sits after the title within the same
        # listing block; grab the enclosing container's text and strip the
        # title out of it, rather than searching document-order-next (which
        # incorrectly matches the title's own text first).
        snippet = ""
        container = a.find_parent(["div", "li", "article"]) or a.parent
        if container:
            full_text = container.get_text(separator=" ", strip=True)
            snippet = full_text.replace(title, "", 1).strip()

        full_url = href if href.startswith("http") else "https://www.guru.com" + href
        haystack = f"{title} {snippet}".lower()
        score = sum(1 for term in query_terms if term in haystack)
        if query_terms and score == 0:
            continue
        scored.append((score, title, snippet, full_url))

    if query_terms:
        best = max(s for s, *_ in scored) if scored else 0
        if best == len(query_terms):
            scored = [row for row in scored if row[0] == best]
        scored.sort(key=lambda row: row[0], reverse=True)

    leads = []
    for score, title, snippet, full_url in scored:
        leads.append({
            "source": "guru",
            "source_url": full_url,
            "title": _fix_mojibake(title),
            "snippet": _fix_mojibake(snippet[:300]),
            "company": "",
            "contact_email": "",
        })
        if len(leads) >= limit:
            break
    return leads


# ---------------- Freelancer.com (official API) ----------------
def find_leads_freelancer(query: str, limit: int = 20) -> List[Dict]:
    """Searches active projects via the official Freelancer.com API.
    Needs FREELANCER_OAUTH_TOKEN in .env (Freelancer Developer portal ->
    create an app -> generate a personal OAuth token). This hits the same
    /api/projects/0.1/projects endpoint Freelancer's own SDK uses, so it
    won't get your account flagged the way a scraper would."""
    token = settings.FREELANCER_OAUTH_TOKEN
    if not token:
        logger.info("[DRY RUN] No FREELANCER_OAUTH_TOKEN set — skipping Freelancer.com search.")
        return []
    url = "https://www.freelancer.com/api/projects/0.1/projects/active"
    headers = {"Freelancer-OAuth-V1": token}
    params = {"query": query, "limit": limit, "full_description": True, "job_details": True}
    r = requests.get(url, headers=headers, params=params, timeout=15)
    r.raise_for_status()
    data = r.json().get("result", {}).get("projects", [])
    leads = []
    for p in data:
        leads.append({
            "source": "freelancer",
            "source_url": f"https://www.freelancer.com/projects/{p.get('seo_url', p.get('id'))}",
            "title": p.get("title"),
            "snippet": (p.get("preview_description") or "")[:300],
            "company": p.get("owner_id", ""),
            "contact_email": "",  # Freelancer hides client emails; contact via their platform
        })
    return leads


# ---------------- Upwork (official API, partner-gated) ----------------
def find_leads_upwork(query: str, limit: int = 20) -> List[Dict]:
    """Upwork's public Jobs Search API now requires an approved partner
    application (not just an API key) — see upwork.com/developer/. Until
    UPWORK_ACCESS_TOKEN is configured with an approved app, this dry-runs
    so the rest of your pipeline still works end-to-end."""
    token = settings.UPWORK_ACCESS_TOKEN
    if not token:
        logger.info("[DRY RUN] No UPWORK_ACCESS_TOKEN set — skipping Upwork search.")
        return []
    url = "https://api.upwork.com/v3/jobs/search"
    headers = {"Authorization": f"Bearer {token}"}
    params = {"q": query, "paging": f"0;{limit}"}
    r = requests.get(url, headers=headers, params=params, timeout=15)
    r.raise_for_status()
    jobs = r.json().get("jobs", [])
    leads = []
    for j in jobs:
        leads.append({
            "source": "upwork",
            "source_url": j.get("url", ""),
            "title": j.get("title"),
            "snippet": (j.get("snippet") or "")[:300],
            "company": j.get("client", {}).get("company_name", ""),
            "contact_email": "",
        })
    return leads


# ---------------- Fiverr (no public leads API) ----------------
def find_leads_fiverr_from_csv(csv_path: str) -> List[Dict]:
    """Fiverr has no public API for buyer requests. If you manually copy
    buyer-request details you're interested in into a CSV
    (columns: title, snippet, source_url), this ingests them into the same
    pipeline so they still get de-duped, tracked and drafted for you."""
    leads = []
    try:
        with open(csv_path, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                leads.append({
                    "source": "fiverr",
                    "source_url": row.get("source_url", ""),
                    "title": row.get("title", ""),
                    "snippet": row.get("snippet", ""),
                    "company": "",
                    "contact_email": row.get("contact_email", ""),
                })
    except FileNotFoundError:
        logger.info(f"[DRY RUN] No Fiverr CSV found at {csv_path} — skipping.")
    return leads


# ---------------- General web (public business listings you're allowed to query) ----------------
def find_leads_web_search(query: str, api_key: Optional[str] = None,
                           cx: Optional[str] = None, limit: int = 10) -> List[Dict]:
    """Uses Google Programmable Search (official API, needs your own
    GOOGLE_SEARCH_API_KEY + GOOGLE_SEARCH_CX) to find businesses/posts
    matching your query — e.g. "hiring freelance <your skill>" — instead of
    scraping search results pages, which violates Google's ToS."""
    api_key = api_key or settings.GOOGLE_SEARCH_API_KEY
    cx = cx or settings.GOOGLE_SEARCH_CX
    if not (api_key and cx):
        logger.info("[DRY RUN] No GOOGLE_SEARCH_API_KEY/CX set — skipping web search.")
        return []
    url = "https://www.googleapis.com/customsearch/v1"
    params = {"key": api_key, "cx": cx, "q": query, "num": min(limit, 10)}
    r = requests.get(url, params=params, timeout=15)
    r.raise_for_status()
    items = r.json().get("items", [])
    leads = []
    for it in items:
        leads.append({
            "source": "web",
            "source_url": it.get("link", ""),
            "title": it.get("title", ""),
            "snippet": it.get("snippet", ""),
            "company": "",
            "contact_email": "",
        })
    return leads


SOURCE_REGISTRY = {
    "freelancer": find_leads_freelancer,
    "upwork": find_leads_upwork,
    "web": find_leads_web_search,
    "remoteok": find_leads_remoteok,
    "weworkremotely": find_leads_weworkremotely,
    "workingnomads": find_leads_workingnomads,
    "freelancermap": find_leads_freelancermap,
    "guru": find_leads_guru,
}
