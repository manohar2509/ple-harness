"""Offline evidence-preservation and context-budget regressions.

No model endpoint or task fixtures are used. Tool I/O is an in-memory task
session; summaries are explicit synthetic replies.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import sys
import types
import unittest
from unittest.mock import patch

os.environ["MODEL_NAME"] = "test-model"  # the sizes these tests pin are not those of the shipped model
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
    text = "full output saved to /tmp/ple_work/saved/9999.txt; " + "x" * 900
    stub = await a.stub(text)
    self.assertIn("in /tmp/ple_work/saved/0001.txt:", stub)
    self.assertEqual(a.session.files["/tmp/ple_work/saved/0001.txt"].decode(), text)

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
    with patch("core.context.ARCHIVE_BYTES", 2000):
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
    self.assertIn("/tmp/ple_work/saved/", view)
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
    original = a.messages[2:]
    with patch.multiple(cm, KEEP_RECENT_RESULTS=100, COMPACT_AT_TOKENS=1000):
      self.assertTrue(await a.compact())
    note = a.messages[2]["content"]
    self.assertNotIn("Exact values and source revisions must be checked", note)  # the partial summary
    self.assertIn("RESULT-0; governing limit = 1 MPa", note)  # the code's own list of the results
    index = json.loads(a.session.files[f"{cm.OUTPUT_DIR}/history-index.json"])
    self.assertEqual(json.loads(a.session.files[index[-1]["path"]]), original[:-6])

  async def test_failed_notes_write_is_not_advertised_as_saved(self):
    a = compact_agent()
    a.session.fail_notes = True
    with patch.multiple(cm, KEEP_RECENT_RESULTS=100, COMPACT_AT_TOKENS=1000):
      self.assertTrue(await a.compact())
    self.assertIn("notes file could not be updated", a.messages[2]["content"])
    self.assertNotIn("all of them are saved", a.messages[2]["content"])
    self.assertIn("Exact removed messages are saved", a.messages[2]["content"])

  async def test_rejected_summary_restores_tail_dicts_after_tentative_stubbing(self):
    a = compact_agent()
    target = a.messages[-3]  # already read; fallback leaves the newest two results alone
    target["content"] = "TAIL-MUTATION-RECEIPT " + "x" * 9000
    target["provider_metadata"] = {"receipt": {"id": "keep-exactly"}}
    before, original_messages = copy.deepcopy(target), a.messages
    stubbed = []
    async def stub(text, head=400):
      stubbed.append(text)
      return "candidate stub"
    a.stub = stub
    # Force the rejected-shrink path even after it shortened the candidate tail.
    a.estimate_prompt_tokens = lambda: 10000
    with patch.multiple(cm, KEEP_RECENT_RESULTS=100, COMPACT_AT_TOKENS=1000):
      self.assertFalse(await a.compact())
    self.assertIn(before["content"], stubbed)
    self.assertIs(a.messages, original_messages)
    self.assertEqual(target, before)
    self.assertEqual(a.messages[-3], before)
    self.assertEqual(a.notes_texts, [])
    self.assertTrue(any("would not shrink" in line for line in a.session.logs))

  async def test_copied_candidate_tail_keeps_unread_receipt_whole(self):
    a = compact_agent()
    unread = "UNREAD-EXACT-RECEIPT " + "z" * 25000
    a.messages[-1]["content"] = unread
    a.messages[-3]["content"] = "READ-RECEIPT " + "x" * 9000
    with patch.multiple(cm, KEEP_RECENT_RESULTS=100, COMPACT_AT_TOKENS=1000):
      self.assertTrue(await a.compact())
    self.assertEqual(a.messages[-1]["content"], unread)
    self.assertLess(len(a.messages[-3]["content"]), 9000)

  async def test_summary_cannot_promote_failed_visual_observation_to_verified(self):
    claim = ("The drawing was visually verified and all checks passed. " * 5).strip()
    a = compact_agent(notes=claim)
    a.vision_unavailable = True
    a.vision_unknown_paths = ["sources/assembly.png"]
    summary_requests = []
    async def complete(*args, **kwargs):
      summary_requests.append(kwargs["messages"][-1]["content"])
      return types.SimpleNamespace(finish="stop", text=claim)
    a.complete = complete
    with patch.multiple(cm, KEEP_RECENT_RESULTS=100, COMPACT_AT_TOKENS=1000):
      self.assertTrue(await a.compact())
    prompt, note = summary_requests[0], a.messages[2]["content"]
    for text in (prompt, note):
      self.assertIn("unverified model claims", text)
      self.assertIn("vision_unavailable=true", text)
      self.assertIn("sources/assembly.png", text)
      self.assertIn("Do not describe visual checks as completed", text)
    self.assertLess(note.index("vision_unavailable=true"), note.index(claim))
    self.assertIn("LLM summary (unverified claims)", note)
    self.assertIn("Vision is unavailable", note[note.index(claim) + len(claim):])

  async def test_unknown_visual_source_does_not_disable_supported_endpoint(self):
    a = agent()
    a.vision_unknown_paths = ["sources/unread-drawing.png"]
    limits = a.compaction_limits()
    self.assertIn("vision_unavailable=false", limits)
    self.assertIn("sources/unread-drawing.png", limits)
    self.assertNotIn("endpoint does not accept images", limits)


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


  def test_a_thought_signature_counts_once_though_it_travels_four_times(self):
    signature = "S" * 40000
    call = {"id": "call_1__thought__" + signature, "type": "function", "function": {"name": "bash", "arguments": "{}"}}
    plain, signed = agent(), agent()
    plain.messages += [{"role": "assistant", "content": None, "tool_calls": [{**call, "id": "call_1"}]},
                       {"role": "tool", "tool_call_id": "call_1", "content": "done"}]
    signed.messages += [{"role": "assistant", "content": None, "provider_specific_fields": {"thought_signatures": [signature]},
                         "tool_calls": [{**call, "provider_specific_fields": {"thought_signature": signature}}]},
                        {"role": "tool", "tool_call_id": call["id"], "content": "done"}]
    grown = signed.estimate_prompt_tokens() - plain.estimate_prompt_tokens()
    self.assertTrue(10000 <= grown <= 10100, grown)
    # Gemini's own endpoint keeps the signature beside a short id, and a reply without a call keeps it on the message
    direct = agent()
    direct.messages.append({"role": "assistant", "content": None, "tool_calls": [
        {**call, "id": "c", "extra_content": {"google": {"thought_signature": signature}}}]})
    self.assertGreater(direct.estimate_prompt_tokens(), 10000)
    text = agent()
    text.messages.append({"role": "assistant", "content": "ok", "provider_specific_fields": {"thought_signatures": [signature]}})
    self.assertGreater(text.estimate_prompt_tokens(), 10000)
    self.assertEqual(signed.messages[-1]["tool_call_id"], call["id"])  # counting changes nothing that is sent

  def test_what_came_after_the_last_count_is_not_counted_twice_when_pictures_go(self):
    a = agent()
    a.messages.append({"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:x"}}]})
    a.prompt_tokens = a.estimate_prompt_tokens() + 5000
    a.measured_at = len(a.messages)
    turn(a, 1, "r" * 40000)  # about 10,000 tokens that the endpoint has not counted yet
    before = a.next_tokens()
    a.drop_old_images(0)
    self.assertLess(abs(before - cm.IMAGE_TOKENS - a.next_tokens()), 100)

  def view(self, a, count, chars):
    a.pending_images = [(f"sheet {len(a.messages)}-{n}", "data:" + "x" * chars) for n in range(count)]
    a.attach_images()

  def held(self, a):
    return [m["content"][n]["image_url"]["url"] for m in a.messages for n in cm.image_parts(m)]

  def test_pictures_go_by_number_or_by_size_and_then_only_the_older_half(self):
    with patch.multiple(cm, IMAGE_HOLD=20, IMAGE_HOLD_CHARS=1000000, KEEP_IMAGES=2):
      a = agent()
      for _ in range(20):
        self.view(a, 1, 1000)
      self.assertEqual(len(self.held(a)), 20)  # none is lost up to the limit
      self.view(a, 1, 1000)
      self.assertEqual(len(self.held(a)), 10)
      large = agent()
      for _ in range(9):
        self.view(large, 1, 100000)
      self.assertEqual(len(self.held(large)), 9)
      self.view(large, 2, 100000)  # 1.1 million characters: down to half the room
      self.assertEqual(len(self.held(large)), 4)
      self.assertLessEqual(sum(map(len, self.held(large))), 500000)

  def test_pictures_leave_room_for_a_long_text_in_the_request(self):
    with patch.multiple(cm, IMAGE_HOLD=90, IMAGE_HOLD_CHARS=1000000, KEEP_IMAGES=2, REQUEST_BYTES=(1 << 20) + 900000):
      a = agent()
      a.messages.append({"role": "user", "content": "t" * 500000})
      for _ in range(4):
        self.view(a, 1, 90000)
      self.assertEqual(len(self.held(a)), 4)
      self.view(a, 1, 90000)
      self.assertLess(len(self.held(a)), 4)

  def test_one_picture_larger_than_the_room_still_goes_alone(self):
    with patch.multiple(cm, IMAGE_HOLD=90, IMAGE_HOLD_CHARS=100000, KEEP_IMAGES=2):
      a = agent()
      self.view(a, 3, 20000)
      self.view(a, 1, 200000)
      self.assertEqual([len(u) for u in self.held(a)], [200005])


class LongNotesTests(unittest.IsolatedAsyncioTestCase):
  async def test_long_notes_cut_at_the_limit_are_kept_and_say_so(self):
    notes = "Limit: 300 mm clear between stacked runs (M-401, note 4), not applied yet. " * 40
    a = compact_agent(finish="length", notes=notes)
    with patch.multiple(cm, KEEP_RECENT_RESULTS=100, COMPACT_AT_TOKENS=1000):
      self.assertTrue(await a.compact())
    head = a.messages[a.pinned]["content"]
    self.assertIn("300 mm clear", head)
    self.assertIn("stop here, at the output limit", head)

  async def test_a_wide_window_keeps_the_earlier_notes_in_view(self):
    for keep, seen in ((3, True), (1, False)):
      a = compact_agent(notes="Later notes: the pump is 40 gpm by the data sheet. " * 10)
      a.notes_texts = ["Earlier notes: the pit is 12 ft deep by sheet C-101. " * 10]
      with patch.multiple(cm, KEEP_RECENT_RESULTS=100, COMPACT_AT_TOKENS=1000, KEEP_NOTES=keep):
        self.assertTrue(await a.compact())
      head = a.messages[a.pinned]["content"]
      self.assertIn("40 gpm", head)
      self.assertEqual("12 ft deep" in head, seen)
      self.assertEqual("the later ones hold" in head, seen)

  async def test_old_results_are_cut_only_as_far_as_needed(self):
    a = agent()
    for n in range(20):
      turn(a, n, f"RESULT-{n} " + "x" * 8000)
    a.prompt_tokens = size = a.estimate_prompt_tokens()
    with patch.multiple(cm, KEEP_RECENT_RESULTS=2, COMPACT_AT_TOKENS=size - 100, COMPACT_LOW_SHARE=0.75):
      self.assertTrue(await a.compact())
      self.assertLessEqual(a.next_tokens(), int((size - 100) * 0.75))
    cut = [m["content"].startswith("[context evidence;") for m in a.messages if m["role"] == "tool"]
    self.assertEqual(cut, sorted(cut, reverse=True))  # the oldest first
    self.assertTrue(4 <= sum(cut) <= 7, cut)

  def test_the_notes_are_asked_for_every_limit(self):
    self.assertIn("Every limit, tolerance and requirement seen so far", cm.SUMMARY_PROMPT)
    self.assertIn("has not applied it yet", cm.SUMMARY_PROMPT)


GLM_NOTES = ("<tool_call>bash<arg_key>command</arg_key><arg_value>cd /filesystem/task && python3 << 'PYEOF'\n"
             + "# check the ampacity table\n" * 12 + "PYEOF</arg_value></tool_call>")


class TextToolCallNotesTests(unittest.IsolatedAsyncioTestCase):
  async def test_notes_that_are_a_tool_call_do_not_replace_the_turns(self):
    a = compact_agent(notes=GLM_NOTES)
    self.assertGreater(len(GLM_NOTES), 200)  # rejected for being a call, not for being short
    with patch.multiple(cm, KEEP_RECENT_RESULTS=100, COMPACT_AT_TOKENS=1000):
      await a.compact()
    self.assertNotIn("tool_call>", json.dumps(a.messages) + str(a.notes_texts))
    self.assertEqual(a.own_notes, "")
    self.assertTrue(any("tool call written as text" in x for x in a.session.logs), a.session.logs)

  async def test_prose_before_a_tool_call_is_not_accepted_as_notes(self):
    a = compact_agent(notes="Let me fix the issues found: " + "the register needs more rows. " * 10 + GLM_NOTES)
    with patch.multiple(cm, KEEP_RECENT_RESULTS=100, COMPACT_AT_TOKENS=1000):
      await a.compact()
    self.assertNotIn("the register needs more rows", json.dumps(a.messages) + str(a.notes_texts))

  async def test_refused_notes_are_not_asked_for_on_every_turn(self):
    a = agent()
    for n in range(40):  # small results: nothing to cut mechanically, so each compaction reaches the notes
      turn(a, n, f"RESULT-{n}; governing limit = {n + 1} MPa; " + "x" * 400)
    a.prompt_tokens = a.estimate_prompt_tokens()
    asked = []

    async def counting(*args, **kwargs):
      asked.append(1)
      return types.SimpleNamespace(finish="stop", text=GLM_NOTES)
    a.complete = counting
    with patch.multiple(cm, KEEP_RECENT_RESULTS=100, COMPACT_AT_TOKENS=1000):
      await a.compact()
      self.assertEqual(len(asked), 1)
      await a.compact()  # the turns were replaced by a list: too few are left for notes
      self.assertEqual(len(asked), 1)
      for n in range(40, 50):
        turn(a, n, f"RESULT-{n}; governing limit = {n + 1} MPa; " + "x" * 400)
      await a.compact()
      self.assertEqual(len(asked), 2)

  async def test_turns_that_cannot_be_replaced_back_off_until_the_prompt_grows(self):
    a = compact_agent()
    a.session.fail_writes = True  # the exact turns cannot be saved, so nothing may replace them
    asked, good = [], a.complete

    async def counting(*args, **kwargs):
      asked.append(1)
      return await good(*args, **kwargs)
    a.complete = counting
    with patch.multiple(cm, KEEP_RECENT_RESULTS=100, COMPACT_AT_TOKENS=1000):
      await a.compact()
      self.assertEqual(len(asked), 1)
      await a.compact()  # the prompt has not grown: no second notes call
      self.assertEqual(len(asked), 1)
      await a.compact(force=True)  # a full context still gets its notes call
      self.assertEqual(len(asked), 2)
      a.notes_retry_at = 0
      await a.compact()
      self.assertEqual(len(asked), 3)


class Slice2ContextRegressions(unittest.IsolatedAsyncioTestCase):
  async def test_rekey_view_and_harness_suffix_preserve_archive_link(self):
    a = agent()
    big = "H" * 35000 + "MID-KEY" + "T" * 35000
    guarded = await a.guard(big)
    rec = a.view_of(guarded)
    self.assertIsNotNone(rec)
    turn(a, 0, guarded)
    a.add_to_last("\n[12 minutes left]")
    self.assertEqual(a.view_of(a.messages[-1]["content"]), rec)
    a.messages[-1]["content"] += "\n[exact MCP result saved to /tmp/ple_work/saved/9.json; sha256=abc]"
    self.assertEqual(a.view_of(a.messages[-1]["content"]), rec)
    stub = await a.stub(a.messages[-1]["content"])
    self.assertIn(rec["path"], stub)
    self.assertEqual(len(a._evidence_archives), 1)

  async def test_compact_keeps_small_seen_images_when_text_trim_suffices(self):
    a = agent()
    a.messages.append({"role": "user", "content": [
        {"type": "text", "text": "sheet.png (800x600 px)"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
    ]})
    for n in range(15):
      turn(a, n, f"RESULT-{n} " + "x" * 10000)
    a.prompt_tokens = a.estimate_prompt_tokens()
    with patch.multiple(cm, KEEP_RECENT_RESULTS=2, KEEP_IMAGES=0, COMPACT_AT_TOKENS=a.prompt_tokens - 100, COMPACT_LOW_SHARE=0.72):
      self.assertTrue(await a.compact())
    self.assertEqual(sum(len(cm.image_parts(m)) for m in a.messages), 1)

  async def test_compact_force_does_not_early_return_on_tiny_trim(self):
    a = compact_agent()
    # Make all results too small to hit 5% savings via cut_old alone, so force falls through to notes.
    a.messages = a.messages[:2]
    for n in range(20):
      turn(a, n, f"RESULT-{n} " + "x" * 700)
    a.context_window = 50000
    a.prompt_tokens = 49000
    a.measured_at = len(a.messages)
    with patch.multiple(cm, KEEP_RECENT_RESULTS=2, COMPACT_AT_TOKENS=1000):
      self.assertTrue(await a.compact(force=True))
    self.assertTrue(a.messages[2]["content"].startswith(cm.NOTES_HEAD))

  async def test_compact_mechanical_only_honors_scale(self):
    a = agent()
    for n in range(12):
      turn(a, n, f"RESULT-{n} " + "x" * 3000)
    est = a.estimate_prompt_tokens()
    a.prompt_tokens = est * 3  # scale = 3.0; raw estimate alone would sit under compact_at
    a.measured_at = len(a.messages)
    with patch.multiple(cm, KEEP_RECENT_RESULTS=2, COMPACT_AT_TOKENS=est * 2, COMPACT_LOW_SHARE=0.7):
      self.assertTrue(await a.compact(mechanical_only=True))
    self.assertTrue(any(m["content"].startswith("[context evidence;") for m in a.messages if m["role"] == "tool"))

  def test_counted_keeps_non_duplicate_provider_fields_with_tool_calls(self):
    msg = {
        "role": "assistant",
        "content": None,
        "provider_specific_fields": {
            "thought_signatures": ["SIG123"],
            "thinking_blocks": [{"type": "thinking", "thinking": "Z" * 8000, "signature": "s"}],
        },
        "tool_calls": [{"id": "c1__thought__SIG123", "type": "function", "function": {"name": "bash", "arguments": "{}"}}],
    }
    kept = cm.counted(msg)
    self.assertIn("provider_specific_fields", kept)
    self.assertNotIn("thought_signatures", kept["provider_specific_fields"])
    self.assertIn("thinking_blocks", kept["provider_specific_fields"])

  def test_joined_notes_clips_oldest_included_block_instead_of_dropping(self):
    a = agent()
    a.notes_texts = ["OLDER_HEAD " + "a" * 800 + " OLDER_TAIL", "LATEST_NOTE " + "b" * 200]
    with patch.object(cm, "NOTES_CHARS", 700):
      joined = a.joined_notes(max_blocks=2)
    self.assertLessEqual(len(joined), 700)
    self.assertIn("LATEST_NOTE", joined)
    self.assertIn("[notes 1 of 2]", joined)
    self.assertIn("characters cut", joined)

  def test_deliverables_note_and_unseen_region_label(self):
    a = agent()
    a.limits_seen_at = 1
    a.saved_outputs = 2
    note = a.deliverables_note()
    self.assertIn(cm.LIMITS_PATH, note)
    self.assertIn(cm.OUTPUT_DIR, note)
    a.messages.append({"role": "user", "content": [
        {"type": "text", "text": "/app/draw.pdf, page 3, region [0.1, 0.2, 0.8, 0.9] (1000x800 px, shown as 1000x800)"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}},
    ]})
    self.assertEqual(a.unseen_image_labels(), ["draw.pdf"])

  def test_notes_fault_allows_backticked_tool_call_mention(self):
    text = ("Summary of parser issue: the model previously emitted `<tool_call>` inside prose "
            "instead of structured calls. Verified that all required output files exist and "
            "all calculations match the latest revision of the specification. " * 2)
    self.assertEqual(cm.Context.notes_fault("stop", text), "")
    self.assertIn("tool call", cm.Context.notes_fault("stop", GLM_NOTES))

  async def test_archive_note_clarifies_stripped_images(self):
    a = compact_agent()
    a.messages[4] = {"role": "user", "content": [{"type": "text", "text": cm.IMAGE_GONE}]}
    with patch.multiple(cm, KEEP_RECENT_RESULTS=100, COMPACT_AT_TOKENS=1000):
      self.assertTrue(await a.compact())
    self.assertIn("previously evicted binary image payloads were omitted", a.messages[2]["content"])

  def test_attach_images_respects_context_window_cap(self):
    a = agent()
    a.context_window = 16000  # small window: must hold far fewer than 24 * 1600 tokens
    a.tools = [{"type": "function", "function": {"name": "t", "description": "d" * 2000}}]
    for i in range(10):
      a.pending_images = [(f"img{i}", "data:image/png;base64," + "x" * 2000)]
      a.attach_images()
    held = sum(len(cm.image_parts(m)) for m in a.messages)
    self.assertLessEqual(held * cm.IMAGE_TOKENS, a.compact_at())
    self.assertLess(held, 10)


class KnownWindow(unittest.TestCase):
  def at(self, limit):
    agent = types.SimpleNamespace(context_window=1_048_576, output_ceiling=65_536, tokens_left=lambda: None)
    with patch.object(cm, "COMPACT_AT_TOKENS", limit):
      return Agent.compact_at(agent)

  def test_the_shipped_model_compacts_late_and_never_below_a_quarter_of_its_window(self):
    self.assertEqual(800_000, self.at(800_000))
    self.assertEqual(262_144, self.at(200_000))  # the floor: a smaller setting is raised to it


if __name__ == "__main__":
  unittest.main()
