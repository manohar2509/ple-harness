"""The requirements list: the clauses code finds in the documents, and the register compared with them."""

import asyncio
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import checks
import clauses
import intake
from stages.intake import Intake as Stage

CRITERIA = """[page 1]
EOR-X-01 Structural Design Criteria Rev 2
Contents
3.1 Loads .............................. 4
3.2 Deck ............................... 5
3.1 Loads. The roof live load shall be 20 psf minimum.
3.2 Deck. Side lap fasteners shall not be spaced over 36 in.
3.3 History. This paragraph tells a story without any figure or rule
4.0 kips largest displacement, Y 0.17 in
0.50 kip/ft on the y = 0 line
5-1.2
Embed plates
Embed plates shall have at least 2 in of edge distance. See BIG 1-200-01, paragraph 2-3.1.
Table 6-1: Fastener values, kips, maximum per foot
"""
RULE = """# 29 CFR 1926.451 - Scaffolds, general requirements

(a) Capacity. (1) Except as provided in
paragraphs (a)(2) and (g) of this section, each scaffold shall support
4 times the load.
(2) Direct connections to roofs shall resist 1.5 times the moment. A fact that
(b)(2) of this section repeats is not a new paragraph.
(b) Platform. (1)
Each platform shall be fully planked as follows:
(i) Each unit shall leave no more than 1 inch;
(ii) the last one shall be 14 inches.
(c) Criteria. The ratio shall not exceed 4 to 1.
"""
XML = """<?xml version="1.0"?><DIV8><HEAD>&#xA7; 1.5 Wage determinations.</HEAD><P>(a) <I>General.</I> (1) Rates shall be paid.</P>
<P>(2) They must be posted within 10 days.</P><P>(b) Limits. The laws under
&#xA7; 5.1 of this subtitle must be met.</P><P>(c) A rate shall hold for 180 days.</P><P>(d) No rate may lapse.</P></DIV8>"""
BIG = ("UNIFIED CRITERIA BIG 1-200-01\n" + "filler text without a number\n" * 2500
       + "2-3.1 Spacing. Supports shall be placed at not more than 5 ft on centers along the whole of the run.\n"
       + "2-9.9 Unrelated. Lavatories shall have hot water at 110 degrees at every fixture of the building at all times.\n"
       + "2-9.8 Fasteners. Side lap fasteners of the roof deck shall be tested at the rate that the diaphragm design states.\n")
# the forms of the federal code: marks that run on in the line of a heading, letters that look like numbers, appendices
CODE = """\u00a7 1926.754 Structural steel assembly.

(a) Stability shall be maintained at all times.

(e) Metal decking\u2014(1) Hoisting and placing of bundles. (i) Straps shall not be used for hoisting.

(ii) Loose items shall be secured within 1 hour.

(iii) Bundles shall land on framing.

(iv) At least 1 support shall be in place.

(v) Bundles shall be secured at the end of the shift.

(2) Roof holes shall be decked over.

(3) Covering roof openings. (i) Covers shall support 2 times the weight.

(h) Two rules. (1) The first shall hold for 1 day.

(2) The second shall hold for 2 days.

(i) A letter shall follow the letter before it.

(j) The next one shall follow it.

As \u00a7 1926.755(b) states in 1 place, and
\u00a7 1926.756(a) repeats, no section opens here.

Appendix A to Subpart R of Part 1926\u2014Guidelines

(a) Scope. The plan shall name at least 1 person.

(b) Classes. The soil is of class A where it reaches 1.5 tsf.

A.2.1 Tests shall be made within 1 day:

(a) By hand, at least 2 times.

\u00a7 434.402 Building envelope.

402.1 The wall shall reach R 13.

(a) A joint shall be sealed within 1 day.

402.1.2 The roof shall reach R 30.
"""
PAGES = """40 CFR Part 403 General rules
\u00a7 403.6
(a) Limits shall hold for 30 days.
\u00a7 403.7
Removal credits.
(a) Introduction\u2014(1) Definitions. For
the purpose of this section 2 terms shall be used:
\u00a7 403.7
(2) Credits shall not exceed 40 percent.
(b) Credits shall be renewed every 5 years.
(c) A POTW shall keep 3 copies.
"""


SPEC = """SECTION 31 20 00 EARTH MOVING
1.4 SUBMITTALS
A. Submit test reports within 5 days.
2.2 STRUCTURAL FILL
A. Gradation:
1. Maximum size: 3 inches.
2. Passing No. 200 sieve: not more than 12 percent.
a. Test every 500 cubic yards.
B.\tMoisture: within 2 percent of optimum.
3.4 COMPACTION
1. Lifts shall not exceed 8 inches.
2. Compact to 95 percent.
J. Smith checked 4 of these.
"""


