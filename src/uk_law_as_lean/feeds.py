"""Paginated effects feeds from legislation.gov.uk -> data/effects.jsonl.

The /changes/affected/{id}/data.feed endpoint is an Atom feed paginated at
50 entries per page (leg:page / leg:totalPages elements). Each <entry>
carries a ukm:Effect element describing one amending instrument's effect on
the affected legislation.
"""

from __future__ import annotations

import hashlib
import time
from pathlib import Path

import httpx
from lxml import etree

from .download import CACHE_DIR, USER_AGENT, _throttle, effects_feed_url

ATOM = "http://www.w3.org/2005/Atom"
UKM = "http://www.legislation.gov.uk/namespaces/metadata"
LEG = "http://www.legislation.gov.uk/namespaces/legislation"

MAX_PAGES_FETCHED = 500  # safety valve


def _fetch_page(feed_url: str, page: int) -> Path:
    name = f"feedpage__{hashlib.sha256((feed_url + f'#{page}').encode()).hexdigest()[:32]}.atom"
    path = CACHE_DIR / name
    if path.exists():
        return path
    url = feed_url if page <= 1 else f"{feed_url}&page={page}"
    _throttle()
    with httpx.Client(
        timeout=120.0, follow_redirects=True, headers={"User-Agent": USER_AGENT}
    ) as client:
        resp = client.get(url)
        resp.raise_for_status()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(resp.content)
    return path


def _total_pages(root: etree._Element) -> int:
    el = root.find(f"{{{LEG}}}totalPages")
    return int(el.text) if el is not None and el.text else 1


def _entry_to_effect(entry: etree._Element) -> dict | None:
    content = entry.find(f"{{{ATOM}}}content")
    if content is None:
        return None
    effect = content.find(f"{{{UKM}}}Effect")
    if effect is None:
        return None

    def attr(name: str) -> str | None:
        return effect.get(name)

    def child_text(ns_tag: str) -> str | None:
        el = effect.find(ns_tag)
        return (el.text or "").strip() if el is not None else None

    affected_refs = [
        {"ref": el.get("Ref"), "uri": el.get("URI"), "text": (el.text or "").strip()}
        for el in effect.findall(f"{{{UKM}}}AffectedProvisions/*")
    ]
    affecting_refs = [
        {"ref": el.get("Ref"), "uri": el.get("URI"), "text": (el.text or "").strip()}
        for el in effect.findall(f"{{{UKM}}}AffectingProvisions/*")
    ]

    return {
        "effect_id": attr("EffectId"),
        "type": attr("Type"),
        "modified": attr("Modified"),
        "applied": attr("Applied"),
        "requires_applied": attr("RequiresApplied"),
        "affected_uri": attr("AffectedURI"),
        "affected_provisions_text": attr("AffectedProvisions"),
        "affected_refs": affected_refs,
        "affected_title": child_text(f"{{{UKM}}}AffectedTitle"),
        "affecting_uri": attr("AffectingURI"),
        "affecting_class": attr("AffectingClass"),
        "affecting_year": attr("AffectingYear"),
        "affecting_number": attr("AffectingNumber"),
        "affecting_title": child_text(f"{{{UKM}}}AffectingTitle"),
        "affecting_provisions_text": attr("AffectingProvisions"),
        "affecting_refs": affecting_refs,
        "affecting_effects_extent": attr("AffectingEffectsExtent"),
    }


def fetch_effects(doc_id: str) -> list[dict]:
    """Fetch every page of the effects feed for doc_id; return effect records."""
    feed_url = effects_feed_url(doc_id)
    records: list[dict] = []
    root = etree.parse(str(_fetch_page(feed_url, 1))).getroot()
    total = _total_pages(root)
    for page in range(1, min(total, MAX_PAGES_FETCHED) + 1):
        page_root = (
            root
            if page == 1
            else etree.parse(str(_fetch_page(feed_url, page))).getroot()
        )
        for entry in page_root.findall(f"{{{ATOM}}}entry"):
            rec = _entry_to_effect(entry)
            if rec is not None:
                rec["document"] = doc_id
                records.append(rec)
    return records