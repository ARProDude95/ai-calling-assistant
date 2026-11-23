# Phase 1 runbook

Do these in order. Each ends with a check, so you know it worked before moving on.

## 0. Prove the code works on your machine (no accounts needed)

    pip install -r calling-assistant/requirements.txt -r jarvis-agent/requirements.txt
    python calling-assistant/test_backend.py
    python jarvis-agent/test_agent.py
    python e2e_local.py

Check: "backend tests passed", "call tools tests passed", "e2e passed".

## 1. Run the calling backend and place a test call

1. `cd calling-assistant && cp .env.example .env`. Generate WEBHOOK_SECRET and ADMIN_KEY (command is in .env.example).
2. `uvicorn main:app --port 8000`, then in a second terminal `ngrok http 8000`.
3. In Vapi:
   - Create an assistant: provider Anthropic with a Claude model, Deepgram transcriber (English + Hindi), a voice, and a first message like "Hi, this is Aria, an AI assistant calling for Mr. Shah."
   - Paste `vapi/system_prompt.txt` as the system prompt.
   - Create the two tools from `vapi/tools.json` (replace YOUR-PUBLIC-URL with your ngrok address) and attach them. Add Vapi's built-in transferCall (boss's number) and endCall tools.
   - Assistant Server URL: `https://<ngrok>/webhook/vapi`, with your WEBHOOK_SECRET as its credential. Turn on the end-of-call-report server message. The webhook accepts the secret as `x-vapi-secret` or `Authorization: Bearer`.
   - Copy the assistant ID and phone number ID into .env, then restart uvicorn.
4. First test the conversation with Vapi's in-browser test call (no phone number needed). Say you want to reschedule: the bot should call check_availability, then book_meeting.
5. Then a real call to your own phone:

       curl -X POST localhost:8000/jobs -H "x-api-key: $ADMIN_KEY" -H "content-type: application/json" \
         -d '{"contact_name":"Test","phone":"+91XXXXXXXXXX","script":"Confirm Friday 4 pm meeting"}'
       curl -X POST localhost:8000/jobs/1/call-now -H "x-api-key: $ADMIN_KEY"
       curl localhost:8000/jobs/1 -H "x-api-key: $ADMIN_KEY"

Check: your phone rings, and after hang-up job 1 shows status "completed" with a summary.
Calling an Indian mobile from a US Vapi number may be blocked or costly. If so, import a Twilio number
into Vapi for testing, or stay on the in-browser test until your Indian number is ready.

## 2. Real calendar

1. Cal.com: create an API key, an event type (e.g. "Call with Mr. Shah"), and note its numeric ID.
2. Put CAL_API_KEY, CAL_EVENT_TYPE_ID, and CAL_FALLBACK_EMAIL (the boss's email) in .env and restart.
3. Redo the in-browser test. Check: the slots the bot offers match the real calendar, and the booking appears in Cal.com.
   Cal.com needs an attendee email: pass `contact_email` when creating the job, or the fallback is used.

Jarvis agent calendar (optional now): `python jarvis-agent/auth_google.py`, then `python jarvis-agent/cli.py --google`.

## 3. Connect Jarvis to the caller

    export ANTHROPIC_API_KEY=...  ADMIN_KEY=...  BACKEND_URL=http://localhost:8000
    cd jarvis-agent && python cli.py

Say: "Call Test on +91XXXXXXXXXX and confirm Friday 4 pm." Approve when asked.
Later: "How did the call go?"
Check: the job appears in the backend, the phone rings, and Jarvis reports the summary.

Phase 1 is done when steps 1 to 3 each pass their check.