class Listing(unittest.TestCase):

  def setUp(self):
    self.temp = tempfile.TemporaryDirectory()
    self.addCleanup(self.temp.cleanup)
    self.text = Path(self.temp.name, "text")
    self.out = [str(Path(self.temp.name, n)) for n in ("c.json", "c.tsv", "more.tsv")]

  def rows(self, files, task="Design the roof deck diaphragm.", left_out=()):
    for name, text in files.items():
      path = self.text / (name + ".txt")
      path.parent.mkdir(parents=True, exist_ok=True)
      path.write_text(text)
    done = subprocess.run([sys.executable, "-c", clauses.SCRIPT, str(self.text), *self.out, json.dumps(list(left_out)), task],
                          capture_output=True, text=True)
    self.assertEqual(done.returncode, 0, done.stderr)
    self.counts = json.loads(done.stdout)
    return json.loads(Path(self.out[0]).read_text())

  def ids(self, rows, why=None):
    return [r["clause"] for r in rows if why in (None, r["why"])]

  def test_the_name_of_a_document_is_no_clause(self):
    rows = self.rows({
        "admin/log.pdf": ("LOG-01 Transmittal Log\n1.1 Current issues shall be used:\nS-201 | Roof Framing Plan | Rev C 2026-06-19\n"
                          "SR-118 | Scan Report | 2026-08-14\n1.2 Older issues must not be used.\n"),
        "survey/SR-118_Scan_Report.pdf": "SR-118 Scan Report page 1\n6.1 The corner is plumb within 0.05 ft.\n6.2 The scan holds 8 targets.\n",
        "vendor/VD-03_Exchanger.pdf": "VD-03 EXCHANGER LIMITS\nDesign pressure 230 psig, maximum 250 psig for 1 hour.\n",
        "drawings/S-201_Roof_Framing_Plan_RevC.dxf": "SHEET S-201 REV C\n1. DECK IS 1-1/2 IN WIDE RIB.\n2. JOISTS AT 5 FT ON CENTRE.\nS-20 bolts shall be A325.\n",
        "spec/05 31 00.pdf": ("SECTION 05 31 00 STEEL DECK\n3.1 Side laps shall be fastened at 36 in at most, as\nSECTION 05 31 00 Page 4\n"
                              "Section 05 05 23 WELDING states.\n3.2 Welds shall be 5/8 in.\n"),
        "standards/BIG_1-200-01.pdf": BIG + "A-1 Best practice. Anchors of a roof deck diaphragm shall be tested once more at the end of the work.\n",
    })
    got = {(r["doc"].split("/")[1][:6], r["clause"]) for r in rows}
    self.assertEqual({("log.pd", "1.1"), ("log.pd", "1.2"), ("SR-118", "6.1"), ("SR-118", "6.2"), ("VD-03_", "VD-03"), ("S-201_", "1"),
                      ("S-201_", "2"), ("S-201_", "S-20"), ("05 31 ", "3.1"), ("05 31 ", "3.2")}, {g for g in got if g[0] != "BIG_1-"})
    self.assertIn(("BIG_1-", "A-1"), got)
    self.assertIn("as SECTION 05 31 00 Page 4 Section 05 05 23 WELDING states", next(r["text"] for r in rows if r["clause"] == "3.1"))

  def test_a_clause_is_not_taken_for_a_file_of_a_similar_name(self):
    files = {"geo/B-1.csv": "depth,soil\n1,clay\n", "geo/B-1.1.csv": "depth,soil\n1,clay\n",
             "geo/B-2.csv": "depth,soil\n1,sand\n", "geo/B-11.csv": "depth,soil\n1,sand\n", "geo/B-12.csv": "depth,soil\n1,silt\n",
             "spec/Site_Standard.pdf": "4.7 Bores: STD 3-550-01 Appendix B (cover, fill) governs the crossings and shall be followed.\n"
                                       "B-1.1 Crossings shall be kept 5 ft from trees.\nB-1 Core holes shall be grouted.\n"
                                       "B-2 | Boring Log | Clay to 10 ft\n",
             "ref/STD_3-550-01.pdf": BIG + "\nC-1\nFORMS.\nThe forms of this appendix shall be used for the record of each crossing made in the field.\n"
                                     "APPENDIX B BORES \nB-1 \nPIPE TYPE. \nProvide smooth pipe that is approved for bores and has a wall of at least 0.5 in.\n"
                                     "B-1.1 \nPipe Design. \nDo not exceed 30 percent fill of the pipe and install it with a minimum cover of 120 inches.\n"
                                     "B-1.2 \nSmall Pipes. \nDo not exceed 35 percent fill of the pipe and install it with a minimum cover of 48 inches.\n"}
    got = {(r["doc"][:8], r["clause"]): r["why"] for r in self.rows(files)}
    for clause in ("B-1", "B-1.1", "B-1.2"):  # an appendix that a paper cites as a whole
        self.assertEqual("cited", got.get(("ref/STD_", clause)), clause)
    self.assertNotEqual("cited", got.get(("ref/STD_", "C-1")))
    self.assertIn(("spec/Sit", "B-1.1"), got)  # mandatory shall clause is not dropped by geo/B-1.1.csv
    self.assertIn(("spec/Sit", "B-1"), got)    # mandatory shall clause is not dropped by geo/B-1.csv
    self.assertNotIn(("spec/Sit", "B-2"), got)  # sheet/log title line matching geo/B-2.csv is still dropped

  def test_a_lettered_number_alone_on_its_line(self):
    files = {"in/Review_Letter.pdf": "Review comments\nG-2\nShow the contours at 1-foot interval at least 50 feet beyond the boundary.\n"
                                     "G-3\nState the required volume.\nG-4\nSee the plan.\nA-7\nLTG-1B\n",
             "dwg/A-501.pdf": "NOTES\n1. Laps shall be 3 in.\nREVISION 3\nA-501\nDETAIL 1 - WALL TO MAT JOINT (POSITIVE SIDE MEMBRANE) AT 3 IN\n",
             "dwg/P-1.dxf": "DXF drawing\nB-15\nLIGHTING PANEL ON THE NORTH WALL OF ROOM 12\n1. Panels shall be 6 ft from the door.\n"}
    got = {(r["doc"][:6], r["clause"]) for r in self.rows(files)}
    self.assertLessEqual({("in/Rev", "G-2"), ("in/Rev", "G-3"), ("dwg/A-", "DETAIL 1")}, got)
    self.assertFalse({("in/Rev", "A-7"), ("dwg/A-", "A-501"), ("dwg/P-", "B-15")} & got, got)

  def test_a_wrapped_sentence_opens_no_clause(self):
    rows = self.rows({"criteria/E-01.pdf": (
        "2.1 Spare capacity. Do not add the spare capacity to the demand load calculation specified in UFC\n"
        "3-501-01. The overall calculation already holds the 15% allowance that is required by\n"
        "paragraph 3-2.7 of that document. It is listed among these:\n\u2022\n1-200-02, Sustainable Buildings\n"
        "2.2 Field work. The six probe locations were advanced to a depth of 60 inches on 14-16 April\n"
        "2026. The moisture content at all six locations shall be reported, and the thermal resistivity is\n"
        "0.60 K.m/W at most.\n"
        "3 Strength tables\n"
        "3.1 Tables 3-1 to 3-4 give the shear strength, which must be divided by 2.0.\n"
        "3.2 Concrete of the pads and of the walls shall reach a minimum of 4000 PSI\n"
        "3.3 Reinforcing shall be grade 60, and the contractor shall do the following,\n"
        "(a) submit the mill certificates within 5 days,\n"
        "(b) tag every bundle with its heat number, at most 1 per tag.\n"
        "3.4 The change of the paragraph above applies to all 4 of the buildings on the site. /3/\n"
        "3-5 Anchors shall be 3/4 in.\n")})
    self.assertEqual(["2.1", "2.2", "3.1", "3.2", "3.3", "3.3(a)", "3.3(b)", "3.4", "3-5"], self.ids(rows))
    self.assertIn("specified in UFC 3-501-01. The overall calculation", rows[0]["text"])
    rows = self.rows({"criteria/E-02.pdf": (
        "6. Anchorage. The roof diaphragm shall be tied across its depth in accordance with ASCE/SEI 7-22\n"
        "Section 12.11.2.2.1. The panels span 28 ft and the ratio shall not exceed 2.5 to 1, a limit that\n"
        "Section 1705 of the building code repeats.\n"
        "7. Weights. The parapet shall be counted.\nTable 7-1 Unit weights, 100 psf at most\n")})
    self.assertEqual(["6.", "7.", "Table 7-1"], [c if c[0] == "T" else c + "." for c in self.ids(rows) if c[0] in "67TS"][-3:])
    self.assertIn("2.5 to 1", next(r["text"] for r in rows if r["clause"] == "6"))

  def test_project_clauses_without_contents_quantities_or_stories(self):
    rows = self.rows({"criteria/EOR-X-01.pdf": CRITERIA})
    self.assertEqual(self.ids(rows), ["3.1", "3.2", "5-1.2", "Table 6-1"])
    self.assertIn("20 psf minimum", rows[0]["text"])
    self.assertIn("2 in of edge distance", rows[2]["text"])

  def test_the_items_of_a_specification_carry_the_number_of_their_article(self):
    rows = self.rows({"specs/312000.docx": SPEC})
    self.assertEqual([c for c in self.ids(rows) if c[0] in "123"],
                     ["1.4.A", "2.2.A.1", "2.2.A.2", "2.2.A.2.a", "2.2.B", "3.4(1)", "3.4(2)"])
    self.assertEqual(Path(self.out[1]).read_text().count("specs/312000.docx"), 1)  # once, above its clauses

  def test_a_regulation_is_numbered_as_it_is_cited(self):
    rows = {r["clause"]: r["text"] for r in self.rows({"rules/29_CFR_1926_451.md": RULE})}
    self.assertIn("4 times the load", rows["1926.451(a)(1)"])
    self.assertIn("1.5 times the moment", rows["1926.451(a)(2)"])
    self.assertIn("fully planked", rows["1926.451(b)(1)"])
    self.assertIn("no more than 1 inch", rows["1926.451(b)(1)(i)"])
    self.assertIn("14 inches", rows["1926.451(b)(1)(ii)"])
    self.assertIn("4 to 1", rows["1926.451(c)"])
    self.assertNotIn("1926.451(b)(2)", rows)  # a wrapped sentence, not a paragraph

  def test_the_forms_of_the_federal_code(self):
    ids = self.ids(self.rows({"rules/29_CFR_1926_Subpart_R.xml": CODE}))
    self.assertEqual(ids, [
        "1926.754(a)", "1926.754(e)", "1926.754(e)(1)", "1926.754(e)(1)(i)", "1926.754(e)(1)(ii)", "1926.754(e)(1)(iii)",
        "1926.754(e)(1)(iv)", "1926.754(e)(1)(v)", "1926.754(e)(2)", "1926.754(e)(3)", "1926.754(e)(3)(i)", "1926.754(h)",
        "1926.754(h)(1)", "1926.754(h)(2)", "1926.754(i)", "1926.754(j)", "Appendix A(a)", "Appendix A(b)", "A.2.1", "A.2.1(a)",
        "402.1", "402.1(a)", "402.1.2"])

  def test_a_printed_page_of_the_federal_code(self):
    ids = self.ids(self.rows({"rules/40_CFR_403.pdf": PAGES}))  # the title of a section below its number, the head of a page
    self.assertEqual(ids, ["403.6(a)", "403.7(a)", "403.7(a)(1)", "403.7(a)(2)", "403.7(b)", "403.7(c)"])

  def test_a_paragraph_of_a_regulation_that_a_paper_cites(self):
    rows = self.rows({"rules/Steel_Erection_eCFR.xml": CODE + "\u00a7 1926.760 Fall protection.\n\n" + "Words without a rule.\n" * 4000,
                      "criteria/C-1.pdf": "3.1 Covers shall meet 29 CFR 1926.754(e)(3) and be marked.\n"})
    self.assertEqual(self.ids(rows, "cited"), ["1926.754(e)(3)", "1926.754(e)(3)(i)"])

  def test_the_section_sign_written_as_an_entity(self):
    rows = {r["clause"]: r["text"] for r in self.rows({"eCFR_Part1.xml": XML})}
    self.assertIn("within 10 days", rows["1.5(a)(2)"])
    self.assertIn("180 days", rows["1.5(c)"])
    self.assertFalse([c for c in rows if c.startswith("5.1")])

  def test_long_standards_give_what_is_cited_and_what_is_closest(self):
    rows = self.rows({"criteria/EOR-X-01.pdf": CRITERIA, "std/BIG_1-200-01.pdf": BIG})
    self.assertEqual(self.ids(rows, "cited"), ["2-3.1"])
    self.assertEqual(self.ids(rows, "words")[0], "2-9.8")  # the deck, before the lavatories
    self.assertEqual(self.counts, {"project": 4, "cited": 1, "words": 2})
    self.assertIn("2-3.1", Path(self.out[1]).read_text())
    self.assertNotIn("2-9.8", Path(self.out[1]).read_text())
    self.assertIn("2-9.8", Path(self.out[2]).read_text())

  def test_a_table_that_a_paper_cites_by_a_short_number_is_listed(self):
    standard = BIG + ("Table E-1 Minimum live loads. A roof shall be designed for a live load of at least 20 psf.\n"
                      "Table E-2 Wheel loads. A garage floor shall be designed for at least 3000 lb.\n"
                      "E-1 Scope. This appendix shall be used for each floor.\n2.13 Freight. An allowance shall be 13 percent.\n")
    paper = ("EOR-X-01 Criteria\n1.3 Roof live loads shall be taken from BIG 1-200-01 Table E-1, not from the code.\n"
             "1.4 Anchors shall be tested to BIG 1-200-01 paragraph 2-3.1, at 2.13 times the load.\n")
    rows = {r["clause"]: r for r in self.rows({"criteria/EOR-X-01.pdf": paper, "std/BIG_1-200-01.pdf": standard})}
    self.assertEqual("cited", rows["Table E-1"]["why"])
    self.assertEqual({"Table E-1", "2-3.1"}, {c for c, r in rows.items() if r.get("named")})  # not the amount, nor paragraph E-1
    self.assertNotEqual("cited", rows.get("Table E-2", {}).get("why"))

  def test_a_table_and_a_paragraph_of_one_number_are_cited_each_by_its_own_name(self):
    standard = BIG + ("4-1 Piers. A pier shall be at least 24 in wide.\nTable 4-1 Pier loads. A pier shall be designed for at least 90 kip.\n"
                      "Figure 4-1 Pier layout. Piers shall be placed at 30 ft at most.\n")
    for words, named in (("paragraph 4-1", {"4-1"}), ("Table 4-1", {"Table 4-1"}), ("Fig. 4-1", {"Figure 4-1"})):
      rows = self.rows({"criteria/EOR-X-01.pdf": f"EOR-X-01 Criteria\n1.3 Piers shall meet BIG 1-200-01 {words} in full.\n", "std/BIG_1-200-01.pdf": standard})
      self.assertEqual(named, {r["clause"] for r in rows if r.get("named")}, words)

  def test_a_method_among_rules_counts_without_a_figure(self):
    method = "9.6 Recovery. The unit shear of an element is Ghat times the engineering strain at the centre of that element.\n"
    criteria = "EOR-X-02 Criteria\n" + "".join(f"9.{n} Limit. The deck shall carry {n} psf.\n" for n in (1, 2, 3, 4, 5, 7, 8, 9)) + method
    letters = "LOG-9 Letters\n" + "".join(f"1.{n} Letter. The office thanked the owner for the kind words about the site visit.\n" for n in range(1, 9))
    rows = {(r["doc"][:5], r["clause"]) for r in self.rows({"a/crit.pdf": criteria, "b/log.pdf": letters + "1.9 The bond shall be 5 percent.\n"})}
    self.assertIn(("a/cri", "9.6"), rows)
    self.assertEqual({("b/log", "1.9")}, {r for r in rows if r[0] == "b/log"})  # a paper that is mostly talk gives its rule alone

  def test_old_editions_templates_the_task_and_other_projects_are_left_out(self):
    rows = self.rows({"archive/EOR-X-01_Rev1.pdf": CRITERIA, "EOR-X-01_SUPERSEDED.pdf": CRITERIA, "templates/r.md": CRITERIA,
                      "task.md": CRITERIA, "projects/other/spec.pdf": CRITERIA}, left_out=["projects/other/spec.pdf"])
    self.assertEqual(rows, [])

  def test_notes_of_drawings_and_property_sets_of_models(self):
    drawing = ("DXF drawing, units feet, from 0, 0 to 9, 9\nText on the drawing, by layer, with its place (at x, y):\n[layer A-ANNO]\n"
               "NOTE 1: AS-BUILT EXTENTS. THE YARD WAS ADDED BY REVISION B.  (at -55, 206)\n3  (at 1, 2)\nROOF PLAN  (at 5, 5)\n"
               "[layer A-EQPM]\nRTU-1  (at 9, 9)\nShapes, by layer:\n[layer A-WALL]\nline 0, 0 to 0, 9\n")
    model = ("IFC model with 2 wall\nPset_Panel | IFCWALL S01 | PanelMark = S01; TopElevationMm = 9448.80\n"
             "Pset_Panel | IFCWALL S02 | PanelMark = S02; TopElevationMm = 10972.80\n")
    rows = self.rows({"dwg/A-101_Roof_Plan.dxf": drawing, "model/Building.ifc": model,
                      "letters/L-1.md": "1. A remark without a figure or a rule of any kind\n"})
    self.assertEqual(sorted(self.ids(rows)), ["NOTE 1", "Pset_Panel"])
    self.assertNotIn("RTU", next(r["text"] for r in rows if r["clause"] == "NOTE 1"))  # a note ends with its layer
    self.assertIn("TopElevationMm = 9448.80", next(r["text"] for r in rows if r["clause"] == "Pset_Panel"))

  def test_when_it_applies(self):
    for text in ("6. `constraint_register.csv`: every requirement you applied", "File a compliance matrix.",
                 "- `register.csv` -- every requirement in the manual, the document and clause", "| `Register` | `req_id` |",
                 "**Register** - the requirements you applied"):
      self.assertTrue(clauses.applies(text), text)
    for text in ("Item 054 on the verification register closes on 07/20/2026.", "Route the services.", "", None):
      self.assertFalse(clauses.applies(text), text)

  def test_the_note(self):
    self.assertEqual(clauses.note({"project": 0, "cited": 0, "words": 0}), "")  # a short list is shown
    note = clauses.note({"project": 40, "cited": 3, "words": 200})
    self.assertIn(clauses.LIST_PATH, note)
    self.assertIn("200 clauses of the long standards", note)
    self.assertNotIn(clauses.MORE_PATH, clauses.note({"project": 40, "cited": 0, "words": 0}))

  def test_scientific_notation_measurements_dates_and_units(self):
    text = (
        "3.1 Steel shall be ASTM A36.\n"
        "1.0E-5 per deg F thermal expansion.\n"
        "1.0E+3 cycles allowed.\n"
        "2.5e-4 strain limit.\n"
        "10.0m minimum setback.\n"
        "2.5x safety factor.\n"
        "3.2A fuse rating.\n"
        "1.25D bend radius.\n"
        "2026-08-04 | DT-880417 transmittal record.\n"
        "08/04/2026 | DT-880418 record.\n"
        "12.5 kPa wind uplift.\n"
        "5.0 Ω grounding resistance.\n"
        "15.0 A AC circuit breaker.\n"
        "3.1a. Sub-clause shall be met.\n"
        "3.2 A valve shall be provided.\n"
        "3.3 in accordance with NFPA 70.\n"
        "3.4 min clear cover shall be 3 in.\n"
        "3.5 20 ft\n"
        "3.6 300 mm\n"
        "3.7 15 kV\n"
        "100.1 Article shall apply.\n"
        "A. General item shall comply.\n"
        "D. Jumped letter shall comply.\n"
        "1. Numbered item shall comply.\n"
        "i. Roman one shall comply.\n"
        "ii. Roman two shall comply.\n"
        "iii. Roman three shall comply.\n"
        "iv. Roman four shall comply.\n"
        "A.3 Valves shall be bronze.\n"
        "1. Valve body shall be rated 150 psi.\n"
    )
    rows = self.rows({"spec/design.pdf": text})
    got = self.ids(rows)
    for bad in ("1.0E", "1.0E-5", "1.0E+3", "2.5e", "2.5e-4", "10.0m", "2.5x", "3.2A", "1.25D",
                "2026-08-04", "08/04/2026", "12.5", "5.0", "15.0", "100.1(1)", "A.3(1)"):
      self.assertNotIn(bad, got, got)
    for good in ("3.1", "3.1a", "3.2", "3.3", "3.4", "3.5", "3.6", "3.7",
                 "100.1", "100.1.A", "100.1.D", "100.1.D.1",
                 "100.1.D.1.i", "100.1.D.1.ii", "100.1.D.1.iii", "100.1.D.1.iv", "A.3", "1"):
      self.assertIn(good, got, got)

  def test_prohibitions_noise_skip_acronyms_note_and_dedup(self):
    text = (
        "4.1 Scope. See clause 4.2.\n"
        "4.2 Grounding. Conductors may not be shared; bonding is forbidden to skip.\n"
        "4.2 Grounding. Conductors may not be shared; bonding is forbidden to skip. Provide dedicated watertight fire-rated seal and verify clearance.\n"
        "4.3 Revision log dated 2026-06-14 by J. Doe.\n"
        "4.4 Title Page\n"
        "4.5 CUI Cover Page\n"
        "4.6 DEFINITIONS\n"
        "4.7 Example: 3 bolts spaced at 6 in.\n"
        "4.8 Invoice #44821 dated 2026-06-14\n"
        "4.9 Structural steel must follow OSHA\n"
        "4.10 Air duct layout shall serve HVAC\n"
        "Note 1: Supports shall be braced at 5 ft\n"
        "4.11 Wall panels shall be isolated and protected with nominal spacing\n"
        "Note 2: Verify anchor torque\n"
    )
    rows = self.rows({"task-order-04.pdf": text, "instruction-sheet.pdf": "1.1 Never omit bracing.\n"})
    by_doc = {(r["doc"], r["clause"]): r["text"] for r in rows}
    self.assertIn(("task-order-04.pdf", "4.2"), by_doc)
    self.assertIn("watertight fire-rated", by_doc[("task-order-04.pdf", "4.2")])  # fullest occurrence kept
    self.assertIn(("task-order-04.pdf", "4.9"), by_doc)
    self.assertIn(("task-order-04.pdf", "4.10"), by_doc)
    self.assertIn(("task-order-04.pdf", "Note 1"), by_doc)
    self.assertIn(("task-order-04.pdf", "Note 2"), by_doc)
    self.assertIn(("instruction-sheet.pdf", "1.1"), by_doc)
    for noise_id in ("4.3", "4.4", "4.5", "4.6", "4.7", "4.8"):
      self.assertNotIn(("task-order-04.pdf", noise_id), by_doc)

  def test_cfr_lookahead_five_levels_inline_digits_duplicates_and_short_sections(self):
    text = (
        "§ 1926.501 Duty to have fall protection.\n"
        "(h) Fire watches shall be stationed.\n"
        "(1) Requirements shall apply:\n"
        "(i) First watch rule shall hold for 1 hr.\n"
        "(A) Sub A rule shall hold for 30 min.\n"
        "(B) Sub B rule shall hold for 60 min.\n"
        "(ii) Second watch rule shall hold for 2 hr.\n"
        "(i) Duplicate shall stay level 2 or 0 without nesting.\n"
        "(j) Next letter rule shall hold for 3 hr.\n"
        "§ 1926.502 Systems criteria.\n"
        "(a) General. (1) Guardrails shall hold 200 lb. (2) Toeboards shall be 3.5 in.\n"
        "(i) Deeply nested:\n"
        "(A) Branch A.\n"
        "(1) 20 psf minimum.\n\n"
        "(2) 42 in height.\n"
    )
    ids = self.ids(self.rows({"rules/29_CFR_1926_501.txt": text}))
    self.assertIn("1926.501(h)(1)(i)", ids)
    self.assertIn("1926.501(h)(1)(i)(A)", ids)
    self.assertIn("1926.501(h)(1)(i)(B)", ids)
    self.assertIn("1926.501(h)(1)(ii)", ids)
    self.assertIn("1926.502(a)(2)", ids)
    self.assertIn("1926.502(a)(2)(i)(A)(1)", ids)
    self.assertIn("1926.502(a)(2)(i)(A)(2)", ids)
    self.assertFalse(any("(i)(i)" in i or "(i)(ii)" in i for i in ids), ids)
    short = "§ 1910.28 Duty.\n(a) Employees shall be protected at 4 ft.\n(b) Covers shall hold 2 times load.\n"
    short_ids = [i for i in self.ids(self.rows({"rules/29_CFR_1910_28.txt": short})) if i.startswith("1910.28")]
    self.assertEqual(short_ids, ["1910.28(a)", "1910.28(b)"])

  def test_long_spec_vs_ref_citations_xref_ifc_and_truncation(self):
    big_spec = "PROJECT SPECIFICATION\n" + "\n".join(
        f"{i}.1 Clause. The assembly shall provide {i} mm clearance and must comply with ratings." for i in range(1, 900))
    self.assertGreater(len(big_spec), 60000)
    self.assertLess(len(big_spec), 150000)
    nfpa = ("NFPA 70 National Electrical Code\n" + "filler text without a number\n" * 2500
            + "250.4 Grounding. Equipment shall be bonded per Section 250.52 and protected.\n"
            + "250.52 Electrodes. Ground rods shall be at least 8 ft long.\n"
            + "110.14.1.2 Grandchild. Terminals shall be rated for 480V and 1/0 AWG conductors.\n"
            + "Table B-1 Grounding table for 120V circuits, minimum 12 in cover.\n"
            + "310.12 Long clause.\n" + ("Must verify spacing and clearance across the entire run.\n" * 45) + "EXCEPT as noted: 45 min max.\n")
    ibc = "IBC\n" + "filler text without a number\n" * 2500 + "1607.1 Loads. Live load shall be 50 psf minimum.\n"
    project_note = ("2.1 Power. See Section 250.4 of NFPA 70 and Appendix B of NFPA 70. "
                    "Also check 110.14 of NFPA 70 and 1607.1 of 2024 IBC. Need 480V 1/0 kV.\n")
    ifc_lines = ["IFC model with 35 sets"] + [f"Pset{i} | IFCWALL W{i} | Val = {i}" for i in range(1, 36)]
    ifc_lines.append("Pset1 | IFCWALL W99 | Val = 99")
    rows = self.rows({
        "specs/Project_Manual.pdf": big_spec,
        "criteria/E-1.pdf": project_note,
        "ref/NFPA_70.pdf": nfpa,
        "ref/2024_IBC_Code.pdf": ibc,
        "model/Site.ifc": "\n".join(ifc_lines),
    }, task="Check 480V 1/0 kV grounding.")
    by_pair = {(r["doc"], r["clause"]): r for r in rows}
    self.assertEqual(by_pair[("specs/Project_Manual.pdf", "1.1")]["why"], "project")
    self.assertEqual(by_pair[("ref/NFPA_70.pdf", "250.4")]["why"], "cited")
    self.assertEqual(by_pair[("ref/NFPA_70.pdf", "250.52")]["why"], "cited")  # chased xref
    self.assertEqual(by_pair[("ref/NFPA_70.pdf", "110.14.1.2")]["why"], "cited")  # grandchild <= 2
    self.assertEqual(by_pair[("ref/NFPA_70.pdf", "Table B-1")]["why"], "cited")  # Appendix B table
    self.assertEqual(by_pair[("ref/2024_IBC_Code.pdf", "1607.1")]["why"], "cited")  # year-prefixed filename
    self.assertIn("EXCEPT as noted: 45 min max.", by_pair[("ref/NFPA_70.pdf", "310.12")]["text"])
    self.assertIn("[cut]", Path(self.out[2]).read_text())
    self.assertIn(("model/Site.ifc", "Pset35"), by_pair)  # >30 sets, no _ required
    self.assertIn("Val = 99", by_pair[("model/Site.ifc", "Pset1")]["text"])  # distinct values kept

  def test_wants_register_tightened_and_expanded(self):
    for yes in ("Deliver output/basis_of_design.md", "Submit a verification checklist.",
                "Produce a compliance checklist", "Provide a regulatory matrix",
                "Build a requirements tracker", "Include a code review checklist",
                "Submit a code table of all limits.", "Deliver code_table.csv"):
      self.assertTrue(clauses.applies(yes), yes)
    for no in ("Per the code table in Section 4, check the beam.",
               "Look up values in the criteria table before sizing.",
               "An entry in the compliance log mentions Tuesday."):
      self.assertFalse(clauses.applies(no), no)


