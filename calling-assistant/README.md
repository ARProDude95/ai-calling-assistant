# AI calling assistant: backend

Flow: `POST /jobs` -> (approval if high stakes) -> scheduler dials via Vapi -> bot uses tools during
the call (Cal.com availability and booking) -> Vapi posts the end-of-call report -> result saved.

Setup and testing steps are in `../PHASE1.md`. Prompt and tool definitions for Vapi are in `vapi/`.

Endpoints (all need `x-api-key` except the webhook and /healthz): `POST /jobs`, `GET /jobs`,
`GET /jobs/{id}`, `POST /jobs/{id}/approve|reject|call-now`, `GET /stats`, `POST /webhook/vapi`.

## Safe defaults built in
- Boss endpoints need `x-api-key`; the webhook needs the shared secret. Both fail closed if unset.
- Dials only 9:00 to 20:00 IST. Each job is marked `calling` before dialing to avoid double calls.
- Tool errors go back to Vapi in the `error` field with HTTP 200, so the bot can recover on the call.

## Not built yet
- DND registry check, DLT registration, recording consent, retries, spend cap.
- Summary push to WhatsApp/Slack. Postgres instead of SQLite before you deploy.
- Cal.com and Vapi payloads follow their current docs but were only tested against mocks: run the live checks in PHASE1.md.
