"""Offline tests with Vapi and Cal.com mocked. Run: python test_backend.py"""
import json
import os
import tempfile

os.environ.update(
    WEBHOOK_SECRET="whs", ADMIN_KEY="adm", VAPI_API_KEY="vk", VAPI_ASSISTANT_ID="asst",
    VAPI_PHONE_NUMBER_ID="pn", CAL_API_KEY="ck", CAL_EVENT_TYPE_ID="42",
    DB_PATH=os.path.join(tempfile.mkdtemp(), "t.db"),
)
import httpx
from fastapi.testclient import TestClient

import main

seen = {}


def handler(req: httpx.Request) -> httpx.Response:
    if req.url.host == "api.vapi.ai":
        seen["vapi"] = json.loads(req.content)
        return httpx.Response(201, json={"id": "call_1"})
    if req.url.path.endswith("/slots"):
        seen["slots_q"] = dict(req.url.params)
        return httpx.Response(200, json={"status": "success", "data": {
            "2030-01-02": [{"start": "2030-01-02T11:00:00.000+05:30"}, {"start": "2030-01-02T11:30:00.000+05:30"}, {"start": "2030-01-02T12:00:00.000+05:30"}],
            "2030-01-03": [{"start": "2030-01-03T15:00:00.000+05:30"}]}})
    if req.url.path.endswith("/bookings"):
        seen["booking"] = json.loads(req.content)
        return httpx.Response(201, json={"status": "success"})
    return httpx.Response(404)


main.new_client = lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler))
main.within_call_window = lambda: True
H, W = {"x-api-key": "adm"}, {"x-vapi-secret": "whs"}


def tool_call(name, args, cid="t1"):
    return {"message": {"type": "tool-calls", "call": {"id": "call_1"},
                        "toolCallList": [{"id": cid, "name": name, "arguments": args}]}}


with TestClient(main.app) as c:
    assert c.post("/jobs", json={}).status_code == 401
    assert c.post("/jobs", headers=H, json={"contact_name": "T", "phone": "98123", "script": "s"}).status_code == 422

    j = c.post("/jobs", headers=H, json={"contact_name": "Rahul", "phone": "+919812345678", "script": "Confirm Friday",
                                         "contact_email": "rahul@example.com", "high_stakes": True}).json()
    assert j["status"] == "pending_approval"
    assert c.post(f"/jobs/{j['id']}/call-now", headers=H).status_code == 409  # not approved yet
    assert c.post(f"/jobs/{j['id']}/approve", headers=H).json()["status"] == "scheduled"
    assert c.post(f"/jobs/{j['id']}/call-now", headers=H).json()["status"] == "calling"
    v = seen["vapi"]
    assert v["assistantId"] == "asst" and v["customer"]["number"] == "+919812345678"
    assert v["assistantOverrides"]["variableValues"]["contact_name"] == "Rahul"
    assert c.get(f"/jobs/{j['id']}", headers=H).json()["vapi_call_id"] == "call_1"

    # webhook auth: x-vapi-secret, Bearer, and rejection
    assert c.post("/webhook/vapi", json={}, headers={"x-vapi-secret": "bad"}).status_code == 401
    assert c.post("/webhook/vapi", json={}, headers={"authorization": "Bearer whs"}).status_code == 200

    # availability: parsed from Cal.com, max 2 per day, ISO in brackets
    r = c.post("/webhook/vapi", headers=W, json=tool_call("check_availability", "{}")).json()["results"][0]
    assert "[2030-01-02T11:00+05:30]" in r["result"] and "12:00" not in r["result"] and "\n" not in r["result"], r
    assert seen["slots_q"]["eventTypeId"] == "42"

    # booking: uses the job's email, sends UTC start to Cal.com
    r = c.post("/webhook/vapi", headers=W, json=tool_call("book_meeting", {"slot": "[2030-01-02T11:00+05:30]"})).json()["results"][0]
    assert r["result"].startswith("Booked"), r
    assert seen["booking"] == {"start": "2030-01-02T05:30:00Z", "eventTypeId": 42,
                               "attendee": {"name": "Rahul", "email": "rahul@example.com", "timeZone": "Asia/Kolkata"}}

    # errors go in the "error" field, still HTTP 200
    r = c.post("/webhook/vapi", headers=W, json=tool_call("book_meeting", {"slot": "tuesday"}))
    assert r.status_code == 200 and "error" in r.json()["results"][0]
    assert "error" in c.post("/webhook/vapi", headers=W, json=tool_call("nope", {})).json()["results"][0]

    # end of call keeps the booked outcome and stores the summary
    c.post("/webhook/vapi", headers=W, json={"message": {"type": "end-of-call-report", "call": {"id": "call_1"},
           "endedReason": "customer-ended-call", "artifact": {"transcript": "hi"}, "analysis": {"summary": "Booked Wed"}}})
    done = c.get(f"/jobs/{j['id']}", headers=H).json()
    assert (done["status"], done["outcome"], done["summary"]) == ("completed", "meeting_booked", "Booked Wed")

    # a failed Vapi dial marks the job failed instead of stalling it
    j2 = c.post("/jobs", headers=H, json={"contact_name": "X", "phone": "+919800000000", "script": "s"}).json()
    main.new_client = lambda: httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    c.post(f"/jobs/{j2['id']}/call-now", headers=H)
    assert c.get(f"/jobs/{j2['id']}", headers=H).json()["status"] == "failed"
print("backend tests passed")
