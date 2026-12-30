"""A run whose notes are refused, or whose time runs out, still moves on and still answers.

From a real run: one refused notes request left the history at its threshold, one old
result was cut on nearly every turn after it (which loses the prompt cache each time),
and the run ended after three hours with no file and an empty final message.
"""
from __future__ import annotations

import json
import os
import sys
import types
import unittest
from unittest.mock import patch

os.environ["MODEL_NAME"] = "test-model"  # the sizes these tests pin are not those of the shipped model
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import context as cm
from core.gateway import CutOff, Reply
from harness import Agent
from tests.test_context import Session, agent

CALL_AS_TEXT = "I will read the remaining files first.\n\n[ran] read_file: {\"path\": \"/tmp/a.txt\"}\n" + "more " * 60
GOOD_NOTES = "MODEL NOTES: the feeder is 350 kcmil, 310 A at 75 C (NEC 310.16). " * 8


def step(a, n, size, name="bash", arguments=None):
  """One turn: a call and its result, with the time mark the loop adds."""
  arguments = arguments or json.dumps({"command": f"sed -n '{n},{n + 50}p' source-{n}.txt"})
  a.messages += [
      {"role": "assistant", "content": None, "tool_calls": [
          {"id": f"s{n}", "type": "function", "function": {"name": name, "arguments": arguments}}]},
      {"role": "tool", "tool_call_id": f"s{n}", "content": f"SOURCE-{n} limit = {n} MPa. " + "x" * size},
  ]


def small_window(a, notes):
  """The agent on a 32k window, with a model that answers each notes request with `notes`."""
  a.context_window, a.output_ceiling = 32768, 4096
  a.messages[0]["content"] = "s" * 20000  # a head as large as in the real run
  a.asked = 0

  async def complete(*args, **kwargs):
    a.asked += 1
    text = notes(a.asked) if callable(notes) else notes
    return types.SimpleNamespace(finish="stop", text=text)
  a.complete = complete
  return a


async def drive(a, turns, size, start=0):
  """Adds `turns` turns, compacting as the loop does. Returns how many rewrote what was already sent."""
  rewritten = 0
  for n in range(start, start + turns):
    step(a, n, size)
    sent = json.dumps(a.messages[:-2])
    if a.next_tokens() > a.compact_at():
      await a.compact()
    rewritten += json.dumps(a.messages[:-2])[:len(sent)] != sent
  return rewritten


