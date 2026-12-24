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
    with patch("core.gateway.REQUEST_BYTES", 1000):
      for field in ("image_url", "encrypted_content"):
        with self.assertRaises(StreamBadRequest):
          Gateway.check_request_bytes({field: "x"*1200})
      Gateway.check_request_bytes({"text": "small"})

  def test_unicode_budget_counts_utf8_bytes(self):
    with patch("core.gateway.REQUEST_BYTES", 100):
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

  def test_side_call_scales_admission_and_does_not_mutate_max_output(self):
    worker = self.worker()
    worker.output_ceiling = 6000
    worker.max_output = 5000
    worker.messages = [{"role": "user", "content": "x" * 4000}]
    worker.measured_at = 1
    worker.prompt_tokens = 2000  # ~2x scale (approx 1000 est)
    create = AsyncMock(return_value=Stream())
    with patch("core.gateway.client.chat.completions.create", create):
      asyncio.run(worker.stream([{"role": "user", "content": "y" * 2000}], "none", 0, no_tools=True))
    self.assertEqual(worker.max_output, 5000)
    self.assertEqual(worker.output_ceiling, 6000)
    # Oversized when scaled 2x should be rejected before hitting the endpoint.
    create.reset_mock()
    worker.context_window = 5000
    with patch("core.gateway.client.chat.completions.create", create):
      with self.assertRaises(StreamBadRequest):
        asyncio.run(worker.stream([{"role": "user", "content": "y" * 20000}], "none", 0, no_tools=True))
    create.assert_not_called()

  def test_stream_options_fallback_and_tight_drop_effort(self):
    worker = self.worker()
    self.assertTrue(asyncio.run(worker.remedy("Unsupported parameter: 'stream_options.include_usage'")))
    self.assertTrue(worker.stream_options_off)
    worker.effort = {"reasoning_effort": "high"}
    self.assertTrue(worker.drop_effort("reasoning_effort 'high' is too low for this request"))
    self.assertEqual(worker.effort, {})
    worker.effort = {"reasoning_effort": "high"}
    self.assertTrue(worker.drop_effort("reasoning_effort minimum is low"))
    self.assertEqual(worker.effort, {})
    worker.effort = {"reasoning_effort": "max"}
    self.assertTrue(worker.drop_effort("Unsupported value for reasoning_effort. Supported values are: low, medium, high"))
    self.assertEqual(worker.effort, {"reasoning_effort": "high"})

  def test_normal_finish_reasoning_delta_fallback_ids_and_pinned_notes(self):
    from core.gateway import normal_finish
    self.assertEqual(normal_finish("SAFETY"), "content_filter")
    self.assertEqual(normal_finish("MALFORMED_FUNCTION_CALL"), "malformed_function_call")
    worker = self.worker()
    worker.pinned = 1
    worker.cache_off = False
    worker.messages = [{"role": "system", "content": "sys"}, {"role": "user", "content": "u1"}]
    captured = {}
    class ListReasoningStream:
      def __aiter__(self):
        async def chunks():
          yield SimpleNamespace(usage=None, choices=[SimpleNamespace(
              finish_reason="tool_calls",
              delta=SimpleNamespace(
                  content="",
                  reasoning=[{"text": "step1 "}, {"thinking": "step2"}],
                  tool_calls=[
                      SimpleNamespace(index=0, id="dup__thought__SIGA", function=SimpleNamespace(name="bash", arguments="{}")),
                      SimpleNamespace(index=1, id="dup__thought__SIGB", function=SimpleNamespace(name="bash", arguments="{}")),
                  ],
              ),
          )])
        return chunks()
    async def fake_create(**kwargs):
      captured.update(kwargs)
      return ListReasoningStream()
    side = [worker.messages[0], {"role": "user", "content": "notes prompt"}]
    with patch("core.gateway.client.chat.completions.create", side_effect=fake_create), patch("core.gateway.CACHE_MARK", True):
      reply = asyncio.run(worker.stream(side, "none", 0, no_tools=True))
    self.assertEqual(reply.reasoning, "step1 step2")
    ids = [c["id"] for c in reply.calls.values()]
    self.assertNotEqual(ids[0], ids[1])
    self.assertTrue(ids[1].endswith("__thought__SIGB"), ids)

  def test_report_passes_written_when_supported_and_http500_drop_images_strict(self):
    from core.gateway import _STRICT_VISION_500
    self.assertIsNone(_STRICT_VISION_500.search("internal image service error"))
    self.assertIsNotNone(_STRICT_VISION_500.search("model does not support images"))
    worker = self.worker()
    seen = []
    async def usage5(model, inp, out, cached, cache_write_tokens=0):
      seen.append((model, inp, out, cached, cache_write_tokens))
    worker.session.usage = usage5
    reply = SimpleNamespace(usage=SimpleNamespace(
        prompt_tokens=10, completion_tokens=5, prompt_tokens_details=None,
        model_extra={"cache_read_input_tokens": 100, "cache_creation_input_tokens": 25},
    ))
    asyncio.run(worker.report(reply))
    self.assertEqual(seen[0][4], 25)

  def test_util_fixes_usage_merged_thinking_clip_image_and_schema(self):
    from PIL import Image
    import io
    from core.util import clip, drop_thinking, encode_image, merged, reasoning_tokens, schema_problems, usage_counts
    # Anthropic native input_tokens >= cached + written
    u = SimpleNamespace(input_tokens=500, output_tokens=20, cache_read_input_tokens=200, cache_creation_input_tokens=100,
                        completion_tokens_details=SimpleNamespace(reasoning_tokens=17))
    self.assertEqual(usage_counts(u), (800, 200, 100, 20))
    self.assertEqual(reasoning_tokens(u), 17)
    self.assertEqual(merged(["a", "b"], ["b", "c"]), ["a", "b", "c"])
    msg = {"role": "assistant", "thinking_blocks": [{"thinking": "unsigned"}],
           "provider_specific_fields": {"thinking_blocks": [{"thinking": "unsigned"}], "other": 1}}
    drop_thinking(msg, unless=lambda b: bool(b.get("signature")))
    self.assertNotIn("thinking_blocks", msg)
    self.assertNotIn("thinking_blocks", msg["provider_specific_fields"])
    self.assertEqual(msg["provider_specific_fields"]["other"], 1)
    self.assertEqual(clip("hello", 0), "")
    # 16-bit TIFF normalization
    img16 = Image.new("I;16", (4, 4), 32768)
    buf = io.BytesIO()
    img16.save(buf, format="TIFF")
    url, _ = encode_image(buf.getvalue(), 1, [0.0, 0.0, 1.0, 1.0])
    self.assertTrue(url.startswith("data:image/png;base64,"))
    # Schema bounds, pattern, $ref, anyOf, cyclic ref guard
    cyclic = {"$defs": {"Node": {"type": "object", "properties": {"next": {"$ref": "#/$defs/Node"}, "n": {"type": "integer", "minimum": 1, "maximum": 5}}}},
              "type": "object", "properties": {"root": {"$ref": "#/$defs/Node"}, "tag": {"type": "string", "pattern": "^[a-z]+$"},
                                              "arr": {"type": "array", "minItems": 1, "maxItems": 2},
                                              "choice": {"anyOf": [{"type": "string"}, {"type": "integer"}]}}}
    self.assertEqual(schema_problems(cyclic, {"root": {"n": 3}, "tag": "ok", "arr": [1], "choice": "hi"}), [])
    self.assertTrue(schema_problems(cyclic, {"root": {"n": 10}}))
    self.assertTrue(schema_problems(cyclic, {"tag": "BAD123"}))
    self.assertTrue(schema_problems(cyclic, {"arr": []}))
    self.assertTrue(schema_problems(cyclic, {"choice": [1, 2]}))


if __name__ == "__main__":
  unittest.main()
