"""Tests for the plain-text citation parser (src/uk_law_as_lean/citations.py).

Run with:  uv run python -m unittest discover -s tests -v
"""

from __future__ import annotations

import unittest

from uk_law_as_lean.citations import parse_text_citations


DOC4 = "ukpga/1992/4"   # Social Security Contributions and Benefits Act 1992
DOC5 = "ukpga/1992/5"   # Social Security Administration Act 1992
DOCW = "ukpga/2012/5"   # Welfare Reform Act 2012
DOCUR = "uksi/2013/376"  # Universal Credit etc. Regulations 2013


def targets_of(mentions: list[dict]) -> list[list[tuple[str, str]]]:
    return [m["targets"] for m in mentions]


class SpanInvariantMixin:
    def assertSpanExact(self, text: str, mentions: list[dict]) -> None:
        """Each mention's raw must be exactly text[start:end] (whitespace-
        stripped), so viewer span checks can compare against the source."""
        for m in mentions:
            self.assertEqual(
                text[m["start"] : m["end"]].strip(),
                m["raw"],
                msg=f"span mismatch for {m['raw']!r}",
            )


class BasicCitations(SpanInvariantMixin, unittest.TestCase):
    def test_section_with_subsection(self):
        text = "For the purposes of section 19(4) below..."
        ms = parse_text_citations(text, doc_id=DOC4, unit_id="section-19")
        self.assertEqual(len(ms), 1)
        self.assertEqual(ms[0]["pattern"], "section_with_subsection")
        self.assertEqual(ms[0]["targets"], [(DOC4, "section-19-4")])
        self.assertSpanExact(text, ms)

    def test_section_range(self):
        text = "References in sections 116 to 120 to..."
        ms = parse_text_citations(text, doc_id=DOC4, unit_id="section-5")
        self.assertEqual(len(ms), 1)
        self.assertEqual(ms[0]["pattern"], "section_range")
        self.assertEqual(
            ms[0]["targets"],
            [(DOC4, f"section-{i}") for i in range(116, 121)],
        )
        self.assertSpanExact(text, ms)

    def test_section_list(self):
        text = "In sections 1, 2 and 3 above..."
        ms = parse_text_citations(text, doc_id=DOC4, unit_id="section-5")
        self.assertEqual(len(ms), 1)
        self.assertEqual(ms[0]["targets"], [(DOC4, "section-1"),
                                            (DOC4, "section-2"),
                                            (DOC4, "section-3")])

    def test_schedule(self):
        text = "Schedule 3 makes provision about..."
        ms = parse_text_citations(text, doc_id=DOC5, unit_id="section-1")
        self.assertEqual(len(ms), 1)
        self.assertEqual(ms[0]["targets"], [(DOC5, "schedule-3")])

    def test_roman_part_with_title(self):
        text = "Part IX of the Administration Act applies."
        ms = parse_text_citations(text, doc_id=DOC4, unit_id="section-1")
        self.assertEqual(len(ms), 1)
        self.assertEqual(ms[0]["targets"], [(DOC5, "part-IX")])
        self.assertFalse(ms[0]["external"])
        self.assertSpanExact(text, ms)

    def test_regulation_with_subsection(self):
        text = "Regulation 22(1) prescribes the amount."
        ms = parse_text_citations(text, doc_id=DOCUR, unit_id="regulation-22")
        self.assertEqual(ms[0]["targets"], [(DOCUR, "regulation-22-1")])

    def test_two_citations_in_one_text(self):
        text = "This is section 19(4) of this Act; and section 20(1) applies."
        ms = parse_text_citations(text, doc_id=DOC4, unit_id="section-18")
        self.assertEqual(
            [m["targets"] for m in ms],
            [[(DOC4, "section-19-4")], [(DOC4, "section-20-1")]],
        )
        self.assertSpanExact(text, ms)