class Styles(unittest.TestCase):
  """A bare "(A)" or "(1)" is numbered under the heading it stands below."""

  setUp, rows = Listing.setUp, Listing.rows

  def ids(self, text):
    return {r["clause"] for r in self.rows({"project/spec.txt": text})}

  def test_electrical_code_style(self):
    found = self.ids("210.19 Conductors - Minimum Ampacity\n(A) Branch circuits shall not be less than 10 AWG.\n"
                     "(1) General conductors shall carry at least 125 percent.\n(a) Where derated, the load shall not exceed 80 percent.\n"
                     "(2) Range circuits shall be at least 40 amperes.\n250.122 Size of Grounding Conductors\n"
                     "(A) General conductors shall not be smaller than shown.\n")
    self.assertTrue({"210.19(A)", "210.19(A)(1)", "210.19(A)(1)(a)", "210.19(A)(2)", "250.122(A)"} <= found, found)

  def test_eurocode_style(self):
    found = self.ids("6.2.5 Bending moment\n(1) The design value shall not exceed the resistance.\n"
                     "(2) The resistance shall be at least the moment.\n(3) Fastener holes may be ignored below 10 percent.\n"
                     "6.2.6 Shear\n(1) The shear force shall not exceed the resistance.\n")
    self.assertTrue({"6.2.5(1)", "6.2.5(2)", "6.2.5(3)", "6.2.6(1)"} <= found, found)


