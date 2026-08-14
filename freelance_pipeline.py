"""
Freelance Client Pipeline
Find leads -> de-dupe -> score by relevance/budget -> draft outreach ->
hold for approval -> send -> sync to CRM -> detect replies -> multi-stage
auto-follow-up -> report on the whole funnel -> export to CSV.

Usage
-----
1) Discover + draft + score + sync to CRM (safe to run repeatedly):
    python freelance_pipeline.py discover "python automation" --platforms remoteok weworkremotely

2) Review what's waiting for your sign-off (highest-scored first):
    python freelance_pipeline.py review

3) Approve one / approve everything pending:
    python freelance_pipeline.py approve 3
    python freelance_pipeline.py approve-all

4) Check your inbox for replies and auto-mark matching leads:
    python freelance_pipeline.py check-replies

5) Multi-stage auto-follow-up (day 3 nudge, day 7 second touch, day 14 final):
    python freelance_pipeline.py follow-up

6) Full funnel report + conversion rates + top sources:
    python freelance_pipeline.py report

7) Export everything to CSV for backup / spreadsheet analysis:
    python freelance_pipeline.py export leads_backup.csv
"""
import argparse
import csv as csv_module
import json
import logging

from agents.lead_store import LeadStore, find_similar_in
from agents.lead_sources import (
    find_leads_freelancer, find_leads_upwork,
    find_leads_web_search, find_leads_fiverr_from_csv,
    find_leads_remoteok, find_leads_weworkremotely,
    find_leads_workingnomads, find_leads_freelancermap,
    find_leads_guru, extract_budget, strip_budget_mentions,
)
from agents.email_agent import EmailAgent
from agents.crm_agent import CRMAgent
from agents.enrichment import enrich_contact
from config import settings

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("FreelancePipeline")

store = LeadStore()
mailer = EmailAgent()
crm = CRMAgent()  # uses CRM_PROVIDER from .env; dry-runs safely if no credentials set

# Multi-stage follow-up cadence: (days since last contact, tone)
FOLLOWUP_STAGES = [
    (3, "Just checking in about {topic}, it's been a few days since we last spoke. "
        "Would love to hear your thoughts."),
    (7, "Circling back on {topic} one more time - happy to answer any questions "
        "or share more detail if that would help you decide."),
    (14, "Last note on {topic} - I don't want to keep bugging you, so I'll leave "
         "this here. Feel free to reach out any time if it's still relevant."),
]


def _extract_crm_id(crm_result: dict) -> str:
    """CRM providers don't share a response shape (HubSpot: {'id': ...},
    Pipedrive/Zoho/Salesforce: often {'data': [...]} or {'data': {...}}),
    and a real API can legitimately return an empty 'data' list on a
    partial success. Pulls the id defensively across every shape instead
    of assuming one, so a mismatched or empty response degrades to 'no id
    captured' instead of raising."""
    if not isinstance(crm_result, dict):
        return ""
    if crm_result.get("id"):
        return str(crm_result["id"])
    data = crm_result.get("data")
    if isinstance(data, dict):
        return str(data.get("id", ""))
    if isinstance(data, list) and data and isinstance(data[0], dict):
        return str(data[0].get("id", ""))
    return ""


def _dedupe_key(lead: dict) -> str:
    return lead.get("contact_email") or lead.get("source_url") or lead.get("title", "")


def _score_lead(lead: dict, query_terms: list) -> int:
    """+1 per matched keyword in title/snippet, +2 if a budget/rate is
    mentioned (signals a serious client), +1 if a direct contact email was
    captured (lower-friction outreach than applying through a platform)."""
    haystack = f"{lead.get('title', '')} {lead.get('snippet', '')}".lower()
    score = sum(1 for t in query_terms if t in haystack)
    if extract_budget(lead.get("snippet", "")):
        score += 2
    if lead.get("contact_email"):
        score += 1
    return score


