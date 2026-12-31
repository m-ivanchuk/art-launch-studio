#!/usr/bin/env python3
"""
Helper to exchange/refresh 60-day Instagram & Threads tokens for GitHub Secrets.

Usage:
    # Check remaining days of current tokens in .env:
    python3 scripts/refresh_meta_tokens.py --check

    # Exchange a short-lived Instagram/Meta token (from Graph API Explorer) -> 60-day token:
    python3 scripts/refresh_meta_tokens.py --exchange-ig <SHORT_LIVED_TOKEN>

    # Refresh an existing 60-day Threads token (must be >24h old and not expired):
    python3 scripts/refresh_meta_tokens.py --refresh-threads
"""

from __future__ import annotations

import argparse
import datetime as dt
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from publish_lib.http_utils import env_str, http_json, load_dotenv  # noqa: E402


def _check_age(label: str, issued_str: str, lifetime_days: int = 60) -> None:
    if not issued_str:
        print(f"• {label}: issued date not set")
        return
    issued = dt.date.fromisoformat(issued_str)
    expires = issued + dt.timedelta(days=lifetime_days)
    left = (expires - dt.date.today()).days
    status = "EXPIRED" if left <= 0 else ("RENEW SOON" if left <= 10 else "OK")
    print(f"• {label}: issued {issued_str}, expires ~{expires.isoformat()} ({left} days left) [{status}]")


def main() -> int:
    parser = argparse.ArgumentParser(description="Check or refresh 60-day Meta (Instagram/Threads) tokens.")
    parser.add_argument("--check", action="store_true", help="Check remaining validity of IG and Threads tokens")
    parser.add_argument("--exchange-ig", metavar="SHORT_TOKEN", help="Exchange short-lived IG token for 60-day token")
    parser.add_argument("--refresh-threads", action="store_true", help="Refresh THREADS_ACCESS_TOKEN for another 60 days")
    args = parser.parse_args()

    load_dotenv(REPO_ROOT / ".env")
    today_iso = dt.date.today().isoformat()

    if args.check or not (args.exchange_ig or args.refresh_threads):
        print("Meta 60-day token health:")
        _check_age("Instagram (IG_TOKEN_ISSUED_AT)", env_str("IG_TOKEN_ISSUED_AT"))
        _check_age("Threads (THREADS_TOKEN_ISSUED_AT)", env_str("THREADS_TOKEN_ISSUED_AT"))

    if args.exchange_ig:
        app_id = env_str("META_APP_ID")
        app_secret = env_str("META_APP_SECRET")
        if not (app_id and app_secret):
            print("ERROR: Set META_APP_ID and META_APP_SECRET in .env", file=sys.stderr)
            return 1
        resp = http_json(
            "GET",
            "https://graph.facebook.com/v22.0/oauth/access_token",
            params={
                "grant_type": "fb_exchange_token",
                "client_id": app_id,
                "client_secret": app_secret,
                "fb_exchange_token": args.exchange_ig,
            },
            timeout=30,
        )
        token = resp.get("access_token", "")
        exp_days = int(resp.get("expires_in", 0)) // 86400
        print("\n=== New Long-Lived Instagram Token (paste into GitHub Secrets) ===")
        print(f"IG_ACCESS_TOKEN={token}")
        print(f"IG_TOKEN_ISSUED_AT={today_iso}  (valid ~{exp_days} days)")
        print("==================================================================\n")

    if args.refresh_threads:
        cur_tok = env_str("THREADS_ACCESS_TOKEN")
        if not cur_tok:
            print("ERROR: Set THREADS_ACCESS_TOKEN in .env", file=sys.stderr)
            return 1
        resp = http_json(
            "GET",
            "https://graph.threads.net/v1.0/refresh_access_token",
            params={"grant_type": "th_refresh_token", "access_token": cur_tok},
            timeout=30,
        )
        token = resp.get("access_token", "")
        exp_days = int(resp.get("expires_in", 0)) // 86400
        print("\n=== Refreshed Threads Token (paste into GitHub Secrets) ===")
        print(f"THREADS_ACCESS_TOKEN={token}")
        print(f"THREADS_TOKEN_ISSUED_AT={today_iso}  (valid ~{exp_days} days)")
        print("===========================================================\n")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
