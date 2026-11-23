"""Calendar backends. The agent only talks to the CalendarProvider interface."""
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from itertools import count
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Kolkata")


@dataclass
class Event:
    id: str
    title: str
    start: datetime
    end: datetime
    attendees: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "attendees": self.attendees,
        }


class FakeCalendar:
    """In-memory calendar so you can build and test with no Google setup."""

    def __init__(self):
        self._ids = count(1)
        self.events: list[Event] = []
        tomorrow = (datetime.now(TZ) + timedelta(days=1)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        self.create_event("Team standup", tomorrow.replace(hour=10), tomorrow.replace(hour=10, minute=30), [])
        self.create_event("Investor call", tomorrow.replace(hour=11), tomorrow.replace(hour=12), [])
        self.create_event("Lunch", tomorrow.replace(hour=13), tomorrow.replace(hour=14), [])

    def list_events(self, start: datetime, end: datetime) -> list[Event]:
        hits = [e for e in self.events if e.start < end and e.end > start]
        return sorted(hits, key=lambda e: e.start)

    def create_event(self, title, start, end, attendees) -> Event:
        ev = Event(f"evt{next(self._ids)}", title, start, end, list(attendees))
        self.events.append(ev)
        return ev


class GoogleCalendar:
    """Google Calendar v3. Run auth_google.py once to create token.json.

    Not exercised in tests: try it against a test calendar first.
    """

    def __init__(self, token_file="token.json", calendar_id="primary"):
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build

        creds = Credentials.from_authorized_user_file(
            token_file, ["https://www.googleapis.com/auth/calendar"]
        )
        self.svc = build("calendar", "v3", credentials=creds)
        self.cal_id = calendar_id

    def list_events(self, start, end):
        items = (
            self.svc.events()
            .list(calendarId=self.cal_id, timeMin=start.isoformat(), timeMax=end.isoformat(),
                  singleEvents=True, orderBy="startTime")
            .execute()
            .get("items", [])
        )
        out = []
        for i in items:
            if "dateTime" not in i["start"]:  # skip all-day events
                continue
            out.append(Event(
                i["id"], i.get("summary", "(no title)"),
                datetime.fromisoformat(i["start"]["dateTime"]),
                datetime.fromisoformat(i["end"]["dateTime"]),
                [a.get("email", "") for a in i.get("attendees", [])],
            ))
        return out

    def create_event(self, title, start, end, attendees):
        body = {
            "summary": title,
            "start": {"dateTime": start.isoformat(), "timeZone": "Asia/Kolkata"},
            "end": {"dateTime": end.isoformat(), "timeZone": "Asia/Kolkata"},
            "attendees": [{"email": a} for a in attendees if "@" in a],
        }
        i = self.svc.events().insert(calendarId=self.cal_id, body=body).execute()
        return Event(i["id"], title, start, end, attendees)