def _build_context(lead: dict, budget: str) -> str:
    """Builds a less-generic outreach message: references the actual
    budget if one was stated, and pulls in a short real detail from the
    listing's own description so it doesn't read as a copy-paste template."""
    title = lead.get("title", "your project")
    source = lead.get("source", "")
    snippet = (lead.get("snippet") or "").strip()

    detail = ""
    if snippet:
        # Grab a short slice of the actual description as a concrete detail,
        # skipping any sentence that's just the budget/price statement
        # itself (already covered by budget_line below) so the message
        # doesn't repeat the same fragment twice.
        for sentence in snippet.split("."):
            candidate = sentence.strip()
            if not candidate:
                continue
            remainder = strip_budget_mentions(candidate)
            if len(remainder) < 8:  # sentence is essentially just the price/type label
                continue
            if 15 < len(candidate) < 160:
                detail = f" I noticed you mentioned: \"{candidate}.\" — that's exactly the kind of work I focus on."
                break

    budget_line = f" I saw the budget listed as {budget}, which works for me." if budget else ""

    return (
        f"I came across your listing \"{title}\" on {source} and think I'd be "
        f"a strong fit.{detail}{budget_line} I'd love to chat about your project "
        f"and how I can help."
    )


SCRAPE_ONLY_PLATFORMS = ["remoteok", "weworkremotely", "workingnomads", "freelancermap", "guru"]
API_PLATFORMS = ["freelancer", "upwork", "web"]  # dry-run safely if no key is set
ALL_PLATFORMS = SCRAPE_ONLY_PLATFORMS + API_PLATFORMS + ["fiverr"]

_SOURCE_FUNCS = {
    "freelancer": find_leads_freelancer,
    "upwork": find_leads_upwork,
    "web": find_leads_web_search,
    "remoteok": find_leads_remoteok,
    "weworkremotely": find_leads_weworkremotely,
    "workingnomads": find_leads_workingnomads,
    "freelancermap": find_leads_freelancermap,
    "guru": find_leads_guru,
}


def _call_with_retry(func, query, attempts=3, base_delay=1.5):
    """Retries a source fetch on transient failure (network blip, timeout,
    momentary 5xx) with exponential backoff, so a single bad moment doesn't
    cost an entire source's results for the cycle. Does not retry on the
    last attempt's exception — that one propagates to the caller, which
    already isolates it per-source."""
    import time
    last_exc = None
    for attempt in range(attempts):
        try:
            return func(query)
        except Exception as e:
            last_exc = e
            if attempt < attempts - 1:
                delay = base_delay * (2 ** attempt)
                logger.info(f"Retrying after transient failure ({e}), waiting {delay:.1f}s...")
                time.sleep(delay)
    raise last_exc


def _fetch_all_sources(query: str, platforms: list) -> list:
    """Calls every requested source, retrying transient failures before
    giving up (see _call_with_retry), and catching/logging any failure
    that survives retries so one bad source never stops the others from
    running — essential once this runs unattended on a schedule."""
    all_new = []
    for platform in platforms:
        if platform == "fiverr":
            try:
                all_new += find_leads_fiverr_from_csv(settings.FIVERR_CSV_PATH)
            except Exception as e:
                logger.warning(f"Source 'fiverr' failed, skipping: {e}")
            continue
        func = _SOURCE_FUNCS.get(platform)
        if not func:
            continue
        try:
            results = _call_with_retry(func, query)
            all_new += results
            logger.info(f"Source '{platform}': {len(results)} result(s)")
        except Exception as e:
            logger.warning(f"Source '{platform}' failed after retries, skipping: {e}")
    return all_new


