"""Connect the assistant to your Google Drive, Docs and Sheets (one time, optional).

Run this on a computer with a web browser (it opens one to sign in):
    pip install google-auth-oauthlib
    python google_auth.py
It creates google_token.json. Copy that file to server/data/ on your server.
"""
from pathlib import Path

from google_auth_oauthlib.flow import InstalledAppFlow

SCOPES = ["https://www.googleapis.com/auth/drive"]
here = Path(__file__).parent
secret = next((p for p in [here / "client_secret.json", *here.glob("client_secret*.json")] if p.exists()), None)
if not secret:
    raise SystemExit("Put the OAuth client file you downloaded from Google Cloud next to this script "
                     "and name it client_secret.json")
flow = InstalledAppFlow.from_client_secrets_file(str(secret), SCOPES)
creds = flow.run_local_server(port=0, prompt="consent", access_type="offline")
out = here / "google_token.json"
out.write_text(creds.to_json())
print(f"Saved {out}. Copy it to server/data/google_token.json on your server.")
