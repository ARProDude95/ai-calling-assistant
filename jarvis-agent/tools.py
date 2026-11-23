"""Tools the agent can use, each with a permission tier."""
import os
from datetime import datetime, timedelta

import httpx

from calendar_provider import TZ

AUTO, APPROVAL = "auto", "approval"

TIERS = {
    "get_events": AUTO,
    "find_free_slots": AUTO,
    "book_meeting": APPROVAL,
    "call_person": APPROVAL,
    "get_call_result": AUTO,
}

TOOL_SPECS = [
    {
        "name": "get_events",
        "description": "List calendar events between two dates (inclusive). Dates are YYYY-MM-DD in IST.",
        "input_schema": {
            "type": "object",
            "properties": {"start_date": {"type": "string"}, "end_date": {"type": "string"}},
            "required": ["start_date"],
        },
    },
    {
        "name": "find_free_slots",
        "description": "Free start times on one day (10:00 to 18:00 IST, 30 minute steps) for a meeting of a given length.",
        "input_schema": {
            "type": "object",
            "properties": {"date": {"type": "string"}, "duration_minutes": {"type": "integer"}},
            "required": ["date"],
        },
    },
    {
        "name": "book_meeting",
        "description": "Create a calendar event. Requires the boss's approval. Only call once the time is agreed.",
        "input_schema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "start": {"type": "string", "description": "YYYY-MM-DDTHH:MM in IST"},
                "duration_minutes": {"type": "integer"},
                "attendees": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["title", "start"],
        },
    },
    {
        "name": "call_person",
        "description": "Have the phone assistant call someone and speak a script. Requires the boss's approval. Use only a phone number the boss gave you (E.164, like +919812345678); never guess one.",
        "input_schema": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "phone": {"type": "string"},
                "script": {"type": "string", "description": "What the call should achieve, in one or two sentences"},
                "contact_memory": {"type": "string", "description": "Useful past context about this person"},
                "contact_email": {"type": "string"},
                "run_at": {"type": "string", "description": "Optional ISO time to call later, IST"},
                "high_stakes": {"type": "boolean", "description": "True for money or sensitive topics: also holds the call for dashboard approval"},
            },
            "required": ["name", "phone", "script"],
        },
    },
    {
        "name": "get_call_result",
        "description": "Check the status, outcome and summary of a call placed with call_person, using its job_id.",
        "input_schema": {
            "type": "object",
            "properties": {"job_id": {"type": "integer"}},
            "required": ["job_id"],
        },
    },
]


def _day(s: str) -> datetime:
    return datetime.strptime(s, "%Y-%m-%d").replace(tzinfo=TZ)


class Toolbox:
    def __init__(self, cal, http=None, backend_url=None, admin_key=None):
        self.cal = cal
        self.http = http or httpx.Client(timeout=15)
        url = backend_url if backend_url is not None else os.getenv("BACKEND_URL", "http://localhost:8000")
        self.backend = url.rstrip("/")
        self.headers = {"x-api-key": admin_key if admin_key is not None else os.getenv("ADMIN_KEY", "")}

    def tier(self, name: str) -> str:
        return TIERS.get(name, APPROVAL)  # unknown tools default to the strict tier

    def call(self, name: str, args: dict):
        if name not in TIERS:
            raise ValueError(f"Unknown tool {name}")
        return getattr(self, f"_{name}")(**args)

    def _get_events(self, start_date, end_date=None):
        s = _day(start_date)
        e = _day(end_date or start_date) + timedelta(days=1)
        return [x.to_dict() for x in self.cal.list_events(s, e)]

    def _find_free_slots(self, date, duration_minutes=30):
        d = _day(date)
        events = self.cal.list_events(d, d + timedelta(days=1))
        dur, step = timedelta(minutes=duration_minutes), timedelta(minutes=30)
        t, end, slots = d.replace(hour=10), d.replace(hour=18), []
        while t + dur <= end:
            if all(t + dur <= ev.start or t >= ev.end for ev in events):
                slots.append(t.strftime("%H:%M"))
            t += step
        return {"date": date, "duration_minutes": duration_minutes, "free_start_times": slots}

    def _book_meeting(self, title, start, duration_minutes=30, attendees=None):
        s = datetime.fromisoformat(start)
        if s.tzinfo is None:
            s = s.replace(tzinfo=TZ)
        e = s + timedelta(minutes=duration_minutes)
        clash = self.cal.list_events(s, e)
        if clash:  # re-check at booking time, the calendar may have changed
            return {"error": f"Conflicts with '{clash[0].title}'. Pick another slot."}
        return {"booked": self.cal.create_event(title, s, e, attendees or []).to_dict()}

    def _call_person(self, name, phone, script, contact_memory="", contact_email="",
                     run_at=None, high_stakes=False):
        body = {"contact_name": name, "phone": phone, "script": script,
                "contact_memory": contact_memory, "contact_email": contact_email,
                "high_stakes": high_stakes}
        if run_at:
            body["run_at"] = run_at
        r = self.http.post(f"{self.backend}/jobs", json=body, headers=self.headers)
        if r.status_code >= 400:
            return {"error": f"Backend refused: {r.status_code} {r.text[:200]}"}
        return r.json()  # {"id": ..., "status": "scheduled" | "pending_approval"}

    def _get_call_result(self, job_id):
        r = self.http.get(f"{self.backend}/jobs/{job_id}", headers=self.headers)
        if r.status_code >= 400:
            return {"error": f"Backend refused: {r.status_code}"}
        j = r.json()
        return {k: j.get(k) for k in ("id", "contact_name", "status", "outcome", "summary", "ended_reason")}
