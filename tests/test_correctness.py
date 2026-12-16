"""Offline regression tests for evidence, final claims, and reversible repairs.

No model, evaluator, task grader, or reference answer is used.
"""

import asyncio
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import checks
from harness import Agent
from stages import ledger, review, snapshot


class Session:
  mcp_servers = []

  def __init__(self, base, instruction="Do the requested work."):
    self.workdir = str(base / "workspace")
    self.cache = str(base / "cache")
    Path(self.workdir).mkdir()
    Path(self.cache).mkdir()
    self.instruction = instruction
    self.final_message = ""
    self.logs = []
    self.fail_exec = False
    Path(self.cache, "start").touch()
    os.utime(Path(self.cache, "start"), (time.time() - 30, time.time() - 30))

  def local(self, text):
    return str(text).replace("/tmp/ple_work", self.cache)

  def time_left(self):
    return 10_000

  async def log(self, text):
    self.logs.append(text)

  async def exec(self, command, timeout_sec=120):
    if self.fail_exec:
      return {"exit_code": 1, "timed_out": True, "output": ""}
    result = subprocess.run(["bash", "-c", self.local(command)], cwd=self.workdir,
                            capture_output=True, timeout=timeout_sec, text=True)
    return {"exit_code": result.returncode, "output": result.stdout + result.stderr,
            "timed_out": False}

  async def read_file(self, path):
    return Path(self.local(path)).read_bytes()

  async def write_file(self, path, data, append=False):
    p = Path(self.local(path))
    if not p.is_absolute():
      p = Path(self.workdir, p)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a" if append else "w") as target:
      target.write(self.local(data))


