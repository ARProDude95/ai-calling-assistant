"""End to end, fully offline: Jarvis agent -> call_person -> backend -> (mock Vapi dial)
-> Vapi tool calls and end-of-call report -> get_call_result.   Run: python e2e_local.py"""
import json, os, sys, tempfile
from types import SimpleNamespace as NS

here = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [f"{here}/calling-assistant", f"{here}/jarvis-agent"]
os.environ.update(WEBHOOK_SECRET="whs", ADMIN_KEY="adm", VAPI_API_KEY="vk", VAPI_ASSISTANT_ID="a",
                  VAPI_PHONE_NUMBER_ID="p", CAL_API_KEY="", DB_PATH=os.path.join(tempfile.mkdtemp(), "e.db"))
import httpx
from fastapi.testclient import TestClient

import main
from calendar_provider import FakeCalendar
from orchestrator import Agent
from tools import Toolbox

main.new_client = lambda: httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(201, json={"id": "call_9"})))
main.within_call_window = lambda: True


class Model:  # scripted stand-in for Claude
    def __init__(self, steps): self.steps, self.messages = list(steps), self
    def create(self, **kw): return self.steps.pop(0)


use = lambda i, n, **a: NS(stop_reason="tool_use", content=[NS(type="tool_use", id=i, name=n, input=a)])
say = lambda t: NS(stop_reason="end_turn", content=[NS(type="text", text=t)])

with TestClient(main.app) as backend:
    tb = Toolbox(FakeCalendar(), http=backend, backend_url="", admin_key="adm")
    H = {"x-api-key": "adm"}

    agent = Agent(tb, lambda n, a: True, boss="Mr. Shah", audit_path=os.path.join(tempfile.mkdtemp(), "audit.jsonl"),
                  client=Model([use("1", "call_person", name="Rahul", phone="+919812345678",
                                    script="Confirm Friday 4 pm meeting"), say("Queued as job 1.")]))
    print("Jarvis:", agent.run("Call Rahul on +919812345678 and confirm Friday 4 pm"))
    job = backend.get("/jobs/1", headers=H).json()
    assert job["status"] == "scheduled", job

    assert backend.post("/jobs/1/call-now", headers=H).json()["status"] == "calling"   # dial via mock Vapi
    W = {"x-vapi-secret": "whs"}
    tc = lambda n, a: {"message": {"type": "tool-calls", "call": {"id": "call_9"}, "toolCallList": [{"id": "t", "name": n, "arguments": a}]}}
    slots = backend.post("/webhook/vapi", headers=W, json=tc("check_availability", {})).json()["results"][0]["result"]
    iso = slots.split("[")[1].split("]")[0]
    booked = backend.post("/webhook/vapi", headers=W, json=tc("book_meeting", {"slot": iso})).json()["results"][0]
    assert booked["result"].startswith("Booked"), booked
    backend.post("/webhook/vapi", headers=W, json={"message": {"type": "end-of-call-report", "call": {"id": "call_9"},
                 "endedReason": "customer-ended-call", "artifact": {"transcript": "..."}, "analysis": {"summary": "Rahul agreed to a new time."}}})

    agent.client = Model([use("2", "get_call_result", job_id=1), say("Rahul booked a new time.")])
    print("Jarvis:", agent.run("How did the Rahul call go?"))
    result = json.loads(agent.messages[-2]["content"][0]["content"])
    assert (result["status"], result["outcome"]) == ("completed", "meeting_booked"), result
print("e2e passed")