def discover(query: str, platforms: list, min_score: int = 0, auto_approve_score: int = None,
             enrich_contacts: bool = False):
    """Pulls leads from each requested platform (failures isolated per
    source, see _fetch_all_sources), skips duplicates (exact + fuzzy),
    scores each new one, drafts personalized outreach, and syncs to your
    CRM. Leads below --min-score are tracked but not drafted. Leads at or
    above --auto-approve-score are approved and sent immediately with no
    manual review — use deliberately, not as the default. With
    enrich_contacts=True, leads with a company but no email get a
    best-effort public contact lookup (agents/enrichment.py) before
    scoring, so more leads qualify for direct email outreach instead of
    platform-only contact."""
    all_new = _fetch_all_sources(query, platforms)

    query_terms = [t for t in query.lower().split() if t]
    created_ids, low_priority_ids, auto_approved_ids = [], [], []

    # One query for the whole batch instead of one per candidate lead;
    # newly-created leads get appended below so intra-batch duplicates
    # (same posting returned by two sources in this same run) are still
    # caught without hitting the DB again.
    recent_leads = store.active_recent_leads()

    for lead in all_new:
        key = _dedupe_key(lead)
        if not key:
            continue

        if store.exists(key):
            continue  # exact repeat (same URL/email) — no need to log, this is the normal case on re-runs

        similar = find_similar_in(lead.get("title", ""), lead.get("company", ""), recent_leads)
        if similar:
            logger.info(
                f"Skipping likely-duplicate lead \"{lead.get('title')}\" — "
                f"looks like lead #{similar['id']} ({similar['title']}, {similar['source']})"
            )
            continue

        if enrich_contacts and not lead.get("contact_email") and lead.get("company"):
            try:
                found = enrich_contact(lead["company"])
                if found:
                    lead["contact_email"] = found
                    key = _dedupe_key(lead)  # recompute now that we have a real email
            except Exception as e:
                logger.warning(f"Enrichment failed for '{lead.get('company')}', continuing without it: {e}")

        score = _score_lead(lead, query_terms)
        budget = extract_budget(lead.get("snippet", ""))

        lead_id = store.add_lead(
            source=lead["source"], dedupe_key=key,
            client_name=lead.get("company") or "there",
            company=lead.get("company", ""),
            contact_email=lead.get("contact_email", ""),
            title=lead.get("title", ""),
            snippet=lead.get("snippet", ""),
            source_url=lead.get("source_url", ""),
            score=score, budget=budget,
        )
        if lead_id is None:
            continue  # duplicate, already tracked

        recent_leads.append({"id": lead_id, "title": lead.get("title", ""),
                              "company": lead.get("company", "")})

        if score < min_score:
            store.mark_status(lead_id, "low_priority")
            low_priority_ids.append(lead_id)
            continue

        created_ids.append(lead_id)

        try:
            crm_result = crm.create_lead(
                name=lead.get("company") or "Freelance lead",
                email=lead.get("contact_email", ""),
                company=lead.get("company", ""),
                freelance_source=lead.get("source", ""),
                freelance_score=str(score),
            )
            crm_id = _extract_crm_id(crm_result)
            if crm_id:
                store.set_crm_id(lead_id, str(crm_id))
        except Exception as e:
            logger.warning(f"CRM sync failed for lead #{lead_id}: {e}")

        try:
            body = mailer.draft_personalized_email(
                name="there",
                context=_build_context(lead, budget),
            )
            store.save_draft(lead_id, subject=f"Re: {lead.get('title', 'your project')}", body=body)
        except Exception as e:
            logger.warning(f"Drafting failed for lead #{lead_id}, left as 'new': {e}")
            continue

        if auto_approve_score is not None and score >= auto_approve_score:
            try:
                approve_and_send(lead_id)
                auto_approved_ids.append(lead_id)
            except Exception as e:
                logger.warning(f"Auto-approve failed for lead #{lead_id}, left pending review: {e}")

    logger.info(
        f"Discovered {len(all_new)} raw result(s): {len(created_ids)} drafted, "
        f"{len(auto_approved_ids)} auto-approved+sent, "
        f"{len(low_priority_ids)} tracked as low-priority (score < {min_score})."
    )
    return created_ids


