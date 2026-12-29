"""Errors, outages, units and effort: what is reported and what is tried again. No model is used."""

import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("MODEL_NAME", "test-model")

import checks  # noqa: E402
from core.errors import classify  # noqa: E402
from harness import Agent  # noqa: E402
from test_tool_broker import MemorySession  # noqa: E402


class Errors(unittest.TestCase):
  def test_the_words_of_a_name_are_not_the_failure(self):
    for text in ("old_text was not found in calc/timeout_check.py", "field timeout_sec must be at most 600",
                 "No such file: network_plan.pdf", "invalid value for network_id", 'Sheet "Temporary Works" not found',
                 "HTTP 404: no such ticket"):
      self.assertEqual("permanent", classify(text), text)

  def test_the_transport_is_still_classed(self):
    self.assertEqual("unknown outcome", classify("the request timed out"))
    self.assertEqual("transient", classify("HTTP 503 Service Unavailable"))


class Units(unittest.TestCase):
  def test_case_and_volumes(self):
    space = {}
    exec("import re, math\n" + checks.UNITS_CONV, space)
    base = lambda u: space["_UNIT_BASE"][space["_norm_unit"](u)]
    self.assertNotEqual(base("mW"), base("MW"))
    self.assertEqual(("press", 1e6), base("MPa"))
    self.assertEqual("kn", space["_norm_unit"]("kN"))
    self.assertEqual("vol", base("cm\u00b3")[0])


class Effort(unittest.TestCase):
  def test_a_budget_that_does_not_fit_raises_the_limit(self):
    agent = Agent(MemorySession([]))
    agent.effort, agent.max_output, agent.output_ceiling = {"reasoning_effort": "high"}, 8000, 8000
    self.assertTrue(agent.drop_effort("thinking_budget must be less than max_output_tokens"))
    self.assertEqual((16000, {"reasoning_effort": "high"}), (agent.output_ceiling, agent.effort))


if __name__ == "__main__":
  unittest.main(verbosity=2)
