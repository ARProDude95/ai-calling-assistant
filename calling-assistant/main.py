"""AI calling assistant backend.

Creates call jobs, holds high-stakes ones for approval, dials due jobs through
Vapi, answers the bot's tool calls mid-call (Cal.com for availability and
booking), and stores the result.
"""
import hmac
import json
import logging
import os
import sqlite3
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

import httpx
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from pydantic import BaseModel, Field

load_dotenv()
log = logging.getLogger("calling-assistant")

VAPI_API_KEY = os.getenv("VAPI_API_KEY", "")
VAPI_ASSISTANT_ID = os.getenv("VAPI_ASSISTANT_ID", "")
VAPI_PHONE_NUMBER_ID = os.getenv("VAPI_PHONE_NUMBER_ID", "")
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "")
ADMIN_KEY = os.getenv("ADMIN_KEY", "")
BOSS_NAME = os.getenv("BOSS_NAME", "the boss")
DB_PATH = os.getenv("DB_PATH", "calls.db")
# Cal.com. If the first two are empty, the tools use fake slots so you can test without it.
CAL_API_KEY = os.getenv("CAL_API_KEY", "")
CAL_EVENT_TYPE_ID = os.getenv("CAL_EVENT_TYPE_ID", "")
CAL_FALLBACK_EMAIL = os.getenv("CAL_FALLBACK_EMAIL", "")  # attendee email when the contact's is unknown
CAL_BASE = "https://api.cal.com/v2"

IST = ZoneInfo("Asia/Kolkata")
CALL_WINDOW = (9, 20)  # only dial between 9:00 and 20:00 IST

# ---------------------------------------------------------------- database

db = sqlite3.connect(DB_PATH, check_same_thread=False)
db.row_factory = sqlite3.Row
db.execute(
    """CREATE TABLE IF NOT EXISTS jobs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        contact_name TEXT NOT NULL,
        phone TEXT NOT NULL,
        script TEXT NOT NULL,
        contact_memory TEXT DEFAULT '',
        run_at TEXT NOT NULL,
        high_stakes INTEGER DEFAULT 0,
        status TEXT NOT NULL,
        vapi_call_id TEXT,
        transcript TEXT,
        summary TEXT,
        outcome TEXT,
        ended_reason TEXT,
        created_at TEXT NOT NULL
    )"""
)
try:  # added later; ignored if the column already exists
    db.execute("ALTER TABLE jobs ADD COLUMN contact_email TEXT DEFAULT ''")
except sqlite3.OperationalError:
    pass
db.commit()


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def run(sql: str, args: tuple = ()) -> sqlite3.Cursor:
    cur = db.execute(sql, args)
    db.commit()
    return cur


def get_job(job_id: int) -> sqlite3.Row:
    row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Job not found")
    return row


def within_call_window() -> bool:
    hour = datetime.now(IST).hour
    return CALL_WINDOW[0] <= hour < CALL_WINDOW[1]


def new_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=20)


