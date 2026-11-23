"""One-time Google login. Needs credentials.json (OAuth desktop client) from Google Cloud."""
from google_auth_oauthlib.flow import InstalledAppFlow

flow = InstalledAppFlow.from_client_secrets_file(
    "credentials.json", ["https://www.googleapis.com/auth/calendar"]
)
open("token.json", "w").write(flow.run_local_server(port=0).to_json())
print("Saved token.json")
