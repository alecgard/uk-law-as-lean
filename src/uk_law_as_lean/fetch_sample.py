"""Fetch one document XML and one effects feed to confirm the URL/pattern."""

from __future__ import annotations

from .download import fetch_doc_xml, fetch_effects_feed

DOC_ID = "ukpga/1992/4"


def run() -> int:
    xml_path = fetch_doc_xml(DOC_ID)
    feed_path = fetch_effects_feed(DOC_ID)
    print(f"doc xml : {xml_path} ({xml_path.stat().st_size} bytes)")
    print(f"feed    : {feed_path} ({feed_path.stat().st_size} bytes)")
    return 0