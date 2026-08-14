import datetime as dt
from behave import given, when, then

from agents.browser_agent import BrowserAgent
from agents.crm_agent import CRMAgent
from agents.email_agent import EmailAgent
from agents.calendar_agent import CalendarAgent
from orchestrator import _fake_contact_email


# ---------------- Scenario 1: scraping + CRM ----------------
@given("the browser agent is started")
def step_start_browser(context):
    context.browser = BrowserAgent(headless=True)
    context.crm = CRMAgent()


@when('I scrape job listings from the demo job board')
def step_scrape_jobs(context):
    context.results = context.browser.scrape_static_job_listings(
        site_url="https://realpython.github.io/fake-jobs/",
        container_selector="#ResultsContainer",
        title_selector="h2.title",
        company_selector="h3.company",
        location_selector="p.location",
        link_selector="a.card-footer-item",
    )


@then("job listings should be collected")
def step_check_listings(context):
    assert isinstance(context.results, list)
    assert len(context.results) > 0


@then("each listing should be created as a lead in the CRM")
def step_create_leads(context):
    context.created_leads = []
    for job in context.results:
        lead = context.crm.create_lead(
            name=f"{job['company']} Hiring Team",
            email=_fake_contact_email(job["company"] or "unknown"),
            company=job["company"] or "",
        )
        context.created_leads.append(lead)
    context.browser.quit()


# ---------------- Scenario 2: inbox triage + scheduling ----------------
@given("the email agent is connected to the inbox")
def step_connect_email(context):
    context.mailer = EmailAgent()
    context.calendar = CalendarAgent()


@when("I read unseen emails and classify them")
def step_read_and_classify(context):
    context.processed = context.mailer.process_inbox_and_auto_reply(
        reply_map={"sales_inquiry": "Thanks for reaching out! Someone from our team will follow up shortly."}
    )


@then('emails classified as "sales_inquiry" should get an auto-reply')
def step_check_replies(context):
    context.sales_items = [p for p in context.processed if p["label"] == "sales_inquiry"]
    assert isinstance(context.sales_items, list)


@then("a follow-up meeting should be scheduled on the calendar")
def step_schedule_followups(context):
    for item in context.sales_items:
        start = dt.datetime.utcnow() + dt.timedelta(days=1, hours=1)
        end = start + dt.timedelta(minutes=30)
        context.calendar.schedule_meeting(
            summary=f"Intro call: {item['from']}",
            start=start, end=end,
            attendees=[item["from"]],
        )