def review():
    pending = store.list_by_status("drafted")
    if not pending:
        print("Nothing pending review.")
        return
    pending.sort(key=lambda l: l["score"], reverse=True)
    for lead in pending:
        budget_str = f" | Budget: {lead['budget']}" if lead["budget"] else ""
        print(f"\n--- Lead #{lead['id']} ({lead['source']}) | Score: {lead['score']}{budget_str} ---")
        print(f"Title:   {lead['title']}")
        print(f"URL:     {lead['source_url']}")
        print(f"Contact: {lead['contact_email'] or '(none captured - reply via platform)'}")
        print(f"Subject: {lead['draft_subject']}")
        print(f"Body:\n{lead['draft_body']}")
    print(f"\n{len(pending)} lead(s) waiting for approval, highest-scored first. "
          f"Run `python freelance_pipeline.py approve <id>` to send.")


def approve_and_send(lead_id: int):
    lead = store.get(lead_id)
    if not lead:
        print(f"No lead #{lead_id}")
        return
    if lead["status"] not in ("drafted", "approved"):
        print(f"Lead #{lead_id} is '{lead['status']}', not ready to send.")
        return
    store.approve(lead_id)
    if lead["contact_email"]:
        try:
            mailer.send_email(lead["contact_email"], lead["draft_subject"], lead["draft_body"])
        except Exception as e:
            logger.warning(f"Send failed for lead #{lead_id}, left as 'approved' for retry: {e}")
            return
    else:
        logger.info(
            f"Lead #{lead_id} has no direct email - reply via the platform's "
            f"own messaging using this drafted text:\n{lead['draft_body']}"
        )
    store.mark_sent(lead_id)
    print(f"Lead #{lead_id} approved and sent.")


def approve_all():
    sent, failed = 0, 0
    for lead in store.list_by_status("drafted"):
        before = store.get(lead["id"])["status"]
        approve_and_send(lead["id"])
        after = store.get(lead["id"])["status"]
        if after == "sent":
            sent += 1
        elif after == before or after == "approved":
            failed += 1
    if failed:
        print(f"\n{sent} sent, {failed} failed and left as 'approved' — retry with "
              f"`approve <id>` once the issue (e.g. email creds/network) is fixed.")


def check_replies():
    """Reads unseen inbox messages and marks any matching a sent lead's
    subject line as 'replied' - dry-runs safely if no email creds are set."""
    try:
        messages = mailer.read_inbox(unseen_only=True, limit=50)
    except Exception as e:
        logger.warning(f"Inbox check failed, skipping this run: {e}")
        return
    if not messages:
        print("No new messages (or no email credentials configured).")
        return
    sent = {l["draft_subject"].lower(): l for l in store.list_by_status("sent")}
    matched = 0
    for msg in messages:
        subj = msg["subject"].lower().replace("re: re:", "re:")
        for draft_subject, lead in sent.items():
            if draft_subject.replace("re: ", "") in subj or subj in draft_subject:
                store.mark_replied(lead["id"])
                matched += 1
                print(f"Lead #{lead['id']} ({lead['title']}) marked as replied - from {msg['from']}")
                break
    print(f"\nChecked {len(messages)} message(s), matched {matched} to open leads.")
    return matched


def follow_up():
    """Multi-stage auto-follow-up: day 3 nudge, day 7 second touch, day 14
    final note - only for leads with a real contact email and no reply."""
    total_sent = 0
    for days, template in FOLLOWUP_STAGES:
        stale = store.list_stale_sent(days=days)
        for lead in stale:
            topic = lead["title"] or "your project"
            try:
                body = mailer.draft_personalized_email(name="there", context=template.format(topic=topic))
                mailer.send_email(lead["contact_email"], f"Following up: {topic}", body)
                store.mark_followed_up(lead["id"])
                total_sent += 1
                print(f"Stage {days}-day follow-up sent for lead #{lead['id']} ({lead['title']}).")
            except Exception as e:
                logger.warning(f"Follow-up failed for lead #{lead['id']}, will retry next run: {e}")
    if total_sent == 0:
        print("No leads are due for a follow-up right now.")
    else:
        print(f"\n{total_sent} follow-up(s) sent across all stages.")
    return total_sent


