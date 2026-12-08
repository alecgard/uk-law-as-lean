"""Plain-text citation parser (added 2026-12-08).

Scans provision text for citations that CLML markup does not always wrap in
marked-up elements, in the styles found in the four in-scope documents:

* "section 19(4)", "regulation 22(1)", "Schedule 3", "Part IX"
* "sections 116 to 120" (inclusive ranges), "sections 1, 2 and 3" (lists)
* "subsection (2) above", "paragraph (a) of that subsection" — relative
  references resolved against the citing provision's own section/regulation/
  schedule paragraph (the enclosing P1 unit)
* "Part IX of the Administration Act" and similar — short titles mapped to
  the in-scope documents (DOC_BY_TITLE / _TITLE_TO_DOC)

Relative references are found by a pre-pass whose spans are masked before the
main token scan, so "of that subsection" is never re-read as an absolute
reference. A mention whose target cannot be resolved carries an empty
``targets`` list and is logged (matched-but-unresolved) by stage1.

A citation immediately followed by "of/to/under <statute title>" naming a
document outside the four in scope ("Part 3 of ITEPA 2003", "section 308 or
308A of ITEPA 2003", "Part 4 ... and Part 5 ... of the Finance Act 2014") is
recorded with ``external=True``, ``doc=None`` and no targets, so it is never
misattributed to the citing document. In-scope titles ("Part 1 of the Welfare
Reform Act 2012" from the UC Regulations) are attributed by the title tokens
and resolve normally.

"of that Act"-style anaphora ("... section 620 or 621 of the Income and
Corporation Taxes Act 1988, or ... section 622(3) of that Act") is resolved
against the nearest preceding statute title in the same provision: an
out-of-scope antecedent makes the mention external, an in-scope one
attributes the target, and with no antecedent at all the mention stays
unresolved rather than defaulting to the citing document.
"""

from __future__ import annotations

import re

# Defined short titles -> in-scope document.
DOC_BY_TITLE = {
    "administration act": "ukpga/1992/5",
    "social security administration act": "ukpga/1992/5",
    "social security administration act 1992": "ukpga/1992/5",
    "contributions and benefits act": "ukpga/1992/4",
    "social security contributions and benefits act": "ukpga/1992/4",
    "social security contributions and benefits act 1992": "ukpga/1992/4",
    "welfare reform act 2012": "ukpga/2012/5",
    "universal credit regulations 2013": "uksi/2013/376",
}

_TITLE_ALTS = [
    r"Social\s+Security\s+Contributions\s+and\s+Benefits\s+Act(?:\s+1992)?",
    r"Social\s+Security\s+Administration\s+Act(?:\s+1992)?",
    r"Contributions\s+and\s+Benefits\s+Act",
    r"Administration\s+Act",
    r"Welfare\s+Reform\s+Act\s+2012",
    r"Universal\s+Credit\s+Regulations\s+2013",
    r"these\s+Regulations",
    r"this\s+Act",
    # Year-form titles ("the 1975 Act", "Act of 1992", "Regulations 2002").
    # Matched last so full in-scope titles win at earlier positions. A
    # year-form title always names a document outside the four in scope
    # (census 2026-12-08: zero in-scope year-form occurrences corpus-wide),
    # so it is never resolved as an in-scope provision number.
    r"(?:19|20)\d{2}\s+Act",
    r"Act\s+of\s+(?:19|20)\d{2}",
    r"Regulations?\s+(?:19|20)\d{2}",
]

# A matched title token that is a bare year-form title: external, no targets.
_YTITLE_RE = re.compile(
    r"(?:the\s+)?(?:(?:19|20)\d{2}\s+Act"
    r"|Act\s+of\s+(?:19|20)\d{2}"
    r"|Regulations?\s+(?:19|20)\d{2})\b",
    re.IGNORECASE,
)


def _is_year_title(matched: str) -> bool:
    return _YTITLE_RE.fullmatch(matched.strip()) is not None

