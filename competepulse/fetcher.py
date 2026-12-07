"""Polite, SSRF-safe HTTP page fetcher with ETag / Last-Modified support."""

from __future__ import annotations

from dataclasses import dataclass
import urllib.error
import urllib.request
from urllib.parse import urljoin

from .security import SSRFError, validate_url

USER_AGENT = "CompetePulseBot/1.0 (+https://competepulse.io/bot; polite competitor monitor)"
MAX_BODY_BYTES = 2 * 1024 * 1024  # 2 MB safety cap


@dataclass
class FetchResult:
    status_code: int
    not_modified: bool
    body: str
    etag: str | None
    last_modified: str | None
    byte_length: int
    final_url: str


class _SSRFSafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Validates every redirect target against the SSRF validator."""

    def __init__(self, allow_private: bool | None = None) -> None:
        super().__init__()
        self._allow_private = allow_private

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        absolute = urljoin(req.full_url, newurl)
        validate_url(absolute, allow_private=self._allow_private)
        return super().redirect_request(req, fp, code, msg, headers, absolute)


def fetch_page(
    url: str,
    *,
    etag: str | None = None,
    last_modified: str | None = None,
    timeout: float = 15.0,
    allow_private: bool | None = None,
) -> FetchResult:
    """Fetch a web page politely with SSRF validation and conditional GET headers."""
    safe_url = validate_url(url, allow_private=allow_private)

    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }
    if etag:
        headers["If-None-Match"] = etag
    if last_modified:
        headers["If-Modified-Since"] = last_modified

    req = urllib.request.Request(safe_url, headers=headers, method="GET")
    opener = urllib.request.build_opener(_SSRFSafeRedirectHandler(allow_private=allow_private))

    try:
        with opener.open(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            raw = resp.read(MAX_BODY_BYTES + 1)
            if len(raw) > MAX_BODY_BYTES:
                raw = raw[:MAX_BODY_BYTES]
            charset = resp.headers.get_content_charset() or "utf-8"
            body = raw.decode(charset, errors="replace")
            return FetchResult(
                status_code=status,
                not_modified=False,
                body=body,
                etag=resp.headers.get("ETag"),
                last_modified=resp.headers.get("Last-Modified"),
                byte_length=len(raw),
                final_url=resp.geturl(),
            )
    except urllib.error.HTTPError as exc:
        code = exc.code
        reason = exc.reason
        resp_etag = exc.headers.get("ETag") if exc.headers else etag
        resp_lm = exc.headers.get("Last-Modified") if exc.headers else last_modified
        exc.close()
        if code == 304:
            return FetchResult(
                status_code=304,
                not_modified=True,
                body="",
                etag=resp_etag,
                last_modified=resp_lm,
                byte_length=0,
                final_url=safe_url,
            )
        raise RuntimeError(f"HTTP {code}: {reason}") from exc
    except SSRFError:
        raise
    except Exception as exc:
        raise RuntimeError(f"Fetch failed: {exc}") from exc
