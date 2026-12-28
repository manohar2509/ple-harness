"""Context recovery retries the newly compacted history; no endpoint is used."""

import copy
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import openai

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.gateway import Gateway, Reply, StreamBadRequest, StreamCut


def reply(*, ignored_tool=False):
  result = Reply()
  result.text, result.finish = ("", "tool_calls") if ignored_tool else ("Finished.", "stop")
  result.calls = {0: {"id": "c1", "name": "bash", "arguments": "{}"}} if ignored_tool else {}
  return result


def status_error(status):
  request = SimpleNamespace(method="POST", url="http://offline.invalid")
  response = SimpleNamespace(status_code=status, request=request, headers={})
  return openai.APIStatusError("synthetic context/body failure", response=response, body={})


class Probe(Gateway):
  def __init__(self):
    self.messages = [{"role": "user", "content": "OLD oversized worker history"}]
    self.finish_margin = 0
    self.session = SimpleNamespace(time_left=lambda: None, log=AsyncMock())
    self.record, self.report, self.log_call = AsyncMock(), AsyncMock(), AsyncMock()
    self.drop_images = lambda error: False
    self.event = lambda *args, **kwargs: None
    self.received = []

  def next_tokens(self):
    return 0

  def compact_at(self):
    return 1000

  def check_tokens(self, messages):
    pass

  def count_tokens(self, messages, usage=None):
    pass

  def replace_history(self):
    self.messages = [{"role": "user", "content": "NEW compacted worker history"}]


