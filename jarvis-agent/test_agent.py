"""Offline test: scripted fake model, fake calendar. Run: python test_agent.py"""
import os
import tempfile
from datetime import datetime, timedelta
from types import SimpleNamespace as NS

from calendar_provider import TZ, FakeCalendar
from orchestrator import Agent
from tools import Toolbox

tomorrow = (datetime.now(TZ) + timedelta(days=1)).strftime("%Y-%m-%d")


class FakeClient:
    def __init__(self, script):
        self.script, self.messages = list(script), self
    def create(self, **kw):
        return self.script.pop(0)


def tool(id, name, /, **inp):
    return NS(stop_reason="tool_use", content=[NS(type="tool_use", id=id, name=name, input=inp)])


def text(t):
    return NS(stop_reason="end_turn", content=[NS(type="text", text=t)])


def scenario(approve_answer):
    cal = FakeCalendar()
    script = [
        tool("a", "find_free_slots", date=tomorrow, duration_minutes=60),
        tool("b", "book_meeting", title="Call with Rahul", start=f"{tomorrow}T14:00", duration_minutes=60),
        text("done"),
    ]
    agent = Agent(Toolbox(cal), lambda n, a: approve_answer, client=FakeClient(script), audit_path=AUDIT)
    agent.run("book Rahul")
    return cal, agent


free = Toolbox(FakeCalendar())._find_free_slots(tomorrow, 60)["free_start_times"]
assert "11:00" not in free and "10:00" not in free and "14:00" in free, free

AUDIT = os.path.join(tempfile.mkdtemp(), "audit.jsonl")
cal, _ = scenario(True)
assert any(e.title == "Call with Rahul" for e in cal.events), "approved booking should exist"

cal, agent = scenario(False)
assert not any(e.title == "Call with Rahul" for e in cal.events), "denied booking must not exist"
assert "Denied" in agent.messages[-2]["content"][0]["content"]

clash = Toolbox(FakeCalendar())._book_meeting("X", f"{tomorrow}T11:30", 30)
assert "error" in clash
print("all tests passed")

# ---- call_person / get_call_result (backend mocked) ----
import httpx

sent = []


def backend(req):
    sent.append(req)
    if req.method == "POST":
        return httpx.Response(200, json={"id": 7, "status": "scheduled"})
    return httpx.Response(200, json={"id": 7, "contact_name": "Rahul", "status": "completed",
                                     "outcome": "meeting_booked", "summary": "Booked Tue", "transcript": "x"})


def calls_scenario(approve_answer):
    sent.clear()
    tb = Toolbox(FakeCalendar(), http=httpx.Client(transport=httpx.MockTransport(backend)),
                 backend_url="http://b", admin_key="k")
    script = [tool("a", "call_person", name="Rahul", phone="+919812345678", script="Confirm Friday"),
              tool("b", "get_call_result", job_id=7), text("done")]
    agent = Agent(tb, lambda n, a: approve_answer, client=FakeClient(script), audit_path=AUDIT)
    agent.run("call Rahul")
    return agent


agent = calls_scenario(True)
assert sent[0].url.path == "/jobs" and sent[0].headers["x-api-key"] == "k"
assert b"+919812345678" in sent[0].content
last = agent.messages[-2]["content"][0]["content"]
assert "meeting_booked" in last and "transcript" not in last  # transcript stays out of the model's context

agent = calls_scenario(False)
assert not any(r.method == "POST" for r in sent), "denied call must never reach the backend"
print("call tools tests passed")
