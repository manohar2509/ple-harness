"""The improvement round and the saved version: files, answers and totals in a real shell, no model."""

import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ["LIMITS_CHECK"] = "1"
os.environ["REVIEW_PASS"] = "0"
os.environ["RECHECK"] = "0"
os.environ["IMPROVE"] = "1"  # off by default
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import checks
import config
import stages.improve as improve
import stages.limits as limits
import stages.quality as quality
from harness import Agent

TASK = ("Lay out the feeders and write `output/feeders.csv`. A feeder shall not exceed 90 m. Every load is served, and the "
        "routes are as short as practical.")
CHECKER = """import csv, json, sys
rows = list(csv.DictReader(open({path!r})))
total = sum(float(r["length_m"]) for r in rows)
long = [r["feeder"] for r in rows if float(r["length_m"]) > 90]
print(json.dumps(dict(limit="A feeder shall not exceed 90 m", source="task", tested=len(rows), worst="see rows", fails=long, left_out=[])))
"""
TOTAL = """print(json.dumps(dict(objective="total routed length", value=round(total, 1), unit="m", better="lower")))\n"""


class Session:
  mcp_servers = []

  def __init__(self, base, instruction):
    self.workdir, self.cache = str(base / "workspace"), str(base / "cache")
    os.makedirs(self.workdir), os.makedirs(self.cache + "/scratch")
    self.instruction, self.final_message, self.logs, self.left = instruction, "", [], 18_000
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

  async def write_file(self, path, content):
    Path(self.local(path)).write_text(content)


