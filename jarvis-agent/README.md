# Jarvis agent: orchestrator + calendar + calling tools

    pip install -r requirements.txt
    export ANTHROPIC_API_KEY=... ADMIN_KEY=... BACKEND_URL=http://localhost:8000
    python test_agent.py        # offline, no keys needed
    python cli.py               # chat, fake calendar
    python cli.py --google      # real calendar (run auth_google.py first)

Tools: get_events, find_free_slots (auto) / book_meeting, call_person (need your approval) /
get_call_result (auto). Unknown tools default to approval. Every tool call is logged to `audit.jsonl`.
Set `AGENT_MODEL` to change the Claude model.
