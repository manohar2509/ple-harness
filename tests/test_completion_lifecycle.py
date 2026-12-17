"""Offline regressions for completion, evidence and bounded independent review.

Fixtures are synthetic tasks. No evaluator, grader, answer key or model is used.
"""

import asyncio
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from harness import Agent
import harness
import checks
from core.gateway import Reply
from stages import ledger, quality, review, snapshot
from test_correctness import Session


class CompletionLifecycle(unittest.TestCase):
  def setUp(self):
    self.directory = tempfile.TemporaryDirectory(prefix="ple-completion-")
    self.session = Session(Path(self.directory.name), "Write `output/result.csv` with the source values.")
    self.agent = Agent(self.session)
    self.agent.tool_calls_run = 1
    p = Path(self.session.workdir, "output/result.csv")
    p.parent.mkdir()
    p.write_text("item,value\nB1,12.5\n")

  def tearDown(self):
    self.directory.cleanup()

  def run_async(self, operation):
    return asyncio.run(operation)

  def source_scan(self, opened=()):
    doc = {"path": "docs/criteria.txt", "chars": 100, "passage": "B1 requires 12.5 kN."}
    scan = SimpleNamespace(opened=set(opened), inspected=set(), docs=[doc], key=[doc])
    scan.unread = lambda: [] if doc["path"] in scan.opened else [doc]
    scan.text_path = lambda d: "/tmp/ple_work/text/" + d["path"] + ".txt"
    self.agent.intake = scan
    self.agent.audit_unread_excerpt = AsyncMock(return_value="")
    return scan

  def test_open_task_asks_alone_trigger_audit_instead_of_clean_acceptance(self):
    self.run_async(self.agent.seed_ledger())
    note = self.run_async(self.agent.audit_note("Done."))
    self.assertIn("rows remain unverified", note)
    self.assertIn("T01", note)
    self.assertTrue(self.agent.audit_open)
    self.assertFalse(any("nothing to fix" in log for log in self.session.logs))

  def test_unread_sources_persist_beyond_excerpt_round_limit(self):
    self.source_scan()
    self.agent.audit_rounds = 2
    with patch.object(quality, "AUDIT_UNREAD_ROUNDS", 2):
      note = self.run_async(self.agent.audit_note("Done."))
    self.assertIn("docs/criteria.txt", note)
    self.assertIn("unread 1", self.session.logs[-1])
    self.agent.audit_unread_excerpt.assert_not_called()

  def test_unknown_check_scope_is_an_audit_deficit(self):
    async def unknown():
      self.agent.unchecked = ["UNKNOWN: a member could not be inspected"]
      return []
    self.agent.code_faults = unknown
    note = self.run_async(self.agent.audit_note("Done."))
    self.assertIn("UNKNOWN is not a pass", note)
    self.assertIn("member could not be inspected", note)

  def test_partial_check_scope_cannot_rank_or_roll_back_a_repair(self):
    async def partially_checked():
      self.agent.unchecked = ["UNKNOWN: archive members beyond the inspection cap were not inspected"]
      return ["output/plan.dxf: corrupt header"]
    self.agent.code_faults = partially_checked
    self.assertIsNone(self.run_async(self.agent.fault_list()))
    self.assertIsNone(self.run_async(self.agent.fault_count()))
    self.agent.review_baseline, self.agent.review_faults = 0, []
    self.agent.review_answer = "Earlier candidate."
    self.agent.put_back = AsyncMock(return_value=True)
    result = self.run_async(self.agent.check_repair("Current candidate with unchecked contents."))
    self.assertEqual("Current candidate with unchecked contents.", result)
    self.agent.put_back.assert_not_called()

  def test_bounded_stop_stays_incomplete_and_final_status_keeps_sources_and_asks(self):
    self.run_async(self.agent.seed_ledger())
    self.source_scan()
    self.agent.audit_rounds = quality.AUDIT_ROUNDS
    self.assertEqual("", self.run_async(self.agent.audit_note("All work complete.")))
    self.assertIn("repair limit", self.agent.audit_stop_reason)
    self.assertTrue(any("stopped incomplete" in log for log in self.session.logs))
    final = self.run_async(self.agent.settle_final_claims("Results saved."))
    self.assertIn("requirements lack verified evidence", final)
    self.assertIn("key project sources remain unread", final)
    self.assertIn("audit stopped with unresolved work", final)

  def test_no_tool_stall_gives_a_concrete_source_read_then_stops_honestly(self):
    self.source_scan()
    self.run_async(self.agent.audit_note("Done."))
    stalled = self.run_async(self.agent.audit_note("Done."))
    self.assertIn("Next action: call read_file", stalled)
    self.assertEqual("", self.run_async(self.agent.audit_note("Done.")))
    self.assertIn("answers in a row ran no tool", self.agent.audit_stop_reason)

  def test_empty_exit_also_checks_open_requirements(self):
    self.run_async(self.agent.seed_ledger())
    self.assertIn("rows remain unverified", self.run_async(self.agent.empty_exit_gate()))

  def test_guard_catches_a_read_and_write_in_one_command_without_output_literal(self):
    self.source_scan(opened=("task.md",))
    with patch.object(quality, "READ_GUARD", True):
      note = self.agent.write_before_read("bash", {"command": "cat task.md; printf 'B1,12.5' > result.csv"})
    self.assertIn("Not yet", note)
    self.assertEqual(1, self.agent.read_guard_hits)

  def test_guard_honors_a_whole_project_source_shown_during_preflight(self):
    self.source_scan(opened=("docs/criteria.txt",))
    self.agent.preflight_opened = {"docs/criteria.txt"}
    with patch.object(quality, "READ_GUARD", True):
      self.assertEqual("", self.agent.write_before_read("write_file", {"path": "output/result.csv"}))

  def test_guard_allows_scratch_and_read_only_commands(self):
    self.source_scan()
    with patch.object(quality, "READ_GUARD", True):
      self.assertEqual("", self.agent.write_before_read("write_file", {"path": "/tmp/notes.txt"}))
      self.assertEqual("", self.agent.write_before_read("bash", {"command": "cat docs/criteria.txt"}))

  def test_seeded_task_requirement_identity_cannot_be_replaced(self):
    self.run_async(self.agent.seed_ledger())
    before = dict(self.agent.ledger["T01"])
    result = self.run_async(self.agent.record_requirements([{
        "id": "T01", "source": "invented.txt", "requirement": "An easier task", "kind": "soft",
        "status": "met", "evidence": "Everything is done"}]))
    for field in ("source", "requirement", "kind"):
      self.assertEqual(before[field], self.agent.ledger["T01"][field])
    self.assertIn("identities preserved", result)
    self.assertIn("T01", self.agent.open_requirements())

  def test_task_instruction_is_written_once_per_source_check_batch(self):
    writes = []
    original = self.session.write_file
    async def counted(path, data, append=False):
      writes.append(path)
      return await original(path, data, append)
    self.session.write_file = counted
    self.run_async(self.agent.record_requirements([
        {"requirement": "Write result", "source": "task instruction"},
        {"requirement": "source values", "source": "task instruction"}]))
    self.assertEqual(1, writes.count("/tmp/ple_work/task_instruction.txt"))

  def test_not_applicable_does_not_delete_a_seeded_task_ask(self):
    self.run_async(self.agent.seed_ledger())
    self.run_async(self.agent.record_requirements([{
        "id": "T01", "status": "n/a", "evidence": "The task need not be checked."}]))
    self.assertIn("T01", self.agent.open_requirements())

  def test_oversized_evidence_is_unknown_without_hashing_it(self):
    path = Path(self.session.workdir, "output/result.csv")
    with path.open("r+b") as f:
      f.truncate(1024 * 1024)
    with patch.object(checks, "ARTIFACT_MAX_FILE_BYTES", 100):
      self.run_async(self.agent.record_requirements([{
          "source": "task instruction", "requirement": "Write result", "status": "met",
          "evidence": "output/result.csv reopened and checked"}]))
      self.assertEqual("unknown", self.agent.ledger["R001"]["evidence_check"])
      self.assertIn("R001", self.agent.open_requirements())
      self.assertEqual("", self.run_async(self.agent.artifact_hash([str(path)])))
      self.assertIn("oversized", self.agent.artifact_scope_unknown)

  def test_oversized_snapshot_is_rejected_before_hash_or_tar(self):
    tar = str(Path(self.session.cache, "prior.tar"))
    Path(tar).write_bytes(b"earlier valid candidate")
    command = snapshot.save_command(self.session.workdir, self.session.local("/tmp/ple_work/start"), tar, 0)
    command = command.replace("def digest(p):", "def digest(p):\n    raise AssertionError('oversized file must not be hashed')")
    result = snapshot.parse(self.run_async(self.session.exec(command)))
    self.assertFalse(result["whole"])
    self.assertEqual(0, result["saved"])
    self.assertEqual(b"earlier valid candidate", Path(tar).read_bytes())

  def test_mixed_repair_keeps_sourced_content_even_with_new_structural_fault(self):
    self.agent.review_baseline = 1
    self.agent.review_faults = ["output/rows.csv: missing required source IDs"]
    self.agent.review_answer = "Earlier invented rows"
    self.agent.fault_list = AsyncMock(return_value=["output/plan.dxf: invalid header", "output/package.zip: corrupt archive"])
    self.agent.put_back = AsyncMock(return_value=True)
    self.assertEqual("Sourced rows retained", self.run_async(self.agent.check_repair("Sourced rows retained")))
    self.agent.put_back.assert_not_called()

  def test_reviewer_repeated_failures_request_a_different_method_then_a_report(self):
    with patch.object(review, "REVIEW_STALL_CALLS", 2):
      self.assertEqual("", self.agent.review_progress_note("exit code 1\nKeyError"))
      self.assertIn("actual header/schema", self.agent.review_progress_note("exit code 1\nKeyError"))
      self.agent.review_progress_note("exit code 1\nKeyError")
      self.agent.review_progress_note("exit code 1\nKeyError")
    self.assertTrue(self.agent.review_stop_requested)

  def test_reviewer_call_cap_collects_one_tool_free_report(self):
    self.agent.reserve = 100
    self.agent.calls_made = 2
    self.agent.connect_mcp = AsyncMock(return_value="")
    self.agent.review_messages = AsyncMock(return_value=[{"role": "system", "content": "Review the work."}])
    async def answer(**kwargs):
      self.assertEqual("none", kwargs["tool_choice"])
      reply = Reply()
      reply.text, reply.finish = "Evidence incomplete. UNKNOWN", "stop"
      return reply
    self.agent.complete = AsyncMock(side_effect=answer)
    with patch.object(harness, "REVIEW_MAX_CALLS", 2):
      result = self.run_async(self.agent.run())
    self.assertIn("UNKNOWN", result)
    self.agent.complete.assert_awaited_once()
    self.assertTrue(self.agent.review_scope_limited)

  def test_missing_verdict_repairs_format_once_without_restarting_inspection(self):
    self.session.final_message = "Result saved."
    async def inspected(agent):
      agent.inspection_ok = 1
      return "The result lacks its governing source citation."
    reply = Reply()
    reply.text, reply.finish = "Correctness remains UNKNOWN.", "stop"
    inspected_calls = []
    async def counted(agent):
      inspected_calls.append(agent)
      return await inspected(agent)
    with patch.object(Agent, "run", counted), patch.object(Agent, "complete", AsyncMock(return_value=reply)) as normalize:
      result = self.run_async(self.agent.review())
    self.assertEqual(1, len(inspected_calls))
    normalize.assert_awaited_once()
    self.assertEqual("none", normalize.call_args.kwargs["tool_choice"])
    self.assertIn("source citation", result)
    self.assertEqual("UNKNOWN", self.agent.verdict["state"])

  def test_deterministic_snapshot_failure_does_not_repeat_the_whole_review(self):
    with patch.object(review, "REVIEW_BACKUP_MB", 0):
      self.assertEqual("", self.run_async(self.agent.review()))
    self.assertEqual(1, self.agent.reviews)
    self.assertEqual("UNKNOWN", self.agent.verdict["state"])


if __name__ == "__main__":
  unittest.main()