class Versions(unittest.TestCase):
  def setUp(self):
    self.directory = tempfile.TemporaryDirectory(prefix="ple-improve-")
    self.session = Session(Path(self.directory.name), TASK)
    old = time.time() - 3600
    for name, text in (("input/loads.csv", "load,kw\nL1,40\n"), ("input/schedule.csv", "row\n1\n")):
      path = self.path(name)
      path.parent.mkdir(exist_ok=True)
      path.write_text(text)
      os.utime(path, (old, old))
    subprocess.run(["bash", "-c", self.session.local(checks.manifest_command(self.session.workdir))], check=True)
    self.agent = Agent(self.session)
    self.agent.tool_calls_run, self.agent.time_total = 1, 20_000
    self.agent.finish_rounds, self.agent.checked_at = 1, -1  # past the first look at the files
    self.agent.asks_checked = True

  def tearDown(self):
    self.directory.cleanup()

  def path(self, name):
    return Path(self.session.workdir, name)

  def design(self, *lengths, total=True):
    """The delivered table, and the worker's checker for it."""
    self.path("output").mkdir(exist_ok=True)
    self.path("output/feeders.csv").write_text("feeder,length_m\n" + "".join(f"F{i},{x}\n" for i, x in enumerate(lengths, 1)))
    Path(self.session.cache, "limits.py").write_text(
        CHECKER.format(path=str(self.path("output/feeders.csv"))) + (TOTAL if total else ""))

  def answer(self, text, work=True):
    """What the finish check says to an answer; `work`: the worker ran a tool before it."""
    self.agent.tool_calls_run += work
    self.agent.record_answer(text)
    return asyncio.run(self.agent.finish_note(text))

  def files(self):
    return sorted(str(p.relative_to(self.session.workdir)) for p in Path(self.session.workdir).rglob("*") if p.is_file())

  # --- the round itself
  def test_a_passing_design_goes_back_once_for_a_better_one(self):
    self.design(80, 70)
    note = self.answer("First design, 150 m in all.")
    self.assertIn("as short as practical", note)
    self.assertIn("total routed length: 150 m", note)
    self.assertIn("/best/files", self.session.local(note))
    self.assertNotIn('"objective"', note)  # the checker prints the total already
    self.assertTrue(self.agent.improving)
    self.assertTrue(Path(self.session.cache, "best/files/output/feeders.csv").is_file())
    self.assertEqual("", self.answer("No other layout is shorter. Final: 150 m.", work=False))
    self.assertEqual(1, self.agent.improve_rounds)
    self.assertEqual("No other layout is shorter. Final: 150 m.", self.session.final_message)

  def test_a_better_design_stands_and_earns_a_second_round(self):
    self.design(80, 70)
    self.answer("First design.")
    self.design(50, 40)
    note = self.answer("Second design, 90 m in all.")
    self.assertIn("beats the one before it (150 to 90 m)", note)
    self.assertEqual(2, self.agent.improve_rounds)
    self.design(45, 40)
    self.assertEqual("", self.answer("Third design, 85 m in all."))  # no third round
    self.assertIn("F1,45", self.path("output/feeders.csv").read_text())
    self.assertEqual("Third design, 85 m in all.", self.session.final_message)

  def test_a_small_gain_earns_no_second_round(self):
    self.design(80, 70)
    self.answer("First design.")
    self.design(80, 69)
    self.assertEqual("", self.answer("Second design."))
    self.assertIn("F2,69", self.path("output/feeders.csv").read_text())

  def test_a_quantity_that_only_the_first_call_named_starts_the_round(self):
    self.session.instruction = "Lay out the feeders and write `output/feeders.csv`. A feeder shall not exceed 90 m. We build the one that needs less copper."
    self.design(80, 70)
    self.assertEqual("", self.answer("First design."))  # the wording rule sees no quantity
    self.agent.scored = ["We build the one that needs less copper."]
    self.design(80, 69)
    self.assertIn("> We build the one that needs less copper.", self.answer("First design, a little shorter."))
    self.assertEqual(1, self.agent.improve_rounds)

  def test_what_a_look_at_later_lines_shows_goes_along_with_the_round(self):
    self.design(80, 70)
    checker = Path(self.session.cache, "limits.py")
    yard = {"limit": "The encasement extends at least 5 ft beyond the paving", "source": "task", "tested": 1,
            "worst": {"item": "F1", "value": 5.0, "bound": 5}, "fails": [], "left_out": []}
    self.agent.limits_looked = True  # the look at the first lines has gone out
    checker.write_text(checker.read_text() + f"print(json.dumps({yard!r}))\n")
    note = self.answer("First design.")
    self.assertIn("The task also scores", " ".join(note.split()))
    self.assertIn("Worth a look in your limits checker as well:\n- These stand exactly on their bound", note)
    self.design(80, 69)
    checker.write_text(checker.read_text() + f"print(json.dumps({yard!r}))\n")
    self.assertNotIn("Worth a look in your limits checker", self.answer("Second design."))

  def test_a_worse_design_is_taken_back_with_its_answer_and_scripts(self):
    self.design(50, 40)
    script = Path(self.session.cache, "scratch/build.py")
    script.write_text("first")
    self.answer("First design, 90 m in all.")
    self.design(80, 70)
    script.write_text("second")
    self.path("output/extra.csv").write_text("a\n1\n")
    self.assertIn("extra.csv", self.answer("Second design, 150 m in all."))  # the checker does not open it
    self.assertEqual("", self.answer("Second design, 150 m in all.", work=False))
    self.assertIn("F1,50", self.path("output/feeders.csv").read_text())
    self.assertEqual("First design, 90 m in all.", self.session.final_message)
    self.assertEqual("first", script.read_text())
    self.assertEqual(["input/loads.csv", "input/schedule.csv", "output/feeders.csv"], self.files())
    self.assertTrue(any("put back" in x for x in self.session.logs))

  def test_a_slightly_longer_design_stands_for_its_margins(self):
    self.design(80, 70)
    self.assertIn("more than 90 percent sure", self.answer("First design."))
    self.design(80, 75)
    self.assertEqual("", self.answer("Second design, with room at F2."))
    self.assertIn("F2,75", self.path("output/feeders.csv").read_text())
    self.assertEqual("Second design, with room at F2.", self.session.final_message)
    self.assertEqual(1, self.agent.improve_rounds)

  def test_a_shorter_design_that_breaks_a_limit_does_not_stand(self):
    self.design(80, 70)
    self.answer("First design.")
    self.design(95, 10)
    note = self.answer("Second design, 105 m in all.")  # its own rounds of the limits check first
    self.assertIn("BROKEN", note)
    for _ in range(config.LIMITS_MOST):
      note = self.answer("I cannot fix F1; second design, 105 m in all.")
      if not note:
        break
    self.assertEqual("", note)
    self.assertIn("F1,80", self.path("output/feeders.csv").read_text())
    self.assertEqual("First design.", self.session.final_message)
    self.assertEqual([], self.agent.limits_left)

  def test_a_limit_the_checker_learned_since_counts_against_the_older_version(self):
    self.design(80, 5)
    self.answer("First design.")
    self.design(60, 40)
    checker = Path(self.session.cache, "limits.py")
    checker.write_text(checker.read_text() + "print(json.dumps(dict(limit='A feeder shall not be less than 20 m', source='task', "
                       "tested=2, worst='', fails=[r['feeder'] for r in rows if float(r['length_m']) < 20], left_out=[])))\n")
    self.answer("Second design, longer, and F2 meets its least length.")
    self.assertIn("F2,40", self.path("output/feeders.csv").read_text())
    self.assertIn("Second design", self.session.final_message)

  def test_without_a_total_the_workers_choice_stands_and_the_note_asks_for_one(self):
    self.design(80, 70, total=False)
    note = self.answer("First design.")
    self.assertIn('{"objective": "what the task counts"', note)
    self.design(50, 40, total=False)
    self.answer("Second design.")
    self.assertIn("F1,50", self.path("output/feeders.csv").read_text())
    self.assertEqual("Second design.", self.session.final_message)

  def test_the_round_is_off_by_default_and_a_passing_version_is_saved(self):
    env = {k: v for k, v in os.environ.items() if k != "IMPROVE"}
    shown = subprocess.run([sys.executable, "-c", "import config; print(config.IMPROVE)"], capture_output=True, text=True,
                           env=env, cwd=Path(config.__file__).parent)
    self.assertEqual("False", shown.stdout.strip())
    with patch.object(improve, "IMPROVE", False):
      self.design(80, 70)
      self.assertEqual("", self.answer("First design."))
      self.design(95, 70)  # a later change breaks the limit and is never repaired
      for _ in range(config.LIMITS_MOST + 1):
        if not self.answer("F1 stays at 95 m."):
          break
    self.assertIn("F1,80", self.path("output/feeders.csv").read_text())
    self.assertEqual("First design.", self.session.final_message)

  def test_when_the_round_does_not_run(self):
    self.design(80, 70)
    for change in ("time", "actions", "task", "off", "broken", "none"):
      with self.subTest(change):
        self.agent.version, self.agent.improve_rounds, self.agent.limits_left = None, 0, []
        self.agent.limits_looked, self.agent.limit_rounds = False, 0
        self.session.left, self.agent.actions, self.session.instruction = 18_000, {}, TASK
        self.design(80, 70)
        flag = True
        if change == "time":
          self.session.left = 3_000  # under an hour of a long budget
        elif change == "actions":
          self.agent.actions = {"k": {"tool": "apps__file", "status": "ok"}}
        elif change == "task":
          self.session.instruction = TASK.replace("as short as practical", "drawn on one sheet")
        elif change == "off":
          flag = False
        elif change == "broken":
          self.design(95, 70)
        elif change == "none":
          Path(self.session.cache, "limits.py").write_text("print('{\"limit\": \"none\", \"why\": \"a list only\"}')\n")
        with patch.object(improve, "IMPROVE", flag):
          note = self.answer("A design.")
        self.assertNotIn("look for a clearly better one", note)
        self.assertEqual(0, self.agent.improve_rounds)

  def test_the_reviewer_is_told_what_was_put_back(self):
    self.design(50, 40)
    self.answer("First design, 90 m in all.")
    self.design(80, 70)

    async def look(answer):
      self.seen = answer
      return "Doubts: F2."

    self.agent.second_look = look
    note = self.answer("Second design, 150 m in all.")
    self.assertEqual("First design, 90 m in all.", self.seen)
    self.assertIn("are back in place", note)
    self.assertIn("150 m against", note)
    self.assertTrue(note.endswith("Doubts: F2."))
    self.agent.second_look = lambda answer: look("")
    self.assertNotIn("back in place", self.answer("First design, rechecked."))

  def test_a_named_file_that_never_comes_does_not_hold_up_the_round(self):
    self.session.instruction = TASK + " It may leave its log in `output/log.json`."
    self.design(80, 70)
    self.agent.finish_rounds = 0
    notes = [self.answer("First design, and the log is not needed.") for _ in range(4)]
    self.assertIn("output/log.json does not exist", notes[0])
    self.assertTrue(any("look for a clearly better one" in n for n in notes))
    self.design(50, 40)
    self.answer("Second design.")
    self.assertIn("F1,50", self.path("output/feeders.csv").read_text())

  def test_a_version_that_lost_a_required_file_does_not_stand(self):
    self.session.instruction = TASK + " Explain the layout in `output/basis.md`."
    self.design(80, 70)
    self.path("output/basis.md").write_text("The feeders follow the north wall, since the loads stand there.\n" * 5)
    self.answer("First design.")
    self.design(50, 40)
    self.path("output/basis.md").unlink()
    for _ in range(4):
      if not self.answer("Second design, without a basis."):
        break
    self.assertTrue(self.path("output/basis.md").is_file())
    self.assertEqual("First design.", self.session.final_message)

  def test_each_step_that_sends_the_work_back_earns_a_file_round(self):
    self.design(80, 70)
    self.agent.finish_rounds = config.FINISH_ROUNDS
    self.answer("First design.")
    self.design(50, 40)
    self.path("output/notes.md").write_text("TODO: finish this\n")
    self.assertIn("notes.md", self.answer("Second design."))

  # --- a correction, and an exit in the middle of a change
  def test_a_correction_after_the_round_stands_whatever_it_costs(self):
    self.design(50, 40)
    self.answer("First design, 90 m in all.")
    self.answer("No other layout is shorter.", work=False)
    self.design(60, 40)
    self.assertEqual("", self.answer("Corrected: F1 is 60 m."))
    self.assertIn("F1,60", self.path("output/feeders.csv").read_text())
    self.assertIn("F1,60", Path(self.session.cache, "best/files/output/feeders.csv").read_text())

  def test_a_rework_that_breaks_a_limit_gives_way_to_the_saved_version(self):
    self.session.instruction = TASK.replace("as short as practical", "drawn on one sheet")
    self.design(50, 40)
    self.assertEqual("", self.answer("First design."))
    self.design(95, 40)
    for _ in range(config.LIMITS_MOST + 1):
      note = self.answer("F1 must be 95 m.")
      if not note:
        break
    self.assertIn("F1,50", self.path("output/feeders.csv").read_text())
    self.assertEqual("First design.", self.session.final_message)

  def test_time_up_in_the_middle_of_a_change(self):
    self.design(80, 70)
    self.answer("First design.")
    self.agent.tool_calls_run += 1
    self.path("output/feeders.csv").write_text("feeder,length_m\nF1,")  # half written
    text = asyncio.run(self.agent.finish("Time is almost up."))
    self.assertEqual("First design.", text)
    self.assertEqual("First design.", asyncio.run(self.agent.leave(text)))
    self.assertIn("F1,80", self.path("output/feeders.csv").read_text())
    self.assertFalse(getattr(self.agent, "termination_reason", ""))

  def test_time_up_after_a_rework_that_passes_keeps_it(self):
    self.session.instruction = TASK.replace("as short as practical", "drawn on one sheet")
    self.design(80, 70)
    self.assertEqual("", self.answer("First design."))
    self.agent.tool_calls_run += 1
    self.design(75, 70)

    async def complete(*args, **kwargs):
      from core.gateway import Reply
      reply = Reply()
      reply.text = "Closing summary: F1 is 75 m."
      return reply

    self.agent.complete = complete
    text = asyncio.run(self.agent.finish("Time is almost up."))
    self.assertEqual("Closing summary: F1 is 75 m.", asyncio.run(self.agent.leave(text)))
    self.assertIn("F1,75", self.path("output/feeders.csv").read_text())

  def rework_then_exit(self, left=40, **broken):
    self.session.instruction = TASK.replace("as short as practical", "drawn on one sheet")
    self.design(80, 70)
    self.assertEqual("", self.answer("First design."))
    self.agent.tool_calls_run += 1
    self.design(75, 70)
    for name, value in broken.items():
      setattr(self.agent, name, value)
    self.session.left = left
    self.agent.record_answer("Second design, reworked.")
    return asyncio.run(self.agent.leave("Second design, reworked."))

  def test_a_rework_that_cannot_be_verified_in_time_stays(self):
    self.assertEqual("Second design, reworked.", self.rework_then_exit())
    self.assertIn("F1,75", self.path("output/feeders.csv").read_text())

  def test_a_checker_that_does_not_finish_does_not_bring_the_old_version_back(self):
    async def no_report():
      return False
    self.assertEqual("Second design, reworked.", self.rework_then_exit(left=600, measure=no_report))
    self.assertIn("F1,75", self.path("output/feeders.csv").read_text())

  def test_code_checks_that_cannot_run_keep_the_files_and_say_so(self):
    async def unknown(**kwargs):
      self.agent.code_check_unknown = "code checks could not run"
      return []
    self.assertEqual("Second design, reworked.", self.rework_then_exit(left=600, code_faults=unknown))
    self.assertIn("F1,75", self.path("output/feeders.csv").read_text())

  def test_time_up_while_only_scripts_ran_gives_the_saved_answer(self):
    self.design(80, 70)
    self.answer("First design, in full.")
    self.agent.tool_calls_run += 1
    self.assertEqual("First design, in full.", asyncio.run(self.agent.finish("Time is almost up.")))

  def test_an_answer_given_late_for_the_same_files_stands(self):
    self.design(80, 70)
    self.answer("First design, in full.")
    self.session.left = 200  # too late for the finish check
    self.assertEqual("", self.answer("The same design, explained better and in full."))
    self.assertEqual("The same design, explained better and in full.", asyncio.run(self.agent.leave(self.session.final_message)))

  # --- the copies
  def tool(self, action):
    return asyncio.run(self.agent.version_tool(action))

  def test_two_swaps_change_nothing(self):
    self.design(80, 70)
    self.path("input/loads.csv").write_text("load,kw\nL1,45\n")  # a file of the task, edited in place
    self.assertEqual(2, self.tool("save")["files"])
    first = {n: self.path(n).read_text() for n in self.files()}
    self.design(50, 40)
    self.path("output/deep/er").mkdir(parents=True)
    self.path("output/deep/er/x.csv").write_text("x\n")
    self.path("input/schedule.csv").write_text("row\n2\n")  # edited since: there is no older copy of it
    second = {n: self.path(n).read_text() for n in self.files()}
    self.assertFalse(self.tool("same")["same"])
    self.assertTrue(self.tool("swap"))
    self.assertEqual({**first, "input/schedule.csv": "row\n2\n"}, {n: self.path(n).read_text() for n in self.files()})
    self.assertTrue(self.tool("swap"))
    self.assertEqual(second, {n: self.path(n).read_text() for n in self.files()})

  def test_the_times_of_the_files_are_kept(self):
    self.design(80, 70)
    path = self.path("output/feeders.csv")
    when = time.time() - 12
    os.utime(path, (when, when))
    self.tool("save")
    self.design(50, 40)
    self.tool("swap")
    self.assertAlmostEqual(when, path.stat().st_mtime, delta=0.01)

  def test_a_saved_copy_that_was_changed_is_not_used(self):
    self.design(80, 70)
    self.tool("save")
    Path(self.session.cache, "best/files/output/feeders.csv").write_text("something else")
    self.design(50, 40)
    self.assertIsNone(self.tool("swap"))
    self.assertIn("F1,50", self.path("output/feeders.csv").read_text())

  def test_a_file_copied_back_by_hand_is_the_same_version(self):
    self.design(80, 70)
    self.tool("save")
    self.design(50, 40)
    self.path("output/feeders.csv").write_text(Path(self.session.cache, "best/files/output/feeders.csv").read_text())
    self.assertTrue(self.tool("same")["same"])

  def test_no_room_or_no_mark_saves_nothing(self):
    self.design(80, 70)
    with patch.object(improve, "VERSION_SCRIPT", improve.VERSION_SCRIPT.replace("600_000_000", "10")):
      self.assertIsNone(self.tool("save"))
    os.remove(Path(self.session.cache, "start"))
    self.assertIsNone(self.tool("save"))
    self.assertEqual(["input/loads.csv", "input/schedule.csv", "output/feeders.csv"], self.files())

  def test_the_total_is_read_in_the_forms_a_checker_prints(self):
    self.design(80, 70, total=False)
    checker = Path(self.session.cache, "limits.py")
    base = checker.read_text()
    for printed, value, better in (
        ('{"objective": "installed cost", "value": "$1,234,567.80", "unit": "USD", "better": "lower"}', 1234567.8, "lower"),
        ('{"objective": "case A", "value": 3}\n{"objective": "total cost", "value": 7}\n{"objective": "case B", "value": 4}', 7, "lower"),
        ('{"objective": "net savings", "value": -12.5, "better": "higher is better"}', -12.5, "higher")):
      with self.subTest(printed):
        checker.write_text(base + f"print({printed!r})\n")
        report = asyncio.run(self.agent.run_limits())
        self.assertEqual((value, better, 1), (report["objective"]["value"], report["objective"]["better"], report["lines"]))
    checker.write_text(base + "print('{\"objective\": \"cost\", \"value\": null}')\n")
    self.assertIsNone(asyncio.run(self.agent.run_limits())["objective"])