class RefusedNotesTests(unittest.IsolatedAsyncioTestCase):
  async def test_refused_notes_do_not_cut_one_result_per_turn(self):
    a = small_window(agent(), CALL_AS_TEXT)
    with patch.object(cm, "COMPACT_AT_TOKENS", 22000):
      rewritten = await drive(a, 60, 8000)
    # each rewrite must last for several turns: 39 of 60 turns lost the cache before
    self.assertLessEqual(rewritten, 15, "the prompt cache was lost on too many turns")
    self.assertLessEqual(a.estimate_prompt_tokens(), 24000)

  async def test_text_the_estimate_counts_low_is_still_cut_for_several_turns(self):
    # numbers take more tokens than the four characters each the estimate assumes
    a = small_window(agent(), CALL_AS_TEXT)
    estimate, counted = a.estimate_prompt_tokens, []

    async def turns(count):
      rewritten = 0
      for n in range(count):
        step(a, len(counted), 6000)
        sent = json.dumps(a.messages[:-2])
        if a.next_tokens() > a.compact_at():
          await a.compact()
        rewritten += json.dumps(a.messages[:-2])[:len(sent)] != sent
        a.prompt_tokens, a.measured_at = int(estimate() * 1.35), len(a.messages)  # the endpoint's count
        counted.append(a.prompt_tokens)
      return rewritten
    with patch.object(cm, "COMPACT_AT_TOKENS", 22000):
      self.assertLessEqual(await turns(60), 16)
    self.assertLess(max(counted), 26000)

  async def test_turns_whose_notes_are_refused_are_listed_by_code(self):
    a = small_window(agent(), CALL_AS_TEXT)
    with patch.object(cm, "COMPACT_AT_TOKENS", 22000):
      await drive(a, 16, 8000)
    note = next(m["content"] for m in a.messages if str(m.get("content")).startswith(cm.NOTES_HEAD))
    self.assertNotIn("I will read the remaining files first", note)  # the refused reply is not used
    self.assertIn("sed -n '1,51p' source-1.txt", note)
    self.assertIn("SOURCE-1 limit = 1 MPa", note)
    # each listed result names a file that holds all of it
    line = next(x for x in note.split("\n") if "source-1.txt" in x)
    path = line.rsplit("/tmp/ple_work/saved/", 1)[1].split(".txt")[0]
    self.assertIn("x" * 8000, a.session.files[f"/tmp/ple_work/saved/{path}.txt"].decode())

  async def test_the_list_keeps_the_last_notes_the_model_wrote(self):
    a = small_window(agent(), lambda n: GOOD_NOTES if n == 1 else CALL_AS_TEXT)
    with patch.object(cm, "COMPACT_AT_TOKENS", 22000):
      await drive(a, 45, 8000)
    self.assertGreater(a.asked, 2)
    note = next(m["content"] for m in a.messages if str(m.get("content")).startswith(cm.NOTES_HEAD))
    self.assertIn("310 A at 75 C", note)
    self.assertLess(len(note), cm.NOTES_CHARS + 3000)

  async def test_good_notes_replace_the_list(self):
    a = small_window(agent(), lambda n: CALL_AS_TEXT if n == 1 else GOOD_NOTES)
    with patch.object(cm, "COMPACT_AT_TOKENS", 22000):
      await drive(a, 30, 8000)
    note = next(m["content"] for m in a.messages if str(m.get("content")).startswith(cm.NOTES_HEAD))
    self.assertIn("310 A at 75 C", note)
    self.assertNotIn("source-1.txt", note)

  async def test_no_notes_are_made_when_time_is_up(self):
    a = small_window(agent(), GOOD_NOTES)

    async def late(*args, **kwargs):
      raise CutOff()
    a.complete = late
    with patch.object(cm, "COMPACT_AT_TOKENS", 22000):
      for n in range(16):
        step(a, n, 8000)
      before = json.dumps(a.messages)
      self.assertFalse(await a.compact())
    # the closing summary comes next: it needs the prompt as the model last saw it
    self.assertEqual(json.dumps(a.messages), before)


class SavedResultTests(unittest.IsolatedAsyncioTestCase):
  async def test_a_cut_result_points_to_the_full_output_not_to_the_clipped_copy(self):
    a = agent()
    a.session.time_left = lambda: 3600.0
    whole = "HEAD " + "a" * 30000 + " MIDDLE=2.7182818 " + "b" * 30000

    async def run_tool(name, args):
      return await a.guard(whole)
    a.run_tool = run_tool
    reply = Reply()
    reply.calls, reply.finish = {0: {"id": "c1", "name": "bash", "arguments": "{}", "extra": {}, "function_extra": {}}}, "tool_calls"
    a.messages.append(reply.message())
    await a.run_calls(reply, [{"command": "cat big.txt"}])
    self.assertIn("minutes left]", a.messages[-1]["content"])
    short = await a.stub(a.messages[-1]["content"])
    path = short.split("the whole result is in ", 1)[1].split(":", 1)[0]
    self.assertIn("MIDDLE=2.7182818", a.session.files[path].decode())


