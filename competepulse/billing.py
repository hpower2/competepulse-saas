"""Polar.sh license-key gating & B2B SaaS plan quotas ($19 Starter / $49 Growth)."""

from __future__ import annotations

import json
import os
import re
from typing import Any
import urllib.request

from .db import Database
from .logging_util import info, warn

PLANS: dict[str, dict[str, Any]] = {
    "free": {
        "id": "free",
        "name": "Free",
        "price_monthly": 0,
        "max_monitors": 3,
        "allow_hourly": False,
        "allow_webhooks": True,
        "allow_ai_summary": False,
        "features": [
            "Up to 3 watched URLs",
            "Daily automated checks",
            "Unified & side-by-side diffs",
            "Price-point extraction",
        ],
    },
    "starter": {
        "id": "starter",
        "name": "Starter",
        "price_monthly": 19,
        "max_monitors": 25,
        "allow_hourly": True,
        "allow_webhooks": True,
        "allow_ai_summary": False,
        "polar_checkout_url": os.environ.get(
            "POLAR_STARTER_CHECKOUT_URL",
            "https://buy.polar.sh/polar_cl_KPnlkf29LNkjdwiPMBpOlVFalPXIdjrtHc71Q0Tsl1q",
        ),
        "features": [
            "Up to 25 watched URLs",
            "Hourly & daily checks",
            "Slack, Discord, Telegram & JSON webhooks",
            "Weekly Markdown/JSON Executive Digest",
        ],
    },
    "growth": {
        "id": "growth",
        "name": "Growth",
        "price_monthly": 49,
        "max_monitors": 500,
        "allow_hourly": True,
        "allow_webhooks": True,
        "allow_ai_summary": True,
        "polar_checkout_url": os.environ.get(
            "POLAR_GROWTH_CHECKOUT_URL",
            "https://buy.polar.sh/polar_cl_NfXFxOncYm1FKonUopUzVF7SqQxkJIsSMFOYV2pJINn",
        ),
        "features": [
            "Unlimited (up to 500) watched URLs",
            "Hourly & daily checks + instant alerts",
            "AI Executive Summaries (OpenAI / Gemini)",
            "Priority support & team webhooks",
        ],
    },
}

_LOCAL_KEY_PATTERN = re.compile(r"^CP-(STARTER|GROWTH)-[A-Z0-9]{4,24}$")


def get_active_license(db: Database) -> dict[str, Any]:
    """Return the active plan and license metadata from SQLite settings."""
    plan_id = db.get_setting("license_plan", "free") or "free"
    if plan_id not in PLANS:
        plan_id = "free"
    raw_key = db.get_setting("license_key", "") or ""
    masked_key = (raw_key[:10] + "..." + raw_key[-4:]) if len(raw_key) > 14 else raw_key
    return {
        "plan": plan_id,
        "plan_details": PLANS[plan_id],
        "license_key_masked": masked_key,
        "status": db.get_setting("license_status", "free_tier"),
        "activated_at": db.get_setting("license_activated_at"),
        "plans": PLANS,
    }


def validate_and_activate_license(db: Database, license_key: str) -> dict[str, Any]:
    """Validate a Polar.sh license key (live API when configured, or deterministic self-host key)."""
    key = (license_key or "").strip().upper()
    if not key:
        raise ValueError("License key cannot be empty")

    org_id = os.environ.get("POLAR_ORGANIZATION_ID", "").strip()
    polar_api_base = os.environ.get("POLAR_API_BASE", "https://api.polar.sh").rstrip("/")

    plan_id: str | None = None
    status = "active"

    # 1. Try Polar.sh Customer Portal License Validation API if organization_id is configured
    if org_id and not _LOCAL_KEY_PATTERN.match(key):
        try:
            payload = json.dumps({"key": key, "organization_id": org_id}).encode("utf-8")
            req = urllib.request.Request(
                f"{polar_api_base}/v1/customer-portal/license-keys/validate",
                data=payload,
                headers={"Content-Type": "application/json", "Accept": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            if data.get("status") != "granted":
                raise ValueError(f"Polar.sh license key status is '{data.get('status')}'")
            benefit_desc = str(data.get("benefit", {}).get("description", "")).lower()
            plan_id = "growth" if "growth" in benefit_desc or "49" in benefit_desc else "starter"
            status = "polar_verified"
            info("billing", f"Validated Polar.sh license key -> plan={plan_id}")
        except ValueError:
            raise
        except Exception as exc:
            warn("billing", f"Polar.sh validation request failed: {exc}")
            raise ValueError(f"Polar.sh license validation failed: {exc}") from exc
    else:
        # 2. Deterministic local / Polar-style key format: CP-STARTER-XXXX or CP-GROWTH-XXXX
        match = _LOCAL_KEY_PATTERN.match(key)
        if not match:
            raise ValueError(
                "Invalid license key format. Enter your Polar.sh license key "
                "(or self-hosted key CP-STARTER-XXXX / CP-GROWTH-XXXX)."
            )
        plan_id = match.group(1).lower()
        status = "active"
        info("billing", f"Activated {plan_id} license key ({key[:10]}...)")

    from .db import utc_now_iso

    db.set_setting("license_plan", plan_id)
    db.set_setting("license_key", key)
    db.set_setting("license_status", status)
    db.set_setting("license_activated_at", utc_now_iso())
    return get_active_license(db)


def check_monitor_quota(db: Database, interval_name: str = "daily") -> None:
    """Enforce plan quotas before creating a monitor. Raises PermissionError on limit."""
    lic = get_active_license(db)
    plan = lic["plan_details"]
    current_count = db.get_stats()["total_monitors"]

    if current_count >= plan["max_monitors"]:
        raise PermissionError(
            f"{plan['name']} plan limit reached ({plan['max_monitors']} monitors). "
            f"Activate a Starter ($19/mo) or Growth ($49/mo) Polar.sh license key to add more."
        )

    if interval_name == "hourly" and not plan["allow_hourly"]:
        raise PermissionError(
            "Hourly checks require Starter ($19/mo) or Growth ($49/mo). "
            "Use 'daily' on the Free plan or activate a Polar.sh license key."
        )
