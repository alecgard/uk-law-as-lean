"""Parse legislation.gov.uk CLML (revised/current versions) into provisions.

Every provision-like element (Part, Pblock, groups, P1..P5, Schedule, Para,
ListItem, Where) carrying an id becomes one record. Text is the provision's
own operative text: nested provisions belong to their own records and
Commentary elements are notes. Repeal content is never current text: the
revised CLML retains repealed wording (RetainText="true") alongside its
substitution, so Repeal subtrees are excluded everywhere and a provision
whose entire operative text is repealed is marked status="repealed". When a
retained repeal leaves two elements with the same id (old text + substitution),
the non-repealed copy wins.
"""

from __future__ import annotations

import bisect
import json
import re
from pathlib import Path

from lxml import etree

NS = "http://www.legislation.gov.uk/namespaces/legislation"
METADATA_NS = "http://www.legislation.gov.uk/namespaces/metadata"
DC_NS = "http://purl.org/dc/elements/1.1/"

PROVISION_TAGS = {
    "Part",
    "Pblock",
    "P1group",
    "P2group",
    "P3group",
    "P1",
    "P2",
    "P3",
    "P4",
    "P5",
    "Schedule",
    "Para",
    "ListItem",
    "Where",
}

# Elements whose content is commentary/notes, never operative text.
SKIP_TAGS = {"Commentary"}
# Numbering is carried in the `number` field, not the text.
SKIP_TEXT_TAGS = {"Pnumber"}
# Elements carrying inserted/amended text (Overseer item 5): citations
# inside are references within amendment instructions, not broken refs.
AMENDMENT_TAGS = {"BlockAmendment", "InlineAmendment"}

_WS_RE = re.compile(r"\s+")


def _normalize(text: str) -> str:
    return _WS_RE.sub(" ", text).strip()


def _collect_text(
    el: etree._Element, amendment_spans: list | None = None
) -> str:
    """Operative text of el's subtree, excluding nested provisions and notes.

    When amendment_spans is a list, it receives [start, end] offsets (in the
    returned text) of every run of <BlockAmendment> content: inserted or
    amended text is not current operative text, so citations inside it must
    not be counted against the revised statute (Overseer item 5)."""
    parts: list[tuple[str, bool]] = []
    seen_tabular: set[str] = set()

    def walk(node: etree._Element, amend: bool = False) -> None:
        for child in node:
            if not isinstance(child.tag, str):
                # comment / processing instruction: keep its tail only
                if child.tail:
                    parts.append((child.tail, amend))
                continue
            tag = etree.QName(child).localname
            if tag in SKIP_TAGS or child.tag.startswith(f"{{{METADATA_NS}}}"):
                if child.tail:
                    parts.append((child.tail, amend))
                continue
            if tag in SKIP_TEXT_TAGS:
                if child.tail:
                    parts.append((child.tail, amend))
                continue
            if tag == "Tabular":
                # A provision may carry several <Tabular> children; some XML
                # repeats a byte-identical table more than once. Keep the
                # first occurrence and any later, different one; skip exact
                # duplicates (their tails still belong to the text).
                ttext = _normalize("".join(child.itertext()))
                if ttext in seen_tabular:
                    if child.tail:
                        parts.append((child.tail, amend))
                    continue
                seen_tabular.add(ttext)
            if tag in PROVISION_TAGS and child.get("id"):
                # nested provision: its text belongs to its own record
                if child.tail:
                    parts.append((child.tail, amend))
                continue
            if tag == "Repeal":
                # repealed text (retained or not) is not current text
                continue
            child_amend = amend or tag in AMENDMENT_TAGS
            if child.text:
                parts.append((child.text, child_amend))
            walk(child, child_amend)
            if child.tail:
                # the tail sits after the element: outside any BlockAmendment
                parts.append((child.tail, amend))

    if el.text:
        parts.append((el.text, False))
    walk(el)

    # Normalise each part individually: whitespace collapsing is then
    # idempotent over the join, so accumulated offsets match the final text
    # exactly. (Empty parts are dropped — they would create double spaces.)
    final_parts: list[str] = []
    offset = 0
    run_start = -1
    run_end = -1
    for ptext, amend in parts:
        ptext = _normalize(ptext)
        if not ptext:
            continue
        if final_parts:
            offset += 1  # joining space
        final_parts.append(ptext)
        offset += len(ptext)
        if amend:
            if run_start < 0:
                run_start = offset - len(ptext)
            run_end = offset
        elif run_start >= 0:
            if amendment_spans is not None:
                amendment_spans.append([run_start, run_end])
            run_start = -1
    if run_start >= 0 and amendment_spans is not None:
        amendment_spans.append([run_start, run_end])
    return " ".join(final_parts)