def same(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


# ---------------------------------------------------------------- auth


def require_admin(x_api_key: str = Header(default="")):
    # Fails closed: if ADMIN_KEY is not set, nothing is allowed.
    if not ADMIN_KEY or not same(x_api_key, ADMIN_KEY):
        raise HTTPException(401, "Invalid API key")


def webhook_authorized(x_vapi_secret: str, authorization: str) -> bool:
    """Accepts the secret as x-vapi-secret or as 'Authorization: Bearer <secret>'."""
    if not WEBHOOK_SECRET:
        return False
    bearer = authorization.removeprefix("Bearer ").strip()
    return any(c and same(c, WEBHOOK_SECRET) for c in (x_vapi_secret, bearer))


# ---------------------------------------------------------------- dialing


async def dial(job_id: int) -> None:
    job = get_job(job_id)
    # Mark first so the scheduler can never dial the same job twice.
    run("UPDATE jobs SET status='calling' WHERE id=?", (job_id,))
    payload = {
        "assistantId": VAPI_ASSISTANT_ID,
        "phoneNumberId": VAPI_PHONE_NUMBER_ID,
        "customer": {"number": job["phone"], "name": job["contact_name"]},
        "assistantOverrides": {
            "variableValues": {
                "boss_name": BOSS_NAME,
                "contact_name": job["contact_name"],
                "script": job["script"],
                "contact_memory": job["contact_memory"] or "None yet",
            }
        },
    }
    try:
        async with new_client() as client:
            r = await client.post(
                "https://api.vapi.ai/call",
                json=payload,
                headers={"Authorization": f"Bearer {VAPI_API_KEY}"},
            )
        r.raise_for_status()
        run("UPDATE jobs SET vapi_call_id=? WHERE id=?", (r.json()["id"], job_id))
    except Exception as exc:  # network error or non-2xx
        log.exception("dial failed for job %s", job_id)
        run(
            "UPDATE jobs SET status='failed', ended_reason=? WHERE id=?",
            (f"dial error: {exc}"[:300], job_id),
        )


async def tick() -> None:
    """Runs every 30 s: dial scheduled jobs whose time has come."""
    if not within_call_window():
        return
    due = db.execute(
        "SELECT id FROM jobs WHERE status='scheduled' AND run_at<=?", (now_iso(),)
    ).fetchall()
    for row in due:
        await dial(row["id"])


scheduler = AsyncIOScheduler()


@asynccontextmanager
async def lifespan(_: FastAPI):
    scheduler.add_job(tick, "interval", seconds=30)
    scheduler.start()
    yield
    scheduler.shutdown()


app = FastAPI(title="AI calling assistant", lifespan=lifespan)

# ---------------------------------------------------------------- boss API


class JobIn(BaseModel):
    contact_name: str
    phone: str = Field(pattern=r"^\+\d{8,15}$", description="E.164, e.g. +919812345678")
    script: str
    contact_memory: str = ""
    contact_email: str = ""  # used as the attendee when the bot books a meeting
    run_at: Optional[str] = None  # ISO time; naive values are treated as IST
    high_stakes: bool = False  # True -> waits for approval first


def to_utc_iso(value: Optional[str]) -> str:
    if not value:
        return now_iso()
    try:
        t = datetime.fromisoformat(value)
    except ValueError:
        raise HTTPException(422, "run_at must be an ISO datetime")
    if t.tzinfo is None:
        t = t.replace(tzinfo=IST)
    return t.astimezone(timezone.utc).isoformat()


@app.post("/jobs", dependencies=[Depends(require_admin)])
async def create_job(body: JobIn):
    status = "pending_approval" if body.high_stakes else "scheduled"
    cur = run(
        """INSERT INTO jobs (contact_name, phone, script, contact_memory, contact_email,
                             run_at, high_stakes, status, created_at)
           VALUES (?,?,?,?,?,?,?,?,?)""",
        (
            body.contact_name,
            body.phone,
            body.script,
            body.contact_memory,
            body.contact_email,
            to_utc_iso(body.run_at),
            int(body.high_stakes),
            status,
            now_iso(),
        ),
    )
    return {"id": cur.lastrowid, "status": status}


@app.get("/jobs", dependencies=[Depends(require_admin)])
async def list_jobs(status: Optional[str] = None):
    if status:
        rows = db.execute(
            "SELECT * FROM jobs WHERE status=? ORDER BY run_at", (status,)
        ).fetchall()
    else:
        rows = db.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT 200").fetchall()
    return [dict(r) for r in rows]


@app.get("/jobs/{job_id}", dependencies=[Depends(require_admin)])
async def one_job(job_id: int):
    return dict(get_job(job_id))


@app.post("/jobs/{job_id}/approve", dependencies=[Depends(require_admin)])
async def approve(job_id: int):
    if get_job(job_id)["status"] != "pending_approval":
        raise HTTPException(409, "Job is not waiting for approval")
    run("UPDATE jobs SET status='scheduled' WHERE id=?", (job_id,))
    return {"id": job_id, "status": "scheduled"}


@app.post("/jobs/{job_id}/reject", dependencies=[Depends(require_admin)])
async def reject(job_id: int):
    if get_job(job_id)["status"] != "pending_approval":
        raise HTTPException(409, "Job is not waiting for approval")
    run("UPDATE jobs SET status='rejected' WHERE id=?", (job_id,))
    return {"id": job_id, "status": "rejected"}


@app.post("/jobs/{job_id}/call-now", dependencies=[Depends(require_admin)])
async def call_now(job_id: int):
    if get_job(job_id)["status"] != "scheduled":
        raise HTTPException(409, "Only scheduled jobs can be dialed")
    if not within_call_window():
        raise HTTPException(409, "Outside permitted calling hours (9:00 to 20:00 IST)")
    await dial(job_id)
    return {"id": job_id, "status": get_job(job_id)["status"]}


@app.get("/stats", dependencies=[Depends(require_admin)])
async def stats():
    by_status = db.execute("SELECT status, COUNT(*) n FROM jobs GROUP BY status").fetchall()
    by_outcome = db.execute(
        "SELECT outcome, COUNT(*) n FROM jobs WHERE outcome IS NOT NULL GROUP BY outcome"
    ).fetchall()
    return {
        "status": {r["status"]: r["n"] for r in by_status},
        "outcome": {r["outcome"]: r["n"] for r in by_outcome},
    }


@app.get("/healthz")
async def healthz():
    return {"ok": True}


# ---------------------------------------------------------------- bot tools
# Each tool returns one short single-line sentence. Raise ToolError for
# failures the bot should handle: Vapi gets it in the "error" field.


class ToolError(Exception):
    pass


def cal_enabled() -> bool:
    return bool(CAL_API_KEY and CAL_EVENT_TYPE_ID)


def cal_headers(version: str) -> dict:
    return {"Authorization": f"Bearer {CAL_API_KEY}", "cal-api-version": version}


def utc_str(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_slot(item) -> Optional[datetime]:
    raw = (item.get("start") or item.get("time")) if isinstance(item, dict) else item
    try:
        return datetime.fromisoformat(str(raw).replace("Z", "+00:00")).astimezone(IST)
    except ValueError:
        return None


def fmt_slot(t: datetime) -> str:
    spoken = t.strftime("%A %d %b, %I:%M %p").replace(" 0", " ")
    return f"{spoken} [{t.isoformat(timespec='minutes')}]"


async def cal_slots(days: int = 7) -> list:
    start = datetime.now(timezone.utc)
    async with new_client() as c:
        r = await c.get(
            f"{CAL_BASE}/slots",
            params={
                "eventTypeId": CAL_EVENT_TYPE_ID,
                "start": utc_str(start),
                "end": utc_str(start + timedelta(days=days)),
                "timeZone": "Asia/Kolkata",
            },
            headers=cal_headers("2024-09-04"),
        )
    r.raise_for_status()
    data = r.json().get("data", {})
    data = data.get("slots", data) if isinstance(data, dict) else {}
    found = [parse_slot(i) for items in data.values() for i in items]
    return sorted(t for t in found if t)


def stub_slots() -> list:
    base = datetime.now(IST).replace(minute=0, second=0, microsecond=0)
    return [
        (base + timedelta(days=d)).replace(hour=h) for d in range(1, 4) for h in (11, 15)
    ]


async def check_availability(call_id: str, date_range: str = "", **_) -> str:
    slots = await cal_slots() if cal_enabled() else stub_slots()
    picked, per_day = [], {}
    for t in slots:  # at most 2 per day, 4 days: enough to offer, short to say
        if per_day.get(t.date(), 0) < 2 and len(per_day) <= 4:
            per_day[t.date()] = per_day.get(t.date(), 0) + 1
            picked.append(t)
    if not picked:
        raise ToolError("No free slots in the next 7 days. Offer to have the boss call back.")
    return (
        "Free slots: " + "; ".join(fmt_slot(t) for t in picked[:8]) +
        ". Offer at most two. Never read the bracketed text aloud. "
        "To book, pass the matching bracketed value as slot."
    )


async def book_meeting(call_id: str, slot: str, title: str = "", **_) -> str:
    try:
        start = datetime.fromisoformat(slot.strip().strip("[]").replace("Z", "+00:00"))
    except ValueError:
        raise ToolError("Use the exact bracketed time from check_availability.")
    if start.tzinfo is None:
        start = start.replace(tzinfo=IST)
    job = db.execute(
        "SELECT contact_name, contact_email FROM jobs WHERE vapi_call_id=?", (call_id,)
    ).fetchone()
    name = job["contact_name"] if job else "Guest"
    email = (job["contact_email"] if job else "") or CAL_FALLBACK_EMAIL
    if cal_enabled():
        if not email:
            raise ToolError("No attendee email available. Offer to send an invite later.")
        async with new_client() as c:
            r = await c.post(
                f"{CAL_BASE}/bookings",
                json={
                    "start": utc_str(start),
                    "eventTypeId": int(CAL_EVENT_TYPE_ID),
                    "attendee": {"name": name, "email": email, "timeZone": "Asia/Kolkata"},
                },
                headers=cal_headers("2024-08-13"),
            )
        if r.status_code >= 300:
            log.error("cal.com booking failed: %s %s", r.status_code, r.text[:300])
            raise ToolError("That slot is no longer available. Call check_availability again.")
    run("UPDATE jobs SET outcome='meeting_booked' WHERE vapi_call_id=?", (call_id,))
    return f"Booked {start.astimezone(IST).strftime('%A %d %b at %I:%M %p').replace(' 0', ' ')}."


TOOLS = {"check_availability": check_availability, "book_meeting": book_meeting}


def parse_args(raw) -> dict:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "{}")
        except json.JSONDecodeError:
            return {}
    return raw if isinstance(raw, dict) else {}


# ---------------------------------------------------------------- Vapi webhook


@app.post("/webhook/vapi")
async def vapi_webhook(
    request: Request,
    x_vapi_secret: str = Header(default=""),
    authorization: str = Header(default=""),
):
    if not webhook_authorized(x_vapi_secret, authorization):
        raise HTTPException(401, "Bad webhook secret")

    msg = (await request.json()).get("message", {})
    kind = msg.get("type")
    call_id = (msg.get("call") or {}).get("id", "")

    if kind == "tool-calls":
        results = []
        for tc in msg.get("toolCallList", []):
            fn = tc.get("function") or {}
            name = tc.get("name") or fn.get("name")
            args = parse_args(tc.get("arguments") or fn.get("arguments"))
            out = {"toolCallId": tc.get("id")}
            tool = TOOLS.get(name)
            try:
                if not tool:
                    raise ToolError(f"Unknown tool {name}.")
                out["result"] = await tool(call_id=call_id, **args)
            except ToolError as exc:
                out["error"] = str(exc)
            except Exception:
                log.exception("tool %s crashed", name)
                out["error"] = f"That failed. Offer to have {BOSS_NAME} call back."
            results.append(out)
        return {"results": results}  # always HTTP 200, as Vapi expects

    if kind == "end-of-call-report":
        ended = msg.get("endedReason", "") or ""
        if "voicemail" in ended:
            outcome = "voicemail"
        elif "did-not-answer" in ended or "no-answer" in ended:
            outcome = "no_answer"
        else:
            outcome = "completed"
        run(
            """UPDATE jobs SET status='completed', transcript=?, summary=?,
                   outcome=COALESCE(outcome, ?), ended_reason=?
               WHERE vapi_call_id=?""",
            (
                (msg.get("artifact") or {}).get("transcript"),
                (msg.get("analysis") or {}).get("summary"),
                outcome,
                ended,
                call_id,
            ),
        )
        # TODO: push summary to WhatsApp/Slack; send SMS follow-up on voicemail.

    return {}
