"""Delete Sidekick-created demo artifacts (dashboards + alerts) for a clean re-run.

Usage: python scripts/reset_demo.py
Only touches this local SigNoz instance. Safe — these are demo artifacts.
"""
from __future__ import annotations

import os

import httpx
from dotenv import load_dotenv

load_dotenv()
URL = os.getenv("SIGNOZ_URL", "http://localhost:8080")
KEY = os.getenv("SIGNOZ_API_KEY", "")
H = {"SIGNOZ-API-KEY": KEY}


def main() -> None:
    with httpx.Client(base_url=URL, headers=H, timeout=30) as c:
        # Dashboards named "APM Metrics"
        dashes = c.get("/api/v1/dashboards").json().get("data", [])
        for d in dashes:
            title = (d.get("data") or {}).get("title") or d.get("title")
            uuid = d.get("uuid") or d.get("id")
            if title == "APM Metrics" and uuid:
                c.delete(f"/api/v1/dashboards/{uuid}")
                print(f"deleted dashboard {uuid} ({title})")

        # Alerts created during testing
        rules = c.get("/api/v1/rules").json().get("data", {})
        rules = rules.get("rules", rules) if isinstance(rules, dict) else rules
        for r in rules or []:
            name, rid = r.get("alert"), r.get("id")
            if rid and (name.startswith("TEST") or name == "High Email Latency"):
                c.delete(f"/api/v1/rules/{rid}")
                print(f"deleted alert {rid} ({name})")

    print("Reset complete.")


if __name__ == "__main__":
    main()