def _collect_citations(el: etree._Element) -> list[etree._Element]:
    """Citation/CitationSubRef elements in el's operative text only."""
    out: list[etree._Element] = []

    def walk(node: etree._Element) -> None:
        for child in node:
            if not isinstance(child.tag, str):
                continue
            tag = etree.QName(child).localname
            if tag in SKIP_TAGS or child.tag.startswith(f"{{{METADATA_NS}}}"):
                continue
            if tag == "Repeal":
                continue  # repealed text is not current text
            if tag in PROVISION_TAGS and child.get("id"):
                continue  # nested provision handles its own citations
            if tag in ("Citation", "CitationSubRef"):
                out.append(child)
            walk(child)

    walk(el)
    return out


def _collect_references(el: etree._Element) -> list[etree._Element]:
    """Reference elements (plain-text same-document cross-references like
    'Regulation 25(2)') in el's operative text only."""
    out: list[etree._Element] = []

    def walk(node: etree._Element) -> None:
        for child in node:
            if not isinstance(child.tag, str):
                continue
            tag = etree.QName(child).localname
            if tag in SKIP_TAGS or child.tag.startswith(f"{{{METADATA_NS}}}"):
                continue
            if tag == "Repeal":
                continue  # repealed text is not current text
            if tag in PROVISION_TAGS and child.get("id"):
                continue
            if tag == "Reference":
                out.append(child)
            walk(child)

    walk(el)
    return out


def _has_repeal(el: etree._Element) -> bool:
    """True if el's subtree contains any Repeal element."""
    return any(
        isinstance(d.tag, str) and etree.QName(d).localname == "Repeal"
        for d in el.iter()
    )


def _effective_attr(el: etree._Element, name: str) -> str | None:
    """Value of attr on el or, failing that, the nearest ancestor / document."""
    node: etree._Element | None = el
    while node is not None:
        if node.get(name):
            return node.get(name)
        node = node.getparent()
    return None


def _find_child(el: etree._Element, localname: str) -> etree._Element | None:
    for child in el:
        if isinstance(child.tag, str) and etree.QName(child).localname == localname:
            return child
    return None


# A spent provision is left in the revised CLML as a structural leaf (no
# descendant carries an id) whose text is dots ("...") or empty. There is no
# Status or Repeal metadata for these; the dots/empty placeholder is the only
# signal. Containers whose children carry ids are live wrappers, not stubs.
_SPENT_TEXT = re.compile(r"[\s.]*\Z")


def _is_structural_leaf(el: etree._Element) -> bool:
    """True when no descendant of el carries an id attribute."""
    for d in el.iter():
        if d is not el and isinstance(d.tag, str) and d.get("id"):
            return False
    return True


def _spent_attribution(
    el: etree._Element, notes_by_ref: dict[str, str]
) -> tuple[str, str | None]:
    """For a dot-stub provision, return (commentary note, amending instrument)
    if a CommentaryRef in the subtree resolves to a note naming the repealer.
    Refs nested inside Addition/Omission count; a ref on the provision's own
    Pnumber is preferred."""
    refs = [
        d
        for d in el.iter()
        if isinstance(d.tag, str) and etree.QName(d).localname == "CommentaryRef"
    ]
    refs.sort(
        key=lambda d: 0
        if d.getparent() is not None
        and etree.QName(d.getparent()).localname == "Pnumber"
        else 1
    )
    for ref in refs:
        note = notes_by_ref.get(ref.get("Ref") or "")
        if note:
            m = re.search(r"\bby\s+(.+?)\s+\((?:c\.|S\.I\.)", note)
            return note, (m.group(1).strip() if m else None)
    return "", None


def _heading(el: etree._Element, tag: str) -> str:
    if tag in ("Part", "Pblock", "P1group", "P2group", "P3group", "Schedule"):
        title = _find_child(el, "Title")
        if title is not None:
            return _normalize("".join(title.itertext()))
        return ""
    if tag == "P1":
        # Real section/regulation titles live in the Title of the enclosing
        # P1group (the element that wraps the P1), e.g. "Outline of
        # contributory system." Fall back to the number when untitled.
        group = el.getparent()
        if group is not None and isinstance(group.tag, str):
            if etree.QName(group).localname == "P1group":
                title = _find_child(group, "Title")
                if title is not None:
                    t = _normalize("".join(title.itertext()))
                    if t:
                        return t
    pnumber = _find_child(el, "Pnumber")
    if pnumber is not None:
        return _normalize("".join(pnumber.itertext()))
    return ""