def mark_won(lead_id: int):
    lead = store.get(lead_id)
    if not lead:
        print(f"No lead #{lead_id}")
        return
    store.mark_won(lead_id)
    print(f"Lead #{lead_id} ({lead['title']}) marked as WON.")


def mark_lost(lead_id: int, reason: str = ""):
    lead = store.get(lead_id)
    if not lead:
        print(f"No lead #{lead_id}")
        return
    store.mark_lost(lead_id, reason)
    reason_str = f" — reason: {reason}" if reason else ""
    print(f"Lead #{lead_id} ({lead['title']}) marked as LOST{reason_str}.")


def status():
    counts = store.counts_by_status()
    if not counts:
        print("No leads tracked yet.")
        return
    for k, v in counts.items():
        print(f"{k:14s} {v}")


def report():
    """Full funnel report: counts by stage, conversion rates, top sources,
    and your best still-open leads by score."""
    counts = store.counts_by_status()
    if not counts:
        print("No leads tracked yet.")
        return

    total = sum(counts.values())
    sent = counts.get("sent", 0) + counts.get("replied", 0)
    replied = counts.get("replied", 0)

    print("=== Funnel ===")
    for stage in ("new", "low_priority", "drafted", "approved", "sent", "replied", "won", "lost"):
        if stage in counts:
            print(f"{stage:14s} {counts[stage]}")
    print(f"\nTotal leads tracked: {total}")
    if sent:
        print(f"Reply rate: {replied}/{sent} ({100 * replied / sent:.0f}%)")

    print("\n=== By source ===")
    for source, n in store.counts_by_source().items():
        print(f"{source:16s} {n}")

    win_rates = store.win_rate_by_source()
    if win_rates:
        print("\n=== Win rate by source (contacted leads only) ===")
        for source, counts in win_rates.items():
            contacted = counts["sent"] + counts["replied"] + counts["won"] + counts["lost"]
            won = counts["won"]
            if contacted:
                print(f"{source:16s} {won}/{contacted} won ({100 * won / contacted:.0f}%)")

    print("\n=== Top-scored leads still open ===")
    shown = 0
    for lead in store.top_scored(15):
        if lead["status"] in ("won", "lost"):
            continue
        budget_str = f" | {lead['budget']}" if lead["budget"] else ""
        print(f"#{lead['id']:<4} [{lead['score']}]{budget_str} {lead['title']} ({lead['source']}, {lead['status']})")
        shown += 1
        if shown >= 5:
            break


def export_csv(path: str):
    leads = store.all_leads()
    if not leads:
        print("No leads to export.")
        return
    fieldnames = list(leads[0].keys())
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv_module.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(leads)
    print(f"Exported {len(leads)} lead(s) to {path}")


