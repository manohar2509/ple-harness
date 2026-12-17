"""Offline observability checks: preserve visible claims without logging arguments."""
import asyncio
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.gateway import Reply
from core.telemetry import Telemetry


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

  def test_logging_off_does_not_disable_structured_usage(self):
    worker = Worker()
    with patch("core.telemetry.TURN_LOG", False), patch("core.telemetry.EVENTS", True):
      asyncio.run(worker.log_call(self.reply(), 1.2, False))
    self.assertEqual(worker.calls_made, 1)
    self.assertEqual(worker.session.logs, [])
    self.assertEqual(json.loads(worker.events[0])["kind"], "model_call")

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


if __name__ == "__main__":
  unittest.main()