class RelativeReferences(SpanInvariantMixin, unittest.TestCase):
    def test_subsection_relative(self):
        text = "Subject to subsection (2), a person..."
        ms = parse_text_citations(text, doc_id=DOC4, unit_id="section-12")
        self.assertEqual(len(ms), 1)
        self.assertEqual(ms[0]["pattern"], "subsection_relative")
        self.assertEqual(ms[0]["targets"], [(DOC4, "section-12-2")])
        self.assertSpanExact(text, ms)

    def test_paragraph_of_that_subsection(self):
        text = ("(1) ... in subsection (3), and paragraph (a) of that "
                "subsection means ...")
        ms = parse_text_citations(text, doc_id=DOC4, unit_id="section-8")
        by_pat = {m["pattern"]: m for m in ms}
        self.assertIn("subsection_relative", by_pat)
        self.assertIn("paragraph_of_that_subsection", by_pat)
        self.assertEqual(
            by_pat["paragraph_of_that_subsection"]["targets"],
            [(DOC4, "section-8-3-a")],
        )

    def test_paragraph_relative_above(self):
        text = "Apply paragraph (b) above for the purposes of..."
        ms = parse_text_citations(text, doc_id=DOC5, unit_id="section-115")
        self.assertEqual(len(ms), 1)
        self.assertEqual(ms[0]["pattern"], "paragraph_relative")
        self.assertEqual(ms[0]["targets"], [(DOC5, "section-115-b")])

    def test_relative_without_unit_id_is_unresolved(self):
        text = "Subject to subsection (2)."
        ms = parse_text_citations(text, doc_id=DOC4, unit_id=None)
        self.assertEqual(len(ms), 1)
        self.assertEqual(ms[0]["targets"], [])

    def test_relative_span_not_reread_by_main_scan(self):
        # "subsection (2)" must not also produce a bare "section" citation.
        text = "In subsection (4) the reference applies."
        ms = parse_text_citations(text, doc_id=DOC4, unit_id="section-3")
        self.assertEqual([m["pattern"] for m in ms], ["subsection_relative"])


class RawSpanHygiene(SpanInvariantMixin, unittest.TestCase):
    def test_closing_paren_semicolon_not_absorbed(self):
        text = "In subsection (4), insert “see section 137); ” and delete it."
        ms = parse_text_citations(text, doc_id=DOC4, unit_id="section-136")
        secs = [m for m in ms if m["kind"] == "section"]
        self.assertEqual(len(secs), 1)
        self.assertEqual(secs[0]["raw"], "section 137")
        self.assertSpanExact(text, ms)

    def test_heading_gloss_not_a_sub(self):
        text = "Part 2 (returns) of this Part applies."
        ms = parse_text_citations(text, doc_id=DOC4, unit_id="section-1")
        self.assertEqual(len(ms), 1)
        self.assertEqual(ms[0]["targets"], [(DOC4, "part-2")])

    def test_means_definition_has_no_citation(self):
        text = ("“ITEPA 2003” means the Income Tax (Earnings and Pensions) "
                "Act 2003.")
        ms = parse_text_citations(text, doc_id=DOC4, unit_id="section-1")
        self.assertEqual(ms, [])


class OutOfScopeAttribution(SpanInvariantMixin, unittest.TestCase):
    def test_part_of_itepa(self):
        text = "Chapter 2 of Part 3 of ITEPA 2003 does not apply."
        ms = parse_text_citations(text, doc_id=DOC4, unit_id="section-1")
        self.assertEqual(len(ms), 1)
        self.assertTrue(ms[0]["external"])
        self.assertIsNone(ms[0]["doc"])
        self.assertEqual(ms[0]["targets"], [])

    def test_list_with_final_title(self):
        text = ("... chargeable to tax by virtue of section 225 or 226 of "
                "ITEPA 2003 (taxation of consideration).")
        ms = parse_text_citations(text, doc_id=DOC4, unit_id="section-1")
        self.assertEqual(len(ms), 1)
        self.assertTrue(ms[0]["external"])
        self.assertEqual(ms[0]["targets"], [])
        self.assertSpanExact(text, ms)

    def test_coordinated_parts_with_glosses(self):
        text = ("Part 4 (follower notices of past income tax loss) and "
                "Part 5 (promoters of tax schemes) of the Finance Act 2014 "
                "make provision.")
        ms = parse_text_citations(text, doc_id=DOC4, unit_id="section-1")
        self.assertEqual(len(ms), 2)
        for m in ms:
            self.assertTrue(m["external"], msg=f"{m['raw']!r} not external")
            self.assertEqual(m["targets"], [])

    def test_abbreviated_title_with_subsection(self):
        text = "Section 63(1) of ITEPA 2003 applies here."
        ms = parse_text_citations(text, doc_id=DOC4, unit_id="section-1")
        self.assertEqual(len(ms), 1)
        self.assertTrue(ms[0]["external"])
        self.assertSpanExact(text, ms)

    def test_in_scope_title_is_not_external(self):
        text = "Part 1 of the Welfare Reform Act 2012 makes provision."
        ms = parse_text_citations(text, doc_id=DOCUR, unit_id="regulation-1")
        self.assertEqual(len(ms), 1)
        self.assertFalse(ms[0]["external"])
        self.assertEqual(ms[0]["targets"], [(DOCW, "part-1")])

    def test_bare_relative_part_stays_internal(self):
        # "Parts 1 to 5 above" with no title: defaults to citing doc.
        text = "Parts 1 to 5 above shall not apply."
        ms = parse_text_citations(text, doc_id=DOC4, unit_id="section-30")
        self.assertEqual(len(ms), 1)
        self.assertFalse(ms[0]["external"])
        self.assertEqual(
            ms[0]["targets"], [(DOC4, f"part-{i}") for i in range(1, 6)]
        )

    def test_short_title_self_reference(self):
        text = "Schedule 3 to the Administration Act applies."
        ms = parse_text_citations(text, doc_id=DOC5, unit_id="section-1")
        self.assertEqual(len(ms), 1)
        self.assertEqual(ms[0]["targets"], [(DOC5, "schedule-3")])


