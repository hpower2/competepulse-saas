"""Clean HTML-to-text extractor, price-point parser, structural diff & severity classifier."""

from __future__ import annotations

from dataclasses import dataclass
import difflib
import hashlib
from html.parser import HTMLParser
import json
import os
import re
from typing import Any
import urllib.request

from .logging_util import warn

_SKIP_TAGS = {"script", "style", "noscript", "svg", "nav", "footer", "header", "iframe", "template", "head"}
_BLOCK_TAGS = {
    "p", "div", "section", "article", "main", "li", "ul", "ol",
    "h1", "h2", "h3", "h4", "h5", "h6", "tr", "td", "th", "br", "hr",
    "blockquote", "pre", "dt", "dd", "figcaption", "table",
}

_PRICE_REGEX = re.compile(
    r"(?P<currency>[$€£¥]|USD\s*|EUR\s*|GBP\s*)"
    r"(?P<amount>\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?)"
    r"(?:\s*(?:/|per\s+)?(?P<period>mo(?:nth)?|yr|year|annually|annual|seat|user|week|day|quarter))?",
    re.IGNORECASE,
)

_TIER_KEYWORDS = (
    "free", "hobby", "starter", "basic", "essential", "standard", "plus",
    "pro", "professional", "growth", "team", "teams", "business", "scale",
    "enterprise", "custom", "ultimate", "premium", "agency",
)

_PRICING_SIGNAL_WORDS = (
    "price", "pricing", "plan", "tier", "billing", "billed", "monthly", "annual",
    "annually", "per seat", "per user", "per month", "discount", "trial",
    "quota", "limit", "limits", "credits", "usage", "overage", "enterprise",
    "free tier", "cost", "subscription", "upgrade", "downgrade",
)

_FEATURE_SIGNAL_WORDS = (
    "new", "launch", "launched", "introducing", "release", "released", "v1.", "v2.", "v3.",
    "changelog", "feature", "integration", "api", "webhook", "sso", "saml", "rbac",
    "soc 2", "hipaa", "gdpr", "ai", "automation", "workflow", "sdk", "beta",
    "support", "deprecated", "deprecating", "migration", "endpoint", "dashboard",
    "analytics", "export", "import", "sla", "uptime", "security",
)


