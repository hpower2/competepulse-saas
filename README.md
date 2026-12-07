# CompetePulse — B2B Competitor Pricing & Changelog Intelligence SaaS

**CompetePulse** is a self-hostable, zero-bloat B2B SaaS (`$49–$149/mo`) that continuously watches competitor pricing pages, changelogs, feature matrices, and legal terms — alerting your team the moment a rival raises prices, reshuffles tiers, or ships a new capability.

---

## Key Capabilities

1. **Persistent SQLite WAL Monitor & Background Worker (`db.py`, `scheduler.py`, `fetcher.py`)**
   - Add competitors & watched URLs tagged as `pricing`, `changelog`, `features`, or `terms`.
   - Configurable `daily` or `hourly` check schedules plus instant **Check Now** triggers.
   - Polite HTTP fetcher with custom `CompetePulseBot/1.0` User-Agent, `ETag` / `Last-Modified` conditional GET (`304 Not Modified`), and **strict SSRF protection** (`security.py`) blocking loopback, RFC1918 private networks, CGNAT, IPv4-mapped IPv6, and cloud metadata IPs (`169.254.169.254`) across initial URLs and redirects.

2. **Structural Diff Engine & Severity Classifier (`diff_engine.py`)**
   - Strips boilerplate `<nav>`, `<header>`, `<footer>`, `<script>`, `<style>`, `<svg>` into clean normalized text.
   - Extracts detected price points (`$49/mo`, `€99/month`, `£19/yr`, `$1,200/year`) and plan tiers (`Starter`, `Pro`, `Growth`, `Enterprise`, etc.).
   - Generates both **Unified** and **Side-by-Side** diffs and classifies changes:
     - `HIGH`: Pricing, tier, quota, or packaging changes (with exact `$` and `%` deltas).
     - `MEDIUM`: New feature launches, changelog releases, integrations, or API updates.
     - `LOW`: Minor copy edits.
   - Zero LLM key required — deterministic rule-based executive bullet summaries work out of the box, with optional `OPENAI_API_KEY` or `GEMINI_API_KEY` executive summary upgrades on the Growth plan.

3. **Instant Multi-Channel Alerting & Weekly Executive Digest (`alerts.py`)**
   - Dispatches formatted payloads to **Slack (Block Kit)**, **Discord (Embeds)**, **Telegram (HTML Bot API)**, and **Generic JSON Webhooks** on `HIGH`/`MEDIUM` changes with exact before/after snippets and direct diff links.
   - Tracks every delivery attempt in `delivery_logs`.
   - Generates shareable **Markdown & JSON Executive Digests** (`GET /api/digest` and `GET /api/digest?format=markdown`).

4. **Polished Dark-Mode SaaS Dashboard & Polar.sh License Gating (`static/index.html`, `billing.py`)**
   - Zero-dependency dark-mode dashboard served at `/`.
   - Manage monitors, inspect side-by-side & unified diffs, filter by severity, audit price-point history, configure webhooks, export digests, and activate **Polar.sh** license keys (`Free $0` / `Starter $49/mo` / `Growth $149/mo`).

---

## Quick Start (Local)

Zero external Python packages required (pure Python 3.11+ standard library):

```bash
python3 -u app.py
# Dashboard: http://localhost:8090
```

## Run Verification Suite

```bash
python3 -u -m unittest discover -s tests -v
```

## Production Deploy on `mt5` (1-Command Docker Compose)

```bash
ssh mt5 'mkdir -p /opt/competepulse && cd /opt/competepulse && ([ -d .git ] && git pull || git clone https://github.com/hpower2/competepulse-saas.git .) && docker compose up -d --build'
```

Verify health on `mt5`:

```bash
ssh mt5 'curl -fsS http://127.0.0.1:8090/api/health'
```

---

## REST API Reference

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/` | Dark-mode SaaS Dashboard |
| `GET` | `/api/health` | Liveness & scheduler health check |
| `GET` | `/api/stats` | Dashboard KPIs & active license info |
| `GET` | `/api/monitors` | List all watched competitor URLs |
| `POST` | `/api/monitors` | Add monitor (enforces plan quota & SSRF checks) |
| `PATCH` | `/api/monitors/:id` | Update interval, URL, tag, or pause/resume |
| `DELETE` | `/api/monitors/:id` | Delete monitor and cascade snapshots/diffs |
| `POST` | `/api/monitors/:id/check` | Execute immediate **Check Now** |
| `GET` | `/api/monitors/:id/snapshots` | Snapshot history for a monitor |
| `GET` | `/api/diffs?severity=HIGH` | List structural diffs with optional severity/monitor filter |
| `GET` | `/api/prices` | Extracted price-point & tier history |
| `GET` | `/api/digest?format=markdown` | Executive Digest (JSON default, or Markdown) |
| `GET/POST/DELETE` | `/api/webhooks` | Manage Slack / Discord / Telegram / JSON webhooks |
| `GET` | `/api/deliveries` | Inspect alert delivery logs |
| `GET` | `/api/license` | Active plan & Polar.sh pricing tiers |
| `POST` | `/api/license/activate` | Validate & activate Polar.sh license key |

## License

MIT