class TimeTests(unittest.IsolatedAsyncioTestCase):
  def timed(self, total, left, missing=("output/report.txt",)):
    a = agent()
    a.time_total, clock = float(total), [float(left)]
    a.clock = clock
    a.session.time_left = lambda: clock[0]
    a.looked = 0

    async def missing_outputs():
      a.looked += 1
      return list(missing)
    a.missing_outputs = missing_outputs
    return a

  async def test_a_run_without_its_files_is_told_at_a_third_of_its_time(self):
    a = self.timed(9000, 7000)
    self.assertEqual(await a.draft_reminder(), "")
    self.assertEqual(a.looked, 0)  # nothing is run in the container before a mark is passed
    a.clock[0] = 5900.0
    text = await a.draft_reminder()
    self.assertIn("output/report.txt", text)
    self.assertIn("first version", text)
    self.assertEqual(await a.draft_reminder(), "")  # once for each mark
    a.clock[0] = 1400.0  # several marks passed in one long call: one reminder
    self.assertIn("output/report.txt", await a.draft_reminder())
    self.assertEqual(await a.draft_reminder(), "")

  async def test_no_reminder_once_the_files_exist_or_without_a_deadline(self):
    a = self.timed(9000, 100, missing=())
    self.assertEqual(await a.draft_reminder(), "")
    b = self.timed(9000, 100)
    b.session.time_left = lambda: None
    self.assertEqual(await b.draft_reminder(), "")

  def test_slow_calls_keep_more_time_for_the_closing_summary(self):
    a = self.timed(10800, 5000)
    self.assertEqual(a.closing_margin(), 300)
    a.call_seconds = [20, 25, 400, 22, 24]  # one long call does not count as the usual one
    self.assertEqual(a.closing_margin(), 300)
    a.call_seconds = [250, 260, 240, 255, 250]
    self.assertEqual(a.closing_margin(), 360)  # capped at min(360, time_total / 10)
    a.call_seconds = [2000] * 5
    self.assertEqual(a.closing_margin(), 360)
    a.side_call_seconds = [15, 20, 18, 22, 19]  # side-call latency governs when present
    self.assertEqual(a.closing_margin(), 300)

  async def test_finish_skips_last_version_inside_margin_and_clamps_reserve(self):
    a = self.timed(10800, 200)
    a.finish_margin = 300
    called = []
    async def lv():
      called.append(True)
      return False
    a.last_version = lv
    seen_reserves = []
    async def fake_complete(*args, reserve=None, **kwargs):
      seen_reserves.append(reserve)
      return types.SimpleNamespace(text="Summary.")
    a.complete = fake_complete
    await a.finish("Time is almost up.")
    self.assertEqual(called, [])
    a.clock[0] = 2.0
    await a.finish("Time is almost up.")
    self.assertEqual(seen_reserves[-1], 0.0)
    a.clock[0] = -5.0
    await a.finish("Time is almost up.")
    self.assertEqual(seen_reserves[-1], 0.0)

  async def test_the_closing_call_sends_the_prompt_the_model_last_saw(self):
    a = self.timed(10800, 400)
    a.context_window, a.output_ceiling = 32768, 4096
    for n in range(12):
      step(a, n, 7000)
    before, sent = json.dumps(a.messages), []

    async def stream(messages, *args, **kwargs):
      sent.append(json.dumps(messages))
      reply = Reply()
      reply.text, reply.finish = "Final summary of the work.", "stop"
      return reply
    a.stream = stream
    with patch.object(cm, "COMPACT_AT_TOKENS", 22000):
      self.assertGreater(a.next_tokens(), a.compact_at())
      await a.finish("Time is almost up.")
    self.assertTrue(sent[0].startswith(before[:-1]), "the history was cut before the closing call")

  async def test_a_run_that_ends_with_no_words_leaves_its_notes(self):
    a = self.timed(9000, 60)
    a.own_notes = GOOD_NOTES
    answer = await a.leave("")
    self.assertIn("310 A at 75 C", answer)
    self.assertIn("output/report.txt", answer)
    self.assertIn("not checked", answer)
    self.assertEqual(a.session.final_message, answer)

  async def test_a_run_with_nothing_to_say_stays_empty(self):
    a = self.timed(9000, 60)
    self.assertEqual(await a.leave(""), "")


if __name__ == "__main__":
  unittest.main()
