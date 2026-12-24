"""Offline observability checks: preserve visible claims without logging arguments."""
import asyncio
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.gateway import Reply
from core.telemetry import Telemetry, tool_state


class Session:
  def __init__(self):
    self.logs = []

  async def log(self, value):
    self.logs.append(value[:20000])


class Worker(Telemetry):
  def __init__(self):
    self.session = Session()
    self.calls_made = 0
    self.reserve = None
    self.events = []
    self.sending_effort = {"reasoning_effort": "low"}


class RunTelemetry(unittest.TestCase):
  def reply(self, text="Still incomplete."):
    result = Reply()
    result.text = text
    result.reasoning = "private-reasoning"
    result.finish = "stop"
    result.calls[0] = {"name": "bash", "arguments": "sensitive-argument"}
    return result

  def test_visible_intermediate_claim_is_preserved(self):
    worker = Worker()
    asyncio.run(worker.log_call(self.reply(), 1.2, False))
    logged = "\n".join(worker.session.logs)
    self.assertIn("Still incomplete.", logged)
    self.assertNotIn("private-reasoning", logged)
    self.assertNotIn("sensitive-argument", logged)
    self.assertTrue(worker.session.logs[-1].startswith("call 1 worker:"))

  def test_escaped_large_reply_stays_valid_after_session_cap(self):
    worker = Worker()
    with patch("core.telemetry.TURN_TEXT_CHARS", 16000):
      asyncio.run(worker.log_call(self.reply("\x01" * 32000), 1.2, False))
    line = next(x for x in worker.session.logs if x.startswith("reply "))
    record = json.loads(line.split(": ", 1)[1])
    self.assertEqual(record["characters"], 32000)
    self.assertTrue(record["truncated"])
    self.assertEqual(len(record["sha256"]), 64)
    self.assertLess(len(line), 20000)

  def test_text_logging_can_be_disabled_independently(self):
    worker = Worker()
    with patch("core.telemetry.TURN_TEXT_CHARS", 0):
      asyncio.run(worker.log_call(self.reply(), 1.2, False))
    self.assertEqual(len(worker.session.logs), 1)
    self.assertTrue(worker.session.logs[0].startswith("call "))

  def test_malformed_provider_unicode_cannot_fail_a_successful_call(self):
    worker = Worker()
    asyncio.run(worker.log_call(self.reply("ok \ud800"), 1.2, False))
    line = next(x for x in worker.session.logs if x.startswith("reply "))
    line.encode("utf-8")
    self.assertEqual(json.loads(line.split(": ", 1)[1])["text"], "ok \ud800")

  def test_side_call_seconds_tracked_separately(self):
    worker = Worker()
    asyncio.run(worker.log_call(self.reply(), 250.0, False))
    asyncio.run(worker.log_call(self.reply(), 12.0, True))
    self.assertEqual(worker.call_seconds, [250.0])
    self.assertEqual(worker.side_call_seconds, [12.0])

  def test_tool_state_and_timed_tool_elapsed_consistency(self):
    self.assertEqual(tool_state("ok"), (True, "ok", "ok"))
    self.assertEqual(tool_state("error: boom"), (False, "error", "error"))
    self.assertEqual(tool_state("exit code 2\nerr"), (False, "exit 2", "failed (exit 2)"))
    self.assertEqual(tool_state("exit code 0\n(timed out after 10 s)"), (False, "timed out", "timed out"))
    worker = Worker()
    async def fake_run_tool(name, args):
      return "exit code 3\nbad"
    async def fake_flush():
      pass
    worker.run_tool = fake_run_tool
    worker.flush_events = fake_flush
    asyncio.run(worker.timed_tool("bash", {"command": "false"}))
    event = json.loads(worker.events[-1])
    self.assertEqual(event["state"], "exit 3")
    self.assertIn("failed (exit 3)", worker.session.logs[-1])
    self.assertIn(f"{event['seconds']:.1f}s", worker.session.logs[-1])


if __name__ == "__main__":
  unittest.main()
