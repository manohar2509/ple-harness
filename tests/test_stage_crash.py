"""An unexpected exception in a stage, a tool or the stream must not end the run.

Synthetic task and fake endpoint. No evaluator, grader, answer key or model is used.
"""

import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("MODEL_NAME", "test-model")

import taskbridge
from harness import Agent
from test_completion_lifecycle import reply
from test_correctness import Session
from test_gateway_budget import Session as Bare, Stream
from test_tool_broker import MemorySession


class Stages(unittest.TestCase):
  def setUp(self):
    self.directory = tempfile.TemporaryDirectory(prefix="ple-crash-")
    self.session = Session(Path(self.directory.name), "Write `output/result.csv` with the source values.")
    self.agent = Agent(self.session)
    for name in ("preflight_task_files", "preflight_named", "scan_workspace"):
      setattr(self.agent, name, AsyncMock())
    self.agent.connect_mcp = AsyncMock(return_value="")

  def tearDown(self):
    self.directory.cleanup()

  def script(self, *steps):
    steps = iter(steps)
    async def complete(*args, **kwargs):
      step = next(steps)
      if isinstance(step, BaseException):
        raise step
      return step
    self.agent.complete = complete

  def logged(self, stage):
    return any(line.startswith(f"stage {stage} failed: IndexError: boom") for line in self.session.logs)

  def test_a_startup_stage_that_crashes_is_skipped(self):
    for stage in ("connect_mcp", "scan_workspace", "list_asks", "preflight_named"):
      with self.subTest(stage):
        self.setUp()
        setattr(self.agent, stage, AsyncMock(side_effect=IndexError("boom")))
        self.agent.finish_note = AsyncMock(return_value="")
        self.script(reply("Done."))
        self.assertEqual("Done.", asyncio.run(self.agent.run()))
        self.assertTrue(self.logged(stage), self.session.logs)

  def test_a_finish_stage_that_crashes_adds_no_note(self):
    for stage in ("file_note", "limits_note", "settle_version", "recheck_note", "second_look", "answers_kept"):
      with self.subTest(stage):
        self.setUp()
        self.agent.tool_calls_run = 1
        for other in ("file_note", "limits_note", "improve_note", "recheck_note", "second_look", "answers_kept"):
          setattr(self.agent, other, AsyncMock(return_value=""))
        self.agent.settle_version = AsyncMock()
        setattr(self.agent, stage, AsyncMock(side_effect=IndexError("boom")))
        self.assertEqual("", asyncio.run(self.agent.finish_note("Done.")))
        self.assertTrue(self.logged(stage), self.session.logs)

  def test_a_crash_before_any_reply_but_after_output_still_ends_with_an_answer(self):
    self.agent.output_reported = True  # a side call has generated: the task will not be run again
    self.agent.finish_note = AsyncMock(return_value="")
    work = self.agent.work
    crashes = [IndexError("boom")]
    async def once():
      if crashes:
        raise crashes.pop()
      return await work()
    self.agent.work = once
    self.script(reply("Done."))
    self.assertEqual("Done.", asyncio.run(self.agent.run()))

  def test_the_scan_reads_a_brief_kept_in_a_file(self):
    self.agent = Agent(self.session)
    self.agent.brief_text = "The governing snow load is in the north annex."
    seen = []
    def command(workdir, instruction, *args, **kwargs):
      seen.append(instruction)
      raise ValueError("stop here")
    with patch("stages.intake.intake.command", command):
      asyncio.run(self.agent.scan_workspace())
    self.assertIn("north annex", seen[0])

  def test_a_forced_mechanical_cleanup_makes_no_model_call(self):
    agent = Agent(self.session)
    agent.complete = agent.side_text = AsyncMock(side_effect=AssertionError("a model call"))
    agent.messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "t"}]
    for n in range(40):
      agent.messages += [{"role": "assistant", "content": "step " + "x" * 3000}, {"role": "user", "content": "go on"}]
    agent.context_window = 50000
    asyncio.run(agent.compact(force=True, mechanical_only=True))
    agent.complete.assert_not_awaited()

  def test_a_crash_in_the_loop_after_a_reply_continues_with_every_call_answered(self):
    self.agent.finish_note = AsyncMock(return_value="")
    self.agent.run_calls = AsyncMock(side_effect=IndexError("boom"))
    self.script(reply(calls={0: {"id": "c1", "name": "bash", "arguments": "{}"}}, finish="tool_calls"), reply("Done."))
    self.assertEqual("Done.", asyncio.run(self.agent.run()))
    self.assertEqual(["c1"], [m["tool_call_id"] for m in self.agent.messages if m["role"] == "tool"])

  def test_a_loop_that_keeps_crashing_still_ends_with_an_answer(self):
    self.agent.finish_note = AsyncMock(side_effect=None, return_value="")
    self.agent.run_calls = AsyncMock(side_effect=IndexError("boom"))
    self.script(*[reply("working", calls={0: {"id": f"c{n}", "name": "bash", "arguments": "{}"}}, finish="tool_calls")
                  for n in range(9)])
    self.assertIsInstance(asyncio.run(self.agent.run()), str)

  def test_cancellation_still_ends_the_run(self):
    self.agent.scan_workspace = AsyncMock(side_effect=taskbridge.Cancelled())
    self.script()
    with self.assertRaises(taskbridge.Cancelled):
      asyncio.run(self.agent.run())


class ToolsAndStream(unittest.TestCase):
  def test_a_tool_that_crashes_gives_the_model_an_error(self):
    agent = Agent(MemorySession())
    def divide(*args, **kwargs):
      return 1 / 0
    agent.path = divide
    result = asyncio.run(agent.run_tool("read_file", {"path": "a"}))
    self.assertTrue(result.startswith("error"), result)

  def test_an_unreadable_stream_event_is_retried(self):
    class Broken:
      def __aiter__(self):
        async def chunks():
          json.loads("")
          yield None
        return chunks()

    class Logged(Bare):
      logs = []
      async def log(self, text):
        self.logs.append(text)

    worker = Agent(Logged())
    worker.messages = [{"role": "user", "content": "worker"}]
    create = AsyncMock(side_effect=[Broken(), Stream()])
    with patch("core.gateway.client.chat.completions.create", create), patch("core.gateway.RETRY_WAITS", (0,)):
      self.assertEqual("Done.", asyncio.run(worker.complete()).text)
    self.assertTrue(any("unreadable stream event" in line for line in worker.session.logs))


if __name__ == "__main__":
  unittest.main(verbosity=2)
