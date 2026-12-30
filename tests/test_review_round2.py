"""Defects a second review found: each test failed before its fix. No model is used."""

import asyncio
import os
from pathlib import Path
import sys
import time
import unittest.mock
import unittest
from unittest.mock import AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("MODEL_NAME", "test-model")

from core.errors import classify  # noqa: E402
from core import schema  # noqa: E402
import intake  # noqa: E402
import solids  # noqa: E402
from harness import Agent  # noqa: E402
from test_final_answer import FULL, Answers as Base, reply  # noqa: E402
from test_reader_gaps import scan  # noqa: E402
from test_tool_broker import MemorySession  # noqa: E402


class ErrorText(unittest.TestCase):
  def test_a_long_error_is_classed_at_once(self):
    for text in ("A" * 100_000, "a." * 50_000):
      began = time.time()
      classify(text)
      self.assertLess(time.time() - began, 0.2)


class Schemas(unittest.TestCase):
  def test_an_optional_object_with_a_description_is_parsed(self):
    spec = {"type": "object", "properties": {"filters": {
        "anyOf": [{"type": "object"}, {"type": "null"}], "description": "Only rows that match"}}}
    parsed = schema.json_objects(schema.model_schema(spec, marked=True), {"filters": '{"a": 1}'})
    self.assertEqual({"filters": {"a": 1}}, parsed)
    self.assertNotIn("x-json-object", str(schema.model_schema(spec)))

  def test_a_string_that_only_says_json_object_stays_a_string(self):
    spec = {"type": "object", "properties": {"note": {"type": "string", "description": "JSON object: as text"}}}
    self.assertEqual({"note": '{"a": 1}'},
                     schema.json_objects(schema.model_schema(spec, marked=True), {"note": '{"a": 1}'}))

  def test_a_malformed_schema_does_not_raise(self):
    self.assertIsNone(schema.model_schema({"type": "object", "required": 5, "properties": {"a": {"type": "string"}}}))


class Revisions(unittest.TestCase):
  def test_the_newer_issue_is_not_called_the_older_one(self):
    text = "pump schedule for chiller plant CH-2, " * 20
    names = ("S-1_R1.txt", "S-1_R2.txt", "visit_2026-03-01.txt", "visit_2026-04-12.txt")
    index = scan({name: text + name for name in names}, "Check the pump schedule for chiller CH-2.")  # no two alike
    by = {d["path"]: d for d in index["docs"]}
    self.assertEqual("S-1_R2.txt", os.path.basename(by["S-1_R1.txt"].get("older_of", "")))
    for name in ("S-1_R2.txt", "visit_2026-03-01.txt", "visit_2026-04-12.txt"):
      self.assertNotIn("older_of", by[name], name)


class Scan(unittest.TestCase):
  def test_a_one_line_instruction_keeps_its_terms(self):
    terms = intake.terms_of("You are working in /app/v1.2/cmms_world. Update work order WO-4471 for chiller CH-2.")
    self.assertIn("WO-4471", terms)
    self.assertIn("CH-2", terms)
    self.assertFalse([t for t in terms if "cmms" in t])


class Clash(unittest.TestCase):
  def test_the_usual_wordings_ask_for_the_contact_test(self):
    for text in ("Deliver an IFC model. Columns and beams must not clash.",
                 "Deliver model.ifc. The model (IFC4) must be clash-free.",
                 "Produce an IFC file. Avoid clashes with the structure.",
                 "IFC model. Zero interferences are allowed.",
                 "IFC model: no sprinkler pipe intersects a beam.",
                 "IFC model. Clash tolerance: 2 mm. Zero hard clashes."):
      self.assertTrue(solids.applies(text), text)

  def test_a_port_joint_of_ducts_is_no_bearing(self):
    self.assertIn("key in connected and structural(ea, eb)", solids.SCRIPT)


class Bookkeeping(Base):
  for name in [n for n in dir(Base) if n.startswith("test_")]:
    locals()[name] = None

  def test_a_bug_on_every_turn_does_not_end_the_run(self):
    self.agent.finish_note = AsyncMock(return_value="")
    self.agent.note_shown = unittest.mock.Mock(side_effect=ValueError("boom"))
    call = {"c1": {"id": "c1", "name": "bash", "arguments": '{"command": "true"}'}}
    self.script(*[reply(calls=call) for _ in range(6)], reply(FULL))
    self.assertEqual(FULL.strip(), asyncio.run(self.agent.run()).strip())


class Filtered(Base):
  for name in [n for n in dir(Base) if n.startswith("test_")]:
    locals()[name] = None

  def test_a_reply_cut_by_a_filter_is_not_joined_to_its_rewrite(self):
    self.agent.finish_note = AsyncMock(return_value="")
    self.script(reply("The design shear is", finish="content_filter"), reply("The design shear is checked."))
    self.assertEqual("The design shear is checked.", asyncio.run(self.agent.run()))

  def test_a_filter_that_cuts_every_time_leaves_one_copy(self):
    self.agent.finish_note = AsyncMock(return_value="")
    self.script(*[reply("The same fragment.", finish="content_filter") for _ in range(12)])
    self.assertEqual(1, asyncio.run(self.agent.run()).count("The same fragment."))


class Ladder(unittest.TestCase):
  def test_the_first_step_keeps_the_effort(self):
    agent = Agent(MemorySession([]))
    agent.effort = {"reasoning_effort": "high"}
    self.assertTrue(asyncio.run(agent.ladder("Request contains an invalid argument.")))
    self.assertEqual({"reasoning_effort": "high"}, agent.effort)

  def test_the_effort_is_dropped_only_as_the_last_step(self):
    agent = Agent(MemorySession([]))
    agent.effort = {"reasoning_effort": "high"}
    steps = 0
    while asyncio.run(agent.ladder("Request contains an invalid argument.")):
      steps += 1
    self.assertEqual({}, agent.effort)
    self.assertGreaterEqual(steps, 2)


if __name__ == "__main__":
  unittest.main(verbosity=2)