def doctor():
    """One-shot check of what's actually live vs dry-run, so you don't have
    to infer it from scattered log lines. Never fails hard — every check is
    independently wrapped, since the whole point is to surface problems,
    not crash on them."""
    print("=== Scrape sources (always live, no config needed) ===")
    for name in SCRAPE_ONLY_PLATFORMS:
        print(f"  [OK] {name}")

    print("\n=== API sources ===")
    checks = [
        ("Freelancer.com", settings.FREELANCER_OAUTH_TOKEN, "FREELANCER_OAUTH_TOKEN"),
        ("Upwork", settings.UPWORK_ACCESS_TOKEN, "UPWORK_ACCESS_TOKEN"),
        ("Google web search", settings.GOOGLE_SEARCH_API_KEY and settings.GOOGLE_SEARCH_CX,
         "GOOGLE_SEARCH_API_KEY + GOOGLE_SEARCH_CX"),
    ]
    for name, configured, env_hint in checks:
        status = "[OK]" if configured else "[DRY RUN]"
        note = "" if configured else f" — set {env_hint} in .env to enable"
        print(f"  {status} {name}{note}")

    print("\n=== Email (SMTP send / IMAP read) ===")
    email_ok = bool(settings.EMAIL_ADDRESS and settings.EMAIL_PASSWORD)
    print(f"  {'[OK]' if email_ok else '[DRY RUN]'} {settings.EMAIL_ADDRESS or '(not set)'}"
          + ("" if email_ok else " — set EMAIL_ADDRESS + EMAIL_PASSWORD in .env to send/read for real"))

    print("\n=== CRM ===")
    provider = settings.CRM_PROVIDER
    key_map = {
        "hubspot": settings.HUBSPOT_API_KEY,
        "pipedrive": settings.PIPEDRIVE_API_TOKEN,
        "zoho": settings.ZOHO_ACCESS_TOKEN,
        "salesforce": settings.SALESFORCE_ACCESS_TOKEN,
    }
    crm_ok = bool(key_map.get(provider))
    print(f"  {'[OK]' if crm_ok else '[DRY RUN]'} {provider}"
          + ("" if crm_ok else f" — set the {provider} API key/token in .env to sync for real"))

    print("\n=== Contact enrichment (--enrich-contacts) ===")
    if settings.GOOGLE_SEARCH_API_KEY and settings.GOOGLE_SEARCH_CX:
        print("  [OK] Google search strategy + domain-guess fallback")
    else:
        print("  [PARTIAL] domain-guess fallback only — set GOOGLE_SEARCH_API_KEY/CX for the stronger strategy")

    print("\n=== Local data ===")
    try:
        counts = store.counts_by_status()
        print(f"  [OK] leads.db readable, {sum(counts.values())} lead(s) tracked")
    except Exception as e:
        print(f"  [ERROR] leads.db not readable: {e}")

    print("\nLegend: [OK] fully live | [DRY RUN] logs instead of acting | [PARTIAL] works with reduced capability")


def build_profile(query: str, platforms: list, min_score: int = 0,
                   auto_approve_score: int = None, enrich_contacts: bool = False,
                   name: str = None) -> dict:
    return {
        "name": name or query,
        "query": query,
        "platforms": platforms,
        "min_score": min_score,
        "auto_approve_score": auto_approve_score,
        "enrich_contacts": enrich_contacts,
    }


def load_profiles(path: str) -> list:
    """Loads multiple saved searches from a JSON file, so one run-once/daemon
    call covers several skills/rates/platforms at once instead of one query
    at a time. Expected format:
    [
      {"name": "python", "query": "python automation", "platforms": ["remoteok", "guru"],
       "min_score": 2, "auto_approve_score": 5, "enrich_contacts": true},
      {"name": "react", "query": "react frontend", "platforms": ["weworkremotely"]}
    ]
    Only "query" is required per profile; everything else falls back to
    sane defaults. A malformed file raises immediately at load time (fail
    fast on bad config) rather than partway through a cycle."""
    with open(path) as f:
        raw = json.load(f)
    if not isinstance(raw, list) or not raw:
        raise ValueError(f"{path} must contain a non-empty JSON list of profiles")
    profiles = []
    for i, entry in enumerate(raw):
        if "query" not in entry:
            raise ValueError(f"Profile #{i} in {path} is missing required key 'query'")
        profiles.append(build_profile(
            query=entry["query"],
            platforms=entry.get("platforms", ALL_PLATFORMS),
            min_score=entry.get("min_score", 0),
            auto_approve_score=entry.get("auto_approve_score"),
            enrich_contacts=entry.get("enrich_contacts", False),
            name=entry.get("name"),
        ))
    return profiles


