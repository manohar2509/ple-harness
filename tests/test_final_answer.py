"""The graded message is the latest complete answer. Scripted model, no model called."""

import asyncio
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("MODEL_NAME", "test-model")

import config
from harness import Agent
from test_completion_lifecycle import reply
from test_correctness import Session

FULL = "The complete answer: demand 18 kN, capacity 24 kN. " * 30


class Answers(unittest.TestCase):
  def setUp(self):
    self.directory = tempfile.TemporaryDirectory(prefix="ple-answer-")
    self.addCleanup(self.directory.cleanup)
    self.session = Session(Path(self.directory.name), "Write `output/a.txt`.")
    self.agent = Agent(self.session)
    for name in ("preflight_task_files", "preflight_named", "scan_workspace"):
      setattr(self.agent, name, AsyncMock())
    self.agent.connect_mcp = AsyncMock(return_value="")

  def script(self, *steps):
    self.calls = []
    queue = iter(steps)
    async def complete(*args, **kwargs):
      self.calls.append(kwargs.get("tool_choice", "auto"))
      return next(queue)
    self.agent.complete = complete

  def test_every_addition_since_the_full_answer_is_kept(self):
    self.agent.record_answer(FULL)
    self.agent.record_answer("Addendum one.")
    self.agent.record_answer("Addendum two.")
    for part in ("Addendum one.", "Addendum two."):
      self.assertIn(part, self.session.final_message)

  def test_the_complete_answer_is_asked_for_after_each_change(self):
    for name in ("file_note", "limits_note", "improve_note", "recheck_note", "second_look", "answers_kept"):
      setattr(self.agent, name, AsyncMock(return_value=""))
    self.agent.settle_version = AsyncMock()
    self.agent.tool_calls_run = 1
    self.agent.record_answer(FULL)
    notes = []
    for work, said in ((2, "Fixed one."), (2, "Fixed one."), (3, "Fixed two.")):
      self.agent.tool_calls_run = work
      self.agent.record_answer(said)
      notes.append(asyncio.run(self.agent.finish_note(said)))
    self.assertEqual([config.FULL_ANSWER_NOTE, "", config.FULL_ANSWER_NOTE], notes)

  def test_a_reply_cut_by_a_content_filter_is_written_again(self):
    self.agent.finish_note = AsyncMock(return_value="")
    self.script(reply('Clause 4.2.1 reads: "The design', finish="content_filter"), reply("The design shear is checked."))
    self.assertEqual("The design shear is checked.", asyncio.run(self.agent.run()))

  def test_a_content_filter_that_shows_no_text_still_ends_with_an_answer(self):
    self.agent.finish_note = AsyncMock(return_value="")
    self.script(reply(finish="content_filter"), reply("The design shear is checked."))
    self.assertEqual("The design shear is checked.", asyncio.run(self.agent.run()))

  def test_a_short_complete_answer_is_not_replaced(self):
    self.agent.finish_note = AsyncMock(return_value="")
    self.script(reply("Yes: the permit is valid until May."))
    self.assertEqual("Yes: the permit is valid until May.", asyncio.run(self.agent.run()))

  def test_an_outside_cancel_is_passed_on_and_the_last_answer_stays(self):
    self.agent.finish_note = AsyncMock(side_effect=["Check row 4.", ""])
    async def complete(*args, **kwargs):
      if self.session.final_message:
        raise asyncio.CancelledError()
      return reply(FULL)
    self.agent.complete = complete
    with self.assertRaises(asyncio.CancelledError):
      asyncio.run(self.agent.run())
    self.assertEqual(FULL.strip(), self.session.final_message.strip())

  def test_a_malformed_reply_does_not_lose_the_stitched_answer(self):
    self.agent.finish_note = AsyncMock(return_value="")
    self.script(reply("PART-A ", finish="length"), reply("PART-B", finish="malformed_function_call"),
                *[reply(finish="stop")] * 12)
    result = asyncio.run(self.agent.run())
    self.assertIn("PART-A PART-B", result)

  def test_a_complete_answer_needs_no_closing_call(self):
    self.agent.tool_calls_run = 1
    self.agent.record_answer(FULL)
    self.script()
    self.assertEqual(FULL, asyncio.run(self.agent.finish("Time is almost up.")))
    self.assertEqual([], self.calls)

  def test_a_short_closing_summary_adds_to_the_complete_answer(self):
    self.agent.tool_calls_run = 1
    self.agent.record_answer(FULL)
    self.agent.tool_calls_run = 2
    self.script(reply("Point 2 was not finished."))
    result = asyncio.run(self.agent.finish("Time is almost up."))
    self.assertIn(FULL.strip(), result)
    self.assertIn("Point 2 was not finished.", result)


if __name__ == "__main__":
  unittest.main(verbosity=2)