class AnaphoraReference(SpanInvariantMixin, unittest.TestCase):
    """"of that Act"-style anaphora resolved against the nearest preceding
    statute title in the same provision (never defaulted to the citing doc)."""

    def test_external_via_out_of_scope_word_title(self):
        # Real text of ukpga/1992/4 section-18A-2: antecedent ITTOIA 2005.
        text = ("\u201c Firm \u201d has the same meaning as in the Income Tax "
                "(Trading and Other Income) Act 2005 (and includes a limited "
                "liability partnership in relation to which section 863(1) of "
                "that Act applies); and \u201cpartner\u201d is to be read "
                "accordingly and includes a former partner.")
        ms = parse_text_citations(text, doc_id=DOC4, unit_id="section-18A-2")
        self.assertEqual(len(ms), 1)
        self.assertTrue(ms[0]["external"])
        self.assertIsNone(ms[0]["doc"])
        self.assertEqual(ms[0]["targets"], [])
        self.assertSpanExact(text, ms)

    def test_external_via_abbreviated_antecedent(self):
        # Real text of ukpga/1992/4 section-4-4-a: "section 479 of ITEPA
        # 2003" then "section 476 of that Act" refers back to ITEPA 2003.
        text = ("the amount of any gain calculated under section 479 of ITEPA "
                "2003 in respect of which an amount counts as employment "
                "income of the earner under section 476 of that Act "
                "(charge on acquisition of securities pursuant to option "
                "etc ), reduced by any amounts deducted under section "
                "480(1) to (6) of that Act in arriving at the amount "
                "counting as such employment income;")
        ms = parse_text_citations(text, doc_id=DOC4, unit_id="section-4-4-a")
        by_raw = {m["raw"]: m for m in ms}
        self.assertIn("section 479", by_raw)
        self.assertTrue(by_raw["section 479"]["external"])
        self.assertEqual(len(ms), 3, msg=f"unexpected: {[m['raw'] for m in ms]}")
        for raw in ("section 476", "section 480(1) to (6)"):
            self.assertTrue(by_raw[raw]["external"], msg=raw)
            self.assertIsNone(by_raw[raw]["doc"])
            self.assertEqual(by_raw[raw]["targets"], [])
        self.assertSpanExact(text, ms)

    def test_in_scope_antecedent_attributes_target(self):
        text = ("section 10 of the Welfare Reform Act 2012 and section 11 of "
                "that Act make provision.")
        ms = parse_text_citations(text, doc_id=DOC4, unit_id="section-5")
        by_raw = {m["raw"]: m for m in ms}
        self.assertFalse(by_raw["section 10"]["external"])
        self.assertEqual(by_raw["section 10"]["targets"],
                         [(DOCW, "section-10")])
        self.assertFalse(by_raw["section 11"]["external"])
        self.assertEqual(by_raw["section 11"]["targets"],
                         [(DOCW, "section-11")])
        self.assertSpanExact(text, ms)

    def test_no_antecedent_stays_unresolved(self):
        text = "A payment under section 19(4) of that Act shall be made."
        ms = parse_text_citations(text, doc_id=DOC4, unit_id="section-19")
        self.assertEqual(len(ms), 1)
        self.assertEqual(ms[0]["targets"], [])
        self.assertIsNone(ms[0]["doc"])
        self.assertFalse(ms[0]["external"])  # unresolved, not external
        self.assertSpanExact(text, ms)

    def test_same_regulations_in_scope(self):
        text = ("Regulation 5 of the Universal Credit Regulations 2013 sets "
                "the rate, and regulation 6 of the same Regulations "
                "applies.")
        ms = parse_text_citations(text, doc_id=DOCUR, unit_id="regulation-5")
        by_raw = {m["raw"]: m for m in ms}
        self.assertEqual(by_raw["Regulation 5"]["targets"],
                         [(DOCUR, "regulation-5")])
        self.assertEqual(by_raw["regulation 6"]["targets"],
                         [(DOCUR, "regulation-6")])
        for m in ms:
            self.assertFalse(m["external"])

    def test_those_regulations_out_of_scope(self):
        text = ("Regulation 12 of the Housing Benefit Regulations 2006 and "
                "regulation 13 of those Regulations shall not apply.")
        ms = parse_text_citations(text, doc_id=DOC4, unit_id="section-30")
        by_raw = {m["raw"]: m for m in ms}
        # "of the Housing Benefit Regulations 2006": OOS window check.
        self.assertTrue(by_raw["Regulation 12"]["external"])
        self.assertEqual(by_raw["Regulation 12"]["targets"], [])
        # "of those Regulations": anaphora back to the same out-of-scope title.
        self.assertTrue(by_raw["regulation 13"]["external"])
        self.assertEqual(by_raw["regulation 13"]["targets"], [])

    def test_principal_act_is_not_anaphora(self):
        # "of the principal Act" means the citing act; not matched by the
        # anaphora connector, so it keeps the default citing-document target.
        text = "Section 19(4) of the principal Act applies."
        ms = parse_text_citations(text, doc_id=DOC4, unit_id="section-19")
        self.assertEqual(len(ms), 1)
        self.assertFalse(ms[0]["external"])
        self.assertEqual(ms[0]["targets"], [(DOC4, "section-19-4")])