class Register(unittest.TestCase):
  """The finish check: a delivered register against the list."""

  TASK = "Deliver `output/constraint_register.csv`: every requirement you applied, with its document and clause."

  def findings(self, register, task=TASK, more=None, seen=""):
    with tempfile.TemporaryDirectory() as d:
      ws, text = Path(d, "ws"), Path(d, "text")
      for name, body in {"criteria/EOR-X-01_Design_Criteria.pdf": CRITERIA, "rules/29_CFR_1926_451.md": RULE, **(more or {})}.items():
        for base, data in ((ws / name, "x"), (text / (name + ".txt"), body)):
          base.parent.mkdir(parents=True, exist_ok=True)
          base.write_text(data)
          os.utime(base, (1, 1))
      paths = [str(Path(d, n)) for n in ("c.json", "c.tsv", "more.tsv")]
      subprocess.run([sys.executable, "-c", clauses.SCRIPT, str(text), *paths, "[]", task], check=True, capture_output=True)
      mark = Path(d, "start")
      mark.touch()
      os.utime(mark, (time.time() - 60,) * 2)
      (ws / "output").mkdir()
      (ws / "output/constraint_register.csv").write_text(register)
      command = checks.command(str(ws), str(mark), task, True, "", True, kept=bool(seen)).replace("> " + checks.REPORT_PATH, "")
      command = command.replace("/tmp/ple_work/register_rows.json", seen)
      command = (command.replace("/tmp/ple_work/text", str(text)).replace("/tmp/ple_work/clauses.json", paths[0])
                 .replace("/tmp/ple_work/clauses_open.tsv", str(Path(d, "open.tsv"))))
      done = subprocess.run(["bash", "-c", command], capture_output=True, text=True)
      self.open = Path(d, "open.tsv").read_text() if Path(d, "open.tsv").exists() else ""
      return json.loads(done.stdout.strip().splitlines()[-1])

  HEAD = "id,document,clause,requirement,value\n"

  def test_clauses_without_a_row_are_named_and_listed(self):
    found = self.findings(self.HEAD + "1,EOR-X-01 Design Criteria Rev 2 (EOR-X-01_Design_Criteria.pdf),Section 3.1,roof live load,20\n")
    note = next(f for f in found if "have no row, though" in f)
    self.assertIn("3 clauses that set a requirement have no row", note)
    self.assertIn("(3 in EOR-X-01_Design_Criteria.pdf)", note)
    self.assertIn("correct extra rows cost nothing", note)
    self.assertIn("\t3.2\tDeck. Side lap", self.open)
    self.assertIn("5-1.2", self.open)
    self.assertNotIn("3.1\tLoads", self.open)  # it has its row
    self.assertNotIn("1926.451", self.open)  # the register does not cite that document: another note names it
    self.assertFalse([f for f in found if "file name alone" in f])

  def test_the_whole_list_goes_out_until_the_register_has_grown_from_it(self):
    rows = [f"{n},EOR-X-01 Design Criteria Rev 2 (EOR-X-01_Design_Criteria.pdf),{c},rule,{v}\n" for n, (c, v) in enumerate((("3.1", 20), ("3.2", 36)))]
    with tempfile.TemporaryDirectory() as d:
      seen = str(Path(d, "seen.json"))
      whole = [any("one by one, and give a row to every clause" in f for f in self.findings(self.HEAD + "".join(rows[:n]), seen=seen)) for n in (1, 1, 2, 2)]
      self.assertEqual([True, True, False, False], whole)
      near = next(f for f in self.findings(self.HEAD + "".join(rows), seen=seen) if "stand closest to your work" in f)
    self.assertIn("5-1.2", near)
    self.assertNotIn(" 3.2 ", near)

  GUIDE = "".join(f"{n}\n{t}\n\n" for n, t in (
      ("4-1", "AREA COST FACTORS. Area cost factors adjust national average unit costs and shall not be applied to an estimate with local prices."),
      ("4-2", "ESCALATION. The estimate shall be escalated to the midpoint of construction."),
      ("7-1.1", "Locations. Underground distribution shall be provided where the distribution is already underground."),
      ("7-1.2", "Conductor type. Aluminum conductors shall be used where the load allows."),
      ("7-1.3", "Buildings. Primary lines shall not be routed under buildings."),
      ("7-1.4", "Marking. Detectable tape shall be installed above each duct bank."),
      ("9-1.1", "Lighting poles. Poles shall be at least 30 ft high and at most 5 ft from the curb."),
      ("9-1.2", "Lighting level. The level shall be at least 2 foot candles.")))

  def guide(self, *clauses):
    rows = "".join(f"{n},UFC-9 Guide (UFC-9_Guide.pdf),{c},{r},{v}\n" for n, (c, r, v) in enumerate(clauses))
    return self.findings(self.HEAD + rows, more={"criteria/UFC-9_Guide.pdf": self.GUIDE})

  def test_the_clauses_beside_those_with_a_row_are_named_first(self):
    note = next(f for f in self.guide(("7-1.3", "routes", "none under buildings"), ("7-1.4", "tape", "1 per bank")) if "have no row, though" in f)
    order = [note.find(f" {c} ") for c in ("7-1.1", "7-1.2", "9-1.1", "9-1.2")]
    self.assertNotIn(-1, order)
    self.assertLess(max(order[:2]), min(order[2:]))  # before the lighting, which has values but no row beside it
    self.assertIn("UFC-9_Guide.pdf: 7-1.1 Locations. Underground distribution shall be provided where the; ", note)  # number and first words
    self.assertEqual([l.split("\t")[1] for l in self.open.splitlines()[1:3]], ["7-1.1", "7-1.2"])  # the file has the same order
    self.assertIn("Go through them one by one", note)

  def test_a_clause_that_the_papers_cite_by_its_number_comes_before_its_neighbours(self):
    paper = "OBD-7 Basis\n1.1 The lighting shall meet UFC 9-100-01 paragraph 9-1.2 and nothing else of that guide.\n"
    guide = self.GUIDE + "Background of the guide, for information.\n" * 9000  # a long standard
    rows = "1,UFC 9-100-01 Guide (UFC_9-100-01_Guide.pdf),7-1.3,routes,none\n2,OBD-7 Basis (OBD-7_Basis.pdf),1.1,lighting,2\n"
    self.findings(self.HEAD + rows, more={"criteria/UFC_9-100-01_Guide.pdf": guide, "criteria/OBD-7_Basis.pdf": paper})
    self.assertEqual("9-1.2", self.open.splitlines()[1].split("\t")[1])

  def test_a_row_on_a_whole_chapter_is_told_the_clause(self):
    row = "unit costs adjusted by area cost factors; not applied to local prices"
    found = self.guide(("Chapter 4 (area cost factors)", row, "none"), ("7-1.3", "routes", "none under buildings"))
    note = next(f for f in found if "cite a whole chapter" in f)
    self.assertIn("UFC-9_Guide.pdf 'Chapter 4 (area cost factors)' (4-1 AREA COST FACTORS.", note)
    self.assertNotIn("7-1.3", note)
    order = next(f for f in found if "have no row, though" in f)
    self.assertLess(order.find(" 4-1 "), order.find(" 9-1.1 "))  # and what stands in that chapter is close to the work
    for clause in ("4-1", "Section 7-1", "Appendix C"):  # a clause, a part of a chapter, a place the list does not know
      self.assertFalse([f for f in self.guide((clause, row, "none")) if "cite a whole chapter" in f], clause)

  def test_a_long_list_names_a_hundred_clauses_and_after_the_rows_have_grown_forty(self):
    long = "".join(f"{n}.{k}\nRule {n} of part {k}. The part shall be made as the drawing shows.\n\n" for n in range(2, 32) for k in range(1, 6))
    head = self.HEAD + "1,EL-9 Guide (EL-9_Guide.pdf),2.1,rule,as shown\n"
    with tempfile.TemporaryDirectory() as d:
      seen, more = str(Path(d, "seen.json")), {"criteria/EL-9_Guide.pdf": long}
      first = next(f for f in self.findings(head, more=more, seen=seen) if "have no row, though" in f)
      after = next(f for f in self.findings(head + "2,EL-9 Guide (EL-9_Guide.pdf),2.2,rule,as shown\n", more=more, seen=seen) if "stand closest to your work" in f)
    self.assertEqual((first.count("Rule "), after.count("Rule ")), (100, 40))
    self.assertIn("Go through the first 100, named here, one by one", first)
    self.assertLess(first.find(" 2.2 "), first.find(" 3.1 "))
    self.assertLess(len(first), 9000)

  def test_a_row_on_a_part_stands_for_its_parent_but_not_the_other_way_round(self):
    rows = [f"{n},29 CFR 1926.451 Scaffolds (29_CFR_1926_451.md),{c},rule,4\n" for n, c in enumerate(("(a)(1)", "1926.451(b)(1)(i)"))]
    self.findings(self.HEAD + "".join(rows))
    self.assertNotIn("1926.451(a)(1)", self.open)
    self.assertNotIn("1926.451(b)(1)\t", self.open)
    self.assertIn("1926.451(b)(1)(ii)", self.open)

  def test_the_ways_to_write_the_number_of_a_clause(self):
    script = checks.SCRIPT if hasattr(checks, "SCRIPT") else Path(checks.__file__).read_text()
    names = {"re": re}
    exec(script[script.index("CLAUSE_ID = re.compile("):script.index("def cited_paths(cell):")], names)
    for text, ids in {"Section 3-2.1(a), Table 5-2": {"3.2.1.a", "5.2"}, "Art. 2.2.A.1": {"2.2.a.1"}, "3.4.B, 3.4.C": {"3.4.b", "3.4.c"},
                      "3.2(1)": {"3.2.1"}, "4.1.2 (b)": {"4.1.2.b"}, "(a)(2)": {".a.2"}, "2.1.1.a.": {"2.1.1.a"}}.items():
      self.assertEqual(names["clause_ids"](text), ids, text)

  def test_a_note_and_a_table_of_one_number_are_two_clauses(self):
    more = {"buy/V-7_Vendor_Catalogue.pdf": "V-7 Vendor Catalogue\nNote 1 Plates shall be braced at 5 ft.\n"
                                            "Table 1 Sections, allowable tension, maximum 33.8 kips\n",
            "model/Building.ifc": "IFC model with 1 wall\nPset_Panel | IFCWALL S01 | TopElevationMm = 9448.80\nPset_Door | IFCDOOR D1 | Width = 900\n"}
    found = self.findings(self.HEAD + "1,V-7 Vendor Catalogue (V-7_Vendor_Catalogue.pdf),Note 1,bracing,5\n"
                          "2,Building model (Building.ifc),Pset_Panel,top of panel,qualitative\n", more=more)
    self.assertIn("\tTable 1\t", self.open)
    self.assertNotIn("\tNote 1\t", self.open)
    self.assertIn("\tPset_Door\t", self.open)
    self.assertNotIn("Pset_Panel", self.open)
    self.assertTrue(any("row 3: no value, though it cites Building.ifc" in f for f in found), found)

  def test_a_thousands_comma_in_any_cell_is_named(self):
    row = "1,EOR-X-01 Design Criteria (EOR-X-01_Design_Criteria.pdf),3.1,%s,310000\n"
    fault = next(f for f in self.findings(self.HEAD + row % '"cost capped at $310,000"') if "thousands comma" in f)
    self.assertIn("1 row(s) write a number with a thousands comma (row 2 '310,000')", fault)
    self.assertNotIn("superseded", fault)  # the advice on other faults stays with them
    self.assertFalse([f for f in self.findings(self.HEAD + row % '"levels 3, 4 and 5 at 310000"') if "thousands comma" in f])

  def test_the_rows_the_task_reads_are_respected(self):
    task = self.TASK + " At most 150 rows are read."
    found = self.findings(self.HEAD + "1,EOR-X-01 Design Criteria (EOR-X-01_Design_Criteria.pdf),3.1,load,20\n", task)
    self.assertTrue(any("the task reads 150 rows and 149 are left" in f for f in found), found)

  def test_a_document_named_by_its_number_or_title(self):
    code = checks.SCRIPT
    names = {"re": re, "os": os}
    exec(code[code.index("APART = re.compile("):code.index("def uncited_documents(cells):")], names)
    files = ["SDC-02_Structural_Design_Criteria_REV2.pdf", "SDC-02_Addendum_1.pdf", "UFGS_33_71_01.pdf", "UFGS_33_71_02.pdf",
             "SUB-33_71_02-07_Cable_Submittal.pdf", "eCFR_29CFR1926_SubpartP.xml", "29_CFR_1910_Subpart_D.xml", "26 05 73.SEC",
             "C-101_Site_Plan_Rev4.dxf", "C-1010_Details.dxf", "RFP_FA4610-26-R-0031_Study.pdf", "RFI_Log_FA4610-26-R-0031.xlsx",
             "ufc_3_501_01_2024.pdf", "B-1.csv", "B-11.csv", "USGS_ASCE7-22_SiteClassD.json"]
    for cell, held in {"SDC-02 Rev 2": [0], "SDC-02 Addendum 1": [0, 1], "Structural Design Criteria": [0], "UFGS 33 71 02 (2026)": [3],
                       "Section 33 71 01": [2], "SUB-33 71 02-07": [4], "29 CFR 1926.652(c)": [5], "29 CFR Part 1910": [6],
                       "UFGS 26 05 73": [7], "C-101 Rev 4": [8], "RFI Log FA4610-26-R-0031": [11], "UFC 3-501-01, 2024": [12],
                       "Boring B-1": [], "ASCE/SEI 7-22": [], "C-10": [], "": []}.items():
      self.assertEqual([files[i] for i in held], [f for f in files if names["stands_for"](cell, f)], cell)

  def test_a_row_that_names_a_second_document_is_told(self):
    more = {"buy/NORD_B-36_Deck_Catalogue_2026.pdf": "NORD B-36 Catalogue\n4.1 The deck shall be 1.5 in deep.\n",
            "buy/Deck_Stock_2026-07.csv": "gage,weeks\n16,14\n"}
    one = self.TASK + " A row that cites requirements of more than one document, or more than three clauses, is wrong."
    def told(name, clause="gage 16", task=one):
      return [f for f in self.findings(f'{self.HEAD}1,"{name}",{clause},lead time,14\n', task, more) if "second document" in f]
    both = "NORD B-36 Deck Stock, July 2026 [Deck_Stock_2026-07.csv]"
    self.assertEqual(1, len(told(both)))
    self.assertIn("'nord b 36' is how NORD_B-36_Deck_Catalogue_2026.pdf is called", told(both)[0])
    self.assertEqual(1, len(told(both, task=self.TASK + " Use one document per row.")))
    self.assertFalse(told(both, task=self.TASK))  # a log may name the report that it belongs to, where the task sets no such rule
    for name, clause in (("Deck Stock, July 2026 [Deck_Stock_2026-07.csv]", "gage 16"), ("NORD B-36 Catalogue 2026 [NORD_B-36_Deck_Catalogue_2026.pdf]", "4.1"),
                         ("NORD B-36 Deck Stock, July 2026", "gage 16")):  # its own title; its own number; no file named
      self.assertFalse(told(name, clause), name)

  def test_a_document_named_by_its_file_alone(self):
    rows = "".join(f"{n},EOR-X-01_Design_Criteria.pdf,{c},rule,20\n" for n, c in enumerate(("3.1", "3.2", "5-1.2", "Table 6-1")))
    note = next(f for f in self.findings(self.HEAD + rows) if "file name alone" in f)
    self.assertIn("4 rows name their document by its file name alone", note)
    self.assertIn("opens with 'EOR-X-01 Structural Design Criteria Rev 2", note)
    named = self.TASK + " In `document`, give the file name."
    self.assertFalse([f for f in self.findings(self.HEAD + rows, named) if "file name alone" in f])


