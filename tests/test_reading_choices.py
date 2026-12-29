"""What is reference material, and which sentences say that a quantity is scored."""

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import config  # noqa: E402
import intake  # noqa: E402
from stages.limits import scored_quantity, within_tolerance  # noqa: E402
import solids  # noqa: E402
import checks  # noqa: E402
import clauses  # noqa: E402
from core.util import named_outputs  # noqa: E402
from stages.quality import outputs_named, rules_said  # noqa: E402
from types import SimpleNamespace  # noqa: E402


def doc(path, chars, title="t"):
  return {"path": path, "chars": chars, "score": 30.0, "hits": ["x"], "passage": "x", "title": title, "copies": [], "cut": False}


class Reference(unittest.TestCase):
  def test_what_the_document_is_decides(self):
    docs = [doc("project/specs/26_05_00.docx", 90000, "Project specification"),
            doc("criteria/Structural_Design_Criteria.docx", 90000, "Structural design criteria"),
            doc("library/NFPA_70.pdf", 20000, "NFPA 70 National Electrical Code"),
            doc("criteria/UFC_3-501-01.pdf", 900000, "UFC 3-501-01")]
    made = intake.Intake(json.dumps({"docs": docs, "other": [], "scanned": []}), 8, config.RANK_NORM_CHARS,
                         (config.REFERENCE_CHARS, config.REFERENCE_FOLDERS))
    self.assertEqual({"library/NFPA_70.pdf", "criteria/UFC_3-501-01.pdf"}, {d["path"] for d in made.docs if d["reference"]})
    self.assertIn("[long: read by section] project/specs/26_05_00.docx", made.note())

  def test_a_standard_title_over_a_project_name_is_the_projects_own(self):
    own = dict(doc("project/loads.pdf", 90000, "ASCE 7-22 load calculation"), project=True)
    made = intake.Intake(json.dumps({"docs": [own], "other": [], "scanned": []}), 8, config.RANK_NORM_CHARS,
                         (config.REFERENCE_CHARS, config.REFERENCE_FOLDERS))
    self.assertFalse(made.docs[0]["reference"])


class Scored(unittest.TestCase):
  def test_a_limit_is_not_a_score(self):
    for text in ("Select the smallest cable size that satisfies ampacity, voltage drop and short-circuit withstand.",
                 "The highest pipe velocity shall not exceed 2.4 m/s."):
      self.assertEqual([], scored_quantity(text), text)

  def test_scores_in_other_words(self):
    for text in ("Credit is proportional to C_min / C_yours.", "Designs are ranked by their life-cycle cost.",
                 "Optimise for minimum steel weight.", "Among designs that satisfy every limit, the lowest cost is wanted."):
      self.assertTrue(scored_quantity(text), text)