class _CleanTextExtractor(HTMLParser):
    """Strips boilerplate tags (nav/header/footer/script/style/svg) into clean normalized lines."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in _SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth == 0 and t in _BLOCK_TAGS:
            self._chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in _SKIP_TAGS:
            if self._skip_depth > 0:
                self._skip_depth -= 1
            return
        if self._skip_depth == 0 and t in _BLOCK_TAGS:
            self._chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            self._chunks.append(data)

    def get_clean_text(self) -> str:
        raw = "".join(self._chunks)
        lines: list[str] = []
        for line in raw.splitlines():
            normalized = re.sub(r"\s+", " ", line).strip()
            if normalized:
                lines.append(normalized)
        return "\n".join(lines)


def html_to_clean_text(html_or_text: str) -> str:
    """Convert HTML document (or plain text) into clean normalized text lines."""
    if not html_or_text:
        return ""
    if "<" in html_or_text and ">" in html_or_text:
        parser = _CleanTextExtractor()
        parser.feed(html_or_text)
        parser.close()
        text = parser.get_clean_text()
        if text:
            return text
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in html_or_text.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def compute_content_hash(clean_text: str) -> str:
    return hashlib.sha256(clean_text.encode("utf-8")).hexdigest()


def extract_price_points(clean_text: str) -> list[dict[str, Any]]:
    """Extract normalized price points with surrounding context and detected tier."""
    found: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    lines = clean_text.splitlines()

    for idx, line in enumerate(lines):
        for match in _PRICE_REGEX.finditer(line):
            currency = match.group("currency").strip().upper()
            amount_str = match.group("amount")
            period = (match.group("period") or "").lower().strip()
            raw_price = match.group(0).strip()

            # Look at current and previous line for a tier name
            context_window = (lines[idx - 1] + " " if idx > 0 else "") + line
            detected_tier = _detect_tier_in_text(context_window)

            key = (raw_price.lower(), detected_tier.lower(), line[:80].lower())
            if key in seen:
                continue
            seen.add(key)

            try:
                numeric_amount = float(amount_str.replace(",", ""))
            except ValueError:
                numeric_amount = 0.0

            found.append(
                {
                    "raw": raw_price,
                    "currency": currency,
                    "amount": numeric_amount,
                    "period": period or "unspecified",
                    "tier": detected_tier,
                    "context": line[:160],
                }
            )
    return found


def _detect_tier_in_text(text: str) -> str:
    lower = text.lower()
    for kw in _TIER_KEYWORDS:
        if re.search(rf"\b{re.escape(kw)}\b", lower):
            return kw.capitalize()
    return "General"


def extract_tiers(clean_text: str) -> list[str]:
    """Return ordered unique tier names detected in the text."""
    found: list[str] = []
    seen: set[str] = set()
    for line in clean_text.splitlines():
        if len(line) > 80:
            continue
        lower = line.lower()
        for kw in _TIER_KEYWORDS:
            if re.search(rf"\b{re.escape(kw)}\b", lower) and kw not in seen:
                seen.add(kw)
                found.append(kw.capitalize())
    return found


@dataclass
class DiffResult:
    changed: bool
    severity: str  # HIGH | MEDIUM | LOW
    category: str  # pricing_change | feature_release | copy_edit
    summary_bullets: list[str]
    ai_summary: str | None
    unified_diff: str
    side_by_side: list[dict[str, Any]]
    added_lines: int
    removed_lines: int
    price_changes: list[dict[str, Any]]


def _build_side_by_side(old_lines: list[str], new_lines: list[str], max_rows: int = 250) -> list[dict[str, Any]]:
    matcher = difflib.SequenceMatcher(None, old_lines, new_lines)
    rows: list[dict[str, Any]] = []

    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            # Show up to 2 context lines at boundaries
            span = i2 - i1
            if span <= 4:
                for k in range(span):
                    rows.append({"type": "equal", "old_num": i1 + k + 1, "old": old_lines[i1 + k], "new_num": j1 + k + 1, "new": new_lines[j1 + k]})
            else:
                for k in range(2):
                    rows.append({"type": "equal", "old_num": i1 + k + 1, "old": old_lines[i1 + k], "new_num": j1 + k + 1, "new": new_lines[j1 + k]})
                rows.append({"type": "skip", "old_num": None, "old": f"... ({span - 4} unchanged lines) ...", "new_num": None, "new": f"... ({span - 4} unchanged lines) ..."})
                for k in range(span - 2, span):
                    rows.append({"type": "equal", "old_num": i1 + k + 1, "old": old_lines[i1 + k], "new_num": j1 + k + 1, "new": new_lines[j1 + k]})
        elif tag == "replace":
            max_len = max(i2 - i1, j2 - j1)
            for k in range(max_len):
                old_line = old_lines[i1 + k] if i1 + k < i2 else ""
                new_line = new_lines[j1 + k] if j1 + k < j2 else ""
                rows.append({
                    "type": "replace",
                    "old_num": (i1 + k + 1) if i1 + k < i2 else None,
                    "old": old_line,
                    "new_num": (j1 + k + 1) if j1 + k < j2 else None,
                    "new": new_line,
                })
        elif tag == "delete":
            for k in range(i1, i2):
                rows.append({"type": "delete", "old_num": k + 1, "old": old_lines[k], "new_num": None, "new": ""})
        elif tag == "insert":
            for k in range(j1, j2):
                rows.append({"type": "insert", "old_num": None, "old": "", "new_num": k + 1, "new": new_lines[k]})

        if len(rows) >= max_rows:
            rows.append({"type": "skip", "old_num": None, "old": "... (diff truncated for display) ...", "new_num": None, "new": "... (diff truncated for display) ..."})
            break

    return rows


def _compare_prices(old_prices: list[dict[str, Any]], new_prices: list[dict[str, Any]]) -> list[dict[str, Any]]:
    old_map = {(p["tier"], p["period"], p["currency"]): p for p in old_prices}
    new_map = {(p["tier"], p["period"], p["currency"]): p for p in new_prices}
    changes: list[dict[str, Any]] = []

    all_keys = list(dict.fromkeys(list(old_map.keys()) + list(new_map.keys())))
    for key in all_keys:
        op = old_map.get(key)
        np = new_map.get(key)
        if op and np:
            if op["amount"] != np["amount"] or op["raw"] != np["raw"]:
                delta = round(np["amount"] - op["amount"], 2)
                pct = round((delta / op["amount"]) * 100, 1) if op["amount"] > 0 else None
                changes.append({
                    "type": "modified",
                    "tier": key[0],
                    "before": op["raw"],
                    "after": np["raw"],
                    "delta": delta,
                    "percent_change": pct,
                })
        elif op and not np:
            changes.append({
                "type": "removed",
                "tier": key[0],
                "before": op["raw"],
                "after": None,
                "delta": None,
                "percent_change": None,
            })
        elif np and not op:
            changes.append({
                "type": "added",
                "tier": key[0],
                "before": None,
                "after": np["raw"],
                "delta": None,
                "percent_change": None,
            })

    return changes


def _maybe_llm_summary(
    competitor_name: str,
    monitor_label: str,
    severity: str,
    unified_diff: str,
    price_changes: list[dict[str, Any]],
) -> str | None:
    """Optional executive summary upgrade when OPENAI_API_KEY or GEMINI_API_KEY is set."""
    openai_key = os.environ.get("OPENAI_API_KEY", "").strip()
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not openai_key and not gemini_key:
        return None

    prompt = (
        f"You are a competitive intelligence analyst. Summarize this {severity} change on "
        f"{competitor_name} ({monitor_label}) in 2 concise executive sentences for a B2B SaaS founder.\n"
        f"Price changes: {json.dumps(price_changes)}\n"
        f"Diff:\n{unified_diff[:3500]}"
    )

    try:
        if openai_key:
            req = urllib.request.Request(
                "https://api.openai.com/v1/chat/completions",
                data=json.dumps({
                    "model": os.environ.get("OPENAI_MODEL", "gpt-4o-mini"),
                    "messages": [{"role": "user", "content": prompt}],
                    "max_tokens": 180,
                    "temperature": 0.2,
                }).encode("utf-8"),
                headers={
                    "Authorization": f"Bearer {openai_key}",
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=12) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return data["choices"][0]["message"]["content"].strip()

        if gemini_key:
            model = os.environ.get("GEMINI_MODEL", "gemini-2.0-flash")
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={gemini_key}"
            req = urllib.request.Request(
                url,
                data=json.dumps({"contents": [{"parts": [{"text": prompt}]}]}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=12) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return data["candidates"][0]["content"]["parts"][0]["text"].strip()
    except Exception as exc:
        warn("diff_engine", f"Optional LLM executive summary failed (falling back to rule-based): {exc}")
    return None


def compute_diff(
    old_text: str,
    new_text: str,
    *,
    old_prices: list[dict[str, Any]] | None = None,
    new_prices: list[dict[str, Any]] | None = None,
    old_tiers: list[str] | None = None,
    new_tiers: list[str] | None = None,
    monitor_tag: str = "pricing",
    competitor_name: str = "Competitor",
    monitor_label: str = "Page",
    enable_llm: bool = True,
) -> DiffResult:
    """Compute unified + side-by-side diffs, classify severity, and produce executive bullets."""
    if old_text == new_text:
        return DiffResult(
            changed=False,
            severity="LOW",
            category="no_change",
            summary_bullets=[],
            ai_summary=None,
            unified_diff="",
            side_by_side=[],
            added_lines=0,
            removed_lines=0,
            price_changes=[],
        )

    old_lines = old_text.splitlines()
    new_lines = new_text.splitlines()

    unified = "\n".join(
        difflib.unified_diff(
            old_lines,
            new_lines,
            fromfile=f"{competitor_name} (before)",
            tofile=f"{competitor_name} (after)",
            lineterm="",
            n=2,
        )
    )

    added_content: list[str] = []
    removed_content: list[str] = []
    for ln in unified.splitlines():
        if ln.startswith("+") and not ln.startswith("+++"):
            added_content.append(ln[1:].strip())
        elif ln.startswith("-") and not ln.startswith("---"):
            removed_content.append(ln[1:].strip())

    old_prices = old_prices if old_prices is not None else extract_price_points(old_text)
    new_prices = new_prices if new_prices is not None else extract_price_points(new_text)
    old_tiers = old_tiers if old_tiers is not None else extract_tiers(old_text)
    new_tiers = new_tiers if new_tiers is not None else extract_tiers(new_text)

    price_changes = _compare_prices(old_prices, new_prices)
    added_tiers = [t for t in new_tiers if t not in old_tiers]
    removed_tiers = [t for t in old_tiers if t not in new_tiers]

    changed_blob = " ".join(added_content + removed_content).lower()
    has_price_regex_in_diff = bool(_PRICE_REGEX.search(changed_blob))
    has_pricing_words = any(w in changed_blob for w in _PRICING_SIGNAL_WORDS)
    has_feature_words = any(w in changed_blob for w in _FEATURE_SIGNAL_WORDS)

    # Severity Classification
    if price_changes or added_tiers or removed_tiers or has_price_regex_in_diff or (monitor_tag == "pricing" and has_pricing_words):
        severity = "HIGH"
        category = "pricing_change"
    elif monitor_tag in ("changelog", "features") or has_feature_words or len(added_content) >= 4:
        severity = "MEDIUM"
        category = "feature_release"
    else:
        severity = "LOW"
        category = "copy_edit"

    # Rule-based Executive Bullet Summary (zero LLM required)
    bullets: list[str] = []
    for pc in price_changes[:5]:
        if pc["type"] == "modified":
            pct_txt = f" ({pc['percent_change']:+}%)" if pc["percent_change"] is not None else ""
            bullets.append(f"Price updated on {pc['tier']} tier: {pc['before']} -> {pc['after']}{pct_txt}.")
        elif pc["type"] == "added":
            bullets.append(f"New price point introduced on {pc['tier']} tier: {pc['after']}.")
        elif pc["type"] == "removed":
            bullets.append(f"Price point removed from {pc['tier']} tier: {pc['before']}.")

    if added_tiers:
        bullets.append(f"New plan tier(s) detected: {', '.join(added_tiers)}.")
    if removed_tiers:
        bullets.append(f"Removed plan tier(s): {', '.join(removed_tiers)}.")

    if not bullets:
        if severity == "HIGH":
            bullets.append(f"Pricing/packaging terms changed on {competitor_name} ({monitor_label}).")
        elif severity == "MEDIUM":
            bullets.append(f"Product/changelog update detected on {competitor_name} ({monitor_label}).")
        else:
            bullets.append(f"Minor copy update detected on {competitor_name} ({monitor_label}).")

    if added_content:
        sample_add = added_content[0][:110]
        bullets.append(f"Added: \"{sample_add}\" (+{len(added_content)} lines / -{len(removed_content)} lines).")
    elif removed_content:
        sample_rem = removed_content[0][:110]
        bullets.append(f"Removed: \"{sample_rem}\" (+{len(added_content)} lines / -{len(removed_content)} lines).")

    side_by_side = _build_side_by_side(old_lines, new_lines)
    ai_summary = (
        _maybe_llm_summary(competitor_name, monitor_label, severity, unified, price_changes)
        if enable_llm
        else None
    )

    return DiffResult(
        changed=True,
        severity=severity,
        category=category,
        summary_bullets=bullets,
        ai_summary=ai_summary,
        unified_diff=unified,
        side_by_side=side_by_side,
        added_lines=len(added_content),
        removed_lines=len(removed_content),
        price_changes=price_changes,
    )
