"""Request admission checks exercise real gateway code without a model server."""

import asyncio
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.gateway import Gateway, StreamBadRequest
from harness import Agent


class Session:
  workdir, instruction, final_message, limits, mcp_servers = "/app", "do it", "", {}, []
  def time_left(self):
    return None


class Stream:
  def __aiter__(self):
    async def chunks():
      yield SimpleNamespace(usage=None, choices=[SimpleNamespace(
          finish_reason="stop", delta=SimpleNamespace(content="Done.", tool_calls=[]))])
    return chunks()


class GatewayBudget(unittest.TestCase):
  def worker(self):
    worker = Agent(Session())
    worker.messages = [{"role": "user", "content": "worker"}]
    worker.context_window = 20000
    worker.prompt_tokens = 19000
    worker.measured_at = len(worker.messages)
    return worker

  def test_small_side_request_has_independent_output_allowance(self):
    worker = self.worker()
    worker.output_ceiling = 6000
    create = AsyncMock(return_value=Stream())
    with patch("core.gateway.client.chat.completions.create", create):
      result = asyncio.run(worker.stream([{"role": "user", "content": "summarize"}], "none", 0))
    self.assertEqual(result.text, "Done.")
    self.assertEqual(create.call_args.kwargs[worker.token_limit], 6000)

  def test_oversized_side_never_hits_endpoint(self):
    worker = self.worker()
    create = AsyncMock()
    with patch("core.gateway.client.chat.completions.create", create):
      with self.assertRaises(StreamBadRequest):
        asyncio.run(worker.stream([{"role": "user", "content": "x"*90000}], "none", 0))
    create.assert_not_called()

  def test_oversized_worker_never_hits_endpoint(self):
    worker = self.worker()
    worker.prompt_tokens = 22000
    create = AsyncMock()
    with patch("core.gateway.client.chat.completions.create", create):
      with self.assertRaises(StreamBadRequest):
        asyncio.run(worker.stream(worker.messages, "auto", 0))
    create.assert_not_called()

  def test_provider_error_count_anchors_current_request(self):
    worker = self.worker()
    worker.measured_at = 0
    worker.messages.append({"role": "tool", "content": "x"*8000, "tool_call_id": "a"})
    self.assertTrue(worker.learn_context("maximum context length is 20000; 19000 input tokens"))
    self.assertEqual(worker.next_tokens(), 19000)

  def test_image_and_opaque_bytes_count_separately_from_tokens(self):
    with patch.dict(os.environ, {"MODEL_REQUEST_BYTES": "1000"}):
      for field in ("image_url", "encrypted_content"):
        with self.assertRaises(StreamBadRequest):
          Gateway.check_request_bytes({field: "x"*1200})
      Gateway.check_request_bytes({"text": "small"})

  def test_unicode_budget_counts_utf8_bytes(self):
    with patch.dict(os.environ, {"MODEL_REQUEST_BYTES": "100"}):
      with self.assertRaises(StreamBadRequest):
        Gateway.check_request_bytes({"text": "漢"*40})

  def test_failed_finalization_returns_explicit_incomplete_state(self):
    worker = self.worker()
    worker.session.final_message = "Tentative earlier answer."
    worker.complete = AsyncMock(side_effect=StreamBadRequest("context window"))
    answer = asyncio.run(worker.finish("Deadline reached."))
    self.assertEqual(answer, "Tentative earlier answer.")
    self.assertIn("could not be completed", worker.termination_reason)

  def test_successful_deadline_summary_does_not_claim_normal_completion(self):
    worker = self.worker()
    worker.complete = AsyncMock(return_value=SimpleNamespace(text="All complete."))
    self.assertEqual("All complete.", asyncio.run(worker.finish("Time is almost up.")))
    self.assertIn("before normal completion was confirmed", worker.termination_reason)


if __name__ == "__main__":
  unittest.main()
