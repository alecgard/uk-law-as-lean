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

from .citations import parse_text_citations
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


# "X" means <title> definitions in a document's own text: the shortest title
# surfaces by which that document refers to an in-scope statute (Overseer
# item 1). Anchored fullmatch against _TITLE_TO_DOC only, so lists like
# section 174's ("the Northern Ireland Contributions and Benefits Act") do
# not produce stray mappings.
_TITLE_DEF_RE = re.compile(
    r"[\"“”']\s*(?P<surface>[^\"“”']{2,60}?)\s*[\"“”']"
    r"\s+means\s+(?P<value>[^;“”'\"]{2,120})",
)


def _build_title_map(doc_id: str, provisions: list[dict]) -> dict[str, str]:
    from .citations import _TITLE_TO_DOC

    tmap: dict[str, str] = {}
    for rec in provisions:
        for m in _TITLE_DEF_RE.finditer(rec["text"]):
            surface = re.sub(r"\s+", " ", m.group("surface").lower()).strip()
            if not surface:
                continue
            value = re.sub(r"\s+", " ", m.group("value")).strip()
            if value.lower().startswith("the "):
                value = value[4:]
            candidates = [value]
            # Definitions often name the statute with its year ("the Social
            # Security Administration Act 1992"); patterns carry no year.
            without_year = re.sub(r"\s+(?:19|20)\d{2}$", "", value)
            if without_year != value:
                candidates.append(without_year)
            doc = None
            for cand in candidates:
                for rx, d in _TITLE_TO_DOC:
                    if rx.fullmatch(cand):
                        doc = d
                        break
                if doc:
                    break
            if doc and surface not in tmap:
                tmap[surface] = doc
    return tmap


def _inside_amendment_text(spans: list, start: int, end: int) -> bool:
    """True if a mention span lies wholly inside a BlockAmendment run."""
    return any(start >= s and end <= e for s, e in spans)


def _analysis_row_counts(rows: list[dict]) -> Counter:
    """Row-level counts over data/citation_analysis.jsonl entries.

    Counting unit: one row per cross-reference string in one provision
    (a row may carry several target URIs, so row counts differ from the
    per-target-URI mention counts in the stats). Categories overlap by
    design: a row can be external AND carry a resolved target, etc."""
    counts: Counter = Counter()
    for e in rows:
        if e["internal_missing"]:
            counts["broken_rows"] += 1
        if e["external"]:
            counts["external_rows"] += 1
        if e["via_stub"]:
            counts["via_stub_rows"] += 1
        if e.get("inside_amendment_text"):
            counts["in_amendment_rows"] += 1
        if e["targets"]:
            counts["resolved_rows"] += 1
    return counts


def _is_derivations_table(rec: dict) -> bool:
    """Editorial tables of derivations, not operative text (Overseer item 6).

    Two exist in scope: ukpga/1992/5#schedule-10-crossheading-...
    (id marker) and ukpga/1992/4#schedule-14 (text marker). ukpga/2012/5's
    schedule-14 is a genuine schedule and must not match.
    """
    return "table-of-derivations" in rec["id"] or (
        "TABLE OF DERIVATIONS" in rec["text"][:200]
    )


def _unit_id_of(prov_id: str) -> str | None:

    """Enclosing P1 unit id for a provision id, for relative references.

    'section-19-1-a' -> 'section-19'; 'schedule-4-paragraph-2-a' ->
    'schedule-4-paragraph-2'; crossheadings and Schedule/Part containers
    have no unit context -> None.
    """
    toks = prov_id.split("-")
    if toks[0] in ("section", "regulation") and len(toks) >= 2:
        return "-".join(toks[:2])
    if (
        toks[0] == "schedule"
        and len(toks) >= 4
        and toks[2] == "paragraph"
        and toks[3].split(".")[0].isdigit()
    ):
        return "-".join(toks[:4])
    return None


def _norm_raw(raw: str) -> str:
    """Normalise raw citation text for dedupe against structured citations."""
    return re.sub(r"[\s.]+$", "", raw.strip().lower())


def _id_to_path(prov_id: str) -> str:
    """Convert a provision id like 'section-19-1-a' or
    'schedule-1-paragraph-2-1' into the legislation.gov.uk URI path form
    'section/19/1/a', for ids NOT present among parsed provisions (so
    ancestors of repealed targets can still be walked)."""
    toks = prov_id.split("-")
    if toks[0] == "part":
        return f"part/{toks[1]}"
    if toks[0] == "schedule":
        if len(toks) >= 4 and toks[2] == "paragraph":
            rest = "/".join(toks[3:])
            return f"schedule/{toks[1]}/paragraph/{rest}"
        return f"schedule/{toks[1]}"
    # section / regulation
    return f"{toks[0]}/{toks[1]}" + ("/" + "/".join(toks[2:]) if len(toks) > 2 else "")


