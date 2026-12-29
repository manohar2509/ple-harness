"""The limits check: the worker's own checker, run on the delivered files. A real shell, no model."""

import asyncio
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import zipfile

os.environ["LIMITS_CHECK"] = "1"
os.environ["REVIEW_PASS"] = "0"
os.environ["RECHECK"] = "0"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import stages.limits as limits
import stages.quality as quality
from harness import Agent

TASK = ("Design the feeders and write `output/submission.zip`. Conduit fill shall not exceed 40 percent anywhere. "
        "One solid overlapping another by > 2 mm anywhere fails the task. A cable may leave the tray for its last 300 mm.")

SOLIDS = "One solid overlapping another by > 2 mm anywhere fails the task"


class Session:
  mcp_servers = []

  def __init__(self, base, instruction):
    self.workdir, self.cache = str(base / "workspace"), str(base / "cache")
    os.makedirs(self.workdir), os.makedirs(self.cache)
    self.instruction, self.final_message, self.logs, self.left = instruction, "", [], 10_000
    start = Path(self.cache, "start")
    start.touch()
    os.utime(start, (time.time() - 30,) * 2)

  def local(self, text):
    return str(text).replace("/tmp/ple_work", self.cache)

  def time_left(self):
    return self.left

  async def log(self, text):
    self.logs.append(text)

  async def exec(self, command, timeout_sec=120):
    done = subprocess.run(["bash", "-c", self.local(command)], cwd=self.workdir, capture_output=True,
                          timeout=timeout_sec, text=True)
    return {"exit_code": done.returncode, "output": done.stdout + done.stderr, "timed_out": False}

  async def read_file(self, path):
    return Path(self.local(path)).read_bytes()


def line(**row):
  """A checker's print statement for one limit."""
  row = {"limit": "Conduit fill shall not exceed 40 percent anywhere", "source": "task", "tested": 2,
         "worst": "F2: 38 percent against 40", "fails": [], "left_out": [], **row}
  return f"print(json.dumps({row!r}))\n"


def workbook(**sheets):
  """A small workbook with these sheets, as its parts lie in the file."""
  held = io.BytesIO()
  with zipfile.ZipFile(held, "w") as z:
    z.writestr("xl/workbook.xml", "<workbook><sheets>" + "".join(f'<sheet name="{n}" sheetId="{i}" r:id="r{i}"/>' for i, n in enumerate(sheets, 1)) + "</sheets></workbook>")
    z.writestr("xl/_rels/workbook.xml.rels", "<Relationships>" + "".join(
        f'<Relationship Id="r{i}" Target="worksheets/sheet{i}.xml"/>' for i in range(1, len(sheets) + 1)) + "</Relationships>")
    for i, rows in enumerate(sheets.values(), 1):
      z.writestr(f"xl/worksheets/sheet{i}.xml", "<worksheet><sheetData>" + "".join(
          "<row>" + "".join(f'<c t="inlineStr"><is><t>{v}</t></is></c>' for v in row) + "</row>" for row in rows) + "</sheetData></worksheet>")
  return held.getvalue()


