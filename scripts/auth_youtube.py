#!/usr/bin/env python3
"""
One-time local OAuth 2.0 helper to obtain a permanent YT_REFRESH_TOKEN for GitHub Actions.

Prerequisites (see docs/PUBLISHING_GUIDE_FREE.md):
  1. Google Cloud Console -> YouTube Data API v3 enabled.
  2. OAuth consent screen published to Production (otherwise refresh token expires in 7 days!).
  3. OAuth Client ID of type "Desktop app" -> client_secret.json (or YT_CLIENT_ID/YT_CLIENT_SECRET in .env).

Usage:
    python3 scripts/auth_youtube.py --client-secret .secrets/youtube_client_secret.json
    # or using YT_CLIENT_ID + YT_CLIENT_SECRET from .env:
    python3 scripts/auth_youtube.py
"""

from __future__ import annotations

import argparse
import http.server
import json
import secrets
import sys
import urllib.parse
import webbrowser
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from publish_lib.http_utils import env_str, http_json, load_dotenv  # noqa: E402

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube",
]


def _load_client_creds(secret_file: Path | None) -> tuple[str, str]:
    if secret_file and secret_file.is_file():
        data = json.loads(secret_file.read_text(encoding="utf-8"))
        block = data.get("installed") or data.get("web") or data
        cid = block.get("client_id", "").strip()
        csec = block.get("client_secret", "").strip()
        if cid and csec:
            return cid, csec

    cid = env_str("YT_CLIENT_ID")
    csec = env_str("YT_CLIENT_SECRET")
    if cid and csec:
        return cid, csec

    raise RuntimeError(
        "Provide --client-secret path/to/client_secret.json OR set YT_CLIENT_ID and YT_CLIENT_SECRET in .env"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Obtain permanent YouTube OAuth refresh_token.")
    parser.add_argument("--client-secret", type=Path, default=None, help="Path to Google OAuth client_secret.json")
    parser.add_argument("--port", type=int, default=8765, help="Local callback port (default: 8765)")
    args = parser.parse_args()

    load_dotenv(REPO_ROOT / ".env")
    client_id, client_secret = _load_client_creds(args.client_secret)

    state = secrets.token_urlsafe(16)
    redirect_uri = f"http://127.0.0.1:{args.port}/callback"
    auth_url = "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode(
        {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": " ".join(SCOPES),
            "access_type": "offline",
            "prompt": "consent",
            "state": state,
        }
    )

    received: dict[str, str] = {}

    class CallbackHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(parsed.query)
            if "code" in qs:
                received["code"] = qs["code"][0]
                received["state"] = qs.get("state", [""])[0]
                msg = b"<h1>Authorization received!</h1><p>You can close this tab and return to your terminal.</p>"
                self.send_response(200)
            else:
                received["error"] = qs.get("error", ["unknown_error"])[0]
                msg = f"<h1>OAuth error: {received['error']}</h1>".encode("utf-8")
                self.send_response(400)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(msg)))
            self.end_headers()
            self.wfile.write(msg)

        def log_message(self, fmt: str, *log_args: object) -> None:
            return

    server = http.server.HTTPServer(("127.0.0.1", args.port), CallbackHandler)
    print("\n1. Opening Google OAuth in your browser...")
    print("   IMPORTANT: select your target YouTube channel / Brand Account if prompted!")
    print(f"   If browser didn't open, paste this URL:\n\n   {auth_url}\n")
    webbrowser.open(auth_url)

    print(f"2. Waiting for callback on {redirect_uri} ...")
    server.handle_request()
    server.server_close()

    if "error" in received:
        print(f"ERROR: Google OAuth returned: {received['error']}", file=sys.stderr)
        return 1
    if received.get("state") != state:
        print("ERROR: State mismatch — aborting.", file=sys.stderr)
        return 1

    print("3. Exchanging authorization code for refresh_token...")
    token_resp = http_json(
        "POST",
        "https://oauth2.googleapis.com/token",
        form_body={
            "code": received["code"],
            "client_id": client_id,
            "client_secret": client_secret,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        },
        timeout=30,
    )

    refresh_token = token_resp.get("refresh_token", "")
    if not refresh_token:
        print(
            f"ERROR: No refresh_token returned (try revoking previous app access at "
            f"https://myaccount.google.com/permissions and re-running): {token_resp}",
            file=sys.stderr,
        )
        return 1

    print("\n=== SUCCESS! Add these 3 secrets to GitHub Actions (and .env for local tests) ===")
    print(f"YT_CLIENT_ID={client_id}")
    print(f"YT_CLIENT_SECRET={client_secret}")
    print(f"YT_REFRESH_TOKEN={refresh_token}")
    print("=================================================================================\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