def _unit_title(el: etree._Element) -> str:
    """Title of the P1group directly wrapping a P1 ("" if none)."""
    group = el.getparent()
    if group is None or not isinstance(group.tag, str):
        return ""
    if etree.QName(group).localname != "P1group":
        return ""
    title = _find_child(group, "Title")
    if title is None:
        return ""
    return _normalize("".join(title.itertext()))


def parse_document(
    xml_path: Path, doc_id: str
) -> tuple[list[dict], list[dict], dict]:
    """Return (provision records, citation records, doc info) for one document."""
    tree = etree.parse(str(xml_path))
    root = tree.getroot()

    doc_info = {
        "document": doc_id,
        "title": "",
        "restrict_extent": root.get("RestrictExtent") or "",
        "restrict_start_date": root.get("RestrictStartDate") or "",
    }
    metadata = _find_child(root, "Metadata")
    if metadata is not None:
        title = metadata.find(f"{{{DC_NS}}}title")
        if title is not None and title.text:
            doc_info["title"] = title.text.strip()

    # Primary legislation nests under <Primary>, statutory instruments under
    # <Secondary>; both contain <Body> (and possibly <Schedules>).
    body = _find_child(root, "Primary")
    if body is None:
        body = _find_child(root, "Secondary")
    if body is None:
        raise ValueError(f"no Primary/Secondary element in {xml_path}")

    # commentary notes (ukm): keyed by id, used to attribute dot-stub repeal
    notes_by_ref: dict[str, str] = {}
    for c in root.iter(f"{{{NS}}}Commentary"):
        cid = c.get("id")
        if cid:
            notes_by_ref[cid] = _normalize("".join(c.itertext()))

    # defined short titles (Term elements), e.g. "the Administration Act";
    # used by the plain-text citation parser to map titles to documents.
    defined_terms: dict[str, str] = {}
    for t in root.iter(f"{{{NS}}}Term"):
        tid = t.get("id")
        if tid:
            defined_terms[tid] = _normalize("".join(t.itertext()))
    doc_info["defined_terms"] = defined_terms

    provisions: list[dict] = []
    citations: list[dict] = []

    def visit(el: etree._Element) -> None:
        tag = etree.QName(el).localname if isinstance(el.tag, str) else ""
        if tag in PROVISION_TAGS and el.get("id"):
            doc_uri = el.get("DocumentURI") or ""
            prefix = "http://www.legislation.gov.uk/"
            path = doc_uri[len(prefix):] if doc_uri.startswith(prefix) else ""
            amendment_spans: list[list[int]] = []
            text = _collect_text(el, amendment_spans)
            has_repeal = _has_repeal(el)
            # Status is an effective attribute in CLML: a container marked
            # Repealed (e.g. a wholly repealed Part left as dot-stubs)
            # transmits repeal to descendants unless they carry their own.
            status_basis = ""
            spent_note, spent_instrument = "", None
            eff_status = _effective_attr(el, "Status")
            if eff_status == "Repealed":
                status = "repealed"
            elif eff_status == "Prospective":
                # CLML Status attribute, inherited from P1/P1group/Part/
                # Schedule/Pblock ancestors (approved 2026-12-08: read the
                # attribute, do not infer from RestrictStartDate dates).
                status = "prospective"
                status_basis = "clml_status"
            else:
                status = "in_force"
                if (
                    status == "in_force"
                    and not has_repeal
                    and _SPENT_TEXT.fullmatch(text)
                    and _is_structural_leaf(el)
                ):
                    # spent placeholder: dots/empty text, no id-bearing
                    # descendants, no Status/Repeal metadata. (Provisions
                    # whose text is entirely inside Repeal elements carry
                    # explicit repeal metadata and are handled by inference.)
                    status = "repealed"
                    status_basis = "dot_stub"
                    spent_note, spent_instrument = _spent_attribution(el, notes_by_ref)
            provisions.append(
                {
                    "id": el.get("id"),
                    "document": doc_id,
                    "path": path,
                    "kind": tag,
                    "number": _heading(el, tag),
                    "heading": _heading(el, tag),
                    "text": text,
                    # offsets in `text` of inserted/amended text (BlockAmendment)
                    "amendment_spans": amendment_spans,
                    "extent": _effective_attr(el, "RestrictExtent")
                    or doc_info["restrict_extent"],
                    "status": status,
                    "status_basis": status_basis,
                    "spent_note": spent_note,
                    "spent_instrument": spent_instrument,
                    "restrict_start_date": _effective_attr(el, "RestrictStartDate")
                    or "",
                    # a retained-repeal copy whose current text lives in
                    # another element with the same id (or nowhere)
                    "superseded": has_repeal and not text,
                    "has_repeal_content": has_repeal,
                }
            )
            for cite in _collect_citations(el):
                citations.append(
                    {
                        "provision_id": el.get("id"),
                        "document": doc_id,
                        "kind": etree.QName(cite).localname,
                        "raw": _normalize("".join(cite.itertext())),
                        "target_uri": cite.get("URI") or "",
                        "citation_ref": cite.get("CitationRef") or "",
                        "section_ref": cite.get("SectionRef") or "",
                    }
                )
            for ref in _collect_references(el):
                citations.append(
                    {
                        "provision_id": el.get("id"),
                        "document": doc_id,
                        "kind": "Reference",
                        "raw": _normalize("".join(ref.itertext())),
                        "target_uri": "",
                        "citation_ref": "",
                        "section_ref": "",
                    }
                )
        for child in el:
            if isinstance(child.tag, str):
                visit(child)

    visit(body)

    # Infer repeal where every scrap of operative text is repealed (the
    # retained wording only). A provision's text excludes nested provisions,
    # so a parent's own text can be empty while its children are in force:
    # process deepest-first (child ids are always longer), mark leaf
    # provisions with no surviving text as repealed, and containers only
    # when every descendant is repealed too.
    ids_sorted = sorted(r["id"] for r in provisions)
    id_to_rec: dict[str, dict] = {}
    for r in provisions:
        id_to_rec.setdefault(r["id"], r)
    for rec in sorted(provisions, key=lambda r: len(r["id"]), reverse=True):
        if rec["status"] == "repealed" or not rec["superseded"]:
            continue
        prefix = rec["id"] + "-"
        lo = bisect.bisect_left(ids_sorted, prefix)
        hi = bisect.bisect_left(ids_sorted, rec["id"] + "\uffff")
        descendants = [d for d in ids_sorted[lo:hi] if d.startswith(prefix)]
        if any(id_to_rec[d]["status"] != "repealed" for d in descendants):
            continue  # partially repealed container stays in force
        rec["status"] = "repealed"
        rec["status_basis"] = "inferred_repeal"

    # Deduplicate: a retained repeal can leave two elements sharing one id
    # (the repealed wording and its substitution). Prefer the copy with no
    # Repeal content; if every copy is repealed, keep the first.
    clean_ids = {r["id"] for r in provisions if not r["has_repeal_content"]}
    kept: set[str] = set()
    final: list[dict] = []
    dropped: list[str] = []
    for rec in provisions:
        rid = rec["id"]
        if rid in kept or (rec["has_repeal_content"] and rid in clean_ids):
            dropped.append(rid)
            continue
        kept.add(rid)
        final.append(rec)
    if dropped:
        doc_info["dropped_duplicate_ids"] = sorted(set(dropped))

    return final, citations, doc_info


