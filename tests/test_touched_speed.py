"""Noting which documents a call opens must not stall the event loop on long content."""

import os
from pathlib import Path
import sys
import time
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("MODEL_NAME", "test-model")

from harness import Agent
from test_gateway_budget import Session


class Speed(unittest.TestCase):
  def agent(self):
    agent = Agent(Session())
    agent.intake = SimpleNamespace(docs=[{"path": f"project/Spec_{n:03d}.pdf"} for n in range(300)])
    agent.touched = set()
    return agent

  def test_long_content_takes_little_time(self):
    path_data = "M10.5-3.2l4.1-2.2" * 12_000  # about 200 KB of SVG path data, one unbroken token
    for args in ({"path": "output/a.svg", "content": path_data}, {"command": "echo " + path_data[:40_000]}):
      agent = self.agent()
      started = time.monotonic()
      agent.note_touched(args)
      self.assertLess(time.monotonic() - started, 0.5)

  def test_names_and_patterns_still_count_as_opened(self):
    agent = self.agent()
    agent.note_touched({"command": "cat project/Spec_001.pdf project/spec_02*.pdf"})
    self.assertIn("project/Spec_001.pdf", agent.touched)
    self.assertIn("project/Spec_020.pdf", agent.touched)


if __name__ == "__main__":
  unittest.main(verbosity=2)