def run_cycle(profiles: list, digest_to: str = None):
    """One full automated pass across one or more query profiles: discover
    -> auto-approve (if configured) -> check replies (once, covers all
    profiles) -> follow up on stale leads (once) -> optional single digest
    email covering everything. Each profile's discover() is independently
    wrapped, so one bad profile (bad query, misconfigured platform) never
    stops the others from running."""
    before = store.counts_by_status()
    per_profile_new = {}

    for profile in profiles:
        try:
            new_ids = discover(
                profile["query"], profile["platforms"], profile["min_score"],
                profile["auto_approve_score"], profile["enrich_contacts"],
            )
            per_profile_new[profile["name"]] = len(new_ids)
        except Exception as e:
            logger.error(f"discover() failed for profile '{profile['name']}', will retry next run: {e}")
            per_profile_new[profile["name"]] = 0

    try:
        replied = check_replies() or 0
    except Exception as e:
        logger.error(f"check_replies() failed this cycle: {e}")
        replied = 0

    try:
        followed_up = follow_up() or 0
    except Exception as e:
        logger.error(f"follow_up() failed this cycle: {e}")
        followed_up = 0

    after = store.counts_by_status()
    total_new = sum(per_profile_new.values())
    summary = (
        f"Cycle complete across {len(profiles)} profile(s): {total_new} new lead(s) drafted "
        f"({per_profile_new}), {replied} reply/replies matched, {followed_up} follow-up(s) sent. "
        f"Funnel now: {after}"
    )
    logger.info(summary)

    if digest_to:
        try:
            top = store.top_scored(5)
            lines = [summary, "", "Top open leads by score:"]
            for lead in top:
                if lead["status"] in ("won", "lost"):
                    continue
                lines.append(f"  #{lead['id']} [{lead['score']}] {lead['title']} ({lead['source']}, {lead['status']})")
            mailer.send_email(digest_to, "Freelance pipeline digest", "\n".join(lines))
        except Exception as e:
            logger.warning(f"Digest email failed (cycle results are unaffected): {e}")

    return {"new": total_new, "per_profile": per_profile_new, "replied": replied,
            "followed_up": followed_up, "before": before, "after": after}