def build_uri_map(provisions_by_doc: dict[str, list[dict]]) -> dict[str, dict]:
    """Map legislation.gov.uk id-URIs -> {document, id} for every provision."""
    uri_map: dict[str, dict] = {}
    for doc_id, provisions in provisions_by_doc.items():
        for rec in provisions:
            uri = f"http://www.legislation.gov.uk/id/{rec['path']}"
            uri_map[uri] = {"document": doc_id, "id": rec["id"]}
    return uri_map


def write_jsonl(path: Path, records: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as fh:
        for rec in records:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------------------
# P1-level extraction units (approved 2026-12-08)
#
# Stage 3 extracts per section / regulation / schedule-paragraph, not per
# fragment: one unit = one id-bearing P1 (Part/crossheading Pblocks, chapter
# headings and title-only elements are not units). Each unit carries the real
# section title (from the wrapping P1group's Title), the full operative text
# including subsection numbering, and the list of id-bearing sub-provisions
# (P2..P5) with human-readable labels derived from their ids.
# ---------------------------------------------------------------------------

_UNIT_ID_RE = re.compile(r"^(section|regulation|schedule)-")


def _collect_text_full(
    el: etree._Element, stop_at_ids: bool
) -> str:
    """Operative text of el including Pnumber numbering; Repeal subtrees and
    Commentary are excluded. With stop_at_ids, id-bearing descendants are
    excluded (their text belongs to their own sub-provision record)."""
    parts: list[str] = []

    def walk(node: etree._Element) -> None:
        for child in node:
            if not isinstance(child.tag, str):
                if child.tail:
                    parts.append(child.tail)
                continue
            tag = etree.QName(child).localname
            if tag in SKIP_TAGS or child.tag.startswith(f"{{{METADATA_NS}}}"):
                if child.tail:
                    parts.append(child.tail)
                continue
            if tag == "Repeal":
                continue
            if stop_at_ids and tag in PROVISION_TAGS and child.get("id"):
                if child.tail:
                    parts.append(child.tail)
                continue
            if child.text:
                parts.append(child.text)
            walk(child)
            if child.tail:
                parts.append(child.tail)

    if el.text:
        parts.append(el.text)
    walk(el)
    return _normalize(" ".join(parts))


def _sub_label(unit_id: str, sub_id: str) -> str:
    """"(4)(a)(i)"-style label from a sub-provision id relative to its unit."""
    suffix = sub_id[len(unit_id) :].lstrip("-")
    return "".join(f"({tok})" for tok in suffix.split("-") if tok)


def build_units(xml_path: Path, doc_id: str) -> list[dict]:
    """P1-level extraction units for one document, in document order."""
    tree = etree.parse(str(xml_path))
    root = tree.getroot()
    body = _find_child(root, "Primary")
    if body is None:
        body = _find_child(root, "Secondary")
    if body is None:
        raise ValueError(f"no Primary/Secondary element in {xml_path}")

    units: list[dict] = []

    def visit(el: etree._Element) -> None:
        tag = etree.QName(el).localname if isinstance(el.tag, str) else ""
        if tag == "P1" and el.get("id") and _UNIT_ID_RE.match(el.get("id")):
            uid = el.get("id")
            has_repeal = _has_repeal(el)
            eff_status = _effective_attr(el, "Status")
            if eff_status == "Repealed":
                status, status_basis = "repealed", ""
            elif eff_status == "Prospective":
                status, status_basis = "prospective", "clml_status"
            else:
                status, status_basis = "in_force", ""
            pnumber = _find_child(el, "Pnumber")
            number = _normalize("".join(pnumber.itertext())) if pnumber is not None else ""
            heading = _unit_title(el) or number
            subs = []
            for d in el.iter():
                if d is el or not isinstance(d.tag, str):
                    continue
                did = d.get("id")
                dtag = etree.QName(d).localname
                if not did or dtag not in ("P2", "P3", "P4", "P5"):
                    continue
                if not did.startswith(uid + "-"):
                    continue
                subs.append(
                    {
                        "id": did,
                        "label": _sub_label(uid, did),
                        "depth": did.count("-") - uid.count("-"),
                    }
                )
            units.append(
                {
                    "key": f"{doc_id}#{uid}",
                    "document": doc_id,
                    "id": uid,
                    "kind": {
                        "section": "section",
                        "regulation": "regulation",
                        "schedule": "schedule_para",
                    }[_UNIT_ID_RE.match(uid).group(1)],
                    "number": number,
                    "heading": heading,
                    "status": status,
                    "status_basis": status_basis,
                    "restrict_start_date": _effective_attr(el, "RestrictStartDate")
                    or "",
                    "text": _collect_text_full(el, stop_at_ids=False),
                    "subs": subs,
                    "has_repeal_content": has_repeal,
                }
            )
        for child in el:
            if isinstance(child.tag, str):
                visit(child)

    visit(body)

    # deduplicate retained-repeal copies (same id twice): prefer the copy
    # without Repeal content, exactly as for provision records
    clean_ids = {u["id"] for u in units if not u["has_repeal_content"]}
    kept: set[str] = set()
    final: list[dict] = []
    for u in units:
        if u["id"] in kept or (u["has_repeal_content"] and u["id"] in clean_ids):
            continue
        kept.add(u["id"])
        final.append(u)
    return final