class Correctness(unittest.TestCase):
  def test_large_trusted_source_registry_does_not_exceed_shell_argument_limit(self):
    self.file("spec.txt", "Clause 1.1 limit 5 kPa.\n")
    docs = [{"path": f"long_folder_{i}/" + "name_"*20 + ".txt", "source_sha256": "a"*64,
             "text_sha256": "b"*64, "cut": False} for i in range(2000)]
    self.agent.intake = types.SimpleNamespace(docs=docs)
    self.agent.ledger = {"R001": {"source": "spec.txt", "requirement": "limit", "clause": "1.1", "value": "5 kPa"}}
    result = self.run_async(self.agent.check_sources(["R001"]))
    self.assertEqual(result, "")
    self.assertEqual(self.agent.ledger["R001"]["source_check"], "located")

  def test_hash_file_enumeration_uses_file_instead_of_oversized_shell_argument(self):
    paths = ["/app/" + "long/"*10 + f"file_{i}.md" for i in range(3000)]
    seen = []
    execute = self.session.exec
    async def bounded(command, timeout_sec=120):
      seen.append(len(command))
      self.assertLess(len(command), 10000)
      return await execute(command, timeout_sec)
    self.session.exec = bounded
    digest = self.run_async(self.agent.artifact_hash(paths))
    self.assertEqual(len(digest), 16)
    self.assertTrue(seen)

  def setUp(self):
    self.directory = tempfile.TemporaryDirectory(prefix="ple-correctness-")
    self.base = Path(self.directory.name)
    self.session = Session(self.base)
    self.agent = Agent(self.session)
    self.agent.tool_calls_run = 1

  def tearDown(self):
    self.directory.cleanup()

  def run_async(self, operation):
    return asyncio.run(operation)

  def file(self, relative, text):
    p = Path(self.session.workdir, relative)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p

  def test_failed_check_cannot_reuse_clean_report_or_claim_files_exist(self):
    Path(self.session.cache, "checks.json").write_text("[]")
    self.session.instruction = "Write output/report.md."
    self.session.fail_exec = True
    self.assertIsNone(self.run_async(self.agent.fault_list()))
    self.assertTrue(self.agent.code_check_unknown)
    self.assertTrue(self.agent.output_check_unknown)
    self.assertIn("could not be verified", self.run_async(self.agent.fallback_answer()))
    self.run_async(self.agent.consider_incumbent("Done"))
    self.assertIsNone(self.agent.incumbent)

  def test_code_report_requires_a_list_of_strings(self):
    for invalid in (b"{}", b'"clean"', b"[false]"):
      with self.assertRaises(ValueError):
        checks.parse(invalid)

  def test_final_claim_checks_exact_output_and_preserves_substantive_results(self):
    self.file("wrong/report.docx", "present elsewhere")
    text = "Calculated demand is 18 kN.\nDelivered [report](output/report.docx)."
    note = self.run_async(self.agent.final_claim_note(text))
    self.assertIn("output/report.docx", note)
    result = self.run_async(self.agent.settle_final_claims(text))
    self.assertIn("Calculated demand is 18 kN.", result)
    self.assertNotIn("Delivered", result)
    self.assertIn("do not exist", result)
    self.assertEqual("", self.run_async(self.agent.final_claim_note("Missing: output/report.docx")))
    self.file("output/report.docx", "real file")
    self.assertEqual("", self.run_async(self.agent.final_claim_note(text)))

  def test_bare_requested_filename_claim_resolves_an_actual_output_file(self):
    self.session.instruction = "Write report.docx."
    self.file("output/report.docx", "real file")
    self.assertEqual("", self.run_async(self.agent.final_claim_note("Delivered report.docx.")))

  def test_failed_source_match_cannot_close_a_requirement(self):
    self.file("spec.txt", "Section 3.2. Maximum pressure 5 kPa.")
    self.run_async(self.agent.record_requirements([{
        "requirement": "Maximum pressure", "source": "spec.txt", "clause": "3.2",
        "value": "999 kPa", "kind": "hard", "status": "met",
        "evidence": "output/calcs.csv was reopened and pressure checked"}]))
    self.assertEqual(["R001"], self.agent.open_requirements())
    self.assertEqual("failed", self.agent.ledger["R001"]["source_check"])
    persisted = json.loads(Path(self.session.cache, "requirements.json").read_text())
    self.assertEqual("failed", persisted[0]["source_check"])

  def test_task_instruction_is_a_legitimate_requirement_source(self):
    self.session.instruction = "Use a maximum pressure of 5 kPa."
    self.file("output/calcs.csv", "pressure_kPa\n4\n")
    note = self.run_async(self.agent.record_requirements([{
        "requirement": "Pressure", "source": "task instruction", "value": "5 kPa",
        "status": "met", "evidence": "output/calcs.csv reopened: 4 kPa <= 5 kPa"}]))
    self.assertNotIn("UNKNOWN", note)
    self.assertEqual("located", self.agent.ledger["R001"]["source_check"])
    self.assertEqual([], self.agent.open_requirements())

  def test_source_digest_invalidates_met_even_with_preserved_mtime(self):
    source = self.file("spec.txt", "Maximum pressure 5 kPa.")
    self.file("output/calcs.csv", "pressure_kPa\n4\n")
    stat = source.stat()
    self.run_async(self.agent.record_requirements([{
        "requirement": "Pressure", "source": "spec.txt", "value": "5 kPa",
        "status": "met", "evidence": "output/calcs.csv reopened: 4 kPa <= 5 kPa"}]))
    source.write_text("Maximum pressure 3 kPa.")
    os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    self.run_async(self.agent.record_requirements([{"id": "R001", "status": "met"}]))
    self.assertEqual("open", self.agent.ledger["R001"]["status"])
    self.assertEqual("", self.agent.ledger["R001"]["evidence"])

  def test_met_and_not_applicable_need_evidence(self):
    self.agent.ledger = {
        "R1": {"status": "met", "source": "spec.txt", "source_check": "located"},
        "R2": {"status": "n/a"},
        "R3": {"status": "n/a", "evidence": "Applies only to steel; task uses timber"}}
    self.assertEqual(["R1", "R2"], self.agent.open_requirements())

  def test_stale_extraction_does_not_override_current_source_bytes(self):
    self.file("spec.txt", "Maximum pressure 3 kPa.")
    copy = Path(self.session.cache, "text", "spec.txt.txt")
    copy.parent.mkdir()
    copy.write_text("Maximum pressure 5 kPa.")
    Path(str(copy) + ".sha256").write_text(hashlib.sha256(b"Maximum pressure 5 kPa.").hexdigest())
    Path(str(copy) + ".text.sha256").write_text(hashlib.sha256(copy.read_bytes()).hexdigest())
    note = self.run_async(self.agent.record_requirements([{
        "requirement": "Pressure", "source": "spec.txt", "value": "5 kPa"}]))
    self.assertIn("value not found", note)
    self.assertEqual("failed", self.agent.ledger["R001"]["source_check"])

  def test_corrupted_extraction_with_unchanged_source_digest_is_rejected(self):
    source = self.file("spec.txt", "Maximum pressure 3 kPa.")
    copy = Path(self.session.cache, "text", "spec.txt.txt")
    copy.parent.mkdir()
    copy.write_bytes(source.read_bytes())
    Path(str(copy) + ".sha256").write_text(hashlib.sha256(source.read_bytes()).hexdigest())
    Path(str(copy) + ".text.sha256").write_text(hashlib.sha256(copy.read_bytes()).hexdigest())
    self.agent.intake = types.SimpleNamespace(docs=[{
        "path": "spec.txt", "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
        "text_sha256": hashlib.sha256(copy.read_bytes()).hexdigest(), "cut": False}])
    copy.write_text("Maximum pressure 5 kPa.")
    # Mutable companions cannot supersede the extraction identity in harness RAM.
    Path(str(copy) + ".text.sha256").write_text(hashlib.sha256(copy.read_bytes()).hexdigest())
    note = self.run_async(self.agent.record_requirements([{
        "requirement": "Pressure", "source": "spec.txt", "value": "5 kPa"}]))
    self.assertIn("value not found", note)
    self.assertEqual("failed", self.agent.ledger["R001"]["source_check"])

  def test_multiple_requirements_can_share_one_trusted_extraction(self):
    self.file("spec.txt", "Section 3.2: pressure 5 kPa. Section 4.1: gap 40 mm.")
    self.run_async(self.agent.scan_workspace())
    note = self.run_async(self.agent.record_requirements([
        {"requirement": "Pressure", "source": "spec.txt", "clause": "3.2", "value": "5 kPa"},
        {"requirement": "Gap", "source": "spec.txt", "clause": "4.1", "value": "40 mm"}]))
    self.assertNotIn("UNKNOWN", note)
    self.assertEqual("located", self.agent.ledger["R001"]["source_check"])
    self.assertEqual("located", self.agent.ledger["R002"]["source_check"])

  def test_deliverable_bytes_invalidate_met_with_preserved_mtime(self):
    self.file("spec.txt", "Maximum pressure 5 kPa.")
    output = self.file("output/calcs.csv", "pressure_kPa\n4\n")
    self.run_async(self.agent.record_requirements([{
        "requirement": "Pressure", "source": "spec.txt", "value": "5 kPa",
        "status": "met", "evidence": "output/calcs.csv reopened: 4 kPa"}]))
    self.assertEqual("bytes_bound", self.agent.ledger["R001"]["evidence_check"])
    stat = output.stat()
    output.write_text("pressure_kPa\n999\n")
    os.utime(output, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    note = self.run_async(self.agent.final_claim_note("Completed output/calcs.csv."))
    self.assertIn("R001", note)
    self.assertEqual("open", self.agent.ledger["R001"]["status"])
    self.assertEqual("stale", self.agent.ledger["R001"]["evidence_check"])

  def test_absence_claim_gets_one_scoped_search_reminder(self):
    note = self.run_async(self.agent.final_claim_note("No supporting record was found."))
    self.assertIn("No completed source search", note)
    self.assertIn("scope searched, terms and result", note)
    self.assertEqual("", self.run_async(self.agent.final_claim_note("No supporting record was found.")))
    self.agent.absence_check_reminded = False
    self.agent.searches_ok = 1
    note = self.run_async(self.agent.final_claim_note("No supporting record was found."))
    self.assertIn("does not by itself prove absence", note)

  def test_absence_claim_in_deliverable_triggers_review_not_structural_fault(self):
    self.file("output/memo.md", "No supporting record was found in the provided source tree.")
    self.assertEqual([], self.run_async(self.agent.code_faults()))
    self.assertTrue(self.agent.absence_in_outputs)
    self.assertIn("negative source-evidence claim", self.run_async(self.agent.final_claim_note("Memo complete.")))

  def test_snapshot_restores_content_links_and_detects_partial_damage(self):
    source = self.file("source.txt", "original")
    link = Path(self.session.workdir, "link.txt")
    link.symlink_to(source.name)
    tar = str(Path(self.session.cache, "snapshot.tar"))
    listing, manifest = tar + ".list", tar + ".json"
    saved = snapshot.parse(self.run_async(self.session.exec(snapshot.save_command(
        self.session.workdir, self.session.local("/tmp/ple_work/start"), tar, 1, listing, manifest))))
    self.assertEqual(0, saved["rc"])
    stat = source.stat()
    source.write_text("tampered")
    os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    link.unlink()
    link.symlink_to("elsewhere.txt")
    self.file("new.txt", "new")
    restored = snapshot.parse(self.run_async(self.session.exec(snapshot.restore_command(
        self.session.workdir, tar, listing, manifest))))
    self.assertEqual(0, restored["rc"])
    self.assertEqual(0, restored["damaged_count"])
    self.assertEqual("original", source.read_text())
    self.assertEqual("source.txt", os.readlink(link))
    self.assertFalse(Path(self.session.workdir, "new.txt").exists())

  def test_failed_restore_does_not_substitute_old_completion_summary(self):
    self.agent.review_baseline = 0
    self.agent.review_faults = []
    self.agent.review_answer = "Earlier files complete."
    async def faults():
      return ["output/report.md: the file is empty"]
    async def failed_restore():
      return False
    self.agent.fault_list = faults
    self.agent.put_back = failed_restore
    self.assertEqual("Current partial result.", self.run_async(self.agent.check_repair("Current partial result.")))

  def test_unknown_scope_cannot_become_an_incumbent(self):
    self.file("output/result.txt", "valid")
    self.agent.unchecked = ["UNKNOWN: file over check limit"]
    async def faults():
      return []
    self.agent.fault_list = faults
    self.run_async(self.agent.consider_incumbent("Done"))
    self.assertIsNone(self.agent.incumbent)

  def test_partial_candidate_snapshot_cannot_overwrite_incumbent(self):
    self.session.instruction = "Write output/a.csv."
    self.file("output/a.csv", "1,2\n")
    self.run_async(self.agent.consider_incumbent("First candidate."))
    self.assertIsNotNone(self.agent.incumbent)
    archive = Path(self.session.cache, "incumbent.tar")
    before = archive.read_bytes()
    self.file("output/a.csv", "3,4\n")
    with patch.object(review, "REVIEW_BACKUP_MB", 0):
      self.run_async(self.agent.consider_incumbent("Second candidate."))
    self.assertEqual("First candidate.", self.agent.incumbent["answer"])
    self.assertEqual(before, archive.read_bytes())

  def test_incumbent_restores_formerly_met_hard_evidence_and_matching_ledger(self):
    self.file("spec.txt", "Maximum pressure 5 kPa.")
    output = self.file("output/calcs.csv", "pressure_kPa\n4\n")
    self.run_async(self.agent.record_requirements([{
        "requirement": "Pressure", "source": "spec.txt", "value": "5 kPa", "kind": "hard",
        "status": "met", "evidence": "output/calcs.csv reopened: 4 kPa <= 5 kPa"}]))
    # the requirement list's open hard rows count as faults here (FAULTS_CONTENT_ONLY=0)
    with patch.object(review, "FAULTS_CONTENT_ONLY", False):
      self.run_async(self.agent.consider_incumbent("Checked 4 kPa candidate."))
      self.assertIsNotNone(self.agent.incumbent)
      output.write_text("pressure_kPa\n999\n")
      result = self.run_async(self.agent.settle_incumbent("New candidate."))
    self.assertEqual("Checked 4 kPa candidate.", result)
    self.assertEqual("pressure_kPa\n4\n", output.read_text())
    self.assertEqual("met", self.agent.ledger["R001"]["status"])
    self.assertEqual([], self.agent.open_requirements())
    persisted = json.loads(Path(self.session.cache, "requirements.json").read_text())
    self.assertEqual("met", persisted[0]["status"])

  def test_partial_snapshot_skips_reviewer_before_any_source_mutation(self):
    self.file("source.txt", "original")
    self.session.final_message = "Completed candidate."
    with patch.object(review, "REVIEW_BACKUP_MB", 0):
      state, text = self.run_async(self.agent.review_once())
    self.assertEqual("UNKNOWN", state)
    self.assertEqual("", text)
    self.assertEqual("original", Path(self.session.workdir, "source.txt").read_text())
    self.assertTrue(any("complete reversible workspace snapshot" in line for line in self.session.logs))

  def test_answer_or_review_scope_change_invalidates_pass(self):
    self.file("output/a.csv", "1,2\n")
    files = self.run_async(self.agent.changed_files())
    digest = self.run_async(self.agent.artifact_hash(files))
    self.agent.verdict = {"state": "PASS", "artifacts": digest, "answer": "Original answer"}
    self.session.final_message = "Changed answer"
    self.run_async(self.agent.final_verification())
    self.assertEqual("UNKNOWN", self.agent.verdict["state"])
    self.file("output/b.csv", "3,4\n")
    with patch.object(review, "HASH_FILES", 1):
      files = self.run_async(self.agent.changed_files())
      self.assertTrue(self.agent.artifact_scope_unknown)
      self.agent.verdict = {"state": "PASS", "artifacts": self.run_async(self.agent.artifact_hash(files)),
                            "answer": self.session.final_message}
      self.run_async(self.agent.final_verification())
      self.assertEqual("UNKNOWN", self.agent.verdict["state"])

  def test_lost_application_evidence_remains_visible_at_finish(self):
    self.agent.mcp_evidence_unknown = 1
    result = self.run_async(self.agent.settle_final_claims("Saved changes."))
    self.assertIn("application evidence could not be preserved", result)

  def test_partial_checks_and_unviewed_visuals_remain_visible_at_finish(self):
    self.agent.unchecked = ["UNKNOWN: member limit"]
    self.agent.vision_unavailable = True
    result = self.run_async(self.agent.settle_final_claims("Saved changes."))
    self.assertIn("omitted contents remain unverified", result)
    self.assertIn("Visual source evidence", result)

  def test_old_mtime_changed_file_is_in_review_identity(self):
    source = self.file("result.csv", "1,2\n")
    os.utime(source, (1000, 1000))
    self.run_async(self.session.exec(checks.manifest_command(self.session.workdir)))
    source.write_text("3,4\n")
    os.utime(source, (1000, 1000))
    self.assertIn(str(source), self.run_async(self.agent.changed_files()))

  def test_archive_layout_is_checked_beyond_content_limit(self):
    path = Path(self.session.workdir, "package.zip")
    with zipfile.ZipFile(path, "w") as z:
      z.writestr("ok.txt", "complete")
      z.writestr("../escape.txt", "not safe")
    with patch.object(checks, "CHECK_MAX_MEMBERS", 1):
      self.run_async(self.session.exec(checks.command(
          self.session.workdir, self.session.local("/tmp/ple_work/start"))))
    problems = checks.parse(Path(self.session.cache, "checks.json").read_bytes())
    self.assertTrue(any("unsafe member paths" in p for p in problems), problems)
    self.assertTrue(any(p.startswith("UNKNOWN:") for p in problems), problems)


if __name__ == "__main__":
  unittest.main()
