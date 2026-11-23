"""Text chat with the agent. Use --google for a real calendar."""
import sys

from calendar_provider import FakeCalendar, GoogleCalendar
from orchestrator import Agent
from tools import Toolbox


def approve(name, args) -> bool:
    print(f"\n[APPROVAL NEEDED] {name}: {args}")
    return input("Approve? (y/n) ").strip().lower() == "y"


if __name__ == "__main__":
    cal = GoogleCalendar() if "--google" in sys.argv else FakeCalendar()
    agent = Agent(Toolbox(cal), approve, boss="Mr. Shah")
    print("Jarvis ready. Try: 'Find 30 minutes tomorrow and book a call with Rahul'. Ctrl+C to quit.")
    while True:
        print("\n" + agent.run(input("\nyou> ")))
