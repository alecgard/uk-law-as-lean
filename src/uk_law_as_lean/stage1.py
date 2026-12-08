"""Stage 1: structure extraction (no LLM).

Parses every provision of the four in-scope documents to data/provisions.jsonl
(with outgoing citations and resolved targets), writes data/effects.jsonl from
the paginated effects feeds, runs the stage checks and writes the report.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

from .download import fetch_doc_xml
from .feeds import fetch_effects
from .parse import build_uri_map, parse_document, write_jsonl

REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = REPO_ROOT / "data"
OUT_DIR = REPO_ROOT / "out"

DOCUMENTS = [
    "ukpga/1992/4",  # Social Security Contributions and Benefits Act 1992
    "ukpga/1992/5",  # Social Security Administration Act 1992
    "ukpga/2012/5",  # Welfare Reform Act 2012
    "uksi/2013/376",  # Universal Credit Regulations 2013
]

DOC_ID_PREFIXES = tuple(f"http://www.legislation.gov.uk/id/{d}/" for d in DOCUMENTS)

# Tokens inside plain-text References like "Sections 68(6) and 103(5).",
# "Section 121DB", "Regulation 39(2) and(3)", "Sections 41, 43 and 50 to 52".
_REF_TOKEN = re.compile(
    r"(?P<kw>\bsections?\b|\bregulations?\b|\bschedules?\b|\bparts?\b)"
    r"|(?P<num>\d+[A-Z]*)(?P<subs>(?:\(\w+\))*)"
    r"|(?P<subsonly>(?:\(\w+\))+)"
    r"|(?P<to>\bto\b)"
    r"|(?P<comma>,)",
    re.IGNORECASE,
)


def resolve_reference(doc_id: str, raw: str) -> list[str] | None:
    """Deterministically resolve a plain-text same-document Reference like
    'Regulation 25(2)' or 'Sections 68(6) and 103(5).' to legislation.gov.uk
    id-URIs. Returns None when the text cannot be parsed with confidence
    (left unresolved, logged with raw text)."""
    text = raw.strip().rstrip(".").strip()
    word: str | None = None
    targets: list[str] = []
    last: tuple[str, list[str]] | None = None  # (num, subs) of previous target
    pending_range = False
    base = f"http://www.legislation.gov.uk/id/{doc_id}"
    for m in _REF_TOKEN.finditer(text):
        if m.group("kw"):
            word = m.group("kw").lower().removesuffix("s")
            continue
        if m.group("comma"):
            continue
        if m.group("to"):
            pending_range = True
            continue
        if m.group("num"):
            num = m.group("num")
            subs = re.findall(r"\((\w+)\)", m.group("subs"))
            if (
                pending_range
                and word is not None
                and last is not None
                and not last[1]
                and num.isdigit()
                and last[0].isdigit()
            ):
                # "50 to 52" -> inclusive integer range
                for i in range(int(last[0]), int(num) + 1):
                    targets.append(f"{base}/{word}/{i}")
            elif word is not None:
                targets.append(
                    f"{base}/{word}/{num}" + "".join(f"/{s}" for s in subs)
                )
            last = (num, subs)
            pending_range = False
            continue
        if m.group("subsonly"):
            vals = re.findall(r"\((\w+)\)", m.group("subsonly"))
            if targets and word is not None and all(v.isdigit() for v in vals):
                # sibling subsections: "Section 21(3) and (4)" -> 21/3, 21/4
                prev = targets[-1]
                if last is not None and last[1] and last[1][-1].isdigit():
                    prev = prev.rsplit("/", 1)[0]  # drop the previous subsection
                targets.append(prev + "/" + "/".join(vals))
            elif targets:
                # sub-levels of the previous target: "21(3)(a) and (b)"
                targets[-1] += "".join(f"/{v}" for v in vals)
            continue
    if word is None or not targets:
        return None
    # order-preserving dedupe (ranges re-add the range start)
    return list(dict.fromkeys(targets))


def _classify_missing_target(uri: str, rec_by_uri: dict[str, dict]) -> dict | None:
    """An unresolved in-scope citation URI can still name a real provision
    whose own id was removed when it was spent (e.g. reg 24A(4) cited after
    reg 24A was revoked and reduced to dots). Walk up to the longest existing
    ancestor; return its record when that ancestor is repealed, else None
    (a genuinely missing target)."""
    cur = uri
    while "/" in cur:
        parent = cur.rsplit("/", 1)[0]
        if not parent.startswith(DOC_ID_PREFIXES):
            return None
        rec = rec_by_uri.get(parent)
        if rec is not None:
            return rec if rec["status"] == "repealed" else None
        cur = parent
    return None


def _mark_missing(cite: dict, uri: str, rec_by_uri: dict[str, dict], stats: Counter) -> None:
    """Record the outcome of an unresolved in-scope citation URI."""
    cite["resolved"] = None
    anc = _classify_missing_target(uri, rec_by_uri)
    if anc is not None:
        cite["repealed_target"] = {
            "document": anc["document"],
            "id": anc["id"],
            "spent_note": anc.get("spent_note", ""),
            "spent_instrument": anc.get("spent_instrument"),
        }
        cite.setdefault("target_uri", uri)
        stats["repealed_target"] += 1
    else:
        cite["internal_missing"] = True
        cite.setdefault("target_uri", uri)
        stats["internal_missing"] += 1


def _load_spend() -> dict:
    path = DATA_DIR / "spend.json"
    if path.exists():
        return json.loads(path.read_text())
    return {"total": 0.0, "by_stage": {}}


def run() -> int:
    provisions_by_doc: dict[str, list[dict]] = {}
    doc_infos: dict[str, dict] = {}
    effects: list[dict] = []

    for doc_id in DOCUMENTS:
        print(f"[stage1] parsing {doc_id} ...", flush=True)
        xml_path = fetch_doc_xml(doc_id)
        provisions, citations, doc_info = parse_document(xml_path, doc_id)
        provisions_by_doc[doc_id] = provisions
        doc_infos[doc_id] = doc_info
        # stash citations on the provision records, resolved below
        for rec in provisions:
            rec["citations"] = []
        by_id = {rec["id"]: rec for rec in provisions}
        for cite in citations:
            owner = by_id.get(cite["provision_id"])
            if owner is None:
                raise AssertionError(
                    f"citation owner {cite['provision_id']!r} not found in {doc_id}"
                )
            owner["citations"].append(cite)
        print(f"[stage1]   {len(provisions)} provisions, {len(citations)} citations", flush=True)

        print(f"[stage1] fetching effects feed for {doc_id} ...", flush=True)
        doc_effects = fetch_effects(doc_id)
        effects.extend(doc_effects)
        print(f"[stage1]   {len(doc_effects)} effects", flush=True)

    uri_map = build_uri_map(provisions_by_doc)
    rec_by_uri: dict[str, dict] = {}
    for doc_recs in provisions_by_doc.values():
        for rec in doc_recs:
            rec_by_uri[f"http://www.legislation.gov.uk/id/{rec['path']}"] = rec

    # Resolve citations against the parsed provisions of all four documents.
    stats = Counter()
    for doc_recs in provisions_by_doc.values():
        for rec in doc_recs:
            for cite in rec["citations"]:
                if cite["kind"] == "Reference":
                    # plain-text same-document cross-reference, e.g.
                    # "Regulation 25(2)" -> resolved deterministically to
                    # one or more legislation.gov.uk id-URIs
                    uris = resolve_reference(cite["document"], cite["raw"]) or []
                    cite["target_uris"] = uris
                    cite["resolved"] = None
                    for u in uris:
                        target = uri_map.get(u)
                        if target is not None:
                            if cite["resolved"] is None:
                                cite["resolved"] = target
                                cite["target_uri"] = u
                            stats["resolved_reference"] += 1
                        elif u.startswith(DOC_ID_PREFIXES):
                            _mark_missing(cite, u, rec_by_uri, stats)
                        else:
                            stats["external"] += 1
                    if not uris:
                        stats["unresolved_reference"] += 1
                    continue
                target = uri_map.get(cite["target_uri"])
                if target is not None:
                    cite["resolved"] = target
                    stats["resolved_citation"] += 1
                elif cite["target_uri"].startswith(DOC_ID_PREFIXES):
                    _mark_missing(cite, cite["target_uri"], rec_by_uri, stats)
                else:
                    cite["resolved"] = None
                    stats["external"] += 1

    # ---- write data files -------------------------------------------------
    all_provisions = [rec for doc in DOCUMENTS for rec in provisions_by_doc[doc]]
    write_jsonl(DATA_DIR / "provisions.jsonl", all_provisions)
    write_jsonl(DATA_DIR / "effects.jsonl", effects)

    # ---- checks ------------------------------------------------------------
    problems: list[str] = []

    seen: set[tuple[str, str]] = set()
    for rec in all_provisions:
        key = (rec["document"], rec["id"])
        if key in seen:
            problems.append(f"duplicate provision id: {key}")
        seen.add(key)

    for rec in all_provisions:
        for cite in rec["citations"]:
            if cite["resolved"] is None and not cite["raw"]:
                problems.append(
                    f"unresolved citation without raw text in "
                    f"{rec['document']}#{rec['id']}"
                )

    # ---- repealed/missing-target analysis ----------------------------------
    # index effects by affected provision uri and by ref
    effects_by_affected_uri: dict[str, list[dict]] = {}
    effects_by_affected_ref: dict[str, list[dict]] = {}
    for eff in effects:
        for ref in eff.get("affected_refs", []):
            if ref.get("uri"):
                effects_by_affected_uri.setdefault(ref["uri"], []).append(eff)
            if ref.get("ref"):
                effects_by_affected_ref.setdefault(ref["ref"], []).append(eff)

    status_by_key = {(r["document"], r["id"]): r for r in all_provisions}

    missing_targets: list[dict] = []
    repealed_targets: list[dict] = []
    for rec in all_provisions:
        for cite in rec["citations"]:
            if cite.get("internal_missing"):
                missing_targets.append(
                    {
                        "citing": f"{rec['document']}#{rec['id']}",
                        "raw": cite["raw"],
                        "target_uri": cite["target_uri"],
                        "amending_instruments": _repeal_sources(
                            cite["target_uri"],
                            None,
                            effects_by_affected_uri,
                            effects_by_affected_ref,
                        ),
                    }
                )
            elif cite.get("repealed_target"):
                rt = cite["repealed_target"]
                target_rec = status_by_key[(rt["document"], rt["id"])]
                repealed_targets.append(
                    {
                        "citing": f"{rec['document']}#{rec['id']}",
                        "raw": cite["raw"],
                        "target": f"{rt['document']}#{rt['id']}",
                        "target_uri": cite.get("target_uri", ""),
                        "via_stub": True,
                        "amending_instruments": _instruments_for(
                            target_rec,
                            cite.get("target_uri"),
                            rt["id"],
                            effects_by_affected_uri,
                            effects_by_affected_ref,
                        ),
                    }
                )
            elif cite["resolved"] is not None:
                target = status_by_key[
                    (cite["resolved"]["document"], cite["resolved"]["id"])
                ]
                if target["status"] == "repealed":
                    repealed_targets.append(
                        {
                            "citing": f"{rec['document']}#{rec['id']}",
                            "raw": cite["raw"],
                            "target": f"{target['document']}#{target['id']}",
                            "target_uri": cite["target_uri"],
                            "amending_instruments": _instruments_for(
                                target,
                                cite["target_uri"],
                                target["id"],
                                effects_by_affected_uri,
                                effects_by_affected_ref,
                            ),
                        }
                    )

    # ---- per-citation analysis artifact (consumed by stage 2) ----------------
    citation_analysis: list[dict] = []
    for rec in all_provisions:
        for cite in rec["citations"]:
            entry: dict = {
                "citing": f"{rec['document']}#{rec['id']}",
                "document": rec["document"],
                "id": rec["id"],
                "kind": cite["kind"],
                "raw": cite["raw"],
                "targets": [],
                "via_stub": None,
                "internal_missing": bool(cite.get("internal_missing")),
                "external": False,
            }
            if cite["kind"] == "Reference":
                uris = cite.get("target_uris") or []
            else:
                uris = [cite["target_uri"]] if cite.get("target_uri") else []
            for u in uris:
                target = uri_map.get(u)
                if target is not None:
                    entry["targets"].append(
                        {
                            "uri": u,
                            "document": target["document"],
                            "id": target["id"],
                            "status": status_by_key[
                                (target["document"], target["id"])
                            ]["status"],
                        }
                    )
                elif not u.startswith(DOC_ID_PREFIXES):
                    entry["external"] = True
            rt = cite.get("repealed_target")
            if rt:
                entry["via_stub"] = {
                    "document": rt["document"],
                    "id": rt["id"],
                    "status": "repealed",
                }
            citation_analysis.append(entry)
    write_jsonl(DATA_DIR / "citation_analysis.jsonl", citation_analysis)

    # ---- report -------------------------------------------------------------
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    report_path = OUT_DIR / "stage1_report.md"
    lines: list[str] = ["# Stage 1 report: structure", ""]

    lines.append("## Provisions")
    lines.append("")
    lines.append("| document | title | provisions | in_force | prospective | repealed | dot stubs |")
    lines.append("|---|---|---|---|---|---|---|")
    for doc_id in DOCUMENTS:
        recs = provisions_by_doc[doc_id]
        counts = Counter(r["status"] for r in recs)
        stubs = sum(1 for r in recs if r.get("status_basis") == "dot_stub")
        lines.append(
            f"| {doc_id} | {doc_infos[doc_id]['title']} | {len(recs)} "
            f"| {counts['in_force']} | {counts['prospective']} | {counts['repealed']} "
            f"| {stubs} |"
        )
    lines.append(f"| **total** | | **{len(all_provisions)}** | | | | |")
    lines.append("")

    lines.append("## Citations")
    lines.append("")
    total_citations = sum(len(r["citations"]) for r in all_provisions)
    lines.append(f"- total cross-references in operative text: {total_citations}")
    lines.append(f"- structured citations resolved to a provision: {stats['resolved_citation']}")
    lines.append(
        f"- plain-text References resolved (per target URI; one reference "
        f"may name several provisions): {stats['resolved_reference']}"
    )
    lines.append(
        f"- citations unresolved, target inside an in-scope document but "
        f"absent (broken references): {stats['internal_missing']}"
    )
    lines.append(
        f"- citations to a provision repealed via a spent dot-stub (target's "
        f"own id removed, ancestor repealed): {stats['repealed_target']}"
    )
    lines.append(
        f"- citations unresolved, target outside scope (external instruments "
        f"such as EU legislation): {stats['external']}"
    )
    lines.append(f"- plain-text References unparseable (logged with raw text): {stats['unresolved_reference']}")
    lines.append("")
    lines.append(
        "Note: commentary notes (ukm notes in the CLML) carry thousands of "
        "Citation/CitationSubRef elements but are editorial, not operative "
        "text, so they are excluded. Body cross-references are mostly "
        "plain text or `Reference` elements; `InternalLink`/`Term` elements "
        "are likewise excluded from citation resolution."
    )
    lines.append("")
    lines.append(
        "Note: spent provisions are retained in the revised CLML as structural "
        "leaves whose text is dots or empty, with no Status/Repeal metadata; "
        "these are classified repealed with `status_basis: dot_stub` and "
        "attributed to the amending instrument named in their commentary note "
        "where one exists."
    )
    lines.append("")

    lines.append("## Citations whose target is missing")
    lines.append("")
    if not missing_targets:
        lines.append("None.")
    else:
        lines.append("| citing provision | raw text | target uri | amending instrument(s) |")
        lines.append("|---|---|---|---|")
        for m in missing_targets:
            lines.append(
                f"| {m['citing']} | {m['raw']} | {m['target_uri']} "
                f"| {_fmt_instruments(m['amending_instruments'])} |"
            )
    lines.append("")

    lines.append("## Citations whose target is repealed")
    lines.append("")
    n_via_stub = sum(1 for m in repealed_targets if m.get("via_stub"))
    lines.append(
        f"{len(repealed_targets)} citations in operative text point at a "
        f"provision that is no longer in force "
        f"({len(repealed_targets) - n_via_stub} resolved directly to a "
        f"repealed provision, {n_via_stub} to a spent dot-stub ancestor)."
    )
    lines.append("")
    if not repealed_targets:
        lines.append("None.")
    else:
        lines.append("| citing provision | raw text | target | amending instrument(s) |")
        lines.append("|---|---|---|---|")
        for m in repealed_targets:
            lines.append(
                f"| {m['citing']} | {m['raw']} | {m['target']} "
                f"| {_fmt_instruments(m['amending_instruments'])} |"
            )
    lines.append("")

    lines.append("## Checks")
    lines.append("")
    if problems:
        lines.append(f"FAILED ({len(problems)} problems):")
        for p in problems[:50]:
            lines.append(f"- {p}")
    else:
        lines.append("- provision ids unique per document: PASS")
        lines.append("- every citation resolved or logged unresolved with raw text: PASS")
    lines.append("")

    spend = _load_spend()
    lines.append("## Spend")
    lines.append("")
    lines.append(f"Running spend: ${spend['total']:.4f} (stages 1-2 use no API).")
    lines.append("")

    report_path.write_text("\n".join(lines))
    print(f"[stage1] report written to {report_path}")
    print("\n".join(lines[:24]))
    if problems:
        print(f"\n[stage1] CHECKS FAILED: {len(problems)} problems")
        return 1
    print(f"[stage1] checks passed; spend ${spend['total']:.4f}")
    return 0


def _repeal_sources(
    target_uri: str | None,
    target_ref: str | None,
    by_uri: dict[str, list[dict]],
    by_ref: dict[str, list[dict]],
) -> list[dict]:
    """Effects records that repealed the target, with their amending instrument."""
    found: list[dict] = []
    seen_ids: set[str] = set()
    candidates: list[dict] = []
    if target_uri:
        candidates.extend(by_uri.get(target_uri, []))
    if target_ref:
        candidates.extend(by_ref.get(target_ref, []))
    for eff in candidates:
        if "repeal" not in (eff.get("type") or "").lower():
            continue
        eid = eff.get("effect_id") or id(eff)
        if eid in seen_ids:
            continue
        seen_ids.add(eid)
        found.append(
            {
                "affecting_uri": eff.get("affecting_uri"),
                "affecting_title": eff.get("affecting_title"),
                "type": eff.get("type"),
                "modified": eff.get("modified"),
            }
        )
    return found


_ATTRACT_RE = re.compile(r"repeal|omit|revok|cease|expir", re.IGNORECASE)


def _instruments_for(
    target_rec: dict,
    target_uri: str | None,
    target_ref: str | None,
    by_uri: dict[str, list[dict]],
    by_ref: dict[str, list[dict]],
) -> list[dict]:
    """Amending-instrument attribution for a repealed target: the commentary
    note on the provision itself first (authoritative for dot stubs, which the
    effects feeds often miss), then matching effects-feed records."""
    out: list[dict] = []
    seen_titles: set[str] = set()
    if target_rec.get("spent_instrument"):
        out.append(
            {
                "affecting_title": target_rec["spent_instrument"],
                "type": "commentary note",
                "modified": "",
            }
        )
        seen_titles.add(target_rec["spent_instrument"])
    seen_ids: set[str] = set()
    candidates: list[dict] = []
    if target_uri:
        candidates.extend(by_uri.get(target_uri, []))
    if target_ref:
        candidates.extend(by_ref.get(target_ref, []))
    for eff in candidates:
        if not _ATTRACT_RE.search(eff.get("type") or ""):
            continue
        eid = eff.get("effect_id") or id(eff)
        if eid in seen_ids:
            continue
        seen_ids.add(eid)
        title = eff.get("affecting_title")
        if title in seen_titles:
            continue
        seen_titles.add(title)
        out.append(
            {
                "affecting_uri": eff.get("affecting_uri"),
                "affecting_title": title,
                "type": eff.get("type"),
                "modified": eff.get("modified"),
            }
        )
    return out


def _fmt_instruments(instruments: list[dict]) -> str:
    if not instruments:
        return "none found"
    parts = []
    for i in instruments:
        title = i.get("affecting_title") or i.get("affecting_uri") or "?"
        extras = ", ".join(x for x in (i.get("type"), i.get("modified")) if x)
        parts.append(f"{title} ({extras})" if extras else title)
    return "; ".join(parts)


if __name__ == "__main__":
    raise SystemExit(run())