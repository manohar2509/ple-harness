"""The contact test for 3D models: when it applies, what goes back to the worker, and how often."""

import asyncio
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ["LIMITS_CHECK"] = "1"
os.environ["REVIEW_PASS"] = "0"
os.environ["RECHECK"] = "0"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import solids
from harness import Agent
from test_limits import Session, line

ROUTE = ("Route the services of the hall. Deliver `output/solution.py`, which writes an IFC4 file. Zero hard clashes: "
         "one solid overlapping another by > 2 mm fails the task.")
CHECKER = "import json\nopen('output/solution.py').read()\n" + line(limit="one solid overlapping another by > 2 mm fails the task")

# stands in for the real program: it writes the report the test wants
STUB = "import sys\nopen(sys.argv[2], 'w').write(open(sys.argv[3] + '/wanted.json').read())\n"


def pair(kind, a="TRAY-1 (IfcCableCarrierSegment)", b="TRAY-2 (IfcCableCarrierSegment)"):
  return {"a": a, "b": b, "kind": kind, "overlap": "1.00 x 128.00 x 147.00 mm"}


class Writing(Session):

  async def write_file(self, path, data, append=False):
    with open(self.local(path), "a" if append else "w") as f:
      f.write(data if isinstance(data, str) else data.decode())
    return len(data)


class Solids(unittest.TestCase):

  def setUp(self):
    self.temp = tempfile.TemporaryDirectory()
    self.addCleanup(self.temp.cleanup)
    self.base = Path(self.temp.name)

  def agent(self, instruction=ROUTE, checker=CHECKER):
    self.session = Writing(self.base, instruction)
    agent = Agent(self.session)
    agent.tool_calls_run, agent.time_total = 3, 20_000
    self.root = Path(self.session.workdir)
    (self.root / "output").mkdir()
    (self.root / "output/solution.py").write_text("import ifcopenshell\n")
    if checker:
      Path(self.session.cache, "limits.py").write_text(checker)
    return agent

  def report(self, *models, state="ran"):
    full = [{"file": "output/solution.py", "solids": 281, "pairs": [], "error": "", **m} for m in models]
    (self.root / "wanted.json").write_text(json.dumps({"state": state, "models": full}))
    os.utime(self.root / "wanted.json", (1, 1))  # not a file the task wrote
    self.designs = getattr(self, "designs", 0) + 1  # a new report stands for a new design: the model script changes
    (self.root / "output/solution.py").write_text(f"import ifcopenshell  # design {self.designs}\n")

  def note(self, agent):
    with patch.object(solids, "SCRIPT", STUB):
      return asyncio.run(agent.limits_note())

  def test_only_a_model_that_must_be_free_of_clashes(self):
    self.assertTrue(solids.applies(ROUTE))
    self.assertTrue(solids.applies("Coordinate the plant room in `model.ifc`: no collisions between services."))
    self.assertFalse(solids.applies("Model each building in `model.ifc` with its property sets."))
    self.assertFalse(solids.applies("Two shifts may overlap by one hour; deliver `plan.xlsx`."))
    self.assertFalse(solids.applies(""))
    self.assertFalse(solids.applies(None))

  def test_overlaps_go_back_even_when_the_checker_passes(self):
    agent = self.agent()
    self.report({"pairs": [pair("routed")] * 22})
    note = self.note(agent)
    self.assertIn("BROKEN: solids that touch or overlap in output/solution.py: 22 pair(s)", note)
    self.assertIn("A stated tolerance does not excuse them", note)
    self.assertIn("extents overlap 1.00 x 128.00 x 147.00 mm", note)
    self.assertTrue(agent.limits_left)

  def test_a_tolerance_the_task_states_excuses_no_contact(self):
    agent = self.agent(ROUTE + " No pipes may be overlapping by more than 5 mm.")
    self.report({"pairs": [pair("routed")] * 3})
    self.assertIn("BROKEN: solids that touch or overlap in output/solution.py: 3 pair(s)", self.note(agent))

  def test_a_clean_model_passes_and_the_reviewer_is_told(self):
    agent = self.agent()
    self.report({})
    self.assertEqual(self.note(agent), "")
    self.assertEqual(agent.limits_left, [])
    self.assertIn("281 solids, 0 pair(s) touch or overlap", agent.limits_text(4000))

  def test_a_run_through_a_floor_is_worth_one_look(self):
    agent = self.agent()
    self.report({"pairs": [pair("crossing", b="ACCESS FLOOR (IfcCovering)")] * 9})
    note = self.note(agent)
    self.assertIn("9 run(s) in output/solution.py pass through a floor", note)
    self.assertNotIn("BROKEN", note)
    agent.tool_calls_run += 1
    self.assertEqual(self.note(agent), "")  # once

  def test_contacts_in_the_owners_own_model_are_not_the_workers(self):
    agent = self.agent()
    self.report({"pairs": [pair("given")] * 40})
    self.assertEqual(self.note(agent), "")

  def test_a_script_that_builds_nothing_goes_back(self):
    agent = self.agent()
    self.report({"solids": 0, "error": "it stopped with exit code 1: no entry point"})
    self.assertIn("does not build its model: it stopped with exit code 1", self.note(agent))

  def test_no_library_and_an_unreadable_model_hold_nothing_up(self):
    agent = self.agent()
    self.report(state="no ifcopenshell here (ImportError)")
    self.assertEqual(self.note(agent), "")
    self.assertTrue(any("no ifcopenshell here" in l for l in self.session.logs))
    agent.tool_calls_run += 1
    self.report({"solids": 0, "untested": "ValueError: the geometry library crashed on it"})
    self.assertNotIn("BROKEN", self.note(agent))

  def test_overlaps_are_told_with_the_request_for_a_checker(self):
    agent = self.agent(checker="")
    self.report({"pairs": [pair("routed")] * 3})
    note = self.note(agent)
    self.assertIn("does not exist. Write it now", note)
    self.assertIn("Already found by the harness: BROKEN: solids that touch or overlap", note)

  def test_progress_earns_more_rounds_and_a_standstill_does_not(self):
    agent = self.agent()
    for left in (22, 18, 9, 4, 1):
      self.report({"pairs": [pair("routed")] * left})
      agent.tool_calls_run += 1
      self.assertIn(f"{left} pair(s)", self.note(agent))
    agent.tool_calls_run += 1
    self.assertEqual(self.note(agent), "")  # the same single pair again
    self.assertTrue(agent.limits_left)

    other = self.base / "second"
    other.mkdir()
    self.base = other
    agent = self.agent()
    self.report({"pairs": [pair("routed")] * 22})
    sent = []
    for _ in range(6):
      agent.tool_calls_run += 1
      sent.append(bool(self.note(agent)))
    self.assertEqual(sent, [True, True, False, False, False, False])

  def test_the_prompt_names_the_tool_only_where_it_applies(self):
    agent = self.agent()
    self.assertTrue(asyncio.run(agent.place_contact_test()))
    self.assertTrue(Path(self.session.cache, "contacts.py").exists())
    other = self.base / "third"
    other.mkdir()
    self.base = other
    agent = self.agent("Write `output/report.md`.")
    self.assertFalse(asyncio.run(agent.place_contact_test()))
    self.assertFalse(Path(self.session.cache, "contacts.py").exists())