class Wiring(unittest.TestCase):

  def run_stage(self, output, instruction="Deliver `constraint_register.csv`."):
    stage = Stage()
    stage.logs, stage.named_text, stage.commands = [], "", []
    index = {"docs": [{"path": p, "chars": 10, "score": 1.0, "hits": [], "copies": [], "title": ""} for p in
                      ("projects/a/x.pdf", "projects/b/y.pdf")], "other": [], "scope_instruction": "in project a"}
    stage.intake = intake.Intake(json.dumps(index))
    stage.intake.project_scopes = {"projects": {"a"}}

    class Session:
      pass
    session = stage.session = Session()
    session.instruction = instruction

    async def execute(command, timeout=0):
      stage.commands.append(command)
      return {"output": output, "exit_code": 0}

    async def log(text):
      stage.logs.append(text)
    session.exec, session.log = execute, log
    return stage, asyncio.run(stage.list_clauses())

  def test_the_worker_is_told_and_other_projects_are_left_out(self):
    stage, note = self.run_stage('{"project": 40, "cited": 3, "words": 0}\n')
    self.assertIn("Requirements list:", note)
    self.assertIn("projects/b/y.pdf", stage.commands[0])
    self.assertNotIn('["projects/a/x.pdf"', stage.commands[0])

  def test_a_failure_or_a_task_without_a_register_changes_nothing(self):
    self.assertEqual(self.run_stage("Traceback: no")[1], "")
    self.assertEqual(self.run_stage("")[1], "")
    stage, note = self.run_stage('{"project": 40}', "Write a memo.")
    self.assertEqual((note, stage.commands), ("", []))


if __name__ == "__main__":
  unittest.main(verbosity=1)
