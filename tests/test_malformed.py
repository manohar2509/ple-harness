"""Tool calls the model could not serialize do not end the run. Scripted model, no model called."""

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
from test_completion_lifecycle import reply
from test_correctness import Session

BAD = dict(finish="malformed_function_call")


class Malformed(unittest.TestCase):
  def run_script(self, steps, left):
    with tempfile.TemporaryDirectory() as directory:
      session = Session(Path(directory), "Write `output/a.txt`.")
      session.time_left = lambda: left[0]
      agent = Agent(session)
      for name in ("preflight_task_files", "preflight_named", "scan_workspace"):
        setattr(agent, name, AsyncMock())
      agent.connect_mcp = AsyncMock(return_value="")
      agent.finish_note = AsyncMock(return_value="")
      agent.finish = AsyncMock(return_value="Closing summary.")
      efforts, queue = [], iter(steps)
      agent.effort = {"reasoning_effort": "high"}
      async def complete(*args, effort=None, **kwargs):
        efforts.append(effort)
        if len(efforts) == 1:
          left[0] = left[1]
        return next(queue)
      agent.complete = complete
      return asyncio.run(agent.run()), efforts, agent

  def test_five_malformed_calls_in_a_row_are_survived_early_and_late(self):
    write = reply(calls={0: {"id": "c1", "name": "bash", "arguments": '{"command": "true"}'}}, finish="tool_calls")
    for later in (9000, 2000):  # more than half the time left, and less
      with self.subTest(later):
        result, efforts, agent = self.run_script([reply(**BAD)] * 5 + [write, reply("Written.")], [10000, later])
        self.assertEqual("Written.", result)
        self.assertEqual(1, agent.tool_calls_run)
        self.assertEqual("medium", efforts[2])

  def test_a_model_that_only_sends_malformed_calls_gets_a_closing_summary(self):
    result, efforts, _ = self.run_script([reply(**BAD)] * 20, [10000, 9000])
    self.assertEqual("Closing summary.", result)
    self.assertEqual(8, len(efforts))


if __name__ == "__main__":
  unittest.main(verbosity=2)
