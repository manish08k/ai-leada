"""
CRM Agent
Create leads, update deals, schedule follow-ups, assign sales reps,
track opportunities. Supports HubSpot, Pipedrive, Zoho, Salesforce.
"""
import logging
from datetime import datetime
from typing import Dict, List, Optional

import requests

from config import settings

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("CRMAgent")


class CRMAgent:
    def __init__(self, provider: str = None):
        self.provider = (provider or settings.CRM_PROVIDER).lower()
        self._session = requests.Session()
        self.dry_run = not self._has_credentials()

    def _has_credentials(self) -> bool:
        creds = {
            "hubspot": settings.HUBSPOT_API_KEY,
            "pipedrive": settings.PIPEDRIVE_API_TOKEN,
            "zoho": settings.ZOHO_ACCESS_TOKEN,
            "salesforce": settings.SALESFORCE_ACCESS_TOKEN,
        }
        return bool(creds.get(self.provider))

    # ---------------- Dispatchers ----------------
    def create_lead(self, name: str, email: str, phone: str = "", company: str = "", **extra) -> Dict:
        if self.dry_run:
            logger.info(f"[DRY RUN] Would create {self.provider} lead: {name} <{email}> @ {company}")
            return {"dry_run": True, "provider": self.provider, "name": name, "email": email, "company": company}
        if self.provider == "hubspot":
            return self._hubspot_create_lead(name, email, phone, company, **extra)
        if self.provider == "pipedrive":
            return self._pipedrive_create_lead(name, email, phone, company, **extra)
        if self.provider == "zoho":
            return self._zoho_create_lead(name, email, phone, company, **extra)
        if self.provider == "salesforce":
            return self._salesforce_create_lead(name, email, phone, company, **extra)
        raise ValueError(f"Unsupported CRM provider: {self.provider}")

    def update_deal(self, deal_id: str, fields: Dict) -> Dict:
        if self.provider == "hubspot":
            return self._hubspot_update_deal(deal_id, fields)
        if self.provider == "pipedrive":
            return self._pipedrive_update_deal(deal_id, fields)
        raise ValueError(f"update_deal not implemented for {self.provider}")

    def schedule_follow_up(self, contact_id: str, note: str, due: datetime) -> Dict:
        if self.provider == "hubspot":
            return self._hubspot_create_task(contact_id, note, due)
        if self.provider == "pipedrive":
            return self._pipedrive_create_activity(contact_id, note, due)
        raise ValueError(f"schedule_follow_up not implemented for {self.provider}")

    def assign_sales_rep(self, deal_id: str, rep_owner_id: str) -> Dict:
        return self.update_deal(deal_id, {"owner_id": rep_owner_id})

    def track_opportunity(self, deal_id: str) -> Dict:
        if self.provider == "hubspot":
            return self._hubspot_get_deal(deal_id)
        if self.provider == "pipedrive":
            return self._pipedrive_get_deal(deal_id)
        raise ValueError(f"track_opportunity not implemented for {self.provider}")

    # ---------------- HubSpot ----------------
    def _hb_headers(self):
        return {"Authorization": f"Bearer {settings.HUBSPOT_API_KEY}", "Content-Type": "application/json"}

    def _hubspot_create_lead(self, name, email, phone, company, **extra):
        url = "https://api.hubapi.com/crm/v3/objects/contacts"
        first, *rest = name.split(" ", 1)
        last = rest[0] if rest else ""
        payload = {"properties": {
            "firstname": first, "lastname": last, "email": email,
            "phone": phone, "company": company, **extra
        }}
        r = self._session.post(url, json=payload, headers=self._hb_headers())
        r.raise_for_status()
        return r.json()

    def _hubspot_update_deal(self, deal_id, fields):
        url = f"https://api.hubapi.com/crm/v3/objects/deals/{deal_id}"
        r = self._session.patch(url, json={"properties": fields}, headers=self._hb_headers())
        r.raise_for_status()
        return r.json()

    def _hubspot_get_deal(self, deal_id):
        url = f"https://api.hubapi.com/crm/v3/objects/deals/{deal_id}"
        r = self._session.get(url, headers=self._hb_headers())
        r.raise_for_status()
        return r.json()

    def _hubspot_create_task(self, contact_id, note, due: datetime):
        url = "https://api.hubapi.com/crm/v3/objects/tasks"
        payload = {"properties": {
            "hs_task_body": note,
            "hs_timestamp": int(due.timestamp() * 1000),
            "hs_task_status": "NOT_STARTED",
        }, "associations": [{
            "to": {"id": contact_id},
            "types": [{"associationCategory": "HUBSPOT_DEFINED", "associationTypeId": 204}]
        }]}
        r = self._session.post(url, json=payload, headers=self._hb_headers())
        r.raise_for_status()
        return r.json()

    # ---------------- Pipedrive ----------------
    def _pd_base(self):
        return f"https://{settings.PIPEDRIVE_DOMAIN}/api/v1"

    def _pipedrive_create_lead(self, name, email, phone, company, **extra):
        url = f"{self._pd_base()}/persons?api_token={settings.PIPEDRIVE_API_TOKEN}"
        payload = {"name": name, "email": [email], "phone": [phone], "org_name": company, **extra}
        r = self._session.post(url, json=payload)
        r.raise_for_status()
        return r.json()

    def _pipedrive_update_deal(self, deal_id, fields):
        url = f"{self._pd_base()}/deals/{deal_id}?api_token={settings.PIPEDRIVE_API_TOKEN}"
        r = self._session.put(url, json=fields)
        r.raise_for_status()
        return r.json()

    def _pipedrive_get_deal(self, deal_id):
        url = f"{self._pd_base()}/deals/{deal_id}?api_token={settings.PIPEDRIVE_API_TOKEN}"
        r = self._session.get(url)
        r.raise_for_status()
        return r.json()

    def _pipedrive_create_activity(self, contact_id, note, due: datetime):
        url = f"{self._pd_base()}/activities?api_token={settings.PIPEDRIVE_API_TOKEN}"
        payload = {
            "subject": note, "type": "call", "person_id": contact_id,
            "due_date": due.strftime("%Y-%m-%d"), "due_time": due.strftime("%H:%M"),
        }
        r = self._session.post(url, json=payload)
        r.raise_for_status()
        return r.json()

    # ---------------- Zoho ----------------
    def _zoho_create_lead(self, name, email, phone, company, **extra):
        url = f"{settings.ZOHO_API_DOMAIN}/crm/v3/Leads"
        first, *rest = name.split(" ", 1)
        last = rest[0] if rest else first
        headers = {"Authorization": f"Zoho-oauthtoken {settings.ZOHO_ACCESS_TOKEN}"}
        payload = {"data": [{
            "Last_Name": last, "First_Name": first, "Email": email,
            "Phone": phone, "Company": company or "N/A", **extra
        }]}
        r = self._session.post(url, json=payload, headers=headers)
        r.raise_for_status()
        return r.json()

    # ---------------- Salesforce ----------------
    def _salesforce_create_lead(self, name, email, phone, company, **extra):
        first, *rest = name.split(" ", 1)
        last = rest[0] if rest else first
        url = f"{settings.SALESFORCE_INSTANCE_URL}/services/data/v60.0/sobjects/Lead"
        headers = {"Authorization": f"Bearer {settings.SALESFORCE_ACCESS_TOKEN}", "Content-Type": "application/json"}
        payload = {"FirstName": first, "LastName": last, "Email": email,
                   "Phone": phone, "Company": company or "N/A", **extra}
        r = self._session.post(url, json=payload, headers=headers)
        r.raise_for_status()
        return r.json()

    def bulk_create_leads_from_scraped(self, scraped_results: List[Dict]) -> List[Dict]:
        """Takes browser_agent.search_jobs_collect_hr_emails() output and pushes leads."""
        created = []
        for item in scraped_results:
            for email in item.get("hr_emails", []):
                try:
                    lead = self.create_lead(name=item.get("title", "Unknown"), email=email)
                    created.append(lead)
                except requests.HTTPError as e:
                    logger.warning(f"Failed to create lead for {email}: {e}")
        return created