class TestYearFormTitles(unittest.TestCase):
    """Overseer item 4: title years read as provision numbers.

    109 rows had raw "Regulations <year>" parsed as regulation-<year>
    targets in the citing document; a year-form title is never an
    in-scope provision number.
    """

    def test_year_form_regulations_not_provision_number(self):
        text = ("provisions amended by the Housing Benefits Regulations 2020 "
                "shall not apply")
        ms = parse_text_citations(text, doc_id=DOCUR, unit_id=None)
        self.assertFalse(
            any(t[1].startswith("regulation-20") for m in ms for t in m["targets"])
        )
        titles = [m for m in ms if m["kind"] == "title_mention"]
        self.assertEqual(len(titles), 1)
        self.assertTrue(titles[0]["external"])
        self.assertEqual(titles[0]["targets"], [])
        self.assertIsNone(titles[0]["doc"])

    def test_year_form_act_after_citation_is_external(self):
        # "section 130(2) of the 1975 Act": the year-form title names the
        # target document; external, no targets, raw includes the title.
        text = "regulations under section 130(2) of the 1975 Act"
        ms = parse_text_citations(text, doc_id=DOC4, unit_id="section-19")
        self.assertEqual(len(ms), 1)
        self.assertTrue(ms[0]["external"])
        self.assertEqual(ms[0]["targets"], [])
        self.assertIn("1975 Act", ms[0]["raw"])

    def test_year_form_act_of_year_is_external(self):
        text = "payments under the Social Security Act of 1975 cease"
        ms = parse_text_citations(text, doc_id=DOC4, unit_id=None)
        titles = [m for m in ms if m["kind"] == "title_mention"]
        self.assertEqual(len(titles), 1)
        self.assertTrue(titles[0]["external"])
        self.assertEqual(titles[0]["targets"], [])


