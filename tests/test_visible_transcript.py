"""Offline diagnostic trace coverage; no provider, Docker or network calls."""

import asyncio
import io
import json
import os
import base64
import shlex
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from visible_transcript import Transcript, Redactor, decode, known_secrets, project_messages
from diagnostic_serve import DiagnosticAgent, MANIFEST
from harness import Agent
from core.gateway import Reply
from test_correctness import Session


class VisibleTranscript(unittest.TestCase):
  def test_large_unicode_answers_and_raw_arguments_round_trip_without_clipping(self):
    stream = io.StringIO()
    trace = Transcript(stream=stream, backup=None)
    text = "engineering 雪 " * 20000
    arguments = '{"command": "' + "very long literal " * 5000 + '"}'
    trace.emit("model_reply", text=text, arguments=arguments)
    trace.emit("transcript_end")
    events = decode(stream.getvalue().splitlines())
    self.assertEqual(text, events[0]["text"])
    self.assertEqual(arguments, events[0]["arguments"])
    self.assertTrue(all(len(line) < 10000 for line in stream.getvalue().splitlines()))

  def test_missing_event_chunk_and_end_are_detected(self):
    stream = io.StringIO()
    trace = Transcript(stream=stream, backup=None)
    trace.emit("start")
    trace.emit("second", text="evidence")
    trace.emit("transcript_end")
    lines = stream.getvalue().splitlines()
    for shortened in (lines[1:], lines[:-1], [lines[0], lines[-1]]):
      with self.assertRaises(ValueError):
        decode(shortened)

  def test_multichunk_payload_is_complete_and_a_missing_middle_is_detected(self):
    stream = io.StringIO()
    trace = Transcript(stream=stream, backup=None)
    payload = base64.b64encode(os.urandom(40000)).decode()
    trace.emit("tool_result", observation=payload)
    trace.emit("transcript_end")
    lines = stream.getvalue().splitlines()
    self.assertGreater(len(lines), 3)
    self.assertEqual(payload, decode(lines)[0]["observation"])
    with self.assertRaisesRegex(ValueError, "missing transcript chunk"):
      decode(lines[:1] + lines[2:])

  def test_known_secret_auth_fields_and_hidden_provider_fields_never_enter_trace(self):
    secret = "synthetic-backend-credential-123456"
    redactor = Redactor([secret])
    messages = [{"role": "assistant", "content": "<think>PRIVATE_REASONING</think>Visible " + secret,
                 "reasoning_content": "PRIVATE_REASONING", "thinking_blocks": [{"text": "PRIVATE_REASONING"}],
                 "provider_specific_fields": {"headers": {"Authorization": secret}},
                 "tool_calls": [{"id": "c1", "function": {"name": "write_file", "arguments": json.dumps({"api_key": secret, "path": "result.txt"})}}]}]
    projected = project_messages(messages, redactor)
    rendered = json.dumps(projected)
    self.assertNotIn(secret, rendered)
    self.assertNotIn("PRIVATE_REASONING", rendered)
    self.assertNotIn("headers", rendered)
    self.assertIn("REDACTED_AUTH_FIELD", rendered)
    self.assertIn("MODEL_PROXY_KEY", {"MODEL_PROXY_KEY": secret})
    self.assertIn(secret, known_secrets({"MODEL_PROXY_KEY": secret}))
    self.assertEqual([], known_secrets({"TOKEN_LIMIT": "max_tokens", "MAX_OUTPUT_TOKENS": "65536"}))
    self.assertIn("ghp_1234567890", known_secrets({"AUTH_TOKEN": "ghp_1234567890"}))
    img_msgs = [{"role": "user", "content": [
        {"type": "text", "text": "Drawing A"},
        {"type": "image_url", "label": "sheet1.png", "image_url": {"url": "data:image/png;base64," + base64.b64encode(b"x" * 100).decode()}},
    ]}]
    img_proj = project_messages(img_msgs, redactor)
    img_block = img_proj[0]["content"][1]
    self.assertEqual(img_block["image_url"]["mime"], "image/png")
    self.assertEqual(img_block["image_url"]["bytes"], 100)
    self.assertEqual(img_block["label"], "sheet1.png")
    self.assertNotIn("base64,", json.dumps(img_proj))

  def test_backup_and_live_stream_merge_and_deduplicate(self):
    with tempfile.TemporaryDirectory() as folder:
      stream = io.StringIO()
      backup = Path(folder, "trace.jsonl")
      trace = Transcript(stream=stream, backup=str(backup))
      ref = trace.blob({"role": "user", "content": "Read the sources."})
      self.assertEqual(ref, trace.blob({"role": "user", "content": "Read the sources."}))
      trace.emit("transcript_end")
      events = decode(stream.getvalue().splitlines() + backup.read_text().splitlines())
      self.assertEqual(["visible_blob", "transcript_end"], [e["kind"] for e in events])

  def test_diagnostic_subclass_preserves_worker_notes_and_visible_tool_payloads(self):
    with tempfile.TemporaryDirectory() as folder:
      session = Session(Path(folder), "Write output/result.csv.")
      output = io.StringIO()
      session._visible_trace = Transcript(stream=output, backup=None)
      worker = DiagnosticAgent(session)
      worker.messages = [{"role": "user", "content": "Write the result."}]
      side = [{"role": "user", "content": "Summarize the work so far."}]
      reply = Reply()
      reply.text, reply.reasoning, reply.finish = "Visible answer", "NEVER_LOG_THOUGHT", "tool_calls"
      raw = '{"command": "' + "literal data " * 3000 + '"}'
      reply.calls = {0: {"id": "c1", "name": "bash", "arguments": raw}}
      async def exercise():
        with patch.object(Agent, "stream", return_value=reply):
          self.assertIs(reply, await worker.stream(worker.messages, "auto", 10))
          self.assertIs(reply, await worker.stream(side, "auto", 10))
        with patch.object(Agent, "run_tool", return_value="exact tool result " * 3000):
          await worker.run_tool("bash", {"command": "literal"})
      asyncio.run(exercise())
      session._visible_trace.emit("transcript_end")
      events = decode(output.getvalue().splitlines())
      replies = [e for e in events if e["kind"] == "model_reply"]
      self.assertEqual(["worker", "notes"], [e["actor"] for e in replies])
      self.assertEqual(raw, replies[0]["tool_calls"][0]["arguments"])
      self.assertTrue(any(e.get("observation") == "exact tool result " * 3000 for e in events))
      self.assertNotIn("NEVER_LOG_THOUGHT", json.dumps(events))

  def test_output_manifest_distinguishes_missing_requested_files_and_saved_outputs(self):
    with tempfile.TemporaryDirectory() as folder:
      session = Session(Path(folder), "Write output/missing.csv.")
      saved = Path(session.workdir, "output/saved.csv")
      saved.parent.mkdir()
      saved.write_text("item,value\nA,1\n")
      command = "python3 -c " + shlex.quote(MANIFEST) + " " + shlex.quote(session.workdir) + " " + shlex.quote(json.dumps(["output/missing.csv"]))
      observed = asyncio.run(session.exec(command))
      rows = json.loads(observed["output"])
      self.assertFalse(rows[0]["regular"])
      self.assertEqual("output/missing.csv", rows[0]["requested"])
      self.assertEqual(str(saved), rows[1]["path"])
      self.assertEqual(hashlib.sha256(saved.read_bytes()).hexdigest(), rows[1]["sha256"])

  def test_interrupted_reply_gap_is_explicit_in_error_and_final_capture_receipt(self):
    with tempfile.TemporaryDirectory() as folder:
      session = Session(Path(folder))
      output = io.StringIO()
      session._visible_trace = Transcript(stream=output, backup=None)
      agent = DiagnosticAgent(session)
      agent.messages = [{"role": "user", "content": "Read the sources."}]
      async def interrupted(*args, **kwargs):
        raise TimeoutError("synthetic interrupted stream")
      async def exercise():
        with patch.object(Agent, "stream", interrupted):
          with self.assertRaises(TimeoutError):
            await agent.stream(agent.messages, "auto", 10)
      asyncio.run(exercise())
      session._visible_trace.emit("transcript_end")
      events = decode(output.getvalue().splitlines())
      error = next(e for e in events if e["kind"] == "model_error")
      self.assertTrue(error["partial_reply_unavailable"])
      self.assertTrue(error["usage_unknown"])
      receipt = events[-1]["capture_receipt"]
      self.assertFalse(receipt["all_received_values_captured"])
      self.assertEqual("partial_model_reply_unavailable", receipt["known_gaps"][0]["kind"])

  def test_actor_honors_role_and_logs_post_fallback_effort(self):
    with tempfile.TemporaryDirectory() as folder:
      session = Session(Path(folder))
      output = io.StringIO()
      session._visible_trace = Transcript(stream=output, backup=None)
      agent = DiagnosticAgent(session)
      agent.role = "checker"
      agent.effort = {"reasoning_effort": "high"}
      agent.messages = [{"role": "user", "content": "Check."}]
      reply = Reply()
      reply.text, reply.finish = "Checked.", "stop"
      async def fake_stream(self_agent, *args, **kwargs):
        self_agent.sending_effort = {"reasoning_effort": "low"}
        return reply
      async def exercise():
        with patch.object(Agent, "stream", fake_stream):
          await agent.stream(agent.messages, "auto", 10, effort="medium")
      asyncio.run(exercise())
      session._visible_trace.emit("transcript_end")
      events = decode(output.getvalue().splitlines())
      reply_ev = next(e for e in events if e["kind"] == "model_reply")
      self.assertEqual(reply_ev["actor"], "checker")
      self.assertEqual(reply_ev["effort"], "low")


if __name__ == "__main__":
  unittest.main()