def _arabic_to_roman(n: int) -> str:
    """1 -> I, 3 -> III, 14 -> XIV (Part numbering only)."""
    vals = [(1000, "M"), (900, "CM"), (500, "D"), (400, "CD"),
            (100, "C"), (90, "XC"), (50, "L"), (40, "XL"),
            (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I")]
    out = []
    for v, s in vals:
        while n >= v:
            out.append(s)
            n -= v
    return "".join(out)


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


def _nearest_ancestor(uri: str, rec_by_uri: dict[str, dict]) -> dict | None:
    """Longest existing ancestor of an unresolved citation URI, whatever its
    status. A plain-text mention like "section 70(5)" often names a
    sub-element the revised CLML never gave its own id; the citing provision
    still genuinely refers to the enclosing section, so the mention resolves
    to that ancestor as a fragment (2026-12-08)."""
    cur = uri
    while "/" in cur:
        parent = cur.rsplit("/", 1)[0]
        if not parent.startswith(DOC_ID_PREFIXES):
            return None
        rec = rec_by_uri.get(parent)
        if rec is not None:
            return rec
        cur = parent
    return None


def _roman_part_uri(uri: str) -> str | None:
    """'…/part/12' -> '…/part/XII' when the part token is arabic, else None.
    Some in-scope documents number their Parts in roman numerals; a plain-text
    mention "Part 12" produces part/12 by the id convention."""
    m = re.search(r"/part/(\d+)$", uri)
    if not m:
        return None
    return uri[: m.start(1)] + _arabic_to_roman(int(m.group(1)))


def _mark_missing_mention(cite: dict, uri: str, rec_by_uri: dict[str, dict],
                          stats: Counter) -> None:
    """Record the outcome of an unresolved in-scope plain-text mention URI:
    repealed dot-stub ancestor -> repealed_target; otherwise nearest existing
    ancestor -> fragment resolution (the mention names a sub-element the
    revised CLML never gave its own id, e.g. "section 70(5)"); otherwise
    internal_missing. Does not clobber a resolved target set by an earlier
    URI of a multi-target mention."""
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
        stats["mention_repealed_target"] += 1
        return
    near = _nearest_ancestor(uri, rec_by_uri)
    if near is not None:
        near_uri = f"http://www.legislation.gov.uk/id/{near['path']}"
        cite.setdefault("uri_resolution", {})[uri] = {
            "uri": near_uri,
            "document": near["document"],
            "id": near["id"],
            "fragment": uri,
        }
        if cite["resolved"] is None:
            cite["resolved"] = {
                "document": near["document"],
                "id": near["id"],
            }
            cite["target_uri"] = near_uri
        stats["mention_fragment"] += 1
        return
    cite["internal_missing"] = True
    cite.setdefault("target_uri", uri)
    stats["internal_missing"] += 1
    stats["mention_internal_missing"] += 1


def _load_spend() -> dict:
    path = DATA_DIR / "spend.json"
    if path.exists():
        return json.loads(path.read_text())
    return {"total": 0.0, "by_stage": {}}


def run() -> int:
    provisions_by_doc: dict[str, list[dict]] = {}
    doc_infos: dict[str, dict] = {}
    effects: list[dict] = []
    derivations_excluded: list[tuple[str, str, int]] = []
    # exact provision id -> uri path (plain-text mention targets carry ids
    # like 'section-19-4'; provision paths are like 'section/19/4').
    # Falls back to _id_to_path for ids not present among parsed provisions.
    id_map: dict[str, dict[str, str]] = {}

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
        id_map[doc_id] = {rec["id"]: rec["path"] for rec in provisions}
        for cite in citations:
            owner = by_id.get(cite["provision_id"])
            if owner is None:
                raise AssertionError(
                    f"citation owner {cite['provision_id']!r} not found in {doc_id}"
                )
            owner["citations"].append(cite)

        # Overseer item 6: tables of derivations are editorial aids, not
        # operative text; drop their citations (structured and plain-text
        # mentions, the latter skipped in the mention pass below) and log.
        for rec in provisions:
            if _is_derivations_table(rec):
                derivations_excluded.append((doc_id, rec["id"]))
                rec["citations"] = []

        print(f"[stage1] fetching effects feed for {doc_id} ...", flush=True)
        doc_effects = fetch_effects(doc_id)
        effects.extend(doc_effects)
        print(f"[stage1]   {len(doc_effects)} effects", flush=True)

    for doc, pid in derivations_excluded:
        print(
            f"[stage1] derivations table excluded: {doc}#{pid}",
            flush=True,
        )

    # plain-text citation mentions (2026-12-08): scan each provision's text
    # for citations the CLML markup does not wrap in elements. Runs after all
    # documents are parsed so short-title references can resolve across docs.
    # Deduped against structured citations by normalised raw text.
    for doc_id in DOCUMENTS:
        provisions = provisions_by_doc[doc_id]
        title_map = _build_title_map(doc_id, provisions)
        if title_map:
            print(f"[stage1] {doc_id} title_map: {title_map}", flush=True)
        for rec in provisions:
            if _is_derivations_table(rec):
                # Overseer item 6: no plain-text mentions either
                continue
            structured_raws = {_norm_raw(c["raw"]) for c in rec["citations"]}
            unit_id = _unit_id_of(rec["id"])
            for m in parse_text_citations(
                rec["text"],
                doc_id=doc_id,
                unit_id=unit_id,
                title_map=title_map,
            ):
                if _norm_raw(m["raw"]) in structured_raws:
                    continue
                inside_amend = _inside_amendment_text(
                    rec.get("amendment_spans", []), m["start"], m["end"]
                )
                rec["citations"].append(
                    {
                        "kind": "TextMention",
                        "pattern": m["pattern"],
                        "provision_id": rec["id"],
                        "document": doc_id,
                        "raw": m["raw"],
                        "external_mention": bool(m.get("external")),
                        "doc_target": m.get("doc_target"),
                        "inside_amendment_text": inside_amend,
                        "start": m["start"],
                        "end": m["end"],
                        "target_uris": [
                            "http://www.legislation.gov.uk/id/"
                            + (
                                id_map[d].get(t)
                                or f"{d}/{_id_to_path(t)}"
                            )
                            for d, t in m["targets"]
                        ],
                    }
                )
        n_mentions = sum(
            1 for rec in provisions for c in rec["citations"]
            if c["kind"] == "TextMention"
        )
        print(
            f"[stage1]   {doc_id}: {len(provisions)} provisions, "
            f"{n_mentions} plain-text mentions",
            flush=True,
        )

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
                if cite["kind"] == "TextMention":
                    # plain-text mention: targets come from the parser;
                    # classify each like structured citations
                    cite["resolved"] = None
                    if cite.get("doc_target"):
                        # standalone in-scope statute title: a mention of
                        # the whole document, not a provision citation
                        stats["doc_mention"] += 1
                        continue
                    for u in cite["target_uris"]:
                        target = uri_map.get(u)
                        if target is not None:
                            if cite["resolved"] is None:
                                cite["resolved"] = target
                                cite["target_uri"] = u
                            cite.setdefault("uri_resolution", {})[u] = {
                                "uri": u,
                                "document": target["document"],
                                "id": target["id"],
                            }
                            stats["resolved_mention"] += 1
                            continue
                        if not u.startswith(DOC_ID_PREFIXES):
                            cite["external_mention"] = True
                            stats["mention_external"] += 1
                            continue
                        # in scope but absent from the revised text.
                        # (a) some documents number Parts in roman numerals;
                        # retry the roman spelling before giving up
                        retry = _roman_part_uri(u)
                        if retry is not None:
                            target = uri_map.get(retry)
                            if target is not None:
                                if cite["resolved"] is None:
                                    cite["resolved"] = target
                                    cite["target_uri"] = retry
                                cite.setdefault("uri_resolution", {})[u] = {
                                    "uri": retry,
                                    "document": target["document"],
                                    "id": target["id"],
                                    "roman_retry": True,
                                }
                                stats["resolved_mention"] += 1
                                stats["mention_roman_retry"] += 1
                                continue
                        # (b) repealed dot-stub ancestor, nearest living
                        # ancestor (fragment resolution), or missing
                        if cite.get("inside_amendment_text"):
                            # reference inside inserted/amendment text:
                            # not a broken reference (Overseer item 5)
                            stats["mention_in_amendment_text"] += 1
                            continue
                        _mark_missing_mention(cite, u, rec_by_uri, stats)
                    if not cite["target_uris"]:
                        if cite.get("external_mention"):
                            stats["mention_external"] += 1
                        else:
                            stats["mention_unresolved"] += 1
                    continue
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
            if cite.get("doc_target"):
                # doc-level statute-title mention, not a provision citation
                continue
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
                "inside_amendment_text": bool(
                    cite.get("inside_amendment_text")
                ),
            }
            if cite["kind"] in ("Reference", "TextMention"):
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
                    continue
                # roman-retry or fragment-resolved mention: the row carries
                # the ancestor provision as its target (stage 2 sees a normal
                # resolved target; the fragment marker is extra metadata)
                res = (cite.get("uri_resolution") or {}).get(u)
                if res is not None:
                    t: dict = {
                        "uri": res["uri"],
                        "document": res["document"],
                        "id": res["id"],
                        "status": status_by_key[
                            (res["document"], res["id"])
                        ]["status"],
                    }
                    if res.get("fragment"):
                        t["fragment"] = res["fragment"]
                    entry["targets"].append(t)
                elif not u.startswith(DOC_ID_PREFIXES):
                    entry["external"] = True
            if cite.get("external_mention") and not entry["targets"]:
                # parser attributed the mention to an out-of-scope instrument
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
    row_counts = _analysis_row_counts(citation_analysis)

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
        f"  - of which plain-text mentions: "
        f"{stats['mention_internal_missing']} (per-target-URI unit; the "
        f"remaining {stats['internal_missing'] - stats['mention_internal_missing']} "
        f"are structured Citation elements)"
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
    lines.append("### Plain-text citation mentions (2026-12-08 parser)")
    lines.append("")
    lines.append(
        "- mentions resolved to an in-scope provision (per target URI): "
        f"{stats['resolved_mention']}"
    )
    lines.append(
        f"- mentions to an in-scope provision that is absent from the "
        f"revised text (broken references): {stats['mention_internal_missing']}"
    )
    lines.append(
        f"- mentions to a provision repealed via a spent dot-stub: "
        f"{stats['mention_repealed_target']}"
    )
    lines.append(
        f"- mentions to targets outside scope (other instruments): "
        f"{stats['mention_external']}"
    )
    lines.append(
        f"- mentions resolved to the nearest existing ancestor provision "
        f"(fragment: the named sub-element has no id of its own in the "
        f"revised text): {stats['mention_fragment']}"
    )
    lines.append(
        f"- mentions needing an arabic-to-roman Part-number retry: "
        f"{stats['mention_roman_retry']}"
    )
    lines.append(
        f"- mentions matched by the parser but with no resolvable target: "
        f"{stats['mention_unresolved']}"
    )
    lines.append("")
    lines.append("Mention counts by pattern:")
    lines.append("")
    lines.append("| pattern | count |")
    lines.append("|---|---|")
    pat_counts = Counter(
        c.get("pattern")
        for r in all_provisions
        for c in r["citations"]
        if c["kind"] == "TextMention"
    )
    for pat, n in pat_counts.most_common():
        lines.append(f"| {pat} | {n} |")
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

    lines.append("## Citation analysis artifact (data/citation_analysis.jsonl)")
    lines.append("")
    lines.append(
        "Counting unit: one row per cross-reference string in one provision "
        "(a row may carry several target URIs, so row counts are lower than "
        "the per-target-URI mention counts above). Doc-level statute-title "
        "mentions (`doc_target`) are excluded from this artifact."
    )
    lines.append("")
    lines.append(f"- total rows: {len(citation_analysis)}")
    lines.append(
        f"- rows with at least one resolved in-scope target: "
        f"{row_counts['resolved_rows']}"
    )
    lines.append(
        f"- broken rows (target inside an in-scope document but absent from "
        f"the revised text): {row_counts['broken_rows']}"
    )
    lines.append(
        f"- external rows (target is another instrument, e.g. EU legislation): "
        f"{row_counts['external_rows']}"
    )
    lines.append(
        f"- rows routed via a spent dot-stub ancestor: "
        f"{row_counts['via_stub_rows']}"
    )
    lines.append(
        f"- mentions inside inserted/amendment text (not counted broken): "
        f"{row_counts['in_amendment_rows']}"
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

    lines.append("## Mentions matched by the parser but not resolved in scope")
    lines.append("")
    unmatched_mentions = [
        {
            "citing": f"{rec['document']}#{rec['id']}",
            "raw": c["raw"],
            "pattern": c.get("pattern"),
            "kind": (
                "external"
                if c.get("external_mention")
                else "unparsed"
            ),
        }
        for rec in all_provisions
        for c in rec["citations"]
        if c["kind"] == "TextMention"
        and not (c.get("resolved") or c.get("internal_missing") or c.get("repealed_target"))
    ]
    lines.append(
        f"{len(unmatched_mentions)} plain-text mentions matched a citation "
        f"pattern but resolved to no in-scope provision (target outside the "
        f"four documents, or target could not be located)."
    )
    lines.append("")
    if not unmatched_mentions:
        lines.append("None.")
    else:
        lines.append("| citing provision | raw text | pattern | reason |")
        lines.append("|---|---|---|---|")
        for m in unmatched_mentions[:500]:
            lines.append(
                f"| {m['citing']} | {m['raw']} | {m['pattern']} | {m['kind']} |"
            )
        if len(unmatched_mentions) > 500:
            lines.append(f"| … | {len(unmatched_mentions) - 500} more | | |")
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