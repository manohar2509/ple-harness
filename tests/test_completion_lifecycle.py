"""Offline tests of the loop's exits: time running out, a model that fails, bad arguments, compaction.

Fixtures are synthetic tasks. No evaluator, grader, answer key or model is used.
"""

import asyncio
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from harness import Agent
from core.gateway import OutOfTime, Reply, StreamCut
from test_correctness import Session


def reply(text="", calls=None, finish="stop"):
  r = Reply()
  r.text, r.finish = text, finish
  r.calls = {k: {"extra": {}, "function_extra": {}, **c} for k, c in (calls or {}).items()}
  return r


class CompletionLifecycle(unittest.TestCase):
  def setUp(self):
    self.directory = tempfile.TemporaryDirectory(prefix="ple-lifecycle-")
    self.session = Session(Path(self.directory.name), "Write `output/result.csv` with the source values.")
    self.agent = Agent(self.session)
    for name in ("preflight_task_files", "preflight_named", "scan_workspace"):
      setattr(self.agent, name, AsyncMock())
    self.agent.connect_mcp = AsyncMock(return_value="")

  def tearDown(self):
    self.directory.cleanup()

  def script(self, *steps):
    """The model's replies in order; an exception in the list is raised in its turn."""
    steps = iter(steps)
    async def complete(*args, **kwargs):
      step = next(steps)
      if isinstance(step, BaseException):
        raise step
      return step
    self.agent.complete = complete

  def test_a_model_that_stops_answering_near_the_deadline_gets_a_closing_summary(self):
    self.script(OutOfTime())
    self.agent.finish = AsyncMock(return_value="Summary of the work so far.")
    result = asyncio.run(self.agent.run())
    self.assertEqual("Summary of the work so far.", result)
    self.assertIn("not answering", self.agent.finish.call_args.args[0])

  def test_a_model_that_fails_after_an_answer_keeps_that_answer(self):
    self.agent.finish_note = AsyncMock(return_value="Before you finish, fix row 4.")
    self.script(reply("Demand 18 kN; output/result.csv written."), StreamCut("connection dropped"))
    result = asyncio.run(self.agent.run())
    self.assertEqual("Demand 18 kN; output/result.csv written.", result)
    self.assertTrue(any("model call failed for good" in line for line in self.session.logs))
    self.assertTrue(any(line.startswith("final status") and "Completion could not be confirmed" in line
                        for line in self.session.logs))

  def test_a_model_that_fails_before_any_reply_raises_so_the_task_is_run_again(self):
    self.script(StreamCut("connection dropped"))
    with self.assertRaises(StreamCut):
      asyncio.run(self.agent.run())

  def test_invalid_arguments_are_logged_by_size_not_content(self):
    secret = "x" * 50 + "PRIVATE"
    self.script(reply(calls={0: {"id": "c1", "name": "bash", "arguments": '{"command": "' + secret}}, finish="tool_calls"),
                reply("Stopped."))
    self.agent.finish_note = AsyncMock(return_value="")
    asyncio.run(self.agent.run())
    rejected = [line for line in self.session.logs if "rejected: invalid arguments" in line]
    self.assertEqual(1, len(rejected))
    self.assertNotIn("PRIVATE", rejected[0])
    result = next(m for m in self.agent.messages if m["role"] == "tool")
    self.assertIn("not a valid JSON object", result["content"])

  def test_a_cut_reply_is_continued_and_joined(self):
    self.agent.finish_note = AsyncMock(return_value="")
    self.script(reply("First half of the answer, ", finish="length"), reply("second half."))
    result = asyncio.run(self.agent.run())
    self.assertEqual("First half of the answer, second half.", result)
    self.assertTrue(any("cut off at the" in str(m.get("content")) for m in self.agent.messages if m["role"] == "user"))

  def test_a_continuation_that_only_thinks_does_not_loop(self):
    self.agent.finish_note = AsyncMock(return_value="")
    self.script(reply("First half, ", finish="length"), reply(finish="length"), reply("second half."))
    self.assertEqual("First half, second half.", asyncio.run(self.agent.run()))
    asks = [str(m["content"]) for m in self.agent.messages if m["role"] == "user"]
    self.assertEqual(1, sum("Continue where it stopped" in t for t in asks))
    self.assertEqual(1, sum("one small step" in t for t in asks))

  def test_an_answer_that_never_ends_is_taken_as_it_stands(self):
    self.agent.finish_note = AsyncMock(return_value="")
    self.script(*[reply(f"part {n} ", finish="length") for n in range(9)])
    result = asyncio.run(self.agent.run())
    self.assertTrue(result.startswith("part 0 part 1 part 2 part 3 part 4"), result)

  def test_the_start_of_an_answer_is_kept_when_the_model_stops_answering(self):
    self.agent.finish_note = AsyncMock(return_value="")
    self.script(reply("The report is in output/a.docx, and ", finish="length"), *[reply(finish="length")] * 9)
    with patch("harness.EMPTY_PERSIST", 2):
      result = asyncio.run(self.agent.run())
    self.assertIn("The report is in output/a.docx", result)

  def test_compaction_runs_when_the_next_request_would_pass_the_line(self):
    self.agent.finish_note = AsyncMock(return_value="")
    self.agent.compact = AsyncMock(return_value=True)
    self.agent.next_tokens = lambda: 10 ** 9
    self.script(reply(calls={0: {"id": "c1", "name": "bash", "arguments": '{"command": "true"}'}}, finish="tool_calls"),
                reply("Done."))
    asyncio.run(self.agent.run())
    self.agent.compact.assert_awaited()

  def test_the_empty_reply_limit_runs_the_finish_check_once_before_ending(self):
    checks = AsyncMock(return_value="")
    self.agent.finish_note = checks
    self.script(reply(), reply(), reply())
    with patch("harness.EMPTY_PERSIST", 2):
      result = asyncio.run(self.agent.run())
    self.assertEqual("", result)
    checks.assert_awaited_once_with("")

  def test_preflight_runs_before_system_and_folder_note_is_conditional(self):
    order = []
    async def p_named():
      order.append("preflight_named")
      self.agent.named_text = "Minimize total cable length across all routes."
    async def p_contact():
      order.append("place_contact_test")
      return False
    async def scan():
      order.append("scan_workspace")
    self.agent.preflight_named = p_named
    self.agent.place_contact_test = p_contact
    self.agent.scan_workspace = scan
    self.agent.finish_note = AsyncMock(return_value="")
    self.script(reply("Done."))
    asyncio.run(self.agent.run())
    self.assertEqual(order, ["preflight_named", "place_contact_test", "scan_workspace"])
    sys_msg = self.agent.messages[0]["content"]
    self.assertIn("Minimize total cable length", sys_msg)
    self.assertNotIn(", the task folder;", sys_msg)

  def test_narration_fallback_preserved_when_next_call_fails(self):
    self.agent.tool_calls_run = 1
    self.agent.finish_note = AsyncMock(return_value="")
    long_reply = "Key result: 42 kN. " + "Next, I will write the final summary."
    self.script(reply(long_reply), StreamCut("dropped"))
    result = asyncio.run(self.agent.run())
    self.assertEqual(long_reply, result)

  def test_unclosed_think_reply_is_not_appended_to_history(self):
    self.agent.finish_note = AsyncMock(return_value="")
    self.script(reply("<think>unclosed hidden chain"), reply("Clean answer."))
    result = asyncio.run(self.agent.run())
    self.assertEqual("Clean answer.", result)
    self.assertFalse(any("<think>" in str(m.get("content", "")) for m in self.agent.messages if m["role"] == "assistant"))

  def test_length_continuation_warns_on_last_round_and_logs_truncation(self):
    self.agent.finish_note = AsyncMock(return_value="")
    self.script(*[reply(f"p{n} ", finish="length") for n in range(6)])
    asyncio.run(self.agent.run())
    user_msgs = [str(m.get("content", "")) for m in self.agent.messages if m["role"] == "user"]
    self.assertTrue(any("last continuation round" in m for m in user_msgs))
    self.assertTrue(any("still truncated at finish=length" in line for line in self.session.logs))

  def test_repaired_write_file_at_finish_length_is_refused(self):
    self.agent.finish_note = AsyncMock(return_value="")
    # Stray trailing bracket triggers repair_arguments while finish="length".
    bad_write = '{"path": "output/a.txt", "content": "partial"]}'
    self.script(reply(calls={0: {"id": "c1", "name": "write_file", "arguments": bad_write}}, finish="length"),
                reply("Done."))
    asyncio.run(self.agent.run())
    tool_msg = next(m["content"] for m in self.agent.messages if m["role"] == "tool")
    self.assertIn("refused to avoid a partial write", tool_msg)
    self.assertFalse((Path(self.session.workdir) / "output" / "a.txt").exists())

  def test_length_efforts_step_down_immediately_when_limit_is_two(self):
    self.agent.effort = {"reasoning_effort": "high"}
    self.agent.finish_note = AsyncMock(return_value="")
    seen_efforts = []
    steps = iter([reply(finish="length"), reply(finish="length"), reply("Done.")])
    async def complete(*args, effort=None, **kwargs):
      seen_efforts.append(effort)
      return next(steps)
    self.agent.complete = complete
    with patch("harness.EMPTY_PERSIST", 2):
      self.session.time_left = lambda: 100.0
      self.agent.time_total = 1000.0
      asyncio.run(self.agent.run())
    self.assertEqual(seen_efforts, [None, "medium", "low"])

  def test_empty_checked_not_locked_after_early_file_note_exit(self):
    calls = []
    async def fake_finish_note(text):
      calls.append(text)
      if len(calls) == 1:
        self.agent.checked_at = self.agent.tool_calls_run
        self.agent.file_faults = ["missing output/result.csv"]
        return "Fix missing file."
      return ""
    self.agent.finish_note = fake_finish_note
    self.script(reply(), reply(), reply(), reply(), reply(), reply())
    with patch("harness.EMPTY_PERSIST", 2):
      asyncio.run(self.agent.run())
    self.assertEqual(len(calls), 2)

  def test_turn_result_chars_lowers_floor_past_budget(self):
    r = reply(calls={i: {"id": f"c{i}", "name": "bash", "arguments": json.dumps({"command": f"echo {i}"})}
                     for i in range(40)}, finish="tool_calls")
    async def fake_tool(name, args):
      return "x" * 4000
    self.agent.run_tool = fake_tool
    with patch("harness.TURN_RESULT_CHARS", 16000):
      asyncio.run(self.agent.run_calls(r, [{"command": f"echo {i}"} for i in range(40)]))
    tool_lens = [len(m["content"]) for m in self.agent.messages if m["role"] == "tool"]
    self.assertLess(sum(tool_lens), 60000)

  def test_parallel_ok_allows_distinct_view_image_only(self):
    self.assertTrue(self.agent.parallel_ok({"name": "view_image"}, {"path": "a.png"}))
    running, max_running = 0, 0
    async def fake_tool(name, args):
      nonlocal running, max_running
      running += 1
      max_running = max(max_running, running)
      await asyncio.sleep(0.01)
      running -= 1
      return f"viewed {args['path']}"
    self.agent.run_tool = fake_tool
    # Distinct paths run in parallel
    r1 = reply(calls={0: {"id": "c0", "name": "view_image", "arguments": '{"path":"a.png"}'},
                      1: {"id": "c1", "name": "view_image", "arguments": '{"path":"b.png"}'}}, finish="tool_calls")
    asyncio.run(self.agent.run_calls(r1, [{"path": "a.png"}, {"path": "b.png"}]))
    self.assertEqual(max_running, 2)
    # Same path serializes
    running = max_running = 0
    r2 = reply(calls={0: {"id": "c0", "name": "view_image", "arguments": '{"path":"a.png"}'},
                      1: {"id": "c1", "name": "view_image", "arguments": '{"path":"a.png"}'}}, finish="tool_calls")
    asyncio.run(self.agent.run_calls(r2, [{"path": "a.png"}, {"path": "a.png"}]))
    self.assertEqual(max_running, 1)


if __name__ == "__main__":
  unittest.main()
