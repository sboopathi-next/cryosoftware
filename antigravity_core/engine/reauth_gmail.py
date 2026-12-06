"""
reauth_gmail.py — One-click / CLI Gmail OAuth Re-Authenticator
================================================================
Generates GMAIL_REFRESH_TOKEN + gmail_token.json for the HDFC email
auto-sync (engine/gmail_bank_sync.py). Run this once after creating a
Google Cloud OAuth client with the Gmail API enabled.
"""

import os
import sys
import re

_ENGINE_DIR = os.path.dirname(os.path.abspath(__file__))
_CORE_DIR   = os.path.dirname(_ENGINE_DIR)
_ROOT_DIR   = os.path.dirname(_CORE_DIR)
for _p in [_ROOT_DIR, _CORE_DIR]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(_ROOT_DIR, ".env"))
except Exception:
    pass

SCOPES = ['https://www.googleapis.com/auth/gmail.readonly']


def perform_reauth():
    client_id = os.getenv("GMAIL_CLIENT_ID", "").strip()
    client_secret = os.getenv("GMAIL_CLIENT_SECRET", "").strip()

    if not client_id or not client_secret:
        print("ERROR: Set GMAIL_CLIENT_ID and GMAIL_CLIENT_SECRET in .env first")
        print("       (Google Cloud Console -> Credentials -> OAuth client ID -> Desktop app).")
        return False

    cred_dict = {
        "installed": {
            "client_id": client_id,
            "project_id": "antigravity-gmail-sync",
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "auth_provider_x509_cert_url": "https://www.googleapis.com/oauth2/v1/certs",
            "client_secret": client_secret,
            "redirect_uris": ["http://localhost"],
        }
    }

    try:
        from google_auth_oauthlib.flow import InstalledAppFlow
        flow = InstalledAppFlow.from_client_config(cred_dict, SCOPES)

        print("\n" + "=" * 70)
        print("OPENING BROWSER FOR GMAIL OAUTH AUTHORIZATION...")
        print("Sign in with the Gmail account that receives your HDFC alerts.")
        print("=" * 70 + "\n")

        creds = flow.run_local_server(port=0)

        token_path = os.path.join(_CORE_DIR, "data", "gmail_token.json")
        os.makedirs(os.path.dirname(token_path), exist_ok=True)
        with open(token_path, "w", encoding="utf-8") as f:
            f.write(creds.to_json())
        print(f"Saved gmail_token.json to {token_path}")

        if creds.refresh_token:
            env_path = os.path.join(_ROOT_DIR, ".env")
            if os.path.exists(env_path):
                with open(env_path, "r", encoding="utf-8") as f:
                    env_content = f.read()
                if "GMAIL_REFRESH_TOKEN" in env_content:
                    env_content = re.sub(
                        r'GMAIL_REFRESH_TOKEN\s*=\s*".*?"',
                        f'GMAIL_REFRESH_TOKEN="{creds.refresh_token}"',
                        env_content
                    )
                else:
                    env_content += f'\nGMAIL_REFRESH_TOKEN="{creds.refresh_token}"\n'
                with open(env_path, "w", encoding="utf-8") as f:
                    f.write(env_content)
                print(f"Updated GMAIL_REFRESH_TOKEN in .env: {creds.refresh_token[:15]}...")

        print("\nDone! The background sync daemon will pick this up automatically.")
        return True
    except Exception as e:
        print(f"Re-authentication error: {e}")
        return False


if __name__ == "__main__":
    perform_reauth()