# Title phrase (without "the") -> doc, for mapping a matched title span.
_TITLE_TO_DOC = [
    (re.compile(r"Social\s+Security\s+Contributions\s+and\s+Benefits\s+Act", re.I), "ukpga/1992/4"),
    (re.compile(r"Contributions\s+and\s+Benefits\s+Act", re.I), "ukpga/1992/4"),
    (re.compile(r"Social\s+Security\s+Administration\s+Act", re.I), "ukpga/1992/5"),
    (re.compile(r"Administration\s+Act", re.I), "ukpga/1992/5"),
    (re.compile(r"Welfare\s+Reform\s+Act\s+2012", re.I), "ukpga/2012/5"),
    (re.compile(r"Universal\s+Credit\s+Regulations\s+2013", re.I), "uksi/2013/376"),
]

# Relative-reference pre-pass patterns, tried in order; a span already claimed
# by an earlier pattern is not re-claimed.
_REL_PATTERNS = [
    (
        "paragraph_of_that_subsection",
        re.compile(
            r"\b(?:sub-?)?paragraphs?\s+\((\w+)\)\s+of\s+that\s+subsections?\b",
            re.I,
        ),
    ),
    (
        "paragraph_of_that_paragraph",
        re.compile(
            r"\b(?:sub-?)?paragraphs?\s+\((\w+)\)\s+of\s+that\s+(?:sub-?)?paragraphs?\b",
            re.I,
        ),
    ),
    ("subsection_relative", re.compile(r"\bsubsections?\s+\((\w+)\)", re.I)),
    ("subparagraph_relative", re.compile(r"\bsubparagraphs?\s+\((\w+)\)", re.I)),
    ("paragraph_relative", re.compile(r"\bparagraphs?\s+\((\w+)\)\s+above", re.I)),
]

# Main token scan. Titles first, then citation keywords, then the tokens that
# extend a citation (parenthesised sub-token, number, connector, separator).
# ``title_surfaces`` are the per-document short-title surfaces defined by the
# citing document's own definitions (e.g. "the act" in uksi/2013/376), given
# longest-first so they win same-position collisions with the static in-scope
# titles; the year-form alts in _TITLE_ALTS stay last.
def _build_master(title_surfaces: tuple[str, ...] = ()) -> re.Pattern:
    dyn = [
        r"\s+".join(re.escape(w) for w in s.split()) for s in title_surfaces
    ]
    return re.compile(
        r"(?P<title>\b(?:the\s+)?(?:" + "|".join(dyn + _TITLE_ALTS) + r")\b)"
        r"|\b(?P<kw>sections?|regulations?|schedules?|parts?)\b"
        r"|(?P<paren>\(\w+\))"
        r"|\b(?P<num>\d+(?:[A-Z])?)\b"
        r"|\b(?P<roman>[IVXLC]+)\b"
        r"|\b(?P<conj>to|and|or)\b"
        r"|[,;]",
        re.IGNORECASE,
    )


_master_cache: dict[tuple[str, ...], re.Pattern] = {}


def _get_master(title_surfaces: tuple[str, ...]) -> re.Pattern:
    rx = _master_cache.get(title_surfaces)
    if rx is None:
        rx = _build_master(title_surfaces)
        _master_cache[title_surfaces] = rx
    return rx

_KW_KIND = {
    "section": "section",
    "sections": "section",
    "regulation": "regulation",
    "regulations": "regulation",
    "schedule": "schedule",
    "schedules": "schedule",
    "part": "part",
    "parts": "part",
}

# Words allowed in the gap between citation tokens without breaking it.
_GAP_OK_WORDS = {"of", "the", "that"}
_GAP_OK_RE = re.compile(r"[A-Za-z]+")

