"""The requirements first: the worker's list is checked when it appears and asked for when it does not; reads end at a line."""

import asyncio
import json
import os
import re
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

os.environ["LIMITS_CHECK"] = "1"
os.environ["REVIEW_PASS"] = "0"
os.environ["RECHECK"] = "0"
sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
import test_improve as base
import clauses
import config
import core.tools as tools
import stages.basis as basis
from harness import Agent

TASK = "Design the pump base and write `output/base.csv` and the requirements register `output/register.csv`."
CRITERIA = """Design Criteria DC-7, Revision 2
3.1 The base shall be at least 300 mm thick.
3.2 Anchor bolts shall have an edge distance of at least 150 mm.
3.3 The grout shall be 40 mm thick.
"""
HEAD = "document\tclause\trequirement\tvalue\tapplies_to\n"


class RequirementsFirst(unittest.TestCase):
  def setUp(self):
    self.temp = tempfile.TemporaryDirectory()
    self.addCleanup(self.temp.cleanup)
    folder = Path(self.temp.name)
    self.session = base.Session(folder, TASK)
    self.agent = Agent(self.session)
    self.agent.clauses_listed, self.agent.tool_calls_run = True, 3
    source, copy = Path(self.session.workdir, "docs", "DC-7.txt"), Path(self.session.cache, "text", "docs", "DC-7.txt.txt")
    for path in (source, copy):
      path.parent.mkdir(parents=True)
      path.write_text(CRITERIA)
    os.utime(source, (1, 1))
    Path(self.session.cache, "clauses.json").write_text(json.dumps([
        {"doc": "docs/DC-7.txt", "clause": c, "text": t, "why": "project", "near": 1}
        for c, t in (line.split(" ", 1) for line in CRITERIA.splitlines()[1:])]))
    Path(self.session.cache, "start_files.json").write_text("{}")

  def list(self, *lines):
    Path(self.session.cache, "requirements.tsv").write_text(HEAD + "".join("\t".join(line) + "\n" for line in lines))

  def word(self, *arguments):
    self.agent.tool_calls_run += 1
    return asyncio.run(self.agent.basis_word(list(arguments)))

  NAMES = {"path": config.BASIS_PATH, "content": "..."}
  ONE = ("DC-7 Design Criteria Revision 2 (DC-7.txt)", "3.1", "The base shall be at least 300 mm thick.", "300", "base")

  def test_the_list_is_checked_as_soon_as_it_is_there(self):
    self.list(self.ONE)
    word = self.word(self.NAMES)
    self.assertIn("1 lines from 1 documents", word)
    self.assertIn("3.2", word)
    self.assertIn("edge distance", word)
    self.assertIn("settle the design", word)
    self.assertNotIn("CHECK:", word)
    self.assertEqual(self.word(self.NAMES), "")  # the same file is not checked twice

  def test_a_later_version_is_checked_again_without_the_next_step(self):
    self.list(self.ONE)
    self.word(self.NAMES)
    self.list(self.ONE, (self.ONE[0], "3.2", "Edge distance at least 150 mm", "150", "bolts"),
              (self.ONE[0], "3.3", "The grout shall be 40 mm thick.", "40", "grout"))
    word = self.word({"command": "python3 make_list.py"})  # a script writes it now
    self.assertIn("3 lines", word)
    self.assertNotIn("have no row", word)
    self.assertNotIn("settle the design", word)

  def test_doubts_about_single_cells_wait_for_the_finish(self):
    self.list((*self.ONE[:3], "350", *self.ONE[4:]))
    self.assertNotIn("350", self.word(self.NAMES))

  def test_the_clauses_without_a_row_are_named_once(self):
    self.list(self.ONE)
    self.assertIn("have no row", self.word(self.NAMES))
    self.list(self.ONE, (self.ONE[0], "3.2", "Edge distance at least 150 mm", "150", "bolts"))
    word = self.word(self.NAMES)
    self.assertNotIn("3.3", word)
    self.assertIn("No fault found", word)
    self.list(self.ONE)  # a rewrite that drops a row is told
    self.assertIn("3.2", self.word(self.NAMES))

  def test_a_rewrite_in_another_notation_loses_nothing(self):
    row = (self.ONE[0], "3.1", "Movement and shares")
    self.list((*row, "1.08e-5 per F; 40 %; 1-1/2 in; circuits C6, C7", "base"))
    self.word(self.NAMES)
    self.list((*row, "1.08 x 10^-5 per F; 0.40; 1.5 in; circuits C6 to C7", "base"))
    self.assertNotIn("Put back", self.word(self.NAMES))
    self.list((*row, "1.08 x 10^-5 per F; 1.5 in", "base"))
    word = self.word(self.NAMES)
    self.assertIn("Put back", word)
    self.assertIn("0.40", word)

  def test_a_paragraph_named_with_its_section_is_the_same_clause(self):
    self.list((self.ONE[0], "(e)(1)", "Written programme", "", "site"))
    self.word(self.NAMES)
    self.list((self.ONE[0], "1910.1200(e)(1)", "Written programme", "", "site"))
    self.assertNotIn("Put back", self.word(self.NAMES))
    self.list((self.ONE[0], "1910.1200(f)(1)", "Labels on containers", "", "site"))
    self.assertIn("Put back", self.word(self.NAMES))

  def test_a_pair_of_coordinates_is_no_thousands_comma(self):
    copy = Path(self.session.cache, "text", "docs", "DC-7.txt.txt")
    copy.write_text(CRITERIA + "3.4 The corner stands at X = 108, Y = 156. The budget is 395000 USD.\n")
    self.list((self.ONE[0], "3.4", "Corner of the base", "(108,156)", "base"))
    self.assertNotIn("thousands comma", self.word(self.NAMES))
    self.list((self.ONE[0], "3.4", "Corner of the base", "(108, 156)", "base"))  # the same pair in another notation
    self.assertNotIn("Put back", self.word(self.NAMES))
    self.list((self.ONE[0], "3.4", "Budget", "395,000", "base"))
    self.assertIn("thousands comma", self.word(self.NAMES))

  def test_a_file_without_the_columns_is_sent_back(self):
    Path(self.session.cache, "requirements.tsv").write_text("The base shall be 300 mm thick\nand so on\n")
    self.assertIn("name the columns", self.word(self.NAMES))

  def test_it_is_asked_for_when_it_does_not_come(self):
    for turns in config.BASIS_ASKS:
      self.agent.tool_calls_run = turns - 2
      self.assertEqual(self.word({"command": "ls"}), "")
      self.assertIn("is not there yet", self.word({"command": "ls"}))
      self.assertEqual(self.word({"command": "ls"}), "")
    self.agent.tool_calls_run = 200
    self.assertEqual(self.word({"command": "ls"}), "")

  def scan(self, *docs):
    """A scan that found these documents; the one that was opened is marked by its path."""
    self.agent.intake = types.SimpleNamespace(opened=set(), docs=[
        {"path": path, "title": title, "score": 3.0, "rank": rank, "named": False} for rank, (path, title) in enumerate(docs)])

  def test_documents_not_opened_yet_are_named_before_the_design(self):
    self.scan(("docs/archive/A-101_RevA.dxf", "Old plan"), ("docs/A-101_RevC.dxf", "Roof plan"), ("docs/DC-7.txt", "Design Criteria"))
    self.agent.touched = {"docs/DC-7.txt"}
    self.agent.tool_calls_run = config.BASIS_ASKS[0] - 1
    asked = self.word({"command": "ls"})
    self.assertIn("have not opened yet: docs/A-101_RevC.dxf: Roof plan.]", asked)  # not the archived one, nor the one opened
    self.list(self.ONE)
    self.assertIn("- Documents that use the task's words and that you have not opened yet: docs/A-101_RevC.dxf", self.word(self.NAMES))
    self.list(self.ONE, self.ONE)
    self.assertNotIn("not opened yet", self.word(self.NAMES))  # said once with a check
    self.scan(*[(f"docs/S-{n}.pdf", "Sheet") for n in range(20)])
    self.assertIn("; and 12 more", self.agent.unread_word())
    self.agent.touched = {f"docs/S-{n}.pdf" for n in range(20)}
    self.assertEqual(self.agent.unread_word(), "")

  def test_nothing_is_said_where_no_register_is_asked_for_or_at_the_finish(self):
    self.list(self.ONE)
    self.agent.clauses_listed = False
    self.assertEqual(self.word(self.NAMES), "")
    self.agent.clauses_listed, self.agent.finish_rounds = True, 1
    self.assertEqual(self.word(self.NAMES), "")
    self.agent.finish_rounds = 0
    with patch.object(basis, "BASIS_FIRST", False):
      self.assertEqual(self.word(self.NAMES), "")
    self.agent.tool_calls_run = 1
    self.assertIn("checked", self.word(self.NAMES))

  def test_the_number_of_checks_is_bounded(self):
    said = []
    for n in range(config.BASIS_CHECKS + 2):
      self.list(*[self.ONE] * (n + 1))
      said.append(bool(self.word(self.NAMES)))
    self.assertEqual(said, [True] * config.BASIS_CHECKS + [False] * 2)

  def test_a_check_that_cannot_run_says_nothing(self):
    self.list(self.ONE)
    with patch.object(basis.checks, "command", lambda *a: "exit 3"):
      self.assertEqual(self.word(self.NAMES), "")
    self.assertTrue(any("not checked" in line for line in self.session.logs))

  def test_the_finish_check_of_the_register_is_not_disturbed(self):
    self.list(self.ONE)
    self.word(self.NAMES)
    out = Path(self.session.workdir, "output")
    out.mkdir()
    (out / "base.csv").write_text("part,mm\nbase,300\n")
    (out / "register.csv").write_text("document,clause,requirement,value\n" + ",".join(self.ONE[:4]) + "\n")
    faults = asyncio.run(self.agent.code_faults(True))
    self.assertEqual(faults, [])
    self.assertTrue(any("3.2" in n for n in self.agent.check_notes))

  def test_the_note_at_the_start_asks_for_it(self):
    counts = {"project": 9, "cited": 3, "words": 2}
    self.assertIn("When you write the register, go through both again", clauses.note(counts))
    asked = clauses.note(counts, config.BASIS_NOTE)
    self.assertIn(config.BASIS_PATH, asked)
    self.assertIn("before you design", asked)
    self.assertIn("gets a row of its own", asked)
    self.assertIn("the one that applies here", asked)
    self.assertNotIn("When you write the register", asked)
    self.assertLess(len(config.BASIS_NOTE), 1700)

  def test_a_compaction_keeps_the_pointer(self):
    self.assertNotIn(config.BASIS_PATH, self.agent.deliverables_note())
    self.agent.basis_seen = "1 2"
    self.assertIn(config.BASIS_PATH, self.agent.deliverables_note())

  def test_read_mentions_do_not_latch_or_poll_cksum(self):
    self.list(self.ONE)
    self.assertEqual(self.word({"command": "grep requirements.tsv notes.md"}), "")
    self.assertEqual(self.word({"path": config.BASIS_PATH}), "")
    self.assertEqual(self.word({"items": [{"content": "write requirements.tsv", "status": "pending"}]}), "")
    self.assertFalse(self.agent.basis_named)
    self.assertEqual(self.agent.basis_seen, "")
    self.assertEqual(self.agent.basis_checks, 0)

  def test_whitespace_and_header_only_stubs_do_not_lock_or_burn_checks(self):
    req = Path(self.session.cache, "requirements.tsv")
    req.write_text("   \n\t\n  ")
    msg = self.word(self.NAMES)
    self.assertIn("empty", msg)
    self.assertIn("tab-separated", msg)
    self.assertEqual(self.agent.basis_seen, "")
    self.assertEqual(self.agent.basis_checks, 0)
    req.write_text(HEAD)
    msg = self.word(self.NAMES)
    self.assertIn("only one non-empty line", msg)
    self.assertEqual(self.agent.basis_seen, "")
    self.assertEqual(self.agent.basis_checks, 0)
    # Turn reminder still fires because no valid list exists yet.
    self.agent.tool_calls_run = config.BASIS_ASKS[0] - 1
    self.assertIn("is not there yet", self.word({"command": "ls"}))
    # First valid list still gets check 1 and BASIS_NEXT.
    self.list(self.ONE)
    word = self.word(self.NAMES)
    self.assertIn("settle the design", word)
    self.assertEqual(self.agent.basis_checks, 1)

  def test_failed_exec_does_not_burn_check_or_silence_reminders(self):
    self.list(self.ONE)
    with patch.object(basis.checks, "command", lambda *a: "exit 3"):
      self.assertEqual(self.word(self.NAMES), "")
    self.assertEqual(self.agent.basis_checks, 0)
    self.assertEqual(self.agent.basis_seen, "")
    self.agent.tool_calls_run = config.BASIS_ASKS[0] - 1
    self.assertIn("is not there yet", self.word({"command": "ls"}))

  def test_first_design_write_triggers_one_shot_reminder(self):
    self.agent.basis_wanted = True
    self.agent.tool_calls_run = 2
    first = self.word({"path": "output/design.py", "content": "print(1)\n"})
    self.assertIn("is not there yet", first)
    second = self.word({"path": "output/design2.py", "content": "print(2)\n"})
    self.assertEqual(second, "")
    # Does not double-nag if BASIS_ASKS also falls on the same turn.
    self.agent.basis_write_asked = False
    self.agent.basis_asked = 0
    self.agent.tool_calls_run = config.BASIS_ASKS[0] - 1
    both = self.word({"path": "output/calc.py", "content": "x = 1\n"})
    self.assertEqual(both.count("is not there yet"), 1)

  def test_low_score_drawings_included_when_few_unopened_docs(self):
    self.agent.intake = types.SimpleNamespace(opened=set(), docs=[
        {"path": "docs/DC-7.txt", "title": "Criteria", "score": 3.0, "rank": 2, "named": False},
        {"path": "docs/S-101.dxf", "title": "Framing plan", "score": 0.0, "rank": 0, "named": False},
    ])
    self.agent.touched = {"docs/DC-7.txt"}
    self.assertIn("docs/S-101.dxf: Framing plan", self.agent.unread_word())


