"""Issue a signed offline MonkeyBot membership key from an operator workstation.

Usage: MONKEYBOT_LICENSE_SECRET=... python scripts/issue_membership_key.py ELITE --days 30
"""
from __future__ import annotations
import argparse
import time
from app.licensing import TIERS, issue_license_key

def main() -> int:
    parser = argparse.ArgumentParser(description="Issue a signed MonkeyBot membership key.")
    parser.add_argument("tier", choices=tuple(TIERS))
    parser.add_argument("--days", type=int, default=365, help="Validity in days; 0 means no expiry.")
    args = parser.parse_args()
    if args.days < 0:
        parser.error("--days cannot be negative.")
    expiry = int(time.time()) + args.days * 86400 if args.days else None
    print(issue_license_key(args.tier, expires_at=expiry))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
