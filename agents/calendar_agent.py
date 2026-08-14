"""
Calendar Agent
Schedule meetings, reschedule, find free slots, create Meet links, send invitations.
Built on Google Calendar API.
"""
import os
import logging
import datetime as dt
from typing import List, Dict, Optional

from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from google.auth.transport.requests import Request
from googleapiclient.discovery import build

from config import settings

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("CalendarAgent")

SCOPES = ["https://www.googleapis.com/auth/calendar"]


class CalendarAgent:
    def __init__(self):
        self.dry_run = not os.path.exists(settings.GOOGLE_CREDENTIALS_FILE)
        if self.dry_run:
            logger.info(
                f"[DRY RUN] No Google credentials file found at "
                f"'{settings.GOOGLE_CREDENTIALS_FILE}' — calendar calls will be simulated."
            )
            self.creds = None
            self.service = None
        else:
            self.creds = self._authenticate()
            self.service = build("calendar", "v3", credentials=self.creds)
        self.calendar_id = settings.GOOGLE_CALENDAR_ID

    def _authenticate(self):
        creds = None
        if os.path.exists(settings.GOOGLE_TOKEN_FILE):
            creds = Credentials.from_authorized_user_file(settings.GOOGLE_TOKEN_FILE, SCOPES)
        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                creds.refresh(Request())
            else:
                flow = InstalledAppFlow.from_client_secrets_file(settings.GOOGLE_CREDENTIALS_FILE, SCOPES)
                creds = flow.run_local_server(port=0)
            with open(settings.GOOGLE_TOKEN_FILE, "w") as f:
                f.write(creds.to_json())
        return creds

    # ---------------- Scheduling ----------------
    def schedule_meeting(self, summary: str, start: dt.datetime, end: dt.datetime,
                          attendees: List[str], description: str = "",
                          create_meet_link: bool = True, timezone: str = "UTC") -> Dict:
        if self.dry_run:
            logger.info(f"[DRY RUN] Would schedule '{summary}' {start} -> {end} with {attendees}")
            return {"dry_run": True, "summary": summary, "start": start.isoformat(),
                    "end": end.isoformat(), "attendees": attendees}
        event = {
            "summary": summary,
            "description": description,
            "start": {"dateTime": start.isoformat(), "timeZone": timezone},
            "end": {"dateTime": end.isoformat(), "timeZone": timezone},
            "attendees": [{"email": a} for a in attendees],
            "reminders": {"useDefault": True},
        }
        if create_meet_link:
            event["conferenceData"] = {
                "createRequest": {
                    "requestId": f"meet-{int(start.timestamp())}",
                    "conferenceSolutionKey": {"type": "hangoutsMeet"},
                }
            }
        created = self.service.events().insert(
            calendarId=self.calendar_id, body=event,
            conferenceDataVersion=1 if create_meet_link else 0,
            sendUpdates="all",
        ).execute()
        logger.info(f"Event created: {created.get('htmlLink')}")
        return created

    def reschedule(self, event_id: str, new_start: dt.datetime, new_end: dt.datetime,
                    timezone: str = "UTC") -> Dict:
        event = self.service.events().get(calendarId=self.calendar_id, eventId=event_id).execute()
        event["start"] = {"dateTime": new_start.isoformat(), "timeZone": timezone}
        event["end"] = {"dateTime": new_end.isoformat(), "timeZone": timezone}
        updated = self.service.events().update(
            calendarId=self.calendar_id, eventId=event_id, body=event, sendUpdates="all"
        ).execute()
        logger.info(f"Event rescheduled: {updated.get('htmlLink')}")
        return updated

    def cancel_meeting(self, event_id: str):
        self.service.events().delete(
            calendarId=self.calendar_id, eventId=event_id, sendUpdates="all"
        ).execute()
        logger.info(f"Event {event_id} cancelled")

    # ---------------- Free/busy ----------------
    def find_free_slots(self, attendees: List[str], day: dt.date,
                         work_start_hour: int = 9, work_end_hour: int = 17,
                         slot_minutes: int = 30, timezone: str = "UTC") -> List[Dict]:
        start = dt.datetime.combine(day, dt.time(work_start_hour, 0))
        end = dt.datetime.combine(day, dt.time(work_end_hour, 0))
        body = {
            "timeMin": start.isoformat() + "Z",
            "timeMax": end.isoformat() + "Z",
            "timeZone": timezone,
            "items": [{"id": a} for a in attendees],
        }
        result = self.service.freebusy().query(body=body).execute()
        busy_periods = []
        for cal in result.get("calendars", {}).values():
            busy_periods.extend(cal.get("busy", []))

        free_slots = []
        cursor = start
        step = dt.timedelta(minutes=slot_minutes)
        while cursor + step <= end:
            slot_end = cursor + step
            overlap = any(
                cursor < dt.datetime.fromisoformat(b["end"].replace("Z", "")) and
                slot_end > dt.datetime.fromisoformat(b["start"].replace("Z", ""))
                for b in busy_periods
            )
            if not overlap:
                free_slots.append({"start": cursor.isoformat(), "end": slot_end.isoformat()})
            cursor += step
        return free_slots

    # ---------------- Invitations ----------------
    def send_invitation(self, event_id: str, new_attendees: List[str]):
        event = self.service.events().get(calendarId=self.calendar_id, eventId=event_id).execute()
        existing = event.get("attendees", [])
        existing_emails = {a["email"] for a in existing}
        for email in new_attendees:
            if email not in existing_emails:
                existing.append({"email": email})
        event["attendees"] = existing
        updated = self.service.events().update(
            calendarId=self.calendar_id, eventId=event_id, body=event, sendUpdates="all"
        ).execute()
        logger.info(f"Invitations sent for event {event_id}")
        return updated