class Clash(unittest.TestCase):
  def test_the_contact_test_needs_a_real_clash_rule(self):
    yes = ("No clashes between pipes and ducts are allowed in `model.ifc`.", "Deliver an IFC model free of collisions between services.",
           "Route the busway in IFC. No two solids may overlap.", "The IFC ducts must not interpenetrate any beam.",
           "Coordinate `model.ifc` without pipe clashes.", "Resolve every clash between services in the IFC model.")
    no = ("Read the IFC. Tributary areas of adjacent beams must not overlap.",
          "Read the IFC. The night shifts may overlap by one hour.", "Check whether the IFC lists collision loads.",
          "Model the building in IFC with property sets.", "The IFC export is due; overlap of roles is fine.",
          "Summarise the overlap between the two specifications for the IFC team.")
    self.assertEqual([], [t for t in yes if not solids.applies(t)])
    self.assertEqual([], [t for t in no if solids.applies(t)])

  def test_connected_runs_and_bearing_members_are_joints(self):
    script = {"__name__": "contacts"}
    exec(solids.SCRIPT, script)
    thing = lambda i, kind="IfcPipeSegment": SimpleNamespace(id=lambda: i, is_a=lambda k=None: kind if k is None else k == kind)
    port = lambda i: SimpleNamespace(id=lambda: i, is_a=lambda k=None: k == "IfcPort")
    p1, p2 = port(10), port(11)
    rels = {"IfcRelNests": [SimpleNamespace(RelatingObject=thing(1), RelatedObjects=[p1]),
                            SimpleNamespace(RelatingObject=thing(2), RelatedObjects=[p2])],
            "IfcRelConnectsPorts": [SimpleNamespace(RelatingPort=p1, RelatedPort=p2)]}
    model = SimpleNamespace(by_type=lambda name: rels.get(name, []))
    self.assertEqual({frozenset((1, 2))}, script["joined"](model))
    beam, column = thing(3, "IfcBeam"), thing(4, "IfcColumn")
    self.assertTrue(script["rests"](beam, column, [0.0, 200.0, 200.0]))
    self.assertFalse(script["rests"](beam, column, [50.0, 200.0, 200.0]))
    self.assertFalse(script["rests"](thing(5), thing(6), [0.0, 100.0, 100.0]))


class Outputs(unittest.TestCase):
  def test_required_files_in_the_usual_wordings(self):
    for text, path in (("Write `output/summary.txt`.", "output/summary.txt"), ("Produce `output/calc.xls`.", "output/calc.xls"),
                       ("Produce `output/model.ifc` (IFC4 is the default schema).", "output/model.ifc"),
                       ("Save the answer as findings.yaml.", "findings.yaml"), ("Write output/site.geojson.", "output/site.geojson")):
      self.assertEqual([path], named_outputs(text), text)
    self.assertEqual([], named_outputs("A side file output/extra.csv is optional."))

  def test_the_call_may_add_only_what_the_brief_says(self):
    brief = "Deliver the memo (memo.docx) to the owner."
    said = '[{"path": "memo.docx", "optional": false}, {"path": "made_up.xlsx"}, {"path": "x.txt", "optional": true}]'
    self.assertEqual(["memo.docx"], outputs_named(said, brief))

  def test_the_call_may_add_row_rules_it_can_quote(self):
    brief = "The reviewer reads no more than the top forty entries of your table."
    said = ('[{"rule": "rows", "value": 40, "quote": "no more than the top forty entries"},'
            ' {"rule": "whole", "value": 1, "quote": "any wrong digit voids the line"}]')
    self.assertEqual({"rows": 40}, rules_said(said, brief))

  def test_row_rules_and_register_words(self):
    self.assertEqual(1, checks.register_rules("A row with any incorrect value fails as a whole.").get("whole"))
    self.assertTrue(clauses.applies("Deliver a code compliance table."))
    self.assertTrue(clauses.applies("Write output/criteria.csv."))


class Margin(unittest.TestCase):
  def test_the_worker_and_the_checkers_are_told_one_room(self):
    self.assertIn(f"{config.ROOM_PCT} % room", config.SYSTEM)


class Tolerance(unittest.TestCase):
  PAIRS = [{"depth": 0.0}, {"depth": 4.0}, {"depth": 40.0}, {"depth": None}]

  def test_the_tasks_own_clash_tolerance(self):
    hard, within, most = within_tolerance(self.PAIRS, "No pipes may be overlapping by more than 5 mm.")
    self.assertEqual((5.0, [{"depth": 0.0}, {"depth": 4.0}]), (most, within))
    self.assertEqual([{"depth": 40.0}, {"depth": None}], hard)

  def test_none_stated_or_any_contact_counts(self):
    for brief in ("No clashes between pipes and ducts.", "Clash tolerance 5 mm, but any contact counts."):
      self.assertEqual((self.PAIRS, [], 0.0), within_tolerance(self.PAIRS, brief), brief)


if __name__ == "__main__":
  unittest.main(verbosity=2)
