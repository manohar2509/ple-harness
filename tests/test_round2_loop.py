"""Second-review cards for the model call and the loop: T44, T47, T48, T50, T63. No model is used."""

import asyncio
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("MODEL_NAME", "test-model")

import openai  # noqa: E402

import config  # noqa: E402
from core import gateway  # noqa: E402
from harness import Agent  # noqa: E402
from test_bad_request import Stream, bad_request  # noqa: E402
from test_final_answer import FULL, Answers, reply  # noqa: E402
from test_tool_broker import MemorySession  # noqa: E402

gateway.LADDER_PAUSE = 0
TURNS = [{"role": "user", "content": "worker"},
         {"role": "assistant", "content": "", "tool_calls": [{"id": "a", "type": "function",
                                                              "function": {"name": "bash", "arguments": "{}"}}]},
         {"role": "tool", "tool_call_id": "a", "content": "ok"}]


def worker(messages=None):
  agent = Agent(MemorySession([]))
  agent.messages = list(messages or [{"role": "user", "content": "worker"}])
  agent.effort = {"reasoning_effort": "high"}
  return agent


def ask(agent, answer):
  """Runs one worker call against `answer(body)`, which returns a stream or raises."""
  seen = []

  async def create(**body):
    seen.append(body)
    return answer(body)

  with patch("core.gateway.client.chat.completions.create", create):
    return asyncio.run(agent.complete()), seen


def refuse_first(n):
  count = []

  def answer(body):
    count.append(1)
    if len(count) <= n:
      raise bad_request("Request contains an invalid argument.")
    return Stream()

  return answer


class Ladder(unittest.TestCase):
  def test_a_passing_refusal_changes_nothing(self):
    agent = worker()
    result, seen = ask(agent, refuse_first(1))
    self.assertEqual(("Done.", 2), (result.text, len(seen)))
    self.assertEqual("high", seen[-1]["reasoning_effort"])
    self.assertIn("stream_options", seen[-1])

  def test_after_a_success_only_the_old_turns_are_flattened(self):
    agent = worker(TURNS)
    ask(agent, lambda body: Stream())
    result, seen = ask(agent, refuse_first(2))
    self.assertEqual("high", seen[-1]["reasoning_effort"])
    self.assertNotIn("It is over", str(seen[-1]["messages"]))
    agent.messages += [dict(TURNS[1]), {"role": "tool", "tool_call_id": "a", "content": "LATER"}]
    result, seen = ask(agent, lambda body: Stream())
    self.assertEqual({"role": "tool", "tool_call_id": "a", "content": "LATER"}, seen[-1]["messages"][-1])
    self.assertIn("RECORD OF THE WORK", str(seen[-1]["messages"][1]))

  def test_native_functions_go_first_and_the_model_is_told(self):
    agent = worker()
    agent.mcp = {"apps__get": (None, {})}
    agent.tools = agent.tools + [{"type": "function", "function": {"name": "apps__get", "parameters": {}}}]
    result, seen = ask(agent, refuse_first(2))
    self.assertNotIn("apps__get", str(seen[-1]["tools"]))
    self.assertIn("mcp_call", str(seen[-1]["messages"]))
    self.assertEqual("high", seen[-1]["reasoning_effort"])


class Budget(unittest.TestCase):
  def test_at_the_ceiling_the_effort_steps_down_and_stays_on(self):
    agent = worker()
    agent.max_output = agent.output_ceiling = config.MAX_OUTPUT_TOKENS
    error = "thinking_budget must be less than max_output_tokens"
    self.assertTrue(agent.drop_effort(error))
    self.assertEqual("medium", agent.effort["reasoning_effort"])
    self.assertTrue(agent.drop_effort(error))
    self.assertEqual("low", agent.effort["reasoning_effort"])
    self.assertFalse(agent.drop_effort(error))
    self.assertEqual("low", agent.effort["reasoning_effort"])


class Broken:
  def __aiter__(self):
    return self

  async def __anext__(self):
    raise ValueError("Expecting value: line 1 column 1")


class AfterTheEnd(Stream):
  def __aiter__(self):
    whole = super().__aiter__()

    async def chunks():
      async for chunk in whole:
        yield chunk
      raise ValueError("Expecting value: line 1 column 1")

    return chunks()


class Events(unittest.TestCase):
  def test_a_complete_reply_is_kept(self):
    result, seen = ask(worker(), lambda body: AfterTheEnd())
    self.assertEqual(("Done.", 1), (result.text, len(seen)))

  def test_the_same_unreadable_event_is_not_an_outage(self):
    with patch.object(gateway, "RETRY_WAITS", (0, 0, 0, 0, 0)):
      seen = []

      async def create(**body):
        seen.append(body)
        return Broken()

      with patch("core.gateway.client.chat.completions.create", create), self.assertRaises(openai.OpenAIError):
        asyncio.run(worker().complete())
    self.assertLessEqual(len(seen), 4)


class Final(Answers):
  for name in [n for n in dir(Answers) if n.startswith("test_")]:
    locals()[name] = None

  def run_with(self, *steps):
    self.agent.finish_note = AsyncMock(return_value="")
    self.script(*steps)
    return asyncio.run(self.agent.run())

  def test_a_reply_blocked_before_any_text_is_asked_for_again(self):
    result = self.run_with(reply(finish="content_filter"), reply(finish="content_filter"),
                           reply(finish="content_filter"), reply(FULL))
    self.assertEqual(FULL.strip(), result.strip())
    self.assertIn("content filter", str(self.agent.messages))

  def test_a_crash_while_recording_keeps_the_reply(self):
    self.agent.record_answer = unittest.mock.Mock(side_effect=ValueError("boom"))
    self.assertEqual(FULL.strip(), self.run_with(*[reply(FULL) for _ in range(8)]).strip())

  def test_the_closing_takes_two_requests_at_most(self):
    kwargs = []
    call = {"c1": {"id": "c1", "name": "bash", "arguments": "{}"}}

    async def complete(*args, **kw):
      kwargs.append(kw)
      return reply(calls=call)

    self.agent.complete = complete
    asyncio.run(self.agent.finish("Time is almost up."))
    self.assertEqual(2, len(kwargs))
    self.assertIs(False, kwargs[-1].get("fallbacks"))

  def test_a_rewrite_is_compared_only_once_a_run(self):
    agent = self.agent
    agent.record_answer(FULL)
    for work in (2, 3, 4):
      agent.tool_calls_run = work
      agent.before_review = ()
      agent.record_answer(FULL + str(work))
      self.assertEqual(work == 2, bool(agent.before_review), work)
    self.assertNotIn("before the review", config.KEPT_NOTE)

  def test_our_own_error_before_the_first_reply_is_recovered(self):
    self.assertEqual(FULL.strip(), self.run_with(ValueError("boom"), reply(FULL)).strip())

  def script(self, *steps):
    self.calls = []
    queue = iter(steps)

    async def complete(*args, **kwargs):
      step = next(queue)
      if isinstance(step, BaseException):
        raise step
      return step

    self.agent.complete = complete


if __name__ == "__main__":
  unittest.main(verbosity=2)