@unittest.skipUnless(importlib.util.find_spec("ifcopenshell"), "the 3D library is only in the task images")
class RealModel(unittest.TestCase):

  def test_boxes_that_overlap_touch_or_keep_clear(self):
    build = '''
import sys, ifcopenshell, ifcopenshell.guid
f = ifcopenshell.file(schema="IFC4"); pt = lambda *c: f.createIfcCartesianPoint(tuple(map(float, c)))
axis = f.createIfcAxis2Placement3D(pt(0, 0, 0), None, None)
body = f.createIfcGeometricRepresentationContext("Body", "Model", 3, 1e-5, axis, None)
unit = f.createIfcUnitAssignment([f.createIfcSIUnit(None, "LENGTHUNIT", "MILLI", "METRE")])
f.createIfcProject(ifcopenshell.guid.new(), None, "p", None, None, None, None, [body], unit)
def box(kind, name, x, dx):
    profile = f.createIfcRectangleProfileDef("AREA", None, f.createIfcAxis2Placement2D(f.createIfcCartesianPoint((0., 0.)), None), float(dx), 100.)
    solid = f.createIfcExtrudedAreaSolid(profile, axis, f.createIfcDirection((0., 0., 1.)), 100.)
    shape = f.createIfcProductDefinitionShape(None, None, [f.createIfcShapeRepresentation(body, "Body", "SweptSolid", [solid])])
    place = f.createIfcLocalPlacement(None, f.createIfcAxis2Placement3D(pt(x, 0, 0), None, None))
    f.create_entity(kind, GlobalId=ifcopenshell.guid.new(), Name=name, ObjectPlacement=place, Representation=shape)
box("IfcPipeSegment", "A", 0, 1000); box("IfcPipeSegment", "B", 999, 1000); box("IfcPipeSegment", "C", 2002, 1000)
f.write(sys.argv[1])
'''
    with tempfile.TemporaryDirectory() as d:
      Path(d, "build.py").write_text(build)
      Path(d, "contacts.py").write_text(solids.SCRIPT)
      out = subprocess.run([sys.executable, d + "/contacts.py", d + "/build.py"], capture_output=True, text=True)
      self.assertEqual(out.returncode, 1, out.stdout + out.stderr)
      self.assertIn("Pairs that touch or overlap: 1 ", out.stdout)
      self.assertIn("A (IfcPipeSegment) x B (IfcPipeSegment): extents overlap 1.00 x 100.00 x 100.00 mm", out.stdout)


if __name__ == "__main__":
  unittest.main(verbosity=1)