class TestDocTitleMap(unittest.TestCase):
    """Overseer item 1: "the Act" must resolve through the citing document's
    own short-title definitions ("the Act" means the Welfare Reform Act 2012
    in uksi/2013/376), while other "X Act" titles stay external."""

    def test_the_act_resolves_via_title_map(self):
        text = "section 26(2)(a) of the Act shall not apply"
        ms = parse_text_citations(
            text,
            doc_id="uksi/2013/376",
            unit_id="regulation-26",
            title_map={"the act": "ukpga/2012/5"},
        )
        self.assertEqual(len(ms), 1)
        self.assertEqual(ms[0]["targets"], [("ukpga/2012/5", "section-26-2-a")])
        self.assertFalse(ms[0]["external"])

    def test_the_act_undefined_in_other_doc_defaults_to_citing(self):
        # In ukpga/1992/4 "the Act" is not a defined short title; the mention
        # keeps the default citing-document target (self-reference).
        text = "section 26(2) of the Act shall not apply"
        ms = parse_text_citations(
            text,
            doc_id="ukpga/1992/4",
            unit_id="section-26",
            title_map={"the administration act": "ukpga/1992/5"},
        )
        self.assertEqual(len(ms), 1)
        self.assertEqual(ms[0]["targets"], [("ukpga/1992/4", "section-26-2")])

    def test_other_act_titles_stay_external_with_dynamic_surface(self):
        # "of the Immigration Act 1971": the word "Immigration" breaks the
        # gap, the mention flushes before the title, and the out-of-scope
        # window marks it external even though "the act" is a defined
        # short title in the citing document.
        text = ("payments under section 10 of the Immigration Act 1971 "
                "shall not apply")
        ms = parse_text_citations(
            text,
            doc_id="uksi/2013/376",
            unit_id=None,
            title_map={"the act": "ukpga/2012/5"},
        )
        self.assertEqual(len(ms), 1)
        self.assertTrue(ms[0]["external"])
        self.assertEqual(ms[0]["targets"], [])

    def test_standalone_in_scope_title_is_doc_mention(self):
        text = "The Welfare Reform Act 2012 makes provision for benefits."
        ms = parse_text_citations(text, doc_id="uksi/2013/376", unit_id=None)
        titles = [m for m in ms if m["kind"] == "title_mention"]
        self.assertEqual(len(titles), 1)
        self.assertEqual(titles[0]["doc_target"], "ukpga/2012/5")
        self.assertFalse(titles[0]["external"])
        self.assertEqual(titles[0]["targets"], [])

    def test_straight_quote_breaks_citation(self):
        # Derivations-table style: a quote in the gap must break the citation
        # so tokens after a quoted gloss are not absorbed into it.
        text = 'section 4 and " 5 of the Act'
        ms = parse_text_citations(text, doc_id="ukpga/1992/4", unit_id=None)
        self.assertTrue(ms)
        for m in ms:
            self.assertNotIn('"', m["raw"])


class TestTrailingInstrument(unittest.TestCase):
    """Overseer item 2: a trailing 'of/to <instrument>' after the provision
    number overrides the default citing document."""

    def test_trailing_full_title_overrides_default_doc(self):
        # ukpga/2012/5 section-59-5: "section 124A" with the full in-scope
        # title of ukpga/1992/4 trailing it.
        text = (
            "the reference to section 124A of the Social Security "
            "Contributions and Benefits Act 1992 is repealed"
        )
        ms = parse_text_citations(
            text, doc_id="ukpga/2012/5", unit_id="section-59-5"
        )
        self.assertEqual(len(ms), 1)
        self.assertEqual(
            ms[0]["targets"], [("ukpga/1992/4", "section-124A")]
        )
        self.assertFalse(ms[0]["external"])

    def test_schedule_to_the_act_resolves_via_title_map(self):
        # uksi/2013/376 regulation-2: "Schedule 14 to the Act".
        text = "the provisions of Schedule 14 to the Act have effect"
        ms = parse_text_citations(
            text,
            doc_id="uksi/2013/376",
            unit_id="regulation-2",
            title_map={"the act": "ukpga/2012/5"},
        )
        self.assertEqual(len(ms), 1)
        self.assertEqual(
            ms[0]["targets"], [("ukpga/2012/5", "schedule-14")]
        )
        self.assertFalse(ms[0]["external"])


class TestYearFormAfterCitation(unittest.TestCase):
    """Overseer item 3: 'the 1975 Act' (and 'the 2002 Regulations') trailing
    a citation are out of scope — external with no targets."""

    def test_of_the_1975_act_is_external(self):
        text = "a contribution under section 11 of the 1975 Act shall be payable"
        ms = parse_text_citations(
            text, doc_id="ukpga/1992/4", unit_id="section-19"
        )
        self.assertEqual(len(ms), 1)
        self.assertTrue(ms[0]["external"])
        self.assertEqual(ms[0]["targets"], [])

    def test_of_the_2002_regulations_is_external(self):
        text = "the amount in section 12 of the 2002 Regulations applies"
        ms = parse_text_citations(
            text, doc_id="ukpga/2012/5", unit_id="section-76-1"
        )
        self.assertEqual(len(ms), 1)
        self.assertTrue(ms[0]["external"])
        self.assertEqual(ms[0]["targets"], [])


if __name__ == "__main__":
    unittest.main()