class CompactionRetries(unittest.IsolatedAsyncioTestCase):
  async def test_http_413_retries_replaced_main_history(self):
    agent = Probe()
    async def shrink():
      agent.replace_history()
      return True
    agent.shrink_request = AsyncMock(side_effect=shrink)
    async def stream(messages, *args, **kwargs):
      agent.received.append(copy.deepcopy(messages))
      if len(agent.received) == 1:
        raise status_error(413)
      return reply()
    agent.stream = stream
    with patch("core.gateway.REQUEST_BYTES", 16 * 1024 * 1024):
      await agent.complete()
    self.assertIn("OLD", agent.received[0][0]["content"])
    self.assertIn("NEW", agent.received[1][0]["content"])

  async def test_context_remedy_retries_replaced_main_history(self):
    agent = Probe()
    async def remedy(error, side=False):
      self.assertFalse(side)
      agent.replace_history()
      return True
    agent.remedy = AsyncMock(side_effect=remedy)
    async def stream(messages, *args, **kwargs):
      agent.received.append(copy.deepcopy(messages))
      if len(agent.received) == 1:
        raise status_error(400)
      return reply()
    agent.stream = stream
    await agent.complete()
    self.assertIn("NEW", agent.received[1][0]["content"])

  async def test_plain_fallback_is_rebuilt_from_new_main_history_after_compaction(self):
    agent = Probe()
    agent.messages += [{"role": "assistant", "content": None, "tool_calls": [{"id": "a", "function": {
        "name": "bash", "arguments": '{"command":"old"}'}}]},
        {"role": "tool", "tool_call_id": "a", "content": "old result"}]
    async def shrink():
      agent.replace_history()
      return True
    agent.shrink_request = AsyncMock(side_effect=shrink)
    async def stream(messages, *args, **kwargs):
      agent.received.append((copy.deepcopy(messages), kwargs.get("no_tools", False)))
      n = len(agent.received)
      if n == 1:
        return reply(ignored_tool=True)
      if n == 2:
        self.assertFalse(any("tool_calls" in message for message in messages))
        raise StreamBadRequest("request body exceeds test limit")
      return reply()
    agent.stream = stream
    with patch("core.gateway.REQUEST_BYTES", 16 * 1024 * 1024):
      await agent.complete("none")
    self.assertEqual(3, len(agent.received))
    self.assertTrue(agent.received[-1][1])
    self.assertIn("NEW", agent.received[-1][0][0]["content"])
    self.assertFalse(any("tool_calls" in message for message in agent.received[-1][0]))

  async def test_explicit_side_context_survives_a_changed_main_history_on_retry(self):
    agent = Probe()
    side = [{"role": "user", "content": "EXPLICIT side context"}]
    async def stream(messages, *args, **kwargs):
      agent.received.append(messages)
      if len(agent.received) == 1:
        agent.replace_history()
        raise StreamCut("synthetic transient interruption")
      return reply()
    agent.stream = stream
    with patch("core.gateway.RETRY_WAITS", (0,)), patch("core.gateway.random.uniform", lambda a, b: 1.0):
      await agent.complete(messages=side)
    self.assertIs(side, agent.received[0])
    self.assertIs(side, agent.received[1])
    agent.record.assert_not_awaited()
    agent.report.assert_awaited_once()

  async def test_plain_fallback_keeps_explicit_side_context_separate(self):
    agent = Probe()
    side = [{"role": "user", "content": "EXPLICIT side context"},
            {"role": "assistant", "content": None, "tool_calls": [{"id": "s1", "function": {"name": "bash", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "s1", "content": "side result"}]
    async def stream(messages, *args, **kwargs):
      agent.received.append(copy.deepcopy(messages))
      if len(agent.received) == 1:
        agent.replace_history()
        return reply(ignored_tool=True)
      return reply()
    agent.stream = stream
    await agent.complete("none", messages=side)
    self.assertEqual(2, len(agent.received))
    self.assertTrue(any("EXPLICIT side context" in str(m.get("content")) for m in agent.received[-1]))
    self.assertFalse(any("NEW compacted worker history" in str(m.get("content")) for m in agent.received[-1]))
    self.assertFalse(any("tool_calls" in m for m in agent.received[-1]))
    self.assertIn("tool_calls", side[1])

  async def test_side_as_record_does_not_permanently_poison_future_side_calls(self):
    agent = Probe()
    side = [{"role": "user", "content": "EXPLICIT side context"},
            {"role": "assistant", "content": None, "tool_calls": [{"id": "s1", "function": {"name": "bash", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "s1", "content": "side result"}]
    calls = []
    async def stream(messages, *args, **kwargs):
      calls.append(copy.deepcopy(messages))
      if len(calls) == 1:
        return reply(ignored_tool=True)
      return reply()
    agent.stream = stream
    await agent.complete("none", messages=side)
    await agent.complete("none", messages=side)
    self.assertEqual(len(calls), 3)
    self.assertTrue(any("tool_calls" in m for m in calls[0]))
    self.assertFalse(any("tool_calls" in m for m in calls[1]))
    # Next independent side call starts fresh with the full turns, not poisoned.
    self.assertTrue(any("tool_calls" in m for m in calls[2]))

  async def test_shrink_request_preserves_unseen_images_first(self):
    agent = Probe()
    agent.messages = [
        {"role": "user", "content": [
            {"type": "text", "text": "old.png"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,OLD1"}},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,OLD2"}},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,OLD3"}},
        ]},
        {"role": "assistant", "content": "saw old"},
        {"role": "user", "content": [
            {"type": "text", "text": "new.png"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,NEW1"}},
        ]},
    ]
    from core.context import Context
    agent.drop_old_images = Context.drop_old_images.__get__(agent, Probe)
    agent._recalibrate_after_shrink = Context._recalibrate_after_shrink.__get__(agent, Probe)
    agent.estimate_prompt_tokens = lambda: 100
    agent.prompt_tokens = 100
    agent.measured_at = len(agent.messages)
    agent.compact = AsyncMock(return_value=False)
    agent.cut_unread = AsyncMock(return_value=False)
    self.assertTrue(await agent.shrink_request())
    # Unseen NEW1 stays intact; oldest seen OLD1 was evicted.
    self.assertEqual(agent.messages[2]["content"][1]["type"], "image_url")
    self.assertEqual(agent.messages[0]["content"][1]["type"], "text")
    self.assertTrue(any("dropped 1 previously seen" in str(c) for c in agent.session.log.call_args_list))

  async def test_complete_caps_adjustment_retry_loops(self):
    agent = Probe()
    agent.remedy = AsyncMock(return_value=True)
    attempts = 0
    async def stream(*args, **kwargs):
      nonlocal attempts
      attempts += 1
      raise status_error(400)
    agent.stream = stream
    with self.assertRaises(openai.APIStatusError):
      await agent.complete()
    self.assertLessEqual(attempts, 25)


if __name__ == "__main__":
  unittest.main()
