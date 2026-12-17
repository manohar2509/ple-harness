"""Provider stream resources close on completion, failure and deadline cancellation."""
import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.gateway import Gateway, CutOff


class Stream:
  def __init__(self, events=(), error=None, block=False):
    self.events, self.error, self.block = events, error, block
    self.closed = False

  def __aiter__(self):
    async def iterate():
      for event in self.events:
        yield event
      if self.block:
        await asyncio.Future()
      if self.error:
        raise self.error
    return iterate()

  async def close(self):
    self.closed = True


class Probe(Gateway):
  def __init__(self, responses=False, left=None):
    self.session = NS(time_left=lambda: left, final_message="Previous candidate.")
    self.messages = [{"role": "user", "content": "Do the task."}]
    self.responses, self.context_window = responses, None
    self.output_ceiling, self.effort, self.tools = 128, {}, []
    self.token_limit, self.cache_off = "max_completion_tokens", False

  def output_limit(self):
    return 128


class CleanupTests(unittest.IsolatedAsyncioTestCase):
  async def test_chat_success_closes_response(self):
    event = NS(usage=None, choices=[NS(finish_reason="stop", delta=NS(content="Done.", tool_calls=[]))])
    stream = Stream([event])
    probe = Probe()
    with patch("core.gateway.client.chat.completions.create", AsyncMock(return_value=stream)):
      result = await probe.stream(probe.messages, "auto", 0)
    self.assertEqual(result.text, "Done.")
    self.assertTrue(stream.closed)

  async def test_both_endpoints_close_on_iterator_failure(self):
    for responses in (False, True):
      with self.subTest(responses=responses):
        stream = Stream(error=RuntimeError("lost stream"))
        probe = Probe(responses=responses)
        method = "responses.create" if responses else "chat.completions.create"
        with patch("core.gateway.client." + method, AsyncMock(return_value=stream)):
          with self.assertRaisesRegex(RuntimeError, "lost stream"):
            await probe.stream(probe.messages, "auto", 0)
        self.assertTrue(stream.closed)

  async def test_responses_success_preserves_completed_text(self):
    item = NS(model_dump=lambda **kwargs: {"type": "message", "content": [
        {"type": "output_text", "text": "Verified output."}]})
    done = NS(output=[item], usage=None, incomplete_details=None)
    stream = Stream([NS(type="response.completed", response=done)])
    probe = Probe(responses=True)
    with patch("core.gateway.client.responses.create", AsyncMock(return_value=stream)):
      result = await probe.stream(probe.messages, "auto", 0)
    self.assertEqual(result.text, "Verified output.")
    self.assertEqual(result.finish, "stop")
    self.assertTrue(stream.closed)

  async def test_both_endpoints_close_on_deadline(self):
    for responses in (False, True):
      with self.subTest(responses=responses):
        stream = Stream(block=True)
        probe = Probe(responses=responses, left=0.02)
        method = "responses.create" if responses else "chat.completions.create"
        with patch("core.gateway.client." + method, AsyncMock(return_value=stream)):
          with self.assertRaises(CutOff):
            await probe.stream(probe.messages, "auto", 0, head="")
        self.assertTrue(stream.closed)

  async def test_close_failure_does_not_replace_original_outcome(self):
    probe = Probe()
    await probe.close_stream(NS(close=AsyncMock(side_effect=OSError("close failed"))))

  async def test_aclose_only_adapter_is_supported(self):
    closer = AsyncMock()
    await Probe().close_stream(NS(aclose=closer))
    closer.assert_awaited_once()

  async def test_external_cancellation_closes_stream(self):
    stream = Stream(block=True)
    probe = Probe()
    with patch("core.gateway.client.chat.completions.create", AsyncMock(return_value=stream)):
      running = asyncio.create_task(probe.stream(probe.messages, "auto", 0))
      # Allow endpoint creation and iterator entry before cancelling the caller.
      await asyncio.sleep(0.01)
      running.cancel()
      with self.assertRaises(asyncio.CancelledError):
        await running
    self.assertTrue(stream.closed)


if __name__ == "__main__":
  unittest.main()