# ---- out-of-scope title detection -----------------------------------------
# A citation may be followed by "of/to/under <statute title>" naming a
# document outside the four in scope ("Part 3 of ITEPA 2003", "section 63(1)
# of ITEPA 2003", "Part 2 (returns) of the Taxes Management Act 1970").
# In-scope titles are matched by the main scan's title tokens; everything
# else that looks like a statute title with an explicit year or chapter
# reference marks the mention out of scope (empty targets, doc None) instead
# of defaulting to the citing document.
_OOS_GLOSS = r"\([^()]{1,120}?\)"  # "Part 2 (returns)" heading gloss
# "and Part 5 (promoters of tax schemes)" — a coordinated continuation of the
# same citation group before the "of <title>" connector.
_OOS_CONT = (
    r"(?:\s*,|\s+(?:and|or)\s+)"
    r"(?:Parts?|Chapters?|Sections?|Schedules?|Regulations?)\s+\d+[A-Z]?"
    r"(?:\s*" + _OOS_GLOSS + r")?"
)
_OOS_YEAR = r"(?:\s+(?:19|20)\d{2}\b|\s*\(\s*c\.\s*\d+)"
_OOS_WORD = r"(?:[A-Za-z][A-Za-z0-9&'/-]*|\([^()]{1,40}\))"
_OOS_WINDOW_RE = re.compile(
    r"^\s*(?:" + _OOS_GLOSS + r")*"
    r"(?:" + _OOS_CONT + r")*"
    r"\s*(?:of|to|under|in)\b\s*(?:the\s+)?"
    r"(?:"
    r"(?P<abbrev>[A-Z]{3,10}\s+(?:19|20)\d{2})"  # "ITEPA 2003", "TMA 1970"
    r"|"
    # Year-form title with the year first: "of the 1975 Act",
    # "of the 2002 Regulations".
    r"(?P<ytitle>(?:19|20)\d{2}\s+"
    r"(?:Act|Regulations?|Order|Scheme|Rules|Code|Measure)\b)"
    r"|"
    r"(?P<title>" + _OOS_WORD + r"(?:\s+" + _OOS_WORD + r"){0,7}"
    r"\s+(?:Act|Regulations?|Order|Scheme|Rules|Code|Measure)\b"
    + _OOS_YEAR + r")"
    r")",
)

# ---- "of that Act" anaphora -------------------------------------------------
# A citation may be followed by "of that Act" / "of the same Regulations" /
# "of that Order", referring back to a statute named earlier in the same
# provision ("...approved under section 620 or 621 of the Income and
# Corporation Taxes Act 1988, or ... within the meaning of section 622(3) of
# that Act"). The nearest preceding title occurrence is the antecedent; an
# out-of-scope antecedent makes the mention external, an in-scope one
# attributes it, and with no antecedent the mention stays unresolved instead
# of silently defaulting to the citing document.
_ANAPHORA_RE = re.compile(
    r"^\s*(?:of|to|under|in)\s+(?:that|the\s+same|said|those)\s+"
    r"(?:Act|Regulations?|Order|Scheme|Rules|Code|Measure)\b",
    re.I,
)
# A statute-title occurrence usable as an antecedent: an abbreviation with a
# year ("ITEPA 2003") or a word title ending in Act/Regulations/Order/...
# with a year ("Income Tax (Trading and Other Income) Act 2005"). Parenthes
# eted insertions count as one word.
_ANT_WORD = r"(?:[A-Za-z][A-Za-z0-9&'/-]*|\([^()]{1,40}\))"
_ANT_RE = re.compile(
    r"\b[A-Z]{3,10}\s+(?:19|20)\d{2}\b"
    r"|\b" + _ANT_WORD + r"(?:\s+" + _ANT_WORD + r"){0,7}"
    r"\s+(?:Act|Regulations?|Order|Scheme|Rules|Code|Measure)\b"
    r"\s+(?:19|20)\d{2}\b"
)


def _title_doc(matched: str) -> str | None:
    for rx, doc in _TITLE_TO_DOC:
        if rx.search(matched):
            return doc
    return None


def _map_title(matched: str, title_map: dict[str, str] | None) -> str | None:
    """Map a matched title span to a document.

    The per-document ``title_map`` (normalised surface -> doc, built from the
    citing document's own "X" means <title> definitions) is consulted first;
    on a miss the leading "the " is retried without it; finally the static
    _TITLE_TO_DOC table applies.
    """
    s = re.sub(r"\s+", " ", matched.lower()).strip()
    if title_map:
        if s in title_map:
            return title_map[s]
        if s.startswith("the "):
            doc = title_map.get(s[4:])
            if doc:
                return doc
    return _title_doc(matched)


def _find_antecedents(text: str) -> list[tuple[int, str | None]]:
    """Statute-title occurrences usable as "of that Act" antecedents.

    Returns (end_pos, doc) sorted by end position, where ``doc`` is the
    in-scope document the title names, or None when it names something
    outside the four documents in scope.
    """
    return [(m.end(), _title_doc(m.group(0))) for m in _ANT_RE.finditer(text)]


