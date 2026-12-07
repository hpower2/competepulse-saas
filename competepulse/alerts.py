"""Multi-channel alert dispatcher (Slack, Discord, Telegram, JSON) and Executive Digest engine."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from typing import Any
import urllib.error
import urllib.request

from .db import Database
from .logging_util import info, warn
from .security import validate_url

SEVERITY_RANK = {"LOW": 1, "MEDIUM": 2, "HIGH": 3}
SEVERITY_COLOR = {"HIGH": 0xEF4444, "MEDIUM": 0xF59E0B, "LOW": 0x3B82F6}
SEVERITY_EMOJI = {"HIGH": "🚨", "MEDIUM": "⚡", "LOW": "📝"}


def _extract_before_after(diff: dict[str, Any]) -> tuple[str, str]:
    removed: list[str] = []
    added: list[str] = []
    for ln in diff.get("unified_diff", "").splitlines():
        if ln.startswith("-") and not ln.startswith("---"):
            removed.append(ln[1:].strip())
        elif ln.startswith("+") and not ln.startswith("+++"):
            added.append(ln[1:].strip())
    before_txt = "\n".join(removed[:4]) or "(none)"
    after_txt = "\n".join(added[:4]) or "(none)"
    return before_txt[:400], after_txt[:400]


def format_alert_payload(
    channel: str,
    diff: dict[str, Any],
    *,
    base_url: str = "http://localhost:8090",
    telegram_chat_id: str | None = None,
) -> dict[str, Any]:
    """Build channel-specific webhook payload with before/after snippets and diff link."""
    severity = diff["severity"]
    emoji = SEVERITY_EMOJI.get(severity, "🔔")
    competitor = diff.get("competitor_name", "Competitor")
    label = diff.get("monitor_label", "Page")
    diff_url = f"{base_url.rstrip('/')}/#diff-{diff['id']}"
    bullets = diff.get("summary_bullets", [])
    bullet_text = "\n".join(f"• {b}" for b in bullets) or "Content changed."
    if diff.get("ai_summary"):
        bullet_text = f"{diff['ai_summary']}\n{bullet_text}"
    before_txt, after_txt = _extract_before_after(diff)

    ch = channel.lower()
    if ch == "slack":
        return {
            "text": f"{emoji} [{severity}] {competitor} — {label} changed",
            "blocks": [
                {
                    "type": "header",
                    "text": {"type": "plain_text", "text": f"{emoji} {severity}: {competitor} ({label})"},
                },
                {
                    "type": "section",
                    "text": {"type": "mrkdwn", "text": f"*Executive Summary*\n{bullet_text}"},
                },
                {
                    "type": "section",
                    "fields": [
                        {"type": "mrkdwn", "text": f"*Before*\n```{before_txt}```"},
                        {"type": "mrkdwn", "text": f"*After*\n```{after_txt}```"},
                    ],
                },
                {
                    "type": "context",
                    "elements": [
                        {"type": "mrkdwn", "text": f"<{diff_url}|Inspect full diff in CompetePulse> | <{diff.get('monitor_url', '')}|Source Page>"}
                    ],
                },
            ],
        }

    if ch == "discord":
        return {
            "username": "CompetePulse",
            "embeds": [
                {
                    "title": f"{emoji} [{severity}] {competitor} — {label}",
                    "url": diff_url,
                    "color": SEVERITY_COLOR.get(severity, 0x6366F1),
                    "description": bullet_text[:2000],
                    "fields": [
                        {"name": "Before", "value": f"```\n{before_txt}\n```", "inline": False},
                        {"name": "After", "value": f"```\n{after_txt}\n```", "inline": False},
                        {"name": "Source URL", "value": diff.get("monitor_url", ""), "inline": False},
                    ],
                    "timestamp": diff.get("created_at"),
                }
            ],
        }

    if ch == "telegram":
        text = (
            f"{emoji} <b>[{severity}] {competitor} — {label}</b>\n\n"
            f"{bullet_text}\n\n"
            f"<b>Before:</b>\n<pre>{before_txt}</pre>\n"
            f"<b>After:</b>\n<pre>{after_txt}</pre>\n"
            f"<a href=\"{diff_url}\">Inspect Diff</a>"
        )
        payload: dict[str, Any] = {
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if telegram_chat_id:
            payload["chat_id"] = telegram_chat_id
        return payload

    # Generic JSON webhook
    return {
        "event": "competitor.change_detected",
        "severity": severity,
        "category": diff.get("category"),
        "diff_id": diff["id"],
        "diff_url": diff_url,
        "competitor": competitor,
        "label": label,
        "source_url": diff.get("monitor_url"),
        "summary_bullets": bullets,
        "ai_summary": diff.get("ai_summary"),
        "price_changes": diff.get("price_changes", []),
        "before_snippet": before_txt,
        "after_snippet": after_txt,
        "added_lines": diff.get("added_lines", 0),
        "removed_lines": diff.get("removed_lines", 0),
        "detected_at": diff.get("created_at"),
    }


def dispatch_alerts(
    db: Database,
    diff: dict[str, Any],
    *,
    base_url: str | None = None,
    allow_private: bool | None = None,
) -> list[dict[str, Any]]:
    """Send alerts to all enabled webhooks matching the diff's severity threshold."""
    effective_base = base_url or os.environ.get("COMPETEPULSE_BASE_URL", "http://localhost:8090")
    diff_rank = SEVERITY_RANK.get(diff["severity"], 1)
    webhooks = db.list_webhooks(enabled_only=True)
    results: list[dict[str, Any]] = []

    for wh in webhooks:
        min_rank = SEVERITY_RANK.get(wh["min_severity"], 2)
        if diff_rank < min_rank:
            continue

        payload = format_alert_payload(
            wh["channel"],
            diff,
            base_url=effective_base,
            telegram_chat_id=wh.get("telegram_chat_id"),
        )
        body = json.dumps(payload).encode("utf-8")

        try:
            safe_url = validate_url(wh["url"], allow_private=allow_private)
            req = urllib.request.Request(
                safe_url,
                data=body,
                headers={
                    "Content-Type": "application/json",
                    "User-Agent": "CompetePulse-AlertBot/1.0",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                status = getattr(resp, "status", 200)
                db.log_delivery(
                    webhook_id=wh["id"],
                    diff_id=diff["id"],
                    channel=wh["channel"],
                    status="delivered",
                    http_status=status,
                )
                results.append({"webhook_id": wh["id"], "status": "delivered", "http_status": status})
                info("alerts", f"Delivered {wh['channel']} alert for diff #{diff['id']} (HTTP {status})")
        except Exception as exc:
            db.log_delivery(
                webhook_id=wh["id"],
                diff_id=diff["id"],
                channel=wh["channel"],
                status="failed",
                error_message=str(exc),
            )
            warn("alerts", f"Failed {wh['channel']} alert for diff #{diff['id']}: {exc}")
            results.append({"webhook_id": wh["id"], "status": "failed", "error": str(exc)})

    if any(r["status"] == "delivered" for r in results):
        db.mark_diff_alerted(diff["id"])

    return results


def build_executive_digest(db: Database, *, limit: int = 30) -> dict[str, Any]:
    """Generate a structured JSON + Markdown Executive Digest of recent competitor changes."""
    diffs = db.list_diffs(limit=limit)
    stats = db.get_stats()
    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    high = [d for d in diffs if d["severity"] == "HIGH"]
    medium = [d for d in diffs if d["severity"] == "MEDIUM"]
    low = [d for d in diffs if d["severity"] == "LOW"]

    md_lines = [
        f"# CompetePulse Executive Digest",
        f"_Generated: {generated_at}_",
        "",
        f"## Summary",
        f"- **Active Monitors:** {stats['active_monitors']} / {stats['total_monitors']}",
        f"- **High-Severity (Pricing / Tier) Changes:** {len(high)}",
        f"- **Medium-Severity (Feature / Changelog) Changes:** {len(medium)}",
        f"- **Low-Severity (Copy) Edits:** {len(low)}",
        "",
    ]

    def _append_section(title: str, items: list[dict[str, Any]]) -> None:
        md_lines.append(f"## {title}")
        if not items:
            md_lines.append("_No changes recorded in this category._")
            md_lines.append("")
            return
        for d in items:
            md_lines.append(f"### {d['competitor_name']} — {d['monitor_label']} (`{d['severity']}`)")
            md_lines.append(f"- **URL:** {d['monitor_url']}")
            md_lines.append(f"- **Detected:** {d['created_at']}")
            if d.get("ai_summary"):
                md_lines.append(f"- **AI Brief:** {d['ai_summary']}")
            for b in d.get("summary_bullets", []):
                md_lines.append(f"- {b}")
            md_lines.append("")

    _append_section("🚨 High Severity — Pricing & Packaging Moves", high)
    _append_section("⚡ Medium Severity — Product & Feature Releases", medium)
    _append_section("📝 Low Severity — Copy & Positioning Edits", low)

    return {
        "generated_at": generated_at,
        "stats": stats,
        "counts": {"high": len(high), "medium": len(medium), "low": len(low)},
        "high": high,
        "medium": medium,
        "low": low,
        "markdown": "\n".join(md_lines),
    }
