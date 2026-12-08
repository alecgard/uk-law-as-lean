import unittest

from lxml import etree

from uk_law_as_lean.parse import _collect_text
from uk_law_as_lean.stage1 import (
    _analysis_row_counts,
    _build_title_map,
    _inside_amendment_text,
    _is_derivations_table,
)


class TestAnalysisRowCounts(unittest.TestCase):
    """Overseer item 7: report broken counts computed from the rows of
    data/citation_analysis.jsonl, with the counting unit (one row per
    citation string, not per target URI) stated."""

    @staticmethod
    def _row(**kw):
        base = {
            "citing": "d#p",
            "document": "d",
            "id": "p",
            "kind": "TextMention",
            "raw": "section 1",
            "targets": [],
            "via_stub": None,
            "internal_missing": False,
            "external": False,
            "inside_amendment_text": False,
        }
        base.update(kw)
        return base

    def test_counts_and_unit(self):
        rows = [
            self._row(targets=[{"uri": "u1", "status": "in_force"}]),
            self._row(internal_missing=True),
            self._row(external=True),
            self._row(
                via_stub={"document": "d", "id": "p2", "status": "repealed"}
            ),
            self._row(internal_missing=True, inside_amendment_text=True),
            # overlap: external row that also carries a resolved target
            self._row(external=True, targets=[{"uri": "u2"}]),
        ]
        counts = _analysis_row_counts(rows)
        self.assertEqual(counts["resolved_rows"], 2)
        self.assertEqual(counts["broken_rows"], 2)
        self.assertEqual(counts["external_rows"], 2)
        self.assertEqual(counts["via_stub_rows"], 1)
        self.assertEqual(counts["in_amendment_rows"], 1)

    def test_empty(self):
        self.assertEqual(dict(_analysis_row_counts([])), {})


class TestBuildTitleMap(unittest.TestCase):
    """Overseer item 1: title_map from the document's own "X" means <title>
    definitions, anchored so distractors do not match."""

    def test_reg2_style_definition(self):
        provs = [
            {
                "id": "regulation-2",
                "text": (
                    "In these Regulations— “ the Act ” means the Welfare "
                    "Reform Act 2012; ... “ Contributions and Benefits Act ” "
                    "means the Social Security Contributions and Benefits "
                    "Act 1992 ; “ carer element ” has the meaning in "
                    "regulation 29;"
                ),
            }
        ]
        self.assertEqual(
            _build_title_map("uksi/2013/376", provs),
            {
                "the act": "ukpga/2012/5",
                "contributions and benefits act": "ukpga/1992/4",
            },
        )

    def test_semicolon_list_with_northern_ireland_distractor(self):
        # ukpga/1992/4 section-174 style: the list contains titles that must
        # NOT map (the Northern Ireland act, the 1975 Act).
        provs = [
            {
                "id": "section-174",
                "text": (
                    "In this Act— “ the 1975 Act ” means the Social Security "
                    "Act 1975; “ the Administration Act ” means the Social "
                    "Security Administration Act 1992; “ the Northern "
                    "Ireland Contributions and Benefits Act ” means the "
                    "Social Security Contributions and Benefits Act "
                    "(Northern Ireland) Act 2001;"
                ),
            }
        ]
        self.assertEqual(
            _build_title_map("ukpga/1992/4", provs),
            {"the administration act": "ukpga/1992/5"},
        )

    def test_no_definitions_no_map(self):
        self.assertEqual(_build_title_map("ukpga/2012/5", [{"id": "s-1", "text": "Nothing here."}]), {})


