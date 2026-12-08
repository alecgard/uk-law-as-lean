"""Download and cache legislation documents and effects feeds from legislation.gov.uk.

Respects a rate limit of at most 2 requests per second. All downloads are
cached on disk under cache/ keyed by URL.
"""

from __future__ import annotations

import hashlib
import time
from pathlib import Path

import httpx

REPO_ROOT = Path(__file__).resolve().parents[2]
CACHE_DIR = REPO_ROOT / "cache"

# Minimum spacing between requests, in seconds (at most 2 req/s).
MIN_REQUEST_INTERVAL = 0.5

USER_AGENT = "uk-law-as-lean/0.1 (proof of concept; contact: alecgard)"

_last_request_ts = 0.0


def _throttle() -> None:
    global _last_request_ts
    now = time.monotonic()
    wait = MIN_REQUEST_INTERVAL - (now - _last_request_ts)
    if wait > 0:
        time.sleep(wait)
    _last_request_ts = time.monotonic()


def fetch(url: str, *, cache_name: str | None = None, force: bool = False) -> Path:
    """Fetch url, caching the body on disk. Returns the cache file path."""
    name = cache_name or hashlib.sha256(url.encode()).hexdigest()
    path = CACHE_DIR / name
    if path.exists() and not force:
        return path
    _throttle()
    with httpx.Client(
        timeout=120.0,
        follow_redirects=True,
        headers={"User-Agent": USER_AGENT},
    ) as client:
        resp = client.get(url)
        resp.raise_for_status()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(resp.content)
    return path


def doc_xml_url(doc_id: str) -> str:
    return f"https://www.legislation.gov.uk/{doc_id}/data.xml"


def effects_feed_url(doc_id: str) -> str:
    return (
        f"https://www.legislation.gov.uk/changes/affected/{doc_id}"
        "/data.feed?results-count=50&sort=modified"
    )


def fetch_doc_xml(doc_id: str) -> Path:
    return fetch(doc_xml_url(doc_id), cache_name=f"xml__{doc_id.replace('/', '__')}.xml")


def fetch_effects_feed(doc_id: str) -> Path:
    return fetch(
        effects_feed_url(doc_id),
        cache_name=f"feed__{doc_id.replace('/', '__')}.atom",
    )