"""Offline tests of the finish check, the checklist and the closing answer.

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

os.environ.update(LIMITS_CHECK="0", REVIEW_PASS="0")  # the limits check and the second look have their own suites
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import checks
from harness import Agent
from stages.quality import FINAL_STATUS_LOG, START_NOTE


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
  def setUp(self):
    self.directory = tempfile.TemporaryDirectory(prefix="ple-correctness-")
    self.base = Path(self.directory.name)
    self.session = Session(self.base)
    self.agent = Agent(self.session)
    self.agent.tool_calls_run = 1
    self.agent.time_total = 20_000  # the session has 10,000 s left: half the time is used

  def tearDown(self):
    self.directory.cleanup()

  def run_async(self, operation):
    return asyncio.run(operation)

  def file(self, relative, text):
    p = Path(self.session.workdir, relative)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p

  def note(self, text="All deliverables are written."):
    return self.run_async(self.agent.finish_note(text))

  # --- the code checks
  def test_code_report_requires_a_list_of_strings(self):
    for invalid in (b"{}", b'"clean"', b"[false]"):
      with self.assertRaises(ValueError):
        checks.parse(invalid)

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

  def test_failed_checks_never_reuse_a_clean_report_or_claim_files_exist(self):
    Path(self.session.cache, "checks.json").write_text("[]")
    self.session.instruction = "Write output/report.md."
    self.session.fail_exec = True
    self.assertEqual([], self.run_async(self.agent.code_faults()))
    self.assertTrue(self.agent.code_check_unknown)
    self.assertEqual([], self.run_async(self.agent.missing_outputs()))
    self.assertTrue(self.agent.output_check_unknown)
    self.assertEqual("", self.run_async(self.agent.fallback_answer()))

  def test_template_blanks_are_a_fault_at_the_finish(self):
    self.session.instruction = "Fill in output/datasheet.md from the template."
    self.file("output/datasheet.md", "Rated current: [_____] A\nEnclosure: NEMA 3R\n" * 3)
    note = self.note()
    self.assertIn("output/datasheet.md", note)
    self.assertIn("blank", note.lower())

  # --- the files the answer names
  def test_claimed_missing_flags_an_absent_output_and_ignores_disclaimers(self):
    self.file("wrong/report.docx", "present elsewhere")
    text = "Calculated demand is 18 kN.\nDelivered [report](output/report.docx)."
    self.assertEqual(["output/report.docx"], self.run_async(self.agent.claimed_missing(text)))
    self.assertEqual([], self.run_async(self.agent.claimed_missing("Missing: output/report.docx")))
    self.file("output/report.docx", "real file")
    self.assertEqual([], self.run_async(self.agent.claimed_missing(text)))

  def test_bare_requested_filename_claim_resolves_an_actual_output_file(self):
    self.session.instruction = "Write report.docx."
    self.file("output/report.docx", "real file")
    self.assertEqual([], self.run_async(self.agent.claimed_missing("Delivered report.docx.")))

  # --- the finish check
  def test_answer_before_any_tool_is_sent_back_twice_at_most(self):
    self.agent.tool_calls_run = 0
    self.assertEqual(START_NOTE, self.note("The answer is 42."))
    self.assertEqual(START_NOTE, self.note("The answer is 42."))
    self.assertEqual("", self.note("The answer is 42."))

  def test_missing_output_is_sent_back_with_where_it_was_written(self):
    self.session.instruction = "Write output/calc.csv with the results."
    Path(self.session.cache, "scratch").mkdir()
    Path(self.session.cache, "scratch", "calc.csv").write_text("a,b\n1,2\n")
    note = self.note()
    self.assertIn("output/calc.csv does not exist", note)
    self.assertIn("scratch/calc.csv", note)
    self.assertIn("complete final answer", note)

  def test_finish_rounds_are_bounded_and_need_new_work(self):
    self.session.instruction = "Write output/memo.md."
    self.assertTrue(self.note())
    self.assertEqual(1, self.agent.finish_rounds)
    # an answer to the note with no tool run in between: the answer stands
    self.assertEqual("", self.note())
    self.agent.tool_calls_run += 1
    self.assertTrue(self.note())
    self.assertEqual(2, self.agent.finish_rounds)
    self.agent.tool_calls_run += 1
    self.assertEqual("", self.note())  # FINISH_ROUNDS reached
    self.assertTrue(any("output/memo.md does not exist" in item for item in self.agent.last_check))

  def test_clean_work_is_accepted_without_a_round(self):
    self.session.instruction = "Write output/result.csv."
    self.file("output/result.csv", "item,value,unit\nbeam span,6.0,m\nmoment,45.2,kNm\n")
    self.assertEqual("", self.note())
    self.assertEqual(0, self.agent.finish_rounds)

  def notes_only(self, *batches):
    """The finish check with these notes from the code checks, one batch per run, and no fault."""
    batches = [list(b) for b in batches]
    async def none(*_a, **_k): return []
    async def notes(**_k):
      self.agent.check_notes = batches.pop(0) if len(batches) > 1 else batches[0]
      return []
    self.agent.missing_outputs, self.agent.claimed_missing, self.agent.code_faults = none, none, notes
    self.session.instruction = "Write a register."

  def finish(self):
    self.agent.tool_calls_run += 1
    return self.note()

  def test_a_note_goes_back_once_and_a_new_one_starts_a_round(self):
    audit = "output/r.csv: register audit of {} rows (value {}): {}. Keep these rows."
    first = audit.format(24, 2, "row 3: value 95 was not found in A.pdf; row 9: value 0.8 was not found in B.pdf")
    kept = audit.format(31, 1, "row 11: value 0.8 was not found in B.pdf")  # one corrected, one left as it was, rows moved
    new = audit.format(31, 2, "row 11: value 0.8 was not found in B.pdf; row 30: value 120 was not found in C.pdf")
    self.notes_only([first], [kept], [new], [new])
    self.assertIn("value 95", self.finish())
    self.assertEqual("", self.finish())  # nothing in it that was not said before
    self.assertEqual(1, self.agent.finish_rounds)
    self.assertIn("value 120", self.finish())
    self.assertEqual("", self.finish())
    self.assertEqual(2, self.agent.finish_rounds)

  def test_notes_past_the_fifth_are_not_lost(self):
    self.notes_only([f"output/{c}.csv: all rows hold the same values" for c in "abcdefg"])
    self.assertIn("output/e.csv", self.finish())
    later = self.finish()
    self.assertIn("output/f.csv", later)
    self.assertNotIn("output/a.csv", later)

  def test_the_extra_round_is_for_faults_only(self):
    self.notes_only(["output/a.csv: all rows hold the same values"])
    self.agent.finish_rounds, self.agent.review_sent = 2, True
    self.assertEqual("", self.finish())
    async def stale(**_k): self.agent.check_notes = []; return ["output/submission.zip holds an old copy of a.csv"]
    self.agent.code_faults = stale
    self.assertIn("old copy", self.finish())
    self.assertEqual("", self.finish())
    self.assertEqual(3, self.agent.finish_rounds)

  def test_a_fault_that_stays_goes_back_twice_running_and_no_more(self):
    asks, old = "output/submission.zip: missing from it: a.csv", "output/submission.zip holds an old copy of b.csv"
    self.notes_only([])
    batches = [[asks, old], [asks], [asks, old], [asks], [old], [asks]]
    async def faults(**_k): self.agent.check_notes = []; return batches.pop(0)
    self.agent.code_faults, self.agent.recheck_sent = faults, 9  # enough rounds
    notes = [self.finish() for _ in range(6)]
    self.assertEqual([True, True, False, False, False, True], [asks in n for n in notes])  # it has gone in between: new again
    self.assertEqual([True, False, True, False, True, False], [old in n for n in notes])
    self.assertEqual("", notes[3])  # nothing else is open: the answer stands
    self.assertTrue(any("1 that went back 2 times left out" in l for l in self.session.logs))

  def test_a_row_with_a_name_for_its_value_is_not_lost_while_it_stands(self):
    self.session.instruction = "Write output/register.csv."
    self.file("project/Quote_114.txt", "Quote 114. Note 6 Duct EB20-5 is 5 in inside. Note 7 Freight is included.\n")
    head = "document,clause,requirement,value\n"
    self.file("output/register.csv", head + "Quote_114.txt,Note 6,duct of the ductbank,EB20-5 at 5.0 in\nQuote_114.txt,Note 7,freight,included\n")
    self.agent.finish_rounds, self.agent.notes_sent = 2, {"all"}
    self.finish()
    self.file("output/register.csv", head + "Quote_114.txt,Note 6,duct of the ductbank,EB20-5 at 5.0 in\nQuote_114.txt,Note 7,freight charge,included\n")
    self.assertNotIn("held at the last check", self.finish())  # the row stands as it was
    self.file("output/register.csv", head + "Quote_114.txt,Note 6,duct of the ductbank,5.0 in inside\nQuote_114.txt,Note 7,freight charge,included\n")
    self.assertNotIn("held at the last check", self.finish())  # "-5" of a part's name is no figure

  def test_a_lost_row_without_a_column_for_its_words_is_named_by_its_value(self):
    self.session.instruction = "Write output/register.csv."
    self.file("project/Quote_114.txt", "Quote 114. Note 6 Duct is 5 in inside. Note 7 Freight is included. Note 8 Lead time 14 weeks.\n")
    head = "document,clause,value,applies_to\n"
    rows = ["Quote_114.txt,Note 6,5.0 in,duct", "Quote_114.txt,Note 7,included,freight", "Quote_114.txt,Note 8,14 weeks,procurement"]
    self.file("output/register.csv", head + "\n".join(rows) + "\n")
    self.agent.finish_rounds, self.agent.notes_sent = 2, {"all"}
    self.finish()
    self.file("output/register.csv", head + "\n".join(rows[:1] + rows[2:]) + "\n")
    note = self.finish()
    self.assertIn("Note 7 (the row: included)", note)
    self.assertNotIn("(the row: )", note)

  def test_a_file_of_the_task_that_the_zip_sentence_goes_on_to_name_is_an_input(self):
    import zipfile
    self.session.instruction = ("Write `output/submission.zip` containing `study.xlsx` and the report at the zip root. Use the sheet names of"
                                " `templates/study_TEMPLATE.xlsx` and add `extra/notes.md` to it.")
    self.file("templates/study_TEMPLATE.xlsx", "a template")
    self.run_async(self.session.exec(checks.manifest_command(self.session.workdir)))
    os.utime(Path(self.session.workdir, "templates/study_TEMPLATE.xlsx"), (1, 1))
    z = self.file("output/submission.zip", "")
    with zipfile.ZipFile(z, "w") as f:
      f.writestr("study.txt", "x")
    found = "\n".join(self.run_async(self.agent.code_faults()) + self.agent.check_notes)
    missing = found[found.index("missing from it: "):].splitlines()[0]
    self.assertIn("study.xlsx", missing)
    self.assertIn("extra/notes.md", missing)  # that one is not among the inputs
    self.assertNotIn("study_TEMPLATE.xlsx", missing)

  def test_what_a_rewrite_takes_out_of_the_register_goes_back_once(self):
    self.session.instruction = "Write output/register.csv."
    self.file("project/Standard_Rev3.txt", "Standard Rev 3. 2.4 Withstand the fault current of the source. 4.9 Spans of 300 ft. 5.1 Trays.\n")
    self.file("project/Schedule.txt", "Relay schedule. 1 Fault current 16.5 kA at bus A.\n")
    head, rows = "document,clause,requirement,value\n", [
        "Standard_Rev3.txt,2.4,withstand of the cable,16.5 kA; 0.5 s", "Standard_Rev3.txt,4.9,longest span,300 ft",
        "Standard_Rev3.txt,5.1,trays,open", "Schedule.txt,1,fault current,16.52 kA"]
    self.file("output/register.csv", head + "\n".join(rows))
    self.agent.finish_rounds, self.agent.notes_sent = 2, {"all"}  # its rounds are used up
    self.assertNotIn("held at the last check", self.finish())
    # the value becomes words, one row goes, one is split, one is reworded and moves its figure to the requirement
    self.file("output/register.csv", head + "\n".join([
        "Standard_Rev3.txt,2.4,withstand of the cable,full fault current for 0.5 s", "Standard_Rev3.txt,4.9.1,longest span of 300 ft,see text"]
        + ["Schedule.txt,1,fault current,16.5 kA"]))
    note = self.finish()
    self.assertIn("2 rows or figures that the register held at the last check", note)
    self.assertIn("Standard_Rev3.txt 2.4 (16.5), 5.1 (the row: trays).", note)
    self.assertEqual(3, self.agent.finish_rounds)
    self.assertNotIn("held at the last check", self.finish())  # it is told once
    # the check that judges another version of the files does not compare
    self.file("output/register.csv", head + rows[2])
    self.assertFalse(any("held at the last check" in f for f in self.run_async(self.agent.code_faults())))

  def test_a_very_early_finish_is_asked_to_recheck_once(self):
    self.agent.time_total = 10_000  # nothing of the time is used yet
    self.session.instruction = "Write output/result.csv."
    self.file("output/result.csv", "item,value,unit\nbeam span,6.0,m\nmoment,45.2,kNm\n")
    note = self.note()
    self.assertIn("You are finishing after 0 minutes", note)
    self.assertEqual("", self.note())  # no tool ran since

  def test_announced_work_is_sent_back(self):
    self.session.instruction = "Write output/result.csv."
    self.file("output/result.csv", "item,value,unit\nbeam span,6.0,m\n")
    self.assertIn("announces work", self.note("Next, I will compute the deflection and update the file."))

  def test_too_little_time_left_accepts_the_answer(self):
    self.session.time_left = lambda: 100
    self.session.instruction = "Write output/memo.md."
    self.assertEqual("", self.note())

  # --- the checklist
  def test_todo_tool_validates_and_renders_the_checklist(self):
    self.assertTrue(self.agent.update_todo("not a list").startswith("error"))
    self.assertTrue(self.agent.update_todo([{"text": "x", "status": "maybe"}]).startswith("error"))
    self.assertTrue(self.agent.update_todo([{"status": "done"}]).startswith("error"))
    result = self.agent.update_todo([{"text": "Write output/memo.md", "status": "done"},
                                     {"text": "Check  voltage drop  <= 3%", "status": "in_progress"},
                                     {"text": "Cite NEC 310.16"}])
    self.assertEqual("Checklist saved: 1 done, 1 in progress, 1 pending.", result)
    self.assertEqual(["Check voltage drop <= 3%", "Cite NEC 310.16"], self.agent.open_todo())
    note = self.agent.todo_note()
    self.assertIn("[x] Write output/memo.md", note)
    self.assertIn("[~] Check voltage drop <= 3%", note)
    self.assertIn("[ ] Cite NEC 310.16", note)

  def test_open_checklist_items_are_sent_back_at_the_finish(self):
    self.session.instruction = "Write output/result.csv."
    self.file("output/result.csv", "item,value,unit\nbeam span,6.0,m\nmoment,45.2,kNm\n")
    self.agent.update_todo([{"text": "Check the deflection limit L/360", "status": "pending"}])
    self.assertIn("Check the deflection limit L/360", self.note())

  def test_todo_is_a_tool_the_model_can_call(self):
    self.assertIn("todo", [t["function"]["name"] for t in self.agent.tools])
    result = self.run_async(self.agent.run_tool("todo", {"items": [{"text": "Read the spec", "status": "done"}]}))
    self.assertIn("1 done", result)

  # --- the closing answer
  def test_brief_follow_up_is_added_to_the_full_answer(self):
    full = "Results: demand 18 kN, capacity 25 kN, ratio 0.72. " * 30
    self.agent.record_answer(full)
    self.agent.record_answer("Fixed the blank in output/datasheet.md.")
    self.assertTrue(self.session.final_message.startswith(full.rstrip()))
    self.assertTrue(self.session.final_message.endswith("Fixed the blank in output/datasheet.md."))
    self.agent.record_answer("A new complete answer. " * 40)
    self.assertEqual("A new complete answer. " * 40, self.session.final_message)

  def test_status_goes_to_the_log_not_the_final_message(self):
    self.agent.last_check = ["output/memo.md does not exist"]
    self.agent.termination_reason = "model requests ended before completion could be confirmed"
    result = self.run_async(self.agent.leave("Demand is 18 kN; memo at output/memo.md."))
    self.assertEqual("Demand is 18 kN; memo at output/memo.md.", result)
    self.assertEqual(result, self.session.final_message)
    log = next(line for line in self.session.logs if line.startswith(FINAL_STATUS_LOG))
    self.assertIn("output/memo.md does not exist", log)
    self.assertIn("Completion could not be confirmed", log)

  def test_a_run_with_no_words_lists_only_files_that_exist(self):
    self.session.instruction = "Write output/a.md and output/b.md."
    self.file("output/a.md", "content")
    result = self.run_async(self.agent.leave(""))
    self.assertEqual("Work ended. Files written: output/a.md. Not found: output/b.md.", result)


if __name__ == "__main__":
  unittest.main()