class LimitsCheck(unittest.TestCase):
  def setUp(self):
    self.directory = tempfile.TemporaryDirectory(prefix="ple-limits-")
    self.session = Session(Path(self.directory.name), TASK)
    self.agent = Agent(self.session)
    self.agent.tool_calls_run = 1
    self.agent.time_total = 20_000

  def tearDown(self):
    self.directory.cleanup()

  def file(self, relative, content="feeder,fill\nF1,30\nF2,38\n"):
    path = Path(self.session.workdir, relative)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content) if isinstance(content, bytes) else path.write_text(content)
    return path

  def zip(self, relative, members):
    path = Path(self.session.workdir, relative)
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as z:
      for name, text in members.items():
        z.writestr(name, text)
    return path

  def copy(self, relative, text):
    """The text copy of a workspace document, as the intake scan leaves it."""
    path = Path(self.session.cache, "text", relative + ".txt")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)

  def checker(self, *lines, opens="output/feeders.csv"):
    Path(self.session.cache, "limits.py").write_text(
        "import json\n" + (f"rows = open({opens!r}, 'rb').read()\n" if opens else "") + "".join(lines))

  def note(self, worked=True):
    self.agent.tool_calls_run += worked
    return asyncio.run(self.agent.limits_note())

  def log(self):
    return "\n".join(self.session.logs)

  # --- when it applies
  def test_a_task_that_hands_over_only_prose_has_no_limits_check(self):
    self.session.instruction = "Write the memo `output/memo.docx`."
    self.assertFalse(self.agent.limits_apply())
    self.session.instruction = "Write a memo that settles the question."
    self.file("Memo.docx", "PK")
    self.file("figures/plan.png", "x")
    self.assertEqual("", self.note())
    self.assertTrue(self.agent.limits_off)
    self.assertIn("only prose", self.log())

  def test_prose_in_a_zip_is_still_prose_and_a_table_in_a_zip_is_not(self):
    self.zip("output/submission.zip", {"memo.docx": "x", "basis.md": "y"})
    self.assertEqual("", self.note())
    self.agent.limits_off = False
    self.zip("output/submission.zip", {"memo.docx": "x", "schedule.csv": "a,b\n1,2\n"})
    self.assertIn("schedule.csv", self.note())

  def test_the_workers_own_script_is_no_deliverable_unless_the_task_names_it(self):
    self.session.instruction = "Write a memo that settles the question."
    self.file("Memo.docx", "PK")
    self.file("make_memo.py", "print('memo')")
    self.assertEqual("", self.note())
    self.assertTrue(self.agent.limits_off)
    self.agent.limits_off = False
    self.session.instruction = "Write `make_memo.py`, a program that lays out the ducts."
    self.assertIn("make_memo.py", self.note())

  def test_it_waits_for_work_and_for_time(self):
    self.file("output/feeders.csv")
    self.session.left = 500
    self.assertEqual("", self.note())
    self.session.left = None  # no time limit
    self.assertIn("does not exist", self.note())
    self.agent.limit_rounds, self.agent.tool_calls_run = 0, 0
    self.assertFalse(self.agent.limits_apply())
    with patch.object(limits, "LIMITS_CHECK", False):
      self.agent.tool_calls_run = 3
      self.assertFalse(self.agent.limits_apply())

  # --- the checker is missing, silent or broken
  def test_a_missing_checker_is_asked_for_twice_at_most(self):
    self.file("output/feeders.csv")
    note = self.note()
    self.assertIn("/tmp/ple_work/limits.py, does not exist", note)
    self.assertIn("feeders.csv", note)
    self.assertIn('"left_out": [{"item"', note)
    self.assertEqual("", self.note(worked=False))  # answered without any work: the answer stands
    self.assertIn("does not exist", self.note())
    self.assertEqual("", self.note())
    self.assertEqual(["no limits checker was written"], self.agent.limits_left)

  def test_a_checker_that_stops_or_prints_nothing_goes_back(self):
    self.file("output/feeders.csv")
    self.checker("raise KeyError('fill')\n")
    self.assertIn("KeyError: 'fill'", self.note())
    self.checker("print('all good')\n")
    self.assertIn("printed no JSON line", self.note())

  def test_a_checker_that_hangs_is_stopped(self):
    self.file("output/feeders.csv")
    self.checker("import time\ntime.sleep(60)\n")
    with patch.object(limits, "LIMITS_RUN_SEC", 1):
      started = time.time()
      self.assertIn("still running after 1 seconds", self.note())
    self.assertLess(time.time() - started, 20)

  # --- what its lines say
  def test_a_clean_checker_lets_the_answer_stand(self):
    self.file("output/feeders.csv")
    self.checker(line(), line(limit="One solid overlapping another by > 2 mm anywhere fails", tested=190, worst="0.4 mm"))
    self.assertEqual("", self.note())
    self.assertIn("limits check: 2 limit(s), 0 broken", self.log())
    self.assertEqual([], self.agent.limits_left)

  def test_a_broken_limit_that_stays_goes_back_once_more_and_in_short(self):
    self.file("output/feeders.csv")
    self.checker(line(fails=["F1: 41 percent", {"item": "F2", "value": 45}], worst="F2: 45 percent against 40"), "raise SystemExit(1)\n")
    note = self.note()
    self.assertIn("BROKEN: Conduit fill shall not exceed 40 percent anywhere [task]: 2 item(s), such as F1: 41 percent; item F2, value 45", note)
    self.assertIn("Worst: F2: 45 percent against 40", note)
    self.assertIn("Change the design, not the checker", note)
    again = self.note()
    self.assertIn("open as before", again)
    self.assertIn("change no file", again)
    self.assertEqual("", self.note())
    self.assertIn("no rounds left", self.log())
    self.assertEqual(1, len(self.agent.limits_left))

  def test_counts_and_words_are_read_as_failures_or_none(self):
    self.file("output/feeders.csv")
    self.checker(line(fails=3))
    self.assertIn("3 item(s)", self.note())
    self.checker(line(fails="none", left_out="none"))
    self.assertEqual("", self.note())
    self.checker("print(json.dumps([{'limit': 'Conduit fill shall not exceed 40 percent', 'source': 'task', 'tested': 2, 'fails': []}]))\n")
    self.assertEqual("", self.note())  # one JSON list in place of lines

  def test_lines_need_not_be_tidy(self):
    self.file("output/feeders.csv")
    tidy = "{'limit': 'Conduit fill shall not exceed 40 percent anywhere', 'source': 'task', 'tested': '1,200 pairs', 'fails': [], 'left_out': []}"
    self.checker("print('checking'); print(json.dumps(" + tidy + ", indent=2)); print('{not a row}')\n")
    note = self.note()  # an object spread over lines is read; the odd line is only named
    self.assertIn("Not a readable line: {not a row}", note)
    self.assertNotIn("TESTED NOTHING", note)
    self.assertIn("limits check: 1 limit(s), 0 broken", self.log())
    self.checker("print(" + tidy + ")\n")  # a printed dict
    self.assertEqual("", self.note())
    self.assertEqual(1, self.agent.limits_report["lines"])

  def test_words_from_a_source_that_cannot_be_searched_are_worth_one_look(self):
    self.file("output/feeders.csv")
    self.copy("specs/26_05_33.pdf", "Conduit fill shall not exceed 40 percent anywhere. " * 8)
    allowed = [{"item": "stub-ups", "words": "stub-ups at the pad are exempt from this note"}]
    self.checker(line(source="drawing E-601.png, note 4", left_out=allowed))
    self.assertIn("Read the source again", self.note())
    self.assertEqual("", self.note())
    self.assertEqual([], self.agent.limits_left)
    self.checker(line(source="26_05_33.pdf 3.2", left_out=allowed))  # this one is text, and does not say it
    self.assertIn("It counts as broken", self.note())

  def test_a_model_found_by_pattern_and_read_by_compiled_code_counts_as_opened(self):
    self.file("output/plant.ifc", "ISO-10303-21;\n")
    self.checker("import glob\npaths = [p for p in ['x'] if p.endswith('.ifc')]\n", line(), line(limit=SOLIDS), opens="")
    self.assertEqual("", self.note())

  def test_something_left_out_needs_the_words_of_the_source(self):
    self.file("output/feeders.csv")
    solids = dict(limit="One solid overlapping another by > 2 mm anywhere fails the task", tested=190)
    self.checker(line(**solids, left_out=["11 JOINT overlaps within one service"]))
    self.assertIn("LEFT OUT of \"One solid", self.note())
    self.checker(line(**solids, left_out=[{"item": "11 joints", "words": "overlaps at tees within a single service are permitted"}]))
    note = self.note()
    self.assertIn("are not in the task or in the text of any document", note)
    self.checker(line(left_out=[{"item": "last 300 mm of cable", "words": "A cable may leave the tray for its last 300 mm"}]))
    self.assertEqual("", self.note())

  def test_words_of_a_document_allow_an_exception(self):
    self.file("output/feeders.csv")
    self.copy("specs/26_05_33.pdf", "[page 1]\n3.2 Nipples shorter than 600 mm may be\nfilled to 60 percent of their area.\n")
    self.checker(line(left_out=[{"item": "nipple N1", "words": "Nipples shorter than 600 mm may be filled to 60 percent"}]))
    note = self.note()
    self.assertNotIn("LEFT OUT", note)
    self.assertRegex(note, r"only by an exception\. [\s\S]*conditions is met:\n  - .*: nipple N1\n")
    self.assertEqual("", self.note())  # it is named once, and stands

  def test_an_exception_that_a_later_design_needs_is_named_with_the_next_note(self):
    self.file("output/feeders.csv")
    self.copy("specs/26_05_33.pdf", "3.2 Nipples shorter than 600 mm may be filled to 60 percent of their area.\n" * 3)
    words = "Nipples shorter than 600 mm may be filled to 60 percent"
    self.checker(line(left_out=[{"item": "nipple N1", "words": words}]))
    self.assertIn("nipple N1", self.note())
    self.checker(line(left_out=[{"item": "nipple N1", "words": words}, {"item": "nipple N2", "words": words}]))
    self.assertEqual("", self.note())
    self.assertEqual(1, len(self.agent.looks_left))
    self.assertIn("nipple N2", self.agent.looks_left[0])
    self.assertNotIn("nipple N1", self.agent.looks_left[0])

  def test_words_that_allow_nothing_are_worth_one_look(self):
    self.file("output/feeders.csv")
    solids = dict(limit="One solid overlapping another by > 2 mm anywhere fails the task", tested=190)
    self.checker(line(**solids, left_out=[{"item": "11 joints", "words": "One solid overlapping another by > 2 mm anywhere fails"}]))
    self.assertIn("state no exception. Read the source again", self.note())
    self.assertEqual("", self.note())

  def test_a_name_in_the_checker_is_not_an_opened_file(self):
    self.file("output/feeders.csv")
    self.file("output/schedule.csv", "a,b\n1,2\n")
    self.checker("names = ['schedule.csv']\n", line())
    self.assertIn("never opens schedule.csv", self.note())

  def test_a_module_loaded_from_its_compiled_copy_counts_as_opened(self):
    self.file("output/solution.py", "LIMIT = 3\n")
    load = "import sys; sys.path.insert(0, 'output'); sys.dont_write_bytecode = False; import solution\n"
    subprocess.run([sys.executable, "-c", load], cwd=self.session.workdir, check=True)  # leaves the compiled copy
    self.checker(load, line(), opens="")
    self.assertNotIn("never opens solution.py", self.note())

  def test_a_checker_that_crashes_or_stops_early_is_told_so(self):
    self.file("output/feeders.csv")
    self.checker(line(), "import os, signal, sys; sys.stdout.flush(); os.kill(os.getpid(), signal.SIGSEGV)\n")
    self.assertIn("The checker did not finish: it was ended by signal 11, a crash, after 1 line(s)", self.note())
    self.checker(line(), "import sys; print('no sheet called Loads', file=sys.stderr); sys.exit(2)\n")
    note = self.note()
    self.assertIn("The checker stopped early: exit code 2", note)
    self.assertIn("no sheet called Loads", note)

  def test_a_worst_item_beyond_its_limit_is_no_pass(self):
    self.file("output/feeders.csv")
    for limit, worst, open_ in (
        ("Conduit fill shall not exceed 40 percent", "F2: 45 percent against 40", True),
        ("Conduit fill shall not exceed 40 percent", "F2: 38 percent against 40", False),
        ("Conduit fill shall not exceed 40 percent", "F2: 40.0% vs 40%", False),  # exactly on it
        ("A clearance of at least 1,200 mm to the panel", "P3: 1,150 mm against 1,200", True),
        ("A clearance of at least 1,200 mm to the panel", "P3: 1,250 mm against 1,200", False),
        ("Cover not less than 24 in", "C1 at 22 in against 24 in", True),
        ("Spacing not more than 5 ft", "J4: 4.5 against 5", False),
        ("A gap of minimum 3 and maximum 9 mm", "G1: 12 against 9", False),  # both ways: not clear
        ("Conduit fill shall not exceed 40 percent", "F2: 45 percent", False)):  # no bound given
      self.agent.limits_looked, self.agent.limit_rounds, self.agent.limits_count = False, 0, None
      self.checker(line(limit=limit, worst=worst))
      with patch.object(limits, "LIMITS_ROUNDS", 9):
        self.assertEqual(open_, "beyond the limit, yet" in self.note(), (limit, worst))

  def test_no_limit_applies_is_doubted_once_when_the_task_sets_numbers(self):
    self.session.instruction = TASK + " Keep a clearance of at least 900 mm in front of the panel."
    self.file("output/feeders.csv")
    self.checker("print(json.dumps({'limit': 'none', 'why': 'nothing to measure'}))\n", opens="")
    note = self.note()
    self.assertIn("You say that no measurable limit applies, but the task sets these", note)
    self.assertIn("at least 900 mm in front", note)
    self.assertEqual("", self.note())

  def test_a_ratio_of_one_in_the_register_is_a_limit(self):
    self.file("output/feeders.csv")
    self.file("output/register.csv", "document,clause,requirement,governing_value\nSpec.pdf,5.1,maximum demand-capacity ratio,1.0\n")
    self.checker(line(worst="F2: 38 percent against 40"))
    self.assertIn("row 2: maximum demand-capacity ratio: 1.0", self.note())
    self.assertEqual("", self.note())

  def test_a_test_of_nothing_needs_a_reason(self):
    self.file("output/feeders.csv")
    self.checker(line(tested=0))
    self.assertIn("TESTED NOTHING", self.note())
    self.checker(line(tested=0, why="the design has no conduit"))
    self.assertEqual("", self.note())

  def test_no_limit_applies_is_accepted_with_a_reason_only(self):
    self.file("output/feeders.csv")
    self.checker("print(json.dumps({'limit': 'none'}))\n", opens="")
    self.assertIn("says that no limit applies", self.note())
    self.checker("print(json.dumps({'limit': 'none', 'why': 'a list of devices with no limit in the task'}))\n", opens="")
    self.agent.limits_looked = True  # the task's own numbers have had their look
    self.assertEqual("", self.note())
    self.assertIn("no measurable limit applies: a list of devices", self.log())

  # --- the files it tests
  def test_a_checker_that_opens_no_delivered_file_goes_back(self):
    self.file("output/feeders.csv")
    self.checker(line(), opens="")
    self.assertIn("opens none of the delivered files (feeders.csv)", self.note())

  def test_a_delivered_file_it_never_opens_is_named_once(self):
    self.file("output/feeders.csv")
    self.file("output/plan.dxf", "0\nEOF\n")
    self.checker(line())
    self.assertIn("never opens plan.dxf", self.note())
    self.assertEqual("", self.note())

  def test_opening_the_zip_opens_its_members_and_running_code_opens_the_code(self):
    self.zip("output/submission.zip", {"feeders.csv": "a,b\n1,2\n", "plan.dxf": "0\nEOF\n"})
    self.checker("import zipfile\nz = zipfile.ZipFile('output/submission.zip'); [z.read(n) for n in z.namelist()]\n", line(), line(limit=SOLIDS),
                 line(limit="the table and the plan agree", source="the harness"), opens="")
    self.assertEqual("", self.note())
    self.agent.limits_looked = False
    self.checker("import zipfile\nzipfile.ZipFile('output/submission.zip').read('feeders.csv')\n", line(), opens="")
    self.assertIn("never opens plan.dxf", self.note())  # one member read is not the other
    self.assertEqual(["output/submission.zip, member feeders.csv", "output/submission.zip, member plan.dxf"], self.agent.limits_report["paths"])
    Path(self.session.workdir, "output/submission.zip").unlink()
    self.file("output/solution.py", "print('model')\n")
    self.checker("import subprocess, sys, glob\nsubprocess.run([sys.executable, glob.glob('output/sol*')[0]], check=True)\n", line(), line(limit=SOLIDS), opens="")
    self.assertEqual("", self.note())

  def test_a_checker_that_changes_a_delivered_file_is_told_so(self):
    self.file("output/feeders.csv")
    self.checker("open('output/feeders.csv', 'a').write('F3,10\\n')\n", line())
    self.assertIn("changed delivered files (output/feeders.csv)", self.note())
    self.assertNotIn("F3,10", Path(self.session.workdir, "output/feeders.csv").read_text())  # put back

  # --- the limits of the run's own register, and the words of the limits
  def test_a_register_limit_no_line_tests_is_named_once(self):
    self.file("output/feeders.csv")
    self.file("output/register.csv", "document,clause,requirement,value\n"
              "Track.pdf,3.1,minimum cover under the railroad,120 in\nSpec.pdf,2.4,maximum conduit fill,0.40\nRates.xlsx,Rates,bond rate,2.5\n"
              "S-201.dxf,2,typical joist spacing,5 ft\nDeck.xlsx,Note 1,deck cover width,36 in\n")
    self.checker(line())
    note = self.note()
    self.assertIn("row 2: minimum cover under the railroad: 120 in [Track.pdf 3.1]", note)
    self.assertNotIn("conduit fill: 0.40", note)  # 40 percent is 0.40
    for other in ("bond rate", "joist spacing", "cover width"):  # values, not limits
      self.assertNotIn(other, note)
    self.assertNotIn("never opens register.csv", note)  # a register states limits; it does not have to meet them
    self.assertEqual("", self.note())  # one look is enough: the register may hold limits of other work

  def test_a_rule_on_how_things_are_arranged_needs_a_line_too(self):
    self.file("output/feeders.csv")
    self.file("output/register.csv", "document,clause,requirement,value\n"
              "Scope.pdf,1.3,feeders enter the plant perpendicular to the wall,within the entry zone\nScope.pdf,1.5,one tray type per room,1\n"
              "Scope.pdf,2.1,construction start,2027-01-04\n")
    self.checker(line(), line(limit="one tray type in each room", source="Scope.pdf 1.5", worst="R1: 1 type"))
    note = self.note()
    self.assertIn("row 2: feeders enter the plant perpendicular to the wall: within the entry zone [Scope.pdf 1.3]", note)
    for other in ("one tray type per room", "construction start"):
      self.assertNotIn(other, note)

  def test_a_clause_number_counts_for_its_own_document_only(self):
    self.file("output/feeders.csv")
    self.file("output/register.csv", "document,clause,requirement,value\n"
              "Plant Wiring Standard PWS [PWS_Rev3.pdf],1.3,minimum distance to the boiler,5 m\n"
              "Scope of Work [Scope_Amd2.pdf],1.3,minimum cover below the yard,0.6 m\nUFC 3-520-01 Interior,4-2,maximum support spacing,3 m\n"
              "UFC 3-550-01 Exterior,4-2,minimum depth of a manhole,2 m\n")
    self.checker(line(limit="boiler distance at least 5 m", source="UFC 3-550-01 7-1; PWS 1.3", worst="F1: 6 m against 5"),
                 line(limit="manholes at least 2 m deep", source="UFC 3-550-01 4-2", worst="M1: 2.4 m against 2"))
    note = self.note()
    self.assertIn("row 3: minimum cover below the yard: 0.6 m [Scope of Work [Scope_Amd2.pdf] 1.3]", note)
    self.assertIn("row 4: maximum support spacing: 3 m [UFC 3-520-01 Interior 4-2]", note)
    for tested in ("distance to the boiler", "depth of a manhole"):
      self.assertNotIn(tested, note)

  def test_a_register_limit_is_tested_by_a_line_on_its_clause_or_in_its_words(self):
    self.file("output/feeders.csv")
    self.file("output/register.csv", "document,clause,requirement,value\n"
              "Spec.pdf,3.7.8,encasement beyond the edge of the paving at least,5 ft\nSpec.pdf,4.1.2,distance between two trenches at least,5 ft\n"
              "Submittal.pdf,Item 1,maximum sidewall pressure of the shielded cable,600 lb/ft\nPlan.dxf,Note 5,clear width at the gate at least,14 ft\n")
    lines = [line(limit="two trenches at least 5 ft apart", source="Spec.pdf 4.1", worst="T1: 6 ft against 5"),
             line(limit="sidewall pressure of the shielded cable at most 600 lb/ft", source="approved submittal", worst="P1: 140 against 600")]
    self.checker(*lines)
    note = self.note()
    # another line that holds a 5, or cites another note, does not test it
    self.assertIn("row 2: encasement beyond the edge of the paving at least: 5 ft [Spec.pdf 3.7.8]", note)
    self.assertIn("row 5: clear width at the gate at least: 14 ft [Plan.dxf Note 5]", note)
    for tested in ("distance between two trenches", "maximum sidewall pressure"):
      self.assertNotIn(tested, note)
    self.agent.limits_looked, self.agent.limit_rounds = False, 0
    self.checker(*lines, line(limit="encasement at least 5 ft past the paving", source="Spec.pdf 3.7.8.1", worst="C4: 5.2 ft against 5"),
                 line(limit="gate clear width at least 14 ft", source="Plan.dxf Note 5", worst="G1: 16 ft against 14"))
    self.assertNotIn("Your own register sets these limits", self.note())

  def test_a_line_that_quotes_more_bounds_than_it_tests_is_named_once(self):
    self.file("output/feeders.csv")
    spacing = ("A manhole stands within 100 ft (30 m) of every riser pole. On straight runs the distance must not exceed 400 ft (120 m)."
               " Where the pull is calculated, up to 600 ft is permitted.")
    self.copy("spec/ufc.pdf", spacing + " Provide 24 inches of cover. The duct is not less than 5 inches.")
    self.checker(line(limit=spacing, source="ufc.pdf 3.6", worst={"item": "P7", "value": 582, "bound": 600}))
    note = self.note()
    self.assertIn("Print one line for each bound", note)
    self.assertRegex(note, r"A manhole stands within 100 ft .*: 100 ft, 400 ft")
    self.assertNotIn("120 m", note.split("Print one line")[1])  # the same bound in another unit
    self.assertEqual("", self.note())

  def test_a_bound_that_another_line_of_the_clause_tests_is_settled(self):
    self.file("output/feeders.csv")
    spacing = "A manhole stands within 100 ft of every riser pole. On straight runs the distance must not exceed 400 ft, or 600 ft with a calculation"
    self.copy("spec/ufc.pdf", spacing + ". Provide 24 inches of cover. The duct is not less than 5 inches.")
    whole = line(limit=spacing, source="ufc.pdf 3.6", worst={"item": "P7", "value": 582, "bound": 600})
    near = line(limit="within 100 ft of every riser pole", source="ufc.pdf 3.6", worst={"item": "R1", "value": 75, "bound": 100})
    self.checker(whole, near, line(limit="cover of at least 400 ft", source="ufc.pdf 3.9", worst="C1: 420 against 400"))
    self.assertRegex(self.note(), r"A manhole stands within 100 ft .*: 400 ft\n")  # another clause settles nothing
    self.agent.limits_looked, self.agent.limit_rounds = False, 0
    self.checker(whole, near, line(limit="straight runs must not exceed 400 ft", source="ufc.pdf 3.6", worst="P2: 380 against 400"))
    self.assertNotIn("Print one line for each bound", self.note())

  def test_a_line_that_prints_yes_or_no_tests_no_figure(self):
    self.file("output/feeders.csv")
    words = "Ducts under the yard are reinforced (and the concrete ends 5 ft beyond the paving)"
    self.copy("spec/ieds.pdf", words + ". " * 3)
    self.checker(line(limit=words, source="ieds.pdf 4.3", worst={"item": "C04-S1", "value": 1.0, "bound": 1}))
    self.assertIn("paving) [ieds.pdf 4.3]: 5 ft", self.note())
    for worst in ({"item": "C04-S1", "value": 5.5, "bound": 5}, "C04-S1: 5.5 against 5"):
      self.agent.limits_looked, self.agent.limit_rounds = False, 0
      self.checker(line(limit=words, source="ieds.pdf 4.3", worst=worst))
      self.assertNotIn("Print one line for each bound", self.note())

  def test_the_words_of_an_exception_count_wherever_the_line_quotes_them(self):
    self.file("output/feeders.csv")
    self.copy("spec/ufc.pdf", "Separation on straight runs must not exceed 400 ft. Where the pull is calculated, up to 600 ft is permitted. " * 2)
    source = "ufc.pdf 3-11.6"
    good = {"over_400_ft": [["P2", 405.0]], "clause": "3-11.6: 'Where the pull is calculated, up to 600 ft is permitted.' The pull's own sheet has it."}
    for entry in (good, "P2 at 405 ft: \"Where the pull is calculated, up to 600 ft is permitted\""):
      self.checker(line(limit="Separation on straight runs must not exceed 400 ft", source=source, worst="P1: 380 ft against 400", left_out=[entry]))
      self.assertNotIn("LEFT OUT", self.note(), str(entry))
      self.assertEqual([], self.agent.limits_left)
    for entry in ({"over": ["P2"], "clause": "3-11.6: 'the owner said that this is fine for him'"}, "P2 at 405 ft, it saves a manhole"):
      self.agent.limit_rounds, self.agent.limits_count = 0, None
      self.checker(line(limit="Separation on straight runs must not exceed 400 ft", source=source, worst="P1: 380 ft against 400", left_out=[entry]))
      note = self.note()
      self.assertIn("LEFT OUT", note, str(entry))
      self.assertIn('{"item": "...", "words": "..."}', note)

  def test_a_length_that_stands_exactly_on_its_bound_gets_one_hint(self):
    self.file("output/feeders.csv")
    words = "The encasement extends at least 5 ft beyond the paving"
    self.copy("spec/ieds.pdf", words + ". The set has at most 4 deck types. " * 2)
    self.checker(line(limit=words, source="ieds.pdf 4.3", worst={"item": "S1", "value": 5.0, "bound": 5}),
                 line(limit="at most 4 deck types", source="ieds.pdf 4.4", worst={"item": "roof", "value": 4, "bound": 4}))
    note = self.note()
    self.assertIn("leave a small margin there:\n  - The encasement extends", note)
    self.assertNotIn("deck types", note)
    self.assertEqual("", self.note())

  def test_a_worst_item_beyond_its_bound_is_seen_in_either_form(self):
    self.file("output/feeders.csv")
    for worst, seen in (({"item": "P2", "value": 405, "bound": 400}, True), ("P2: 405 ft against 400", True), ({"item": "P2", "value": 380, "bound": 400}, False),
                        ({"item": "P2", "value": "405", "bound": 600}, False), ({"value": None, "bound": 400}, False)):
      self.agent.limits_looked, self.agent.limit_rounds = False, 0
      self.checker(line(limit="A straight run must not exceed 400 ft", worst=worst))
      self.assertEqual(seen, 'yet "fails" is empty' in self.note(), str(worst))

  def test_a_limit_without_any_item_needs_its_reason_only(self):
    self.file("output/feeders.csv")
    pit = {"limit": "at least 50 ft from a hydrant pit", "source": "task", "tested": 0, "worst": None, "fails": [],
           "left_out": ["the site has no hydrant pit"]}
    self.checker(f"print(json.dumps({pit!r}))\n")
    note = self.note()
    self.assertIn("TESTED NOTHING", note)
    self.assertNotIn("LEFT OUT", note)

  def test_what_is_no_second_bound_is_not_named(self):
    self.file("output/feeders.csv")
    for limit, worst in (("Conduit fill shall not exceed 40 percent (53 percent with one cable)", "F2: 38 percent against 40"),
                         ("Provide a minimum cover of 600 mm 24 inches from the finished grade", "C1: 25 against 24"),
                         ("A minimum duct size of 5 inches for voltages greater than 1,000 V and less than 34.5 kV", "D1: 5 against 5"),
                         ("The manhole is at least 6.5 ft deep, precast 6 ft x 8 ft", "M1: 7 against 6.5"),
                         ("At most 4 deck types, and 150 rows are read", "roof: 4 against 4"),
                         ("At least 20 ft apart, except within 50 ft of the fence", "C1: 32 ft against 20")):
      self.agent.limits_looked, self.agent.limit_rounds = False, 0
      self.checker(line(limit=limit, worst=worst))
      self.assertNotIn("Print one line for each bound", self.note(), limit)

  def test_a_limit_that_is_not_in_the_words_of_its_source_is_named(self):
    self.file("output/feeders.csv")
    self.checker(line(limit="Different services overlapping by more than 5 mm between trades fail the coordination"))
    self.assertIn("not in the words of the source they cite", self.note())
    self.checker(line(limit="Rated short-circuit withstand of 25 kA for the switchboard", source="drawing E-601, sheet note 4"))
    self.assertEqual("", self.note())  # a drawing held only as an image cannot be searched

  def test_a_limit_in_short_words_of_its_own_passes_with_the_figure_of_the_source_only(self):
    self.file("output/feeders.csv")
    self.copy("spec/26_05_19.pdf", "3.4 Pulling. The pulling tension on a conductor must stay under 1.05 kN per square "
                                   "millimetre at every pull. 3.5 A schedule that cites a superseded drawing is returned.")
    good = [line(limit="fill <= 40 percent"), line(limit="overlap of solids > 2 mm"),
            line(limit="pulling tension, conductor <= 1.05 kN/mm2", source="26_05_19.pdf 3.4"),
            line(limit="superseded drawings cited", source="26_05_19.pdf 3.5")]
    self.checker(*good)
    self.assertEqual("", self.note())
    for wrong, source in (("fill <= 45 percent", "task"), ("pulling tension, conductor <= 1.5 kN/mm2", "26_05_19.pdf 3.4"),
                          ("bending radius of the conductor <= 1.05 m", "26_05_19.pdf 3.4"), ("spare drawings issued", "26_05_19.pdf 3.5")):
      self.agent.limits_looked, self.agent.limit_rounds = False, 0
      self.checker(*good, line(limit=wrong, source=source))
      note = self.note()
      self.assertIn("not in the words of the source they cite", note, wrong)
      self.assertIn("test what it says:\n  - " + wrong, note)

  def test_a_rule_of_the_task_that_no_line_holds_is_named_once(self):
    self.agent.session.instruction = ("Lay out the panels and write `output/panels.csv`. Conduit fill shall not exceed 40 percent anywhere. "
        "A bay any part of which lies in a framed opening carries no panel. The panels must not overlap. "
        "The memo must state the area in m2. The site is in a coastal town with mild winters.")
    self.file("output/panels.csv")
    self.checker(line(), opens="output/panels.csv")
    note = self.note()
    self.assertIn("A bay any part of which lies in a framed opening carries no panel", note)
    self.assertIn("nothing stands where nothing may", note)
    for other in ("The memo must", "coastal town", "\n  - Conduit fill"):
      self.assertNotIn(other, note)
    self.assertEqual("", self.note())
    self.agent.limits_looked, self.agent.looks_sent = False, frozenset()
    self.checker(line(), line(limit="panels must not overlap"), line(limit="no panel in a bay that lies in part in a framed opening"), opens="output/panels.csv")
    self.assertEqual("", self.note())

  def test_a_checker_that_never_compares_the_parts_of_a_delivery_is_told_so_once(self):
    self.file("output/feeders.csv")
    self.checker(line(), line(limit=SOLIDS))
    self.assertEqual("", self.note())  # one table has nothing to agree with
    self.file("output/supports.csv", "feeder,support\nF1,S1\n")
    opens = "open('output/supports.csv').read()\n"
    self.agent.limits_looked = False
    self.checker(opens, line(), line(limit=SOLIDS))
    note = self.note()
    self.assertIn("compares the parts of the delivery with each other", note)
    self.assertIn("(feeders.csv, supports.csv). Add a line for it: every support, structure, joint or corner", note)
    self.assertEqual("", self.note())
    self.agent.limits_looked, self.agent.looks_sent = False, frozenset()
    self.checker(opens, line(), line(limit=SOLIDS), line(limit="the parts of the delivery agree", source="the harness", worst=""))
    self.assertEqual("", self.note())

  def test_the_sheets_of_a_workbook_are_parts_and_its_register_is_none(self):
    self.zip("output/submission.zip", {"study.xlsx": workbook(Segments=[["id", "route"], ["C1", "0 0; 5 0"]], Structures=[["id", "x"], ["P1", "3"]],
                                                              Register=[["document", "clause"], ["A.pdf", "1"]], Empty=[["head"]])})
    self.checker("import zipfile\nprint(zipfile.ZipFile('output/submission.zip').namelist()[:0] or '')\n", line(), opens="output/submission.zip")
    self.note()
    self.assertEqual(["study.xlsx Segments", "study.xlsx Structures"], self.agent.limits_report["apart"])

  def test_the_revision_of_a_document_is_not_its_clause(self):
    self.file("output/feeders.csv")
    self.file("output/register.csv", "document,clause,requirement,value\nDuct Spec,3.7.8.1,encasement extends beyond the road at least,5 ft\n"
              "Design Standard Rev 3,2.1,minimum conductor size,1/0 AWG\n")
    self.checker(line(), line(limit=SOLIDS), line(limit="Minimum size 1/0 AWG", source="Design Standard Rev 3 2.1", worst=""))
    note = self.note()
    self.assertIn("encasement extends beyond the road at least: 5 ft", note)
    self.assertNotIn("minimum conductor size", note)

  def test_a_checker_that_tests_less_than_before_is_told_so(self):
    self.file("output/feeders.csv")
    self.checker(line(tested=100, fails=["F1: 41"]), line(limit=SOLIDS, tested=190))
    self.note()
    self.checker(line(tested=20, fails=["F1: 41"]))
    note = self.note()
    self.assertIn("tests less than in the round before", note)
    self.assertIn("no line any more: one solid overlapping", note.lower())
    self.assertIn("tested on 20 items, 100 before", note)

  # --- its place in the finish
  def test_files_come_first_then_limits_and_a_stale_zip_after_the_rework_is_caught(self):
    self.file("output/feeders.csv", "feeder,fill\nF1,30\nF2,TBD\n")
    self.zip("output/submission.zip", {"feeders.csv": "feeder,fill\nF1,30\nF2,TBD\n"})
    self.checker(line(fails=["F2: 44"]))
    finish = lambda: asyncio.run(self.agent.finish_note("All files are written."))
    first = finish()
    self.assertIn("automatic checks", first)
    self.assertNotIn("BROKEN", first)
    self.agent.tool_calls_run += 1
    self.file("output/feeders.csv", "feeder,fill\nF1,30\nF2,44\n")
    self.zip("output/submission.zip", {"feeders.csv": "feeder,fill\nF1,30\nF2,44\n"})
    self.assertIn("BROKEN", finish())
    self.agent.tool_calls_run += 1
    self.file("output/feeders.csv", "feeder,fill\nF1,30\nF2,38\n")  # the design is fixed, the zip is not rebuilt
    self.checker(line())
    self.assertIn("rebuild the zip", finish())
    self.agent.tool_calls_run += 1
    self.zip("output/submission.zip", {"feeders.csv": "feeder,fill\nF1,30\nF2,38\n"})
    self.assertEqual("", finish())
    self.assertEqual([], self.agent.last_check)

  def test_file_faults_that_stay_do_not_hide_the_limits(self):
    self.file("output/feeders.csv", "feeder,fill\nF1,TBD\n")
    self.zip("output/submission.zip", {"feeders.csv": "feeder,fill\nF1,TBD\n"})
    self.checker(line(fails=["F1: no value"]))
    notes = []
    for _ in range(7):
      notes.append(asyncio.run(self.agent.finish_note("Done.")))
      self.agent.tool_calls_run += 1
    self.assertEqual(2, sum("BROKEN" in n for n in notes))
    self.assertEqual("", notes[-1])  # every kind of round is bounded
    self.assertTrue(any("BROKEN" in x for x in self.agent.limits_left))

  def test_the_reviewer_reads_the_checker_and_what_it_printed(self):
    self.file("output/feeders.csv")
    self.zip("output/submission.zip", {"feeders.csv": "feeder,fill\nF1,30\nF2,38\n"})
    self.checker("SKIP_JOINTS = True\n", line(), line(limit=SOLIDS))
    seen = []
    async def side(system, user, effort="low", who=""):
      seen.append((system, user, effort))
      return "CONCERN: the checker skips joints. CHECK: the clash rule in the task, which says anywhere."
    self.agent.side_text = side
    with patch.object(quality, "REVIEW_PASS", True):
      note = asyncio.run(self.agent.finish_note("Done."))
    self.assertIn("skips joints", note)
    system, user, effort = seen[-1]
    self.assertIn("limits checker does not test", system)
    self.assertIn("SKIP_JOINTS = True", user)
    self.assertIn("38 percent against 40", user)
    self.assertEqual("", effort)  # the worker's own level

  def test_a_report_that_cannot_be_made_never_holds_the_answer(self):
    self.file("output/feeders.csv")
    async def broken(command, timeout_sec=120):
      return {"exit_code": 1, "output": "python3: not found", "timed_out": False}
    self.session.exec = broken
    self.assertEqual("", self.note())
    self.assertIn("could not run", self.log())


if __name__ == "__main__":
  unittest.main()