class TestAmendmentSpans(unittest.TestCase):
    """Overseer item 5: <BlockAmendment> content (inserted/amended text)
    gets its own span bucket so references inside it are not counted as
    broken references in the revised statute."""

    def _spans(self, xml: str):
        el = etree.fromstring(xml)
        spans: list = []
        text = _collect_text(el, spans)
        return text, spans

    def test_inserted_reference_inside_span(self):
        text, spans = self._spans(
            "<Pblock>In consequence, in section 1 of the principal Act, "
            "after <BlockAmendment>section 1B(2)</BlockAmendment> insert "
            "the words 'and regulations'.</Pblock>"
        )
        self.assertEqual(len(spans), 1)
        start, end = spans[0]
        self.assertEqual(text[start:end], "section 1B(2)")
        # the mention "section 1B(2)" lies wholly inside the span
        pos = text.index("section 1B(2)")
        self.assertTrue(
            _inside_amendment_text(spans, pos, pos + len("section 1B(2)"))
        )

    def test_plain_reference_outside_span(self):
        text, spans = self._spans(
            "<Pblock>This Act amends <BlockAmendment>section 5</BlockAmendment> "
            "and section 124A of the Social Security Contributions and "
            "Benefits Act 1992.</Pblock>"
        )
        self.assertEqual(len(spans), 1)
        pos = text.index("section 124A")
        self.assertFalse(
            _inside_amendment_text(spans, pos, pos + len("section 124A"))
        )

    def test_offsets_exact_around_multiline_parts(self):
        # raw XML carries newlines/indentation inside the amendment; the
        # span must still match the whitespace-normalised text exactly
        text, spans = self._spans(
            "<Pblock>Alpha beta\n  <BlockAmendment>\n    gamma\n delta\n"
            "  </BlockAmendment> epsilon</Pblock>"
        )
        self.assertEqual(text, "Alpha beta gamma delta epsilon")
        self.assertEqual(len(spans), 1)
        start, end = spans[0]
        self.assertEqual(text[start:end], "gamma delta")

    def test_inline_amendment_also_counted(self):
        # ukpga/2012/5 section-52-2 style: quoted inserted text carries an
        # <InlineAmendment>, not a <BlockAmendment>
        text, spans = self._spans(
            '<Pblock>there is inserted <InlineAmendment>(and see '
            "section 1B(2))</InlineAmendment>.</Pblock>"
        )
        self.assertEqual(len(spans), 1)
        start, end = spans[0]
        self.assertEqual(text[start:end], "(and see section 1B(2))")

    def test_no_amendment_no_spans(self):
        text, spans = self._spans("<Pblock>Nothing amended here.</Pblock>")
        self.assertEqual(spans, [])
        self.assertEqual(text, "Nothing amended here.")


class TestDerivationsTable(unittest.TestCase):
    """Overseer item 6: only the two genuine tables of derivations match."""

    def test_id_marker(self):
        self.assertTrue(
            _is_derivations_table(
                {
                    "id": "schedule-10-crossheading-table-of-derivations",
                    "text": "TABLE OF DERIVATIONS ...",
                }
            )
        )

    def test_text_marker(self):
        self.assertTrue(
            _is_derivations_table(
                {"id": "schedule-14", "text": "TABLE OF DERIVATIONS Note: 1. ..."}
            )
        )

    def test_genuine_schedule_not_excluded(self):
        self.assertFalse(
            _is_derivations_table(
                {"id": "schedule-14", "text": "Transitional and transitory provisions ..."}
            )
        )


class TestTabularDedupe(unittest.TestCase):
    """parse.py: byte-identical repeated <Tabular> children must not repeat
    in the collected text; a later different table is kept."""

    def _pblock(self, xml: str):
        return etree.fromstring(xml)

    def test_duplicate_tabular_kept_once(self):
        el = self._pblock(
            "<Pblock>Intro <Tabular>a b c</Tabular>"
            "<Tabular>a b c</Tabular><Tabular>d e f</Tabular> Outro</Pblock>"
        )
        text = _collect_text(el)
        self.assertEqual(text.count("a b c"), 1)
        self.assertEqual(text.count("d e f"), 1)
        self.assertIn("Intro", text)
        self.assertIn("Outro", text)


if __name__ == "__main__":
    unittest.main()