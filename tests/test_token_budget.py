"""The contest stops a task at 100 million tokens. The guard must keep a long run under that, and leave every
run that we have seen alone: the largest of 80 recorded ones used 38 million, with 143 calls of up to 717,000.
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import AsyncMock, patch

import openai

try:
  import httpx2 as httpx  # what the pinned openai package brings
except ImportError:
  import httpx  # what an older one on a developer's machine brings

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core import budget, context
from core.gateway import OutOfTokens, Reply, StreamCut
from harness import Agent
from test_correctness import Session

WINDOW = 1_048_576


def used(prompt, out=0):
  return types.SimpleNamespace(prompt_tokens=prompt, completion_tokens=out, prompt_tokens_details=None, model_extra=None)


def said(text="", usage=None, calls=None):
  r = Reply()
  r.text, r.usage, r.finish = text, usage, "tool_calls" if calls else "stop"
  r.calls = {k: {"extra": {}, "function_extra": {}, **c} for k, c in (calls or {}).items()}
  return r


class TokenBudget(unittest.TestCase):
  def setUp(self):
    self.directory = tempfile.TemporaryDirectory(prefix="ple-tokens-")
    self.session = Session(Path(self.directory.name), "Write `output/result.csv` with the source values.")
    self.session.usage = AsyncMock()
    gemini = patch.object(context, "COMPACT_AT_TOKENS", 800_000)  # as config.py has it for that model
    gemini.start()
    self.addCleanup(gemini.stop)
    self.addCleanup(self.directory.cleanup)
    self.agent = self.worker()

  def worker(self, prompt=0, spent=0):
    """An agent on a window of a million tokens whose last request had `prompt` tokens, `spent` in all."""
    a = Agent(self.session)
    a.context_window, a.output_ceiling = WINDOW, 65536
    a.messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "do it"}]
    a.prompt_tokens, a.measured_at, a.tokens_used = prompt, len(a.messages), spent
    return a

  def replies(self, a, *steps):
    """The endpoint's answers in order; an exception in the list is raised in its turn. Returns the calls made."""
    steps, sent = iter(steps), []

    async def stream(messages, *args, **kwargs):
      sent.append(messages)
      step = next(steps)
      if isinstance(step, BaseException):
        raise step
      return step
    a.stream = stream
    return sent

  # ---------------------------------------------------------------- counting
  def test_every_call_counts_with_its_cached_tokens_and_its_output(self):
    a = self.agent
    self.replies(a, said("a", used(1000, 50)), said("b", used(400, 7)))
    asyncio.run(a.complete())
    asyncio.run(a.complete("none", messages=[{"role": "user", "content": "list the parts"}]))
    self.assertEqual(1457, a.tokens_used)

  def test_a_call_without_usage_counts_by_its_estimate(self):
    a = self.agent
    a.messages[1]["content"] = "x" * 40000
    self.replies(a, said("a"))
    asyncio.run(a.complete())
    self.assertGreater(a.tokens_used, 10000)

  def test_a_stream_that_breaks_off_counts_and_a_refused_call_does_not(self):
    a = self.worker(prompt=50000)
    request = httpx.Request("POST", "http://127.0.0.1/v1")
    busy = openai.RateLimitError("slow down", response=httpx.Response(429, request=request), body=None)
    self.replies(a, busy, StreamCut("gone"), openai.APITimeoutError(request=request), said("a", used(60000, 10)))
    with patch("core.gateway.asyncio.sleep", AsyncMock()):
      asyncio.run(a.complete())
    self.assertEqual(50000 + 50000 + 60010, a.tokens_used)

  # ---------------------------------------------------------------- far from the cap
  def test_the_largest_recorded_run_meets_no_guard(self):
    for prompt, spent in ((717_000, 37_900_000), (315_000, 24_900_000), (84_000, 26_700_000)):
      a = self.worker(prompt, spent)
      self.assertEqual(self.worker().compact_at(), a.compact_at(), "the history is condensed no earlier")
      self.assertEqual("", a.tokens_word())
      self.replies(a, said("fine", used(prompt, 10)))
      self.assertEqual("fine", asyncio.run(a.complete()).text)
      self.assertLess(a.rework_tokens(), a.tokens_left() - WINDOW, "and the checker still fits")

  def test_no_budget_means_no_guard(self):
    with patch.object(budget, "TOKEN_BUDGET", 0):
      a = self.worker(700_000, 10**9)
      self.replies(a, said("fine", used(700_000, 10)))
      self.assertEqual("fine", asyncio.run(a.complete()).text)
      self.assertEqual("", a.tokens_word())
      self.assertEqual(800_000, a.compact_at())

  # ---------------------------------------------------------------- near the cap
  def test_the_history_is_condensed_earlier_as_the_budget_goes(self):
    marks = [self.worker(0, m * 1_000_000).compact_at() for m in (0, 40, 50, 65, 80, 94)]
    self.assertEqual([800_000, 800_000, 750_000, 500_000], marks[:4])
    self.assertEqual([WINDOW // 4] * 2, marks[4:], "never below a quarter of the window")

  def test_the_model_hears_how_many_calls_are_left(self):
    self.assertIn("about 26 more calls", self.worker(250_000, 90_000_000).tokens_word())

  def test_the_last_calls_are_kept_for_the_closing_summary(self):
    a = self.worker(250_000, 94_200_000)
    sent = self.replies(a, said("Summary: result.csv holds 12 rows.", used(250_000, 40)))
    with self.assertRaises(OutOfTokens):
      asyncio.run(a.complete())
    self.assertEqual([], sent, "nothing was sent")
    a.last_version = AsyncMock(return_value=False)
    answer = asyncio.run(a.finish("The token limit of this task is almost used up."))
    self.assertTrue(answer.endswith("Summary: result.csv holds 12 rows."), answer)
    self.assertTrue(answer.startswith("Not delivered: output/result.csv"), "no file was written, whatever the summary says")
    self.assertIn("do NOT exist: output/result.csv", sent[0][-1]["content"])
    self.assertIn("token limit", sent[0][-1]["content"])

  def test_a_checker_leaves_room_for_the_repairs(self):
    a = self.worker(250_000, 89_000_000)  # 6.0 million left, 6.25 for the repairs
    peer = a.second_agent("check", "the files")
    self.replies(peer, said("WRONG: row 4", used(20_000, 10)))
    self.assertEqual(("", False), asyncio.run(peer.heard(5, None)))
    a = self.worker(250_000, 88_000_000)
    peer = a.second_agent("check", "the files")
    self.replies(peer, said("WRONG: row 4", used(20_000, 10)))
    self.assertEqual(("WRONG: row 4", True), asyncio.run(peer.heard(5, None)))
    a.undo_changes = AsyncMock()
    asyncio.run(a.take_over(peer))
    self.assertEqual(88_020_010, a.tokens_used, "its calls count for the run")

  # ---------------------------------------------------------------- a whole run
  def test_a_model_that_never_stops_ends_under_the_cap_with_an_answer(self):
    a = self.agent
    for name in ("preflight_task_files", "preflight_named", "scan_workspace", "list_asks"):
      setattr(a, name, AsyncMock())
    a.connect_mcp = AsyncMock(return_value="")
    a.last_version = AsyncMock(return_value=False)
    a.save_evidence = AsyncMock(side_effect=lambda text, *_: {"path": "/tmp/x", "characters": len(text), "incomplete": False, "sha256": "0"})
    sizes = []

    async def stream(messages, tool_choice, *args, **kwargs):
      size = a.message_tokens(messages)
      sizes.append(size)
      if "token limit" in str(messages[-1]["content"]) and "Stop working now" in str(messages[-1]["content"]):
        return said("Closing summary.", used(size, 900))
      if "Reply directly in plain text with the notes only" in str(messages[-1]["content"]):
        return said("NOTES: the feeder is 350 kcmil, 310 A at 75 C (NEC 310.16). " * 12, used(size, 900))
      n = len(sizes)
      return said("", used(size, 2500), {0: {"id": f"c{n}", "name": "bash", "arguments": '{"command": "echo %d"}' % n}})

    async def run_calls(reply, arguments, repaired):
      for call in reply.calls.values():
        a.messages.append({"role": "tool", "tool_call_id": call["id"], "content": f"row {len(sizes)} " + "x" * 60_000})
      if a.next_tokens() > a.compact_at():
        await a.compact()
    a.stream, a.run_calls = stream, run_calls
    with patch.object(budget, "TOKEN_BUDGET", 9_500_000), patch.object(context, "COMPACT_AT_TOKENS", 80_000):
      a.context_window, a.output_ceiling = 104_857, 6_553  # a tenth of the real sizes keeps the test quick
      answer = asyncio.run(a.run())
    self.assertTrue(answer.endswith("Closing summary."), answer[-200:])
    self.assertGreater(a.tokens_used, sum(sizes), "input and output both count")
    self.assertLess(a.tokens_used, 9_500_000)
    self.assertGreater(a.tokens_used, 9_000_000, "the budget is used, not thrown away")
    self.assertTrue(any(line.startswith("token budget: ") for line in self.session.logs))


if __name__ == "__main__":
  unittest.main(verbosity=2)
