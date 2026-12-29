"""The one coverage check of the requests is not lost when an output is missing at the first finish. No model."""

import asyncio
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("MODEL_NAME", "test-model")

from harness import Agent
from test_correctness import Session


class Coverage(unittest.TestCase):
  def test_it_runs_at_the_first_finish_where_the_outputs_exist(self):
    with tempfile.TemporaryDirectory() as directory:
      agent = Agent(Session(Path(directory), "Write `output/a.md`."))
      agent.asks, agent.tool_calls_run = ["one", "two"], 1
      agent.missing_outputs = AsyncMock(side_effect=[["output/a.md"], [], []])
      agent.code_faults = AsyncMock(return_value=[])
      agent.claimed_missing = AsyncMock(return_value=[])
      agent.delivered_text = AsyncMock(return_value="")
      agent.side_text = AsyncMock(return_value="2: not answered")
      notes = []
      for turn in range(3):
        agent.tool_calls_run = turn + 1
        notes.append(asyncio.run(agent.file_note("done")))
      self.assertNotIn("request 2", notes[0])
      self.assertIn("request 2", notes[1])
      self.assertEqual(1, agent.side_text.await_count)


if __name__ == "__main__":
  unittest.main(verbosity=2)