def _nearest_antecedent(
    antecedents: list[tuple[int, str | None]], end: int
) -> tuple[str | None, bool]:
    """Last title occurrence ending at or before ``end``.

    Returns (doc, found); ``doc`` is None when the title names a document
    outside the four in scope.
    """
    found = False
    doc = None
    for end_pos, adoc in antecedents:
        if end_pos <= end:
            found = True
            doc = adoc
        else:
            break
    return doc, found


def _new_state(kw: str, start: int, text: str, doc: str | None) -> dict:
    return {
        "kw": kw.lower(),
        "doc": doc,
        # True when the document came from an explicit in-scope title
        # attribution ("... of the Administration Act"); suppresses the
        # out-of-scope window check at flush time.
        "title_attribution": doc is not None,
        "items": [],  # {"type": "single"|"range", "nums": [str], "subs": [str]}
        "raw_start": start,
        "end": start,
        "had_sub": False,
        "allow_new_num": True,
        "pending_to": False,
        # True when a year-form title ("of the 1975 Act") named the target:
        # the mention is external with no targets.
        "oos_title": False,
    }


# Sub-provision label inside parentheses: "(4)", "(2a)", "(a)", "(ia)".
# A parenthesised word that does not look like a label ("(returns)") is a
# heading gloss or prose, not a sub-reference.
_SUB_TOKEN_RE = re.compile(r"[a-z]{1,3}|\d{1,3}[a-z]{0,2}")


def _flush(
    state: dict | None,
    doc_id: str,
    mentions: list[dict],
    text: str = "",
    antecedents: list | None = None,
) -> None:
    """Turn a collected citation state into mention records (may be several
    when a list/range expands, e.g. "sections 1, 2 and 3")."""
    if state is None or not state["items"]:
        return
    kw = state["kw"]
    kind = _KW_KIND.get(kw, kw)

    n = len(state["items"])
    has_range = any(i["type"] == "range" for i in state["items"])
    if kind == "part":
        pattern = "part"
    elif has_range:
        pattern = f"{kind}_range"
    elif n > 1:
        pattern = f"{kind}_list"
    elif state["had_sub"]:
        pattern = f"{kind}_with_subsection"
    else:
        pattern = f"{kind}_single"

    def mention(targets: list, doc: str | None, external: bool) -> dict:
        return {
            "pattern": pattern,
            "kind": kind,
            "raw": state["raw"],
            "start": state["raw_start"],
            "end": state["end"],
            "targets": targets,
            "doc": doc,
            "external": external,
        }

    # ---- year-form title ----------------------------------------------------
    # "section 130(2) of the 1975 Act": a year-form title named the target
    # document directly. It is always outside the four in scope, so the
    # mention is external with no targets. Checked before the anaphora
    # branch so "of that Act" never re-attributes it.
    if state.get("oos_title"):
        mentions.append(mention([], None, True))
        return

    # ---- "of that Act"-style anaphora --------------------------------------
    # "section 622(3) of that Act" refers back to the nearest preceding
    # statute title in the same provision. An out-of-scope antecedent makes
    # the mention external; an in-scope one attributes the target; with no
    # antecedent at all the mention stays unresolved. It never defaults to
    # the citing document.
    if not state["title_attribution"] and text and antecedents is not None:
        window = text[state["end"] : state["end"] + 60]
        if _ANAPHORA_RE.match(window):
            adoc, found = _nearest_antecedent(antecedents, state["end"])
            if not found:
                mentions.append(mention([], None, False))
                return
            if adoc is None:
                mentions.append(mention([], None, True))
                return
            state["doc"] = adoc
            state["title_attribution"] = True

    doc = state["doc"] or doc_id

    targets: list[tuple[str, str]] = []
    for item in state["items"]:
        nums = item["nums"]
        subs = item["subs"]
        if item["type"] == "range" and len(nums) == 2:
            a, b = nums
            if a.isdigit() and b.isdigit() and int(a) <= int(b):
                for i in range(int(a), int(b) + 1):
                    targets.append((doc, f"{kind}-{i}"))
            else:  # e.g. a roman "range" we could not expand
                targets.append((doc, f"{kind}-{a}"))
                targets.append((doc, f"{kind}-{b}"))
        else:
            tid = f"{kind}-{nums[0]}" + "".join(f"-{s}" for s in subs)
            targets.append((doc, tid))
    if not targets:
        return

    # Out-of-scope attribution: if the citation is immediately followed by
    # "of/to/under <statute title>" naming a document outside the four in
    # scope ("Part 3 of ITEPA 2003", "section 63(1) of ITEPA 2003",
    # "Part 4 ... and Part 5 ... of the Finance Act 2014"), record the
    # mention as external with no targets instead of defaulting to the
    # citing document. In-scope titles are attributed by the main scan's
    # title tokens and set title_attribution, which suppresses this check.
    if not state["title_attribution"] and text:
        window = text[state["end"] : state["end"] + 300]
        if _OOS_WINDOW_RE.match(window):
            mentions.append(mention([], None, True))
            return

    mentions.append(mention(targets, doc, False))


