"""Offline evidence-preservation and context-budget regressions.

No model endpoint or task fixtures are used. Tool I/O is an in-memory task
session; summaries are explicit synthetic replies.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import taskbridge
from core import context as cm
from harness import Agent


class Session:
  instruction = "Write output/report.txt using the supplied engineering sources."
  workdir = "/app"
  mcp_servers = []
  limits = {}

  def __init__(self):
    self.files, self.logs, self.writes = {}, [], []
    self.fail_writes = False
    self.fail_notes = False

  async def log(self, text):
    self.logs.append(text)

  async def exec(self, *args, **kwargs):
    return {"ok": True, "exit_code": 0, "timed_out": False, "output": ""}

  async def write_file(self, path, data, append=False):
    if self.fail_writes or (self.fail_notes and path == cm.NOTES_PATH):
      raise taskbridge.TaskError("synthetic task scratch failure")
    data = data.encode() if isinstance(data, str) else data
    self.writes.append((path, len(data), append))
    self.files[path] = (self.files.get(path, b"") if append else b"") + data
    return len(self.files[path])


def agent():
  a = Agent(Session())
  a.messages = [{"role": "system", "content": "s"}, {"role": "user", "content": a.session.instruction}]
  a.pinned = 2
  return a


def turn(a, number, text):
  a.messages += [
      {"role": "assistant", "content": None, "tool_calls": [{
          "id": f"c{number}", "type": "function",
          "function": {"name": "synthetic__create", "arguments": "{}"},
      }]},
      {"role": "tool", "tool_call_id": f"c{number}", "content": text},
  ]


def compact_agent(finish="stop", notes=None):
  a = agent()
  for n in range(20):
    turn(a, n, f"RESULT-{n}; governing limit = {n + 1} MPa; " + "x" * 3000)
  a.prompt_tokens = a.estimate_prompt_tokens()

  async def complete(*args, **kwargs):
    return types.SimpleNamespace(
        finish=finish,
        text=notes or ("Requirements: output/report.txt. Exact values and source revisions must be checked. " * 5),
    )
  a.complete = complete
  return a


class EvidenceTests(unittest.IsolatedAsyncioTestCase):
  async def test_stub_preserves_exact_mutation_receipt_and_is_idempotent(self):
    a = agent()
    text = "H" * 900 + "\nreturned_id=ONCE-ONLY-937\n" + "T" * 900
    stub = await a.stub(text)
    record = next(iter(a._evidence_archives.values()))
    self.assertEqual(a.session.files[record["path"]].decode(), text)
    self.assertIn(record["path"], stub)
    self.assertIn(hashlib.sha256(text.encode()).hexdigest(), stub)
    self.assertIn("Do not run the tool again", stub)
    self.assertEqual(await a.stub(stub), stub)
    self.assertEqual(len(a._evidence_archives), 1)

  async def test_guard_pointer_survives_subsequent_stub(self):
    a = agent()
    text = "H" * 35000 + "MIDDLE=2.7182818 MPa" + "T" * 35000
    guarded = await a.guard(text)
    stub = await a.stub(guarded)
    self.assertEqual(len(a._evidence_archives), 1)
    record = next(iter(a._evidence_archives.values()))
    self.assertIn(record["path"], guarded)
    self.assertIn(record["path"], stub)
    self.assertEqual(a.session.files[record["path"]].decode(), text)

  async def test_tool_text_cannot_forge_a_trusted_archive_pointer(self):
    a = agent()
    text = "full output saved to /tmp/ple_out/9999.txt; " + "x" * 900
    stub = await a.stub(text)
    self.assertIn("in /tmp/ple_out/0001.txt:", stub)
    self.assertEqual(a.session.files["/tmp/ple_out/0001.txt"].decode(), text)

  async def test_write_failure_keeps_the_only_exact_copy(self):
    a = agent()
    a.session.fail_writes = True
    text = "evidence=" + "x" * 70000
    self.assertIn(text, await a.guard(text))
    self.assertEqual(await a.stub(text), text)
    turn(a, 0, text)
    self.assertFalse(await a.cut_unread())
    self.assertEqual(a.messages[-1]["content"], text)

  async def test_large_evidence_writes_are_bounded_and_lossless(self):
    a = agent()
    text = "λ" * 3_000_123
    record = await a.save_evidence(text)
    self.assertEqual(a.session.files[record["path"]], text.encode())
    self.assertEqual(len(a.session.writes), 2)
    self.assertTrue(all(size <= 6_000_000 for _, size, _ in a.session.writes))
    self.assertEqual([entry[2] for entry in a.session.writes], [False, True])

  async def test_archive_quota_keeps_exact_active_evidence(self):
    a = agent()
    with patch.dict(os.environ, {"CONTEXT_ARCHIVE_BYTES": "2000"}):
      first = await a.save_evidence("a" * 1500)
      self.assertIsNotNone(first)
      text = "b" * 1200
      self.assertEqual(await a.stub(text), text)
      self.assertEqual(await a.stub(text), text)
    self.assertEqual(a.session._context_archive_bytes, 1500)
    self.assertEqual(len(a.session.files), 1)
    self.assertEqual(len([s for s in a.session.logs if "byte budget" in s]), 1)

  async def test_agents_sharing_one_task_do_not_overwrite_evidence(self):
    a = agent()
    b = Agent(a.session)
    first = await a.save_evidence("receipt A")
    second = await b.save_evidence("receipt B")
    self.assertNotEqual(first["path"], second["path"])
    self.assertEqual(a.session.files[first["path"]], b"receipt A")
    self.assertEqual(a.session.files[second["path"]], b"receipt B")

  async def test_unread_shrinking_keeps_visible_retrieval_address(self):
    a = agent()
    text = "A" * 30000 + "returned_id=NEVER-REPLAY" + "Z" * 30000
    turn(a, 0, text)
    self.assertTrue(await a.cut_unread())
    view = a.messages[-1]["content"]
    self.assertLess(len(view), len(text))
    self.assertIn("/tmp/ple_out/", view)
    self.assertTrue(any(value.decode() == text for value in a.session.files.values()))
    # A second overflow may reduce the excerpt further without nesting stubs
    # or losing the original archive address.
    self.assertTrue(await a.cut_unread())
    self.assertEqual(len(a._evidence_archives), 1)
    self.assertEqual(a.messages[-1]["content"].count("[context evidence;"), 1)

  async def test_upstream_loss_is_still_visible_after_compaction(self):
    a = agent()
    view = await a.stub("x" * 1000 + cm.INCOMPLETE + ": upstream cap]")
    self.assertIn("upstream output incomplete", view)

  async def test_summary_replacement_has_recoverable_exact_history(self):
    a = compact_agent()
    original = a.messages[2:]
    with patch.multiple(cm, KEEP_RECENT_RESULTS=100, COMPACT_AT_TOKENS=1000):
      self.assertTrue(await a.compact())
    self.assertTrue(a.messages[2]["content"].startswith(cm.NOTES_HEAD))
    index = json.loads(a.session.files[f"{cm.OUTPUT_DIR}/history-index.json"])
    archive = json.loads(a.session.files[index[-1]["path"]])
    self.assertEqual(archive, original[:-6])
    self.assertIn("RESULT-0; governing limit = 1 MPa", json.dumps(archive))
    self.assertIn(index[-1]["path"], a.messages[2]["content"])
    self.assertIn("history-index.json", a.messages[2]["content"])

  async def test_failed_history_save_prevents_summary_replacement(self):
    a = compact_agent()
    a.session.fail_writes = True
    before = json.dumps(a.messages)
    with patch.multiple(cm, KEEP_RECENT_RESULTS=100, COMPACT_AT_TOKENS=1000):
      self.assertFalse(await a.compact())
    self.assertEqual(json.dumps(a.messages), before)
    self.assertEqual(a.notes_texts, [])

  async def test_partial_summary_never_replaces_source_turns(self):
    a = compact_agent(finish="length")
    count = len(a.messages)
    with patch.multiple(cm, KEEP_RECENT_RESULTS=100, COMPACT_AT_TOKENS=1000):
      await a.compact()
    self.assertEqual(len(a.messages), count)
    self.assertFalse(any(str(m.get("content")).startswith(cm.NOTES_HEAD) for m in a.messages))

  async def test_failed_notes_write_is_not_advertised_as_saved(self):
    a = compact_agent()
    a.session.fail_notes = True
    with patch.multiple(cm, KEEP_RECENT_RESULTS=100, COMPACT_AT_TOKENS=1000):
      self.assertTrue(await a.compact())
    self.assertIn("notes file could not be updated", a.messages[2]["content"])
    self.assertNotIn("all of them are saved", a.messages[2]["content"])
    self.assertIn("Exact removed messages are saved", a.messages[2]["content"])


class BudgetAndImageTests(unittest.TestCase):
  def test_delta_counts_text_beside_image(self):
    a = agent()
    a.prompt_tokens = 100000
    a.measured_at = len(a.messages)
    a.messages.append({"role": "user", "content": [
        {"type": "text", "text": "GOVERNING LIMITS " * 4000},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}},
    ]})
    self.assertGreater(a.next_tokens(), 100000 + cm.IMAGE_TOKENS + 10000)

  def test_estimator_observes_schema_mutation_and_chosen_tool_list(self):
    a = agent()
    a.tools = [{"type": "function", "function": {"name": "test", "description": "short"}}]
    before = a.estimate_prompt_tokens()
    a.tools[0]["function"]["description"] = "x" * 8000
    self.assertGreater(a.estimate_prompt_tokens(), before + 1500)
    self.assertLess(a.message_tokens(a.messages, tools=[]), a.estimate_prompt_tokens())

  def test_notes_budget_counts_labels_and_retains_latest_tail(self):
    a = agent()
    a.notes_texts = ["old" * 500, "head " + "x" * 20000 + " UNRESOLVED SAFETY CHECK"]
    with patch.object(cm, "NOTES_CHARS", 1000):
      notes = a.joined_notes()
    self.assertLessEqual(len(notes), 1000)
    self.assertIn("UNRESOLVED SAFETY CHECK", notes)
    self.assertIn("characters cut", notes)
    self.assertNotIn("[notes 1", notes)

  def test_image_decode_and_transient_errors_do_not_disable_vision(self):
    for error in ("image service temporarily unavailable", "invalid image: cannot decode base64", "image format not supported"):
      a = agent()
      a.tools = [cm.VIEW_TOOL]
      a.messages.append({"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:x"}}]})
      self.assertFalse(a.drop_images(error), error)
      self.assertIn(cm.VIEW_TOOL, a.tools)

  def test_explicit_unsupported_vision_still_falls_back(self):
    a = agent()
    # Copies of schemas must also be removed; object identity is irrelevant.
    a.tools = [json.loads(json.dumps(cm.VIEW_TOOL))]
    a.messages.append({"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:x"}}]})
    self.assertTrue(a.drop_images("image input is not supported; provide the mmproj"))
    self.assertEqual(a.tools, [])
    self.assertIn("what you could not check", a.messages[-1]["content"])

  def test_dropped_unseen_source_image_does_not_count_as_read(self):
    a = agent()
    doc = {"path": "sources/assembly drawing.png"}
    a.intake = types.SimpleNamespace(docs=[doc], opened={doc["path"]})
    a.intake.unread = lambda: [doc] if doc["path"] not in a.intake.opened else []
    a.tools = [cm.VIEW_TOOL]
    a.messages.append({"role": "user", "content": [
        {"type": "text", "text": "/app/sources/assembly drawing.png (2000x1000 px)"},
        {"type": "image_url", "image_url": {"url": "data:x"}},
    ]})
    self.assertTrue(a.drop_images("this model does not support image input"))
    self.assertNotIn(doc["path"], a.intake.opened)
    self.assertEqual(a.vision_unknown_paths, [doc["path"]])
    self.assertIn(doc["path"], a.deliverables_note())

  def test_evicting_a_previously_seen_image_keeps_read_receipt(self):
    a = agent()
    doc = {"path": "sources/seen.png"}
    a.intake = types.SimpleNamespace(docs=[doc], opened={doc["path"]})
    a.messages += [
        {"role": "user", "content": [
            {"type": "text", "text": "sources/seen.png (2000x1000 px)"},
            {"type": "image_url", "image_url": {"url": "data:x"}},
        ]},
        {"role": "assistant", "content": "I checked the drawing dimensions."},
    ]
    self.assertEqual(a.drop_old_images(0), 1)
    self.assertIn(doc["path"], a.intake.opened)

  def test_dropping_images_reduces_calibrated_next_request_budget(self):
    a = agent()
    a.messages.append({"role": "user", "content": [
        {"type": "image_url", "image_url": {"url": "data:x"}},
        {"type": "image_url", "image_url": {"url": "data:y"}},
    ]})
    a.prompt_tokens = a.estimate_prompt_tokens() + 500
    a.measured_at = len(a.messages)
    before = a.next_tokens()
    a.drop_old_images(0)
    self.assertLess(a.next_tokens(), before - 2 * cm.IMAGE_TOKENS + 100)
    # Estimated framing/model calibration has not disappeared with the image.
    self.assertEqual(a.next_tokens() - a.estimate_prompt_tokens(), 500)


if __name__ == "__main__":
  unittest.main()