def daemon(profiles: list, interval_hours: float, digest_to: str = None):
    """Runs run_cycle() on a repeating schedule until stopped (Ctrl+C).
    For real unattended operation, prefer OS-level scheduling (cron /
    Task Scheduler / launchd, see README) over leaving this running in a
    terminal — this mode is here for quick local testing of the schedule
    itself."""
    import time
    names = [p["name"] for p in profiles]
    logger.info(f"Starting daemon: every {interval_hours}h, profiles={names}")
    while True:
        try:
            run_cycle(profiles, digest_to)
        except Exception as e:
            # Belt-and-braces: run_cycle already isolates its own steps,
            # but nothing should ever be able to kill the loop itself.
            logger.error(f"Unexpected error in daemon cycle, continuing on schedule: {e}")
        logger.info(f"Sleeping {interval_hours}h until next cycle...")
        time.sleep(interval_hours * 3600)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Freelance client acquisition pipeline")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_discover = sub.add_parser("discover", help="Find, score, draft, and CRM-sync new leads")
    p_discover.add_argument("query", help="Search terms, e.g. 'python automation'")
    p_discover.add_argument("--platforms", nargs="+", choices=ALL_PLATFORMS, default=ALL_PLATFORMS)
    p_discover.add_argument("--min-score", type=int, default=0,
                             help="Leads scoring below this are tracked but not drafted (default: 0, draft everything)")
    p_discover.add_argument("--auto-approve-score", type=int, default=None,
                             help="Leads scoring at/above this are approved and sent immediately, no manual review")
    p_discover.add_argument("--enrich-contacts", action="store_true",
                             help="Best-effort public contact lookup for leads with a company but no email")

    sub.add_parser("review", help="List drafts waiting for your approval, highest-scored first")

    p_approve = sub.add_parser("approve", help="Approve + send one lead's draft")
    p_approve.add_argument("lead_id", type=int)

    sub.add_parser("approve-all", help="Approve + send every pending draft")
    sub.add_parser("check-replies", help="Check inbox and auto-mark leads that replied")
    sub.add_parser("follow-up", help="Multi-stage auto-follow-up (3/7/14 day cadence)")
    sub.add_parser("status", help="Show lead counts by status")
    sub.add_parser("report", help="Full funnel report: conversion rates, sources, top leads")
    sub.add_parser("doctor", help="One-shot check of what's live vs dry-run across every integration")

    p_won = sub.add_parser("mark-won", help="Mark a lead as won")
    p_won.add_argument("lead_id", type=int)

    p_lost = sub.add_parser("mark-lost", help="Mark a lead as lost, optionally with a reason")
    p_lost.add_argument("lead_id", type=int)
    p_lost.add_argument("--reason", default="", help="Why it was lost, e.g. 'went with another freelancer'")

    p_export = sub.add_parser("export", help="Export all leads to a CSV file")
    p_export.add_argument("path", help="Output CSV path, e.g. leads_backup.csv")

    p_once = sub.add_parser("run-once", help="One full automated cycle: discover (one query, or --profiles-file for several) + check-replies + follow-up (+ optional digest) — this is what cron/Task Scheduler should call")
    p_once.add_argument("query", nargs="?", default=None, help="Search terms; omit if using --profiles-file")
    p_once.add_argument("--platforms", nargs="+", choices=ALL_PLATFORMS, default=ALL_PLATFORMS)
    p_once.add_argument("--min-score", type=int, default=0)
    p_once.add_argument("--auto-approve-score", type=int, default=None)
    p_once.add_argument("--enrich-contacts", action="store_true")
    p_once.add_argument("--profiles-file", default=None, help="JSON file with multiple saved searches; overrides query/platforms/etc if set")
    p_once.add_argument("--digest-to", default=None, help="Email address to send a summary digest to after each cycle")

    p_daemon = sub.add_parser("daemon", help="Runs run-once repeatedly on a schedule until stopped (Ctrl+C) — for quick local testing; prefer cron/Task Scheduler for real unattended use, see README")
    p_daemon.add_argument("query", nargs="?", default=None, help="Search terms; omit if using --profiles-file")
    p_daemon.add_argument("--platforms", nargs="+", choices=ALL_PLATFORMS, default=ALL_PLATFORMS)
    p_daemon.add_argument("--interval-hours", type=float, default=24)
    p_daemon.add_argument("--min-score", type=int, default=0)
    p_daemon.add_argument("--auto-approve-score", type=int, default=None)
    p_daemon.add_argument("--enrich-contacts", action="store_true")
    p_daemon.add_argument("--profiles-file", default=None)
    p_daemon.add_argument("--digest-to", default=None)

    args = parser.parse_args()

    if args.cmd == "discover":
        discover(args.query, args.platforms, args.min_score, args.auto_approve_score, args.enrich_contacts)
    elif args.cmd == "review":
        review()
    elif args.cmd == "approve":
        approve_and_send(args.lead_id)
    elif args.cmd == "approve-all":
        approve_all()
    elif args.cmd in ("run-once", "daemon"):
        if args.profiles_file:
            profiles = load_profiles(args.profiles_file)
        elif args.query:
            profiles = [build_profile(args.query, args.platforms, args.min_score,
                                       args.auto_approve_score, args.enrich_contacts)]
        else:
            parser.error(f"{args.cmd} needs either a query or --profiles-file")
        if args.cmd == "run-once":
            run_cycle(profiles, args.digest_to)
        else:
            daemon(profiles, args.interval_hours, args.digest_to)
    elif args.cmd == "check-replies":
        check_replies()
    elif args.cmd == "follow-up":
        follow_up()
    elif args.cmd == "status":
        status()
    elif args.cmd == "report":
        report()
    elif args.cmd == "doctor":
        doctor()
    elif args.cmd == "mark-won":
        mark_won(args.lead_id)
    elif args.cmd == "mark-lost":
        mark_lost(args.lead_id, args.reason)
    elif args.cmd == "export":
        export_csv(args.path)