def parse_text_citations(
    text: str,
    *,
    doc_id: str,
    unit_id: str | None,
    title_map: dict[str, str] | None = None,
) -> list[dict]:
    """Extract citation mentions from one unit's text.

    Returns mention dicts with keys: pattern, kind, raw, start, end,
    targets (list of (document, id); empty when unresolved), doc. Relative
    references resolve against unit_id (the enclosing P1); when unit_id is
    None they come back with empty targets for the caller to log.
    ``title_map`` maps the citing document's own short-title surfaces
    (normalised, e.g. "the act") to in-scope documents.
    """
    mentions: list[dict] = []
    master = _get_master(
        tuple(sorted(title_map or {}, key=len, reverse=True))
    )
    # Statute-title occurrences for "of that Act"-style anaphora resolution.
    antecedents = _find_antecedents(text)

    # ---- pre-pass: relative references; mask their spans -------------------
    masked = list(text)
    covered = [False] * len(text)
    rel_spans: list[tuple[int, int, str, re.Match]] = []
    for pat_name, rx in _REL_PATTERNS:
        for m in rx.finditer(text):
            if any(covered[m.start() : m.end()]):
                continue  # already claimed by a longer pattern
            for i in range(m.start(), m.end()):
                covered[i] = True
                masked[i] = " "
            rel_spans.append((m.start(), m.end(), pat_name, m))

    # ---- main scan ----------------------------------------------------------
    events: list[tuple[int, int, str, object]] = []
    for start, end, pat_name, m in rel_spans:
        events.append((start, end, "rel", (pat_name, m)))
    for m in master.finditer("".join(masked)):
        events.append((m.start(), m.end(), "tok", m))
    events.sort(key=lambda e: e[0])

    state: dict | None = None
    pending_title_doc: str | None = None
    last_sub_value: str | None = None   # for "paragraph (a) of that subsection"
    last_para_id: str | None = None     # for "paragraph (a) of that paragraph"
    pos = 0

    def gap_breaks(prev_end: int, start: int) -> bool:
        gap = "".join(masked[prev_end:start])
        if '"' in gap:
            return True  # quoted text between tokens is not citation glue
        return any(w.lower() not in _GAP_OK_WORDS for w in _GAP_OK_RE.findall(gap))

    for start, end, typ, payload in events:
        if gap_breaks(pos, start):
            if state is not None:
                _flush(state, doc_id, mentions, text, antecedents)
                state = None
            pending_title_doc = None
        pos = end

        if typ == "rel":
            pat_name, m = payload
            value = m.group(1)
            if pat_name == "paragraph_of_that_subsection":
                targets = (
                    [(doc_id, f"{unit_id}-{last_sub_value}-{value}")]
                    if unit_id and last_sub_value
                    else []
                )
            elif pat_name == "paragraph_of_that_paragraph":
                targets = (
                    [(doc_id, f"{last_para_id}-{value}")]
                    if unit_id and last_para_id
                    else []
                )
            else:
                targets = (
                    [(doc_id, f"{unit_id}-{value}")] if unit_id else []
                )
                if pat_name == "subsection_relative":
                    last_sub_value = value
                if pat_name in ("subparagraph_relative", "paragraph_relative"):
                    last_para_id = f"{unit_id}-{value}" if unit_id else None
            mentions.append(
                {
                    "pattern": pat_name,
                    "kind": "paragraph",
                    "raw": m.group(0).strip(),
                    "start": start,
                    "end": end,
                    "targets": targets,
                    "doc": doc_id,
                    "external": False,
                }
            )
            continue

        m = payload
        if m.group("title"):
            matched = m.group("title")
            if state is not None and state["items"]:
                if _is_year_title(matched):
                    # "section 130(2) of the 1975 Act": extend the raw span
                    # over the title and mark the mention external.
                    state["oos_title"] = True
                    state["end"] = end
                    state["raw"] = text[state["raw_start"] : end]
                else:
                    doc = _map_title(matched, title_map)
                    # "Part IX of the Administration Act"
                    if doc:
                        state["doc"] = doc
                        state["title_attribution"] = True
            elif _is_year_title(matched):
                # Standalone year-form title: external mention, no targets.
                mentions.append(
                    {
                        "pattern": "title_mention",
                        "kind": "title_mention",
                        "raw": matched,
                        "start": start,
                        "end": end,
                        "targets": [],
                        "doc": None,
                        "external": True,
                    }
                )
            elif matched.lower().replace("  ", " ") in (
                "these regulations",
                "this act",
            ):
                pending_title_doc = doc_id  # self-reference
            else:
                doc = _map_title(matched, title_map)
                if doc:
                    # Standalone in-scope title mention: record it as a
                    # doc_target line (stage1 files it under "doc_mention",
                    # not as a broken citation) and let a following citation
                    # keyword attribute to it.
                    mentions.append(
                        {
                            "pattern": "title_mention",
                            "kind": "title_mention",
                            "raw": matched,
                            "start": start,
                            "end": end,
                            "targets": [],
                            "doc": None,
                            "external": False,
                            "doc_target": doc,
                        }
                    )
                    pending_title_doc = doc
            continue

        if m.group("kw"):
            _flush(state, doc_id, mentions, text, antecedents)
            state = _new_state(
                m.group("kw"), start, text, pending_title_doc
            )
            pending_title_doc = None
            continue

        if state is None:
            continue

        if m.group("paren"):
            # A parenthesised token is a sub-provision label only when it
            # looks like one ("(4)", "(a)", "(ia)"); heading glosses like
            # "Part 2 (returns)" are prose and neither extend nor label.
            inner = m.group("paren")[1:-1]
            if state["items"] and _SUB_TOKEN_RE.fullmatch(inner):
                state["items"][-1]["subs"].append(inner)
                state["had_sub"] = True
                state["end"] = end
                state["raw"] = text[state["raw_start"] : end]
            continue

        if m.group("num"):
            num = m.group("num")
            it = state["items"]
            if it and state["pending_to"] and it[-1]["type"] == "single" and not it[-1]["subs"] and num.isdigit() and it[-1]["nums"][0].isdigit():
                it[-1] = {"type": "range", "nums": [it[-1]["nums"][0], num], "subs": []}
            elif state["allow_new_num"]:
                it.append({"type": "single", "nums": [num], "subs": []})
            else:
                continue  # number after a number with no connector: ignore
            state["end"] = end
            state["raw"] = text[state["raw_start"] : end]
            state["allow_new_num"] = False
            state["pending_to"] = False
            continue

        if m.group("roman"):
            tok = m.group(0)
            # uppercase only (IGNORECASE is on globally), and only Parts take
            # roman numerals
            if _KW_KIND.get(state["kw"]) == "part" and tok.isupper():
                if state["allow_new_num"]:
                    state["items"].append(
                        {"type": "single", "nums": [tok], "subs": []}
                    )
                    state["end"] = end
                    state["raw"] = text[state["raw_start"] : end]
                state["allow_new_num"] = False
                state["pending_to"] = False
            continue

        if m.group("conj"):
            state["pending_to"] = m.group("conj").lower() == "to"
            state["allow_new_num"] = True  # "sections 1, 2 and 3"
            continue

        # comma / semicolon: list separator. Does not extend the citation —
        # "section 137);" must not keep ");" in its raw span.
        state["pending_to"] = False
        state["allow_new_num"] = True

    _flush(state, doc_id, mentions, text, antecedents)
    mentions.sort(key=lambda x: x["start"])
    return mentions