class Reads(unittest.TestCase):
  """A long file is shown from its first line on, in whole lines, and says where to go on."""

  def setUp(self):
    self.temp = tempfile.TemporaryDirectory()
    self.addCleanup(self.temp.cleanup)
    self.session = base.Session(Path(self.temp.name), TASK)
    self.session.limits = {}

    async def save(path, content, append=False):
      kept = Path(self.session.local(path))
      kept.parent.mkdir(parents=True, exist_ok=True)
      kept.write_text(content if isinstance(content, str) else content.decode())
    self.session.write_file = save
    self.agent = Agent(self.session)
    self.lines = [f"line {n} " + "x" * 90 for n in range(1, 1001)]
    Path(self.session.workdir, "long.txt").write_text("\n".join(self.lines))

  def read(self, **args):
    return asyncio.run(self.agent.dispatch_tool("read_file", {"path": "long.txt", **args}))

  def test_every_line_can_be_reached_and_none_is_cut_out(self):
    seen, start = [], 1
    while start:
      part = self.read(start_line=start)
      self.assertLessEqual(len(part), tools.READ_CHARS + 1000)
      self.assertNotIn("characters cut", part)
      seen += [line for line in part.split("\n") if line.startswith("line ")]
      more = re.search(r"go on with start_line=(\d+)\]$", part)
      start = int(more[1]) if more else 0
    self.assertEqual(seen, self.lines)

  def test_a_whole_file_and_a_range_over_the_limit_end_at_a_line(self):
    for part in (self.read(), self.read(start_line=1, end_line=900)):
      self.assertTrue(part.startswith("[lines 1-"))
      self.assertIn("are not shown yet", part)
      self.assertNotIn("characters cut", part)

  def test_a_short_range_is_given_as_it_is(self):
    self.assertEqual(self.read(start_line=5, end_line=6), "[lines 5-6 of 1000]\n" + "\n".join(self.lines[4:6]))

  def test_one_endless_line_is_cut_and_kept_on_disk(self):
    Path(self.session.workdir, "long.txt").write_text("y" * (tools.READ_CHARS * 3))
    part = self.read(start_line=1)
    self.assertIn("characters cut", part)
    self.assertLess(len(part), tools.READ_CHARS + 2000)

  def bash(self, command):
    return asyncio.run(self.agent.dispatch_tool("bash", {"command": command}))

  def test_a_long_output_names_the_lines_it_leaves_out_and_they_can_be_read(self):
    part = self.bash("cat long.txt long.txt")
    self.assertLess(len(part), config.READ_CHARS + 1000)
    first, last = map(int, re.search(r"\[\.\.\. lines (\d+)-(\d+) are not shown here", part).groups())
    path, start = re.search(r'read_file\(path="(\S+?)", start_line=(\d+)\)', part).groups()
    self.assertEqual(int(start), first)
    whole = Path(self.session.cache, "saved", Path(path).name).read_text().split("\n")
    shown = [line for line in part.split("\n") if line.startswith("line ")]
    hidden = whole[first - 1:last]
    self.assertEqual(len(shown) + sum(line.startswith("line ") for line in hidden), 2 * len(self.lines) - 1)  # two lines run together
    more = asyncio.run(self.agent.dispatch_tool("read_file", {"path": path, "start_line": first, "end_line": last}))
    self.assertIn(hidden[0], more.split("\n"))

  def test_an_output_within_the_limit_is_whole_and_an_endless_line_is_cut_anywhere(self):
    self.assertNotIn("clipped", self.bash("head -c 20000 long.txt"))
    part = self.bash("tr -d '\\n' < long.txt; tr -d '\\n' < long.txt")
    self.assertIn("characters cut", part)
    self.assertIn("full output saved to", part)
    self.assertNotIn("start_line", part)


if __name__ == "__main__":
  unittest.main(verbosity=1)
