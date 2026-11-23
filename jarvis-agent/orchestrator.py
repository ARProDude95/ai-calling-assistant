"""The agent loop: model decides, tools act, risky tools need approval."""
import json
import os
from datetime import datetime

from calendar_provider import TZ
from tools import APPROVAL, TOOL_SPECS

MODEL = os.getenv("AGENT_MODEL", "claude-sonnet-5-5")
MAX_STEPS = 8

SYSTEM = """You are Jarvis, executive assistant to {boss}. Today is {today} (IST).
- Always check the calendar with tools before suggesting or confirming any time. Never guess availability.
- Offer at most 2 or 3 options. Keep replies short.
- book_meeting needs the boss's approval and should only be called once a time is agreed.
- To phone someone use call_person, with the exact number the boss gave. If you have no number, ask for it. Never guess.
- After placing a call, tell the boss the job id. Use get_call_result later to report how it went.
- If a tool result says denied, do not retry; ask what the boss wants instead."""


class Agent:
    def __init__(self, toolbox, approve, client=None, boss="the boss", audit_path="audit.jsonl"):
        self.tb, self.approve, self.boss, self.audit_path = toolbox, approve, boss, audit_path
        self.messages: list = []
        if client is None:
            from anthropic import Anthropic  # reads ANTHROPIC_API_KEY
            client = Anthropic()
        self.client = client

    def _log(self, name, args, outcome):
        rec = {"t": datetime.now(TZ).isoformat(), "tool": name, "args": args, "outcome": outcome}
        with open(self.audit_path, "a") as f:
            f.write(json.dumps(rec) + "\n")

    def _exec(self, name, args) -> str:
        if self.tb.tier(name) == APPROVAL and not self.approve(name, args):
            self._log(name, args, "denied")
            return "Denied by the boss. Do not retry."
        try:
            result = self.tb.call(name, args)
            self._log(name, args, "ok")
            return json.dumps(result)
        except Exception as exc:
            self._log(name, args, f"error: {exc}")
            return json.dumps({"error": str(exc)})

    def run(self, user_text: str) -> str:
        self.messages.append({"role": "user", "content": user_text})
        system = SYSTEM.format(boss=self.boss, today=datetime.now(TZ).strftime("%A %d %B %Y"))
        for _ in range(MAX_STEPS):
            resp = self.client.messages.create(
                model=MODEL, max_tokens=1024, system=system,
                tools=TOOL_SPECS, messages=self.messages,
            )
            self.messages.append({"role": "assistant", "content": resp.content})
            if resp.stop_reason != "tool_use":
                return "".join(b.text for b in resp.content if b.type == "text")
            results = [
                {"type": "tool_result", "tool_use_id": b.id, "content": self._exec(b.name, b.input)}
                for b in resp.content if b.type == "tool_use"
            ]
            self.messages.append({"role": "user", "content": results})
        return "Stopped after too many steps."
