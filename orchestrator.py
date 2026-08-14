"""
Orchestrator
Wires Browser, CRM, Email, and Calendar agents into one pipeline.

Runs successfully with ZERO configuration:
- Scrapes a stable, scraping-practice job site (no bot-blocking, no search box needed)
- CRM / Email / Calendar agents auto-detect missing credentials and DRY-RUN
  (log what they would do) instead of crashing.

Once you add real credentials to .env / credentials.json, the exact same
code performs the real actions instead of dry-running them.
"""
import re
import datetime as dt
import logging

from agents.browser_agent import BrowserAgent
from agents.crm_agent import CRMAgent
from agents.email_agent import EmailAgent
from agents.calendar_agent import CalendarAgent

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("Orchestrator")


def _fake_contact_email(company: str) -> str:
    """Builds a deterministic placeholder contact address from a company name.
    Used only for the demo target site, which has no real HR emails."""
    slug = re.sub(r"[^a-z0-9]+", "", company.lower()) or "company"
    return f"hr@{slug}.example.com"


def run_job_lead_pipeline_demo():
    """End-to-end demo: scrape -> CRM lead -> outreach email.
    Targets https://realpython.github.io/fake-jobs/, a static site built
    specifically for scraping practice (no anti-bot measures, stable HTML)."""
    browser = BrowserAgent(headless=True)
    crm = CRMAgent()
    mailer = EmailAgent()

    try:
        listings = browser.scrape_static_job_listings(
            site_url="https://realpython.github.io/fake-jobs/",
            container_selector="#ResultsContainer",
            title_selector="h2.title",
            company_selector="h3.company",
            location_selector="p.location",
            link_selector="a.card-footer-item",
        )
        logger.info(f"Scraped {len(listings)} job listings")

        created_leads = []
        for job in listings:
            contact_email = _fake_contact_email(job["company"] or "unknown")
            lead = crm.create_lead(
                name=f"{job['company']} Hiring Team",
                email=contact_email,
                company=job["company"] or "",
            )
            created_leads.append(lead)

            body = mailer.draft_personalized_email(
                name="Hiring Manager",
                context=f"We noticed your listing '{job['title']}' and wanted to connect."
            )
            mailer.send_email(contact_email, f"Regarding: {job['title']}", body)

        return created_leads
    finally:
        browser.quit()


def run_job_lead_pipeline_custom(site_url: str, query: str,
                                  search_box_selector: str, search_button_selector: str,
                                  job_card_selector: str):
    """For search-driven sites you control (an internal ATS, your own careers page, etc).
    Public boards like Indeed/LinkedIn block automated scraping, so avoid targeting them."""
    browser = BrowserAgent(headless=True)
    crm = CRMAgent()
    mailer = EmailAgent()

    try:
        results = browser.search_jobs_collect_hr_emails(
            site_url=site_url, query=query,
            search_box_selector=search_box_selector,
            search_button_selector=search_button_selector,
            job_card_selector=job_card_selector,
        )
        logger.info(f"Scraped {len(results)} listings")

        created_leads = crm.bulk_create_leads_from_scraped(results)
        logger.info(f"Created {len(created_leads)} CRM leads")

        for item in results:
            for email in item.get("hr_emails", []):
                body = mailer.draft_personalized_email(
                    name="Hiring Manager",
                    context=f"We noticed your listing '{item.get('title')}' and wanted to connect."
                )
                mailer.send_email(email, f"Regarding: {item.get('title')}", body)

        return created_leads
    finally:
        browser.quit()


def run_inbox_triage_and_schedule(reply_map: dict, meeting_duration_minutes: int = 30):
    mailer = EmailAgent()
    calendar = CalendarAgent()

    processed = mailer.process_inbox_and_auto_reply(reply_map=reply_map)
    for item in processed:
        if item["label"] == "sales_inquiry":
            start = dt.datetime.utcnow() + dt.timedelta(days=1, hours=1)
            end = start + dt.timedelta(minutes=meeting_duration_minutes)
            calendar.schedule_meeting(
                summary=f"Intro call: {item['from']}",
                start=start, end=end,
                attendees=[item["from"]],
                description="Auto-scheduled based on inbound sales inquiry.",
            )
    return processed


if __name__ == "__main__":
    leads = run_job_lead_pipeline_demo()
    print(f"\nPipeline complete. {len(leads)} lead(s) processed (see log lines above for details).")