class Wording(unittest.TestCase):
  def test_a_task_that_scores_a_quantity(self):
    for text in ("Among the designs that comply, minimize `1.0 x pipe length + 0.5 x duct length`.",
                 "Choose the beams at the lowest installed cost.", "Keep the runs as short as practicable.",
                 "A lighter frame that complies scores\nhigher than a heavier one.",
                 "Among designs that comply, the one with the lower\nproject cost is the better design.",
                 "O is the reference cost divided by the cost of your scheme.",
                 "The objective credit is paid only when no hard limit is missed.",
                 "`score = compliance x min(1, L_best / L_yours)`", "Maximise the annual energy yield."):
      with self.subTest(text):
        self.assertTrue(limits.scored_quantity(text))

  def test_a_task_that_scores_none(self):
    for text in ("Minimise disruption to the occupants.", "The minimum cover is 40 mm.", "Use the shortest end time the standard allows.",
                 "The register score is min(1, precision / 0.6).", "Write a short memo at the lowest reading level.",
                 "The lower bound of the soil values gives credit to no pile.", "A register with fewer rows loses that credit.",
                 "Report the smallest margin of each member.", "State the maximum drift ratio."):
      with self.subTest(text):
        self.assertEqual([], limits.scored_quantity(text))

  def test_the_sentence_is_quoted_whole_and_short(self):
    text = "## Task\nServe all loads. The routes are as short\nas practical, and nothing collides. Write it up.\n\n- One list\n- Two"
    self.assertEqual(["The routes are as short as practical, and nothing collides."], limits.scored_quantity(text))
    long = "word " * 200 + "at the lowest cost of all " + "tail " * 200
    quoted = limits.scored_quantity(long)[0]
    self.assertLess(len(quoted), 330)
    self.assertIn("lowest cost", quoted)

  def test_the_prompt_and_the_form_ask_for_the_total(self):
    with tempfile.TemporaryDirectory() as base:
      session = Session(Path(base), TASK)
      agent = Agent(session)
      agent.tool_calls_run, agent.time_total = 1, 20_000
      Path(session.workdir, "output").mkdir()
      Path(session.workdir, "output/feeders.csv").write_text("feeder,length_m\nF1,20\n")
      self.assertIn('{"objective": "what the task counts"', asyncio.run(agent.limits_note()))
      session.instruction = "Write `output/feeders.csv`. A feeder shall not exceed 90 m."
      agent.limit_rounds = 0
      self.assertNotIn('"objective"', asyncio.run(agent.limits_note()))


if __name__ == "__main__":
  unittest.main()
