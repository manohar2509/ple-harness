"""The independent check: a second agent with a context of its own, in a real shell, with a scripted model."""

import asyncio
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
import test_improve as base
import config
import openai
import stages.recheck as recheck
import taskbridge
from core.gateway import OutOfTime, Reply
from harness import Agent

REPORT = """1. WRONG: feeder F2, delivered 70 m, mine 95 m along the tray, limit 90 m. WHY: "measured along the tray".
**TIGHT**: F1 meets 90 m only centre to centre (88 m); face to face it is 91 m. WHY: "shall not exceed 90 m".
AGREES: the loads and the table."""


def said(text="", calls=(), finish=None):
  reply = Reply()
  reply.text = text
  for n, command in enumerate(calls):
    reply.calls[n] = {"id": f"c{n}", "name": "bash", "arguments": base.json.dumps({"command": command}), "extra": {}, "function_extra": {}}
  reply.finish = finish or ("tool_calls" if calls else "stop")
  return reply


class Recheck(unittest.TestCase):
  tearDown, path, design, answer, files = (getattr(base.Versions, n) for n in ("tearDown", "path", "design", "answer", "files"))

  def setUp(self):
    base.Versions.setUp(self)
    self.session.limits = {}
    self.talk = []  # (role, tool choice, tools, messages) of each call of a model
    self.script = []
    on = patch.object(recheck, "RECHECK", True)
    on.start()
    self.addCleanup(on.stop)

    async def complete(agent, tool_choice="auto", **kw):
      self.talk.append((agent.role, tool_choice, [t["function"]["name"] for t in agent.tools], [dict(m) for m in agent.messages]))
      step = self.script.pop(0)
      if isinstance(step, Exception):
        raise step
      agent.calls_made += 1
      agent.event("model_call", who=agent.role)
      return step
    model = patch.object(Agent, "complete", complete)
    model.start()
    self.addCleanup(model.stop)
    self.agent.messages = [{"role": "system", "content": "worker"}, {"role": "user", "content": base.TASK}]
    self.agent.improve_rounds = config.IMPROVE_ROUNDS  # the search for a better design is over

  def test_a_passing_design_is_worked_out_again_by_a_second_agent(self):
    self.design(80, 70)
    self.script = [said(calls=["cat output/feeders.csv", "mkdir -p /tmp/ple_work/check; echo own > /tmp/ple_work/check/a.txt"]), said(REPORT)]
    self.agent.calls_made = 7
    note = self.answer("First design, 150 m in all.")
    self.assertIn("- WRONG: feeder F2, delivered 70 m, mine 95 m", note)
    self.assertIn("- TIGHT: F1 meets 90 m only centre to centre", note)
    self.assertNotIn("AGREES", note)
    self.assertIn("search again with the corrected limits", note)
    first, second = self.talk
    self.assertEqual(("checker", "auto", ["bash", "read_file", "view_image"]), first[:3])
    self.assertEqual(["system", "user"], [m["role"] for m in first[3]])
    self.assertIn("checking engineer", first[3][0]["content"])
    self.assertIn(base.TASK, first[3][1]["content"])
    self.assertIn("\n- output/feeders.csv", first[3][1]["content"])  # with its folder
    self.assertNotIn("First design", str(first[3]))  # neither the worker's answer nor its talk
    self.assertIn("F1,80", second[3][3]["content"])  # its command ran in the task folder
    self.assertEqual(2, len(self.agent.messages))  # the worker's own talk is untouched
    self.assertEqual(9, self.agent.calls_made)
    self.assertEqual(2, sum('"checker"' in e for e in self.agent.events))
    self.assertEqual("own\n", Path(self.session.cache, "check/a.txt").read_text())
    self.assertEqual("First design, 150 m in all.", self.session.final_message)

  def test_points_are_read_in_the_forms_that_models_give_them(self):
    clause = "the clause says so in these words"
    for form in ("WRONG: feeder F2 is 95 m long\nWHY: {c}", "**WRONG:** feeder F2 is 95 m long\n  **WHY:** {c}", "### WRONG\n- feeder F2 is 95 m long\n- {c}",
                 "1) WRONG \u2013 feeder F2 is 95 m long. {c}", "[WRONG] feeder F2 is 95 m long ({c})", "- Wrong: feeder F2 is 95 m long\n\n{c}",
                 "* **WRONG** - feeder F2 is 95 m long; {c}", "WRONG (hard limit): feeder F2 is 95 m long. {c}"):
      points = recheck.report_points("Here is my report.\n" + form.format(c=clause) + "\nTIGHT: F1 stands at 89.9 m of 90 m\nWHY: 4.2\nAGREES: the rest\nof the table")
      self.assertEqual(2, len(points), form)
      self.assertTrue(points[0].startswith("WRONG: ") and "feeder F2 is 95 m long" in points[0] and clause in points[0], points[0])
      self.assertEqual("TIGHT: F1 stands at 89.9 m of 90 m WHY: 4.2", points[1])
    self.assertEqual(["WRONG: feeder F2 is 95 m long WHY: 4.2"],  # two rounds of one checker, each with its closing word
                     recheck.report_points("DONE\nWRONG: feeder F2 is 95 m long\nWHY: 4.2\n" + "**DONE**\nWRONG: feeder F2 is 95 m long\nWHY: 4.2\nDONE."))
    for text in ("", "AGREES: all of it, worked out again", "WRONG: none", "Wrong bolts would fail, but these are right.\nTight schedule, too.",
                 "AGREES: loads.\nThe wrong reading was tried: it gives 91 m."):
      self.assertEqual([], recheck.report_points(text), text)

  def test_it_runs_once_on_the_design_that_the_search_ended_with(self):
    self.agent.improve_rounds = 0
    self.design(80, 70)
    self.assertIn("as short as practical", self.answer("First design."))
    self.assertEqual([], self.talk)
    self.script = [said(calls=["cat output/feeders.csv"]), said(REPORT)]
    self.design(80, 69.5)  # too small a gain for a second round
    self.assertIn("WRONG", self.answer("Second design."))
    self.assertIn("F2,69.5", self.talk[1][3][3]["content"])
    self.design(80, 75)  # a correction stands, though it costs more
    self.assertEqual("", self.answer("Corrected design."))
    self.assertEqual(2, len(self.talk))
    self.assertIn("F2,75", self.path("output/feeders.csv").read_text())
    self.assertEqual("Corrected design.", self.session.final_message)

  def test_a_check_that_agrees_sends_nothing_back(self):
    self.design(80, 70)
    self.script = [said("AGREES: every length and the total.")]
    self.assertEqual("", self.answer("First design."))
    self.assertFalse(self.agent.recheck_sent)

  def test_the_delivery_is_put_back_when_the_check_changed_it(self):
    self.design(80, 70)
    self.script = [said(calls=["echo spoiled > output/feeders.csv; echo x > output/extra.csv"]), said(REPORT)]
    self.answer("First design.")
    self.assertIn("F1,80", self.path("output/feeders.csv").read_text())
    self.assertFalse(self.path("output/extra.csv").exists())
    self.assertIn("F1,80", Path(self.session.cache, "best/files/output/feeders.csv").read_text())
    self.assertTrue(any("put back" in line for line in self.session.logs))

  def test_an_error_inside_the_check_never_ends_the_run(self):
    self.design(80, 70)
    self.script = [said(calls=["echo spoiled > output/feeders.csv"]), said(REPORT)]
    with patch.object(recheck, "report_points", side_effect=KeyError("verdict")):
      self.assertEqual("", self.answer("First design."))
    self.assertIn("F1,80", self.path("output/feeders.csv").read_text())  # what the checker changed is put back
    self.assertTrue(any("independent check failed: KeyError" in line for line in self.session.logs))
    self.assertEqual((0, "First design."), (self.agent.recheck_sent, self.session.final_message))
    self.agent.rechecked = False
    with patch.object(Agent, "limit_slices", side_effect=taskbridge.Cancelled()), self.assertRaises(taskbridge.Cancelled):
      self.answer("First design.")  # the evaluator's own stop goes through

  def test_it_has_to_report_after_its_last_turn(self):
    self.design(80, 70)
    self.script = [said(calls=["true"]), said(calls=["true"]), said(REPORT)]
    with patch.object(recheck, "RECHECK_TURNS", 2):
      self.assertIn("WRONG", self.answer("First design."))
    self.assertEqual(["auto"] * 3, [t[1] for t in self.talk])  # the tools stay in the last call, and the cache with them
    self.assertEqual(config.RECHECK_STOP, self.talk[-1][3][-1]["content"])

  def test_a_report_is_forced_where_the_last_call_would_go_on(self):
    self.design(80, 70)
    self.script = [said(calls=["true"]), said("Let me look.", calls=["touch output/more"]), said(REPORT)]
    with patch.object(recheck, "RECHECK_TURNS", 1):
      self.assertIn("WRONG", self.answer("First design."))
    self.assertEqual(["auto", "auto", "none"], [t[1] for t in self.talk])
    self.assertEqual(self.talk[1][3], self.talk[2][3])  # the call was not run, and leaves no trace
    self.assertFalse(self.path("output/more").exists())

  def test_it_is_told_how_much_of_its_budget_is_used(self):
    self.design(80, 70)
    self.script = [said(calls=[f"echo {i}"]) for i in range(20)] + [said(REPORT)]
    with patch.object(recheck, "RECHECK_TURNS", 20):
      self.assertIn("WRONG", self.answer("First design."))
    self.assertIn("You have 20 turns", self.talk[0][3][0]["content"])
    told = [(i, m["content"].split(".")[0]) for i, m in enumerate(self.talk[-1][3][2:]) if m["role"] == "user"]
    # after its tenth call, six before the last, and at the end; each call leaves two messages (the call and its result)
    self.assertEqual([(20, "10 of your 20 turns are used"), (29, "6 turns are left"), (42, "Stop here")], told)

  def test_it_takes_the_limits_first_and_from_the_requirements_list(self):
    self.design(80, 70)
    self.script = [said("AGREES: all.")]
    self.answer("First design.")
    system = self.talk[0][3][0]["content"]
    self.assertLess(system.index("first the limits on what is built"), system.index("last, by a sample"))
    self.assertNotIn("clauses.tsv", system)  # no list was made for this task
    self.agent.clauses_listed, self.agent.rechecked, self.script = True, False, [said("AGREES: all.")]
    self.design(80, 69)
    self.answer("First design, a little shorter.")
    self.assertIn("/tmp/ple_work/clauses.tsv lists the numbered clauses that set a requirement", self.talk[1][3][0]["content"])

  def test_it_has_to_report_when_its_share_of_the_time_is_used(self):
    self.design(80, 70)
    self.script = [said(calls=["true"]), said(REPORT)]
    seen = []

    def left():  # the clock jumps once the second agent has made its first call
      seen.append(1)
      return 18_000 if not self.talk else 14_000
    self.session.time_left = left
    self.assertIn("WRONG", self.answer("First design."))
    self.assertEqual(config.RECHECK_STOP, self.talk[-1][3][-1]["content"])

  def test_a_model_that_fails_or_says_nothing_holds_nothing_up(self):
    for script in ([OutOfTime("late")], [openai.APIConnectionError(request=None)], [said(), said(), said()]):
      with self.subTest(str(script[0])[:30]):
        self.agent.rechecked, self.agent.version, self.script = False, None, list(script)
        self.design(80, 70)
        self.assertEqual("", self.answer("First design."))
        self.assertFalse(self.agent.recheck_sent)

  def test_when_it_stays_away(self):
    self.design(95, 70)  # a broken limit goes back first
    self.assertIn("BROKEN", self.answer("First design."))
    self.design(80, 70)
    self.session.left = 1_500  # too little time for the check and the rework
    self.assertNotIn("checking engineer", self.answer("Second design."))
    self.assertEqual([], self.talk)

  def test_the_workspace_note_goes_along(self):
    self.design(80, 70)
    row = {"path": "input/loads.csv", "title": "Loads", "score": 3, "rank": 1, "chars": 20, "snippet": "", "kind": "csv"}
    self.agent.intake = type("Scan", (), {"docs": [row], "opened": set(), "note": lambda self, cap: "A scan of the workspace read 1 document."})()
    self.script = [said("AGREES: all.")]
    self.answer("First design.")
    self.assertIn("THE WORKSPACE:\nA scan of the workspace", self.talk[0][3][1]["content"])

  def test_a_design_with_a_limit_left_open_is_checked_too(self):
    self.design(95, 70)
    self.assertIn("BROKEN", self.answer("First design."))
    self.agent.limit_rounds = 99  # the rounds of the limits check are used
    self.script = [said(calls=["echo spoiled > output/feeders.csv"]), said(REPORT)]
    note = self.answer("Feeder F1 cannot be shorter.")
    self.assertIn("- WRONG: feeder F2", note)
    self.assertIn("F1,95", self.path("output/feeders.csv").read_text())  # put back from a copy made for the check
    self.assertIsNone(self.agent.version)  # no version has passed
    self.design(95, 60)
    self.assertIn("BROKEN", self.answer("F2 is shorter now."))  # the rework has its own rounds of the limits check
    self.assertEqual(2, len(self.talk))  # and no second check


LIMITS = [{"source": "the task", "words": "A feeder shall not exceed 90 m", "figures": "", "clause": "", "worth": 9.0}] + [
    {"source": f"Standard.pdf, 4.{n}", "words": f"Rule {n}", "figures": f"{n} m", "clause": f"The rule asks for {n} m.", "worth": 3.0} for n in range(2, 8)]
HEAD = "limit\titem\tfrom\tvalue\tbound\tstated\tverdict\twhy\n"


def lines(*rows):
  """A command that adds rows to the table of the first check: "L01 F1 80 <= 90 MEETS" with an optional reason."""
  text = HEAD + "".join("\t".join((r[0], r[1], "feeders.csv", r[2], r[3], "-", r[4], r[5] if len(r) > 5 else "")) + "\n" for r in rows)
  return "cat > /tmp/ple_work/check/{n}/verdicts.tsv <<'EOT'\n" + text + "EOT"


def settled(n, *ids, **broken):
  """What a checker writes that finds a line for each of these limits; `broken`: a value that breaks one of them."""
  return lines(*((i, "F1", broken.get(i, "1 m"), f"<= {int(i[1:])} m" if i != "L01" else "<= 90 m", "BREAKS" if i in broken else "MEETS",
                  "the rule asks for it") for i in ids)).replace("{n}", str(n))


class SmallChecks(Recheck):
  """The same check, dealt out to small checks that each fill in a table."""

  def setUp(self):
    super().setUp()
    for name, value in (("RECHECK_SLICES", 2), ("RECHECK_SLICE", 4), ("RECHECK_SLICE_LEAST", 4)):
      on = patch.object(recheck, name, value)
      on.start()
      self.addCleanup(on.stop)
    listed = patch.object(recheck.verdicts, "limit_list", lambda *a: [dict(i) for i in self.limits])
    listed.start()
    self.addCleanup(listed.stop)
    self.limits = LIMITS[:1]  # too short a list: the tests of the broad check, run again, hold with the setting on

  def sliced(self, *script):
    self.limits, self.script = LIMITS, list(script)
    self.design(80, 70)

  def events(self):
    return [base.json.loads(e) for e in self.agent.events if '"recheck_table"' in e]

  def test_each_check_gets_its_own_slice_and_the_findings_come_back_as_one_list(self):
    self.sliced(said(calls=[settled(1, "L01", "L02", "L03", "L04", L03="3.4 m")]), said("DONE"),
                said(calls=[settled(2, "L05", "L06", "L07")]), said("DONE\nWRONG: load L9 is not served at all, 0 of 1. WHY: \"Every load is served\"."))
    note = self.answer("First design.")
    self.assertIn("- WRONG: Rule 3 [Standard.pdf, 4.3]. F1 (from feeders.csv): 3.4 m, limit <= 3 m. WHY: the rule asks for it\n- WRONG: load L9", note)
    self.assertNotIn("Rule 2", note)
    self.assertTrue(self.agent.recheck_sent)
    first, second = self.talk[0][3], self.talk[2][3]
    self.assertEqual(first[0], second[0])  # one system prompt, and one beginning of the message up to the table: both are read from the cache
    same, mine = first[1]["content"].split("YOUR TABLE")
    self.assertEqual(same, second[1]["content"].split("YOUR TABLE")[0])
    self.assertIn(base.TASK, same)
    self.assertIn("/tmp/ple_work/check/1/verdicts.tsv", mine)
    self.assertIn("L03 | Standard.pdf, 4.3 | Rule 3 | 3 m\n    clause: The rule asks for 3 m.", mine)
    self.assertNotIn("Rule 5", mine)
    self.assertEqual(2, len(second))  # nothing of the first check's talk
    self.assertEqual([(4, 4, 0, 1, 1), (3, 3, 0, 1, 1)], [(e["limits"], e["lines"], e["lacking"], e["rounds"], e["points"]) for e in self.events()])

  def test_only_one_of_several_checkers_is_told_of_the_others(self):
    for slices, size, count in ((2, 4, 2), (1, 48, 1)):
      with self.subTest(slices), patch.object(recheck, "RECHECK_SLICES", slices), patch.object(recheck, "RECHECK_SLICE", size):
        self.agent.rechecked, self.agent.version, self.talk = False, None, []
        self.sliced(*[said("DONE")] * 6)
        self.answer("First design.")
        told = {t[3][0]["content"] for t in self.talk}
        self.assertEqual(1, len(told))
        self.assertEqual(count > 1, "Other checkers settle the other limits" in told.pop())
        self.assertEqual(3 * count, len(self.talk))

  def test_a_table_may_send_back_more_points_than_the_broad_check(self):
    self.limits = [{"source": f"Standard.pdf, 4.{n}", "words": f"Rule {n}", "figures": "", "clause": "", "worth": 3.0} for n in range(1, 31)]
    names = [f"L{n:02d}" for n in range(1, 31)]
    self.script = [said(calls=[settled(1, *names, **{n: "99 m" for n in names})]), said("DONE")]
    self.design(80, 70)
    with patch.object(recheck, "RECHECK_SLICES", 1), patch.object(recheck, "RECHECK_SLICE", 48):
      note = self.answer("First design.")
    self.assertEqual(config.RECHECK_SLICE_MAX, note.count("- WRONG: Rule"))

  def test_the_log_says_how_many_limits_fell_off_the_list(self):
    for count, size, said_so in ((30, 12, "30 limits on the list, the 14 least telling left out"), (10, 12, "10 limits on the list")):
      with self.subTest(count), patch.object(recheck, "RECHECK_SLICES", 1), patch.object(recheck, "RECHECK_SLICE", size):
        self.agent.rechecked, self.agent.version, self.talk = False, None, []
        self.limits = [{"source": f"Standard.pdf, 4.{n}", "words": f"Rule {n}", "figures": "", "clause": "", "worth": 3.0} for n in range(1, count + 1)]
        self.script = [said("DONE")] * 3
        self.design(80, 70)
        self.answer("First design.")
        self.assertIn(f"independent check: {said_so}", self.agent.session.logs)

  def test_what_the_table_lacks_goes_back_to_the_same_checker(self):
    self.sliced(said(calls=[settled(1, "L01", "L02")]), said("DONE"),
                said(calls=[settled(1, "L01", "L02", "L03", "L04", L04="4.9 m")]), said("DONE"),
                said(calls=[settled(2, "L05", "L06", "L07")]), said("DONE"))
    self.assertIn("4.9 m, limit <= 4 m", self.answer("First design."))
    back = self.talk[2][3]
    self.assertEqual({"role": "assistant", "content": "DONE"}, back[-2])
    self.assertIn("- L03: it has no line.\n- L04: it has no line.\n", back[-1]["content"])
    self.assertEqual([2, 1], [e["rounds"] for e in self.events()])

  def test_a_spacing_on_its_bound_is_asked_about_once_and_then_settled(self):
    def table(why):
      return (f"mkdir -p /tmp/ple_work/check/1; cat > /tmp/ple_work/check/1/verdicts.tsv <<'END'\nlimit\titem\tfrom\tvalue\tbound\tstated\tverdict\twhy\n"
              + "".join(f"L0{n}\tplate spacing {n}\tfeeders.csv\t{n} m\t<= {n} m\t-\tMEETS\t{why}\n" for n in range(1, 5)) + "END")
    self.limits, self.script = LIMITS[:4], [said(calls=[table("length / count")]), said("DONE"), said(calls=[table("take-off rule 3.7: ceil(L / n)")]), said("DONE")]
    self.design(80, 70)
    self.assertEqual("", self.answer("First design."))
    self.assertIn("- Exactly on the largest spacing allowed: L01 (plate spacing 1, 1 m); L02", self.talk[2][3][-1]["content"])
    self.assertIn("a rule on how these pieces are counted", self.talk[2][3][-1]["content"])
    self.assertEqual([(0, 2)], [(e["lacking"], e["rounds"]) for e in self.events()])

  def test_a_table_goes_back_twice_at_most(self):
    self.sliced(*[said("DONE")] * 6)
    self.assertEqual("", self.answer("First design."))
    self.assertEqual(6, len(self.talk))
    self.assertEqual([4, 3], [e["lacking"] for e in self.events()])
    self.assertFalse(self.agent.recheck_sent)

  def test_lines_in_the_last_message_count(self):
    self.sliced(said(calls=["true"]), said("L01 | F1 | feeders.csv | 95 m | <= 90 m | 80 m | BREAKS | along the tray\nL02 | - | - | - | - | - | NONE | no such part\n"
                                           "L03 | - | - | - | - | - | OPEN | not found\nL04 | - | - | - | - | - | NONE | no such part"),
                said("DONE"), said(calls=[settled(2, "L05", "L06", "L07")]), said("DONE"))
    with patch.object(recheck, "RECHECK_SLICE_TURNS", -1):  # with half of its four limits: one turn
      note = self.answer("First design.")
    self.assertIn("F1 (from feeders.csv): 95 m, limit <= 90 m, stated as 80 m. WHY: along the tray", note)
    self.assertEqual(("auto", config.RECHECK_SLICE_STOP), (self.talk[1][1], self.talk[1][3][-1]["content"]))
    self.assertIn("- L03: it is still OPEN.", self.talk[2][3][-1]["content"])  # asked for once more, and not a second time
    self.assertEqual([(1, 2), (0, 1)], [(e["lacking"], e["rounds"]) for e in self.events()])

  def test_a_checker_hears_of_a_table_that_does_not_grow(self):
    busy, few = said(calls=["true"]), said(calls=[settled(1, "L01", "L02")])
    self.sliced(*[busy] * 7, few, *[busy] * 6, said(calls=[settled(1, "L01", "L02", "L03", "L04")]), *[busy] * 3, said("DONE"))
    self.limits = LIMITS[:4]
    with patch.object(recheck, "RECHECK_SLICES", 1), patch.object(recheck, "RECHECK_SLICE_TURNS", 18):  # with half of its four limits: 20 turns
      self.assertEqual("", self.answer("First design."))
    told = [(sum(x["role"] == "assistant" for x in self.talk[-1][3][:i]), m["content"]) for i, m in enumerate(self.talk[-1][3][2:], 2) if m["role"] == "user"]
    # looked at after 6, 9, 12, 15 and 18 calls: empty, grown, not grown, complete, complete
    self.assertEqual([6, 12, 14], [n for n, _ in told])
    self.assertIn("/tmp/ple_work/check/1/verdicts.tsv after 6 of your 20 turns: it holds no line yet.", told[0][1])
    self.assertTrue(told[0][1].endswith("Without a line: all of them."), told[0][1])
    self.assertIn("it has lines for 2 of the 4 limits, no more than at the last look", told[1][1])
    self.assertTrue(told[1][1].endswith("Without a line: L03, L04."), told[1][1])
    self.assertIn("6 turns are left", told[2][1])

  def test_a_line_in_a_message_is_not_asked_for_in_the_table(self):
    self.sliced(said("L01 | F1 | feeders.csv | 80 m | <= 90 m | - | MEETS | -"), *[said(calls=["true"])] * 7, *[said("DONE")] * 2)
    self.limits = LIMITS[:4]
    with patch.object(recheck, "RECHECK_SLICES", 1), patch.object(recheck, "RECHECK_BACK_TURNS", 9):
      self.answer("First design.")
    words = [m["content"] for m in self.talk[4][3] if m["role"] == "user" and "Without a line" in m["content"]]  # after 3 calls of the second round
    self.assertEqual(1, len(words))
    self.assertIn("after 3 of your 10 turns: it has lines for 1 of the 4 limits", words[0])
    self.assertTrue(words[0].endswith("Without a line: L02, L03, L04."), words[0])

  def test_a_last_call_that_writes_into_the_table_counts(self):
    self.sliced(said(calls=["true"]), said(calls=[settled(1, "L01", "L02", "L03", "L04", L02="2.5 m")]),
                said(calls=[settled(2, "L05", "L06", "L07")]), said("DONE"))
    with patch.object(recheck, "RECHECK_SLICE_TURNS", -1):  # one turn, and the call after it
      self.assertIn("2.5 m, limit <= 2 m", self.answer("First design."))
    self.assertEqual(["auto"] * 4, [t[1] for t in self.talk])
    self.assertEqual([(0, 1), (0, 1)], [(e["lacking"], e["rounds"]) for e in self.events()])

  def test_the_delivery_is_put_back_before_the_next_check(self):
    self.sliced(said(calls=["echo spoiled > output/feeders.csv; " + settled(1, "L01", "L02", "L03", "L04")]), said("DONE"),
                said(calls=["cat output/feeders.csv", settled(2, "L05", "L06", "L07")]), said("DONE"))
    self.assertEqual("", self.answer("First design."))
    self.assertIn("F1,80", self.talk[3][3][3]["content"])

  def test_what_was_settled_stands_when_the_model_fails(self):
    self.sliced(said(calls=[settled(1, "L01", "L02", "L03", L02="2.5 m")]), openai.APIConnectionError(request=None))
    self.assertIn("2.5 m, limit <= 2 m", self.answer("First design."))
    self.assertEqual(2, len(self.talk))  # no second check on an endpoint that is down

  def test_the_time_is_shared_out(self):
    self.sliced(said(calls=["true"]), said("DONE"), said(calls=[settled(2, "L05", "L06", "L07")]), said("DONE"))
    clock = iter([18_000] * 60)

    def left():  # the first check uses its half of the 2,700 s; the second one still gets its own
      return next(clock) if len(self.talk) < 1 else 16_600 if len(self.talk) < 2 else 16_500
    self.session.time_left = left
    self.answer("First design.")
    self.assertEqual([False, True, False, False], [t[3][-1]["content"] == config.RECHECK_SLICE_STOP for t in self.talk])

  def test_with_the_setting_off_or_a_short_list_the_broad_check_runs(self):
    for slices, limits in ((0, LIMITS), (2, LIMITS[:3])):
      with self.subTest(slices), patch.object(recheck, "RECHECK_SLICES", slices):
        self.agent.rechecked, self.agent.version, self.talk = False, None, []
        self.limits, self.script = limits, [said("AGREES: all.")]
        self.design(80, 70)
        self.answer("First design.")
        self.assertIn("Your last message has at most", self.talk[0][3][0]["content"])

  # --- the look after the rework
  def checked(self, *first, limits=5, again=True):
    """One checker, its first table, and the worker's note for it."""
    for name, value in (("RECHECK_SLICES", 1), ("RECHECK_SLICE", 48), ("RECHECK_AGAIN", again)):
      on = patch.object(recheck, name, value)
      on.start()
      self.addCleanup(on.stop)
    self.limits, self.script = LIMITS[:limits], [said(calls=list(first)), said("DONE")]
    self.design(80, 70)
    return self.answer("First design.")

  def test_the_same_checker_measures_the_reworked_files_once_more(self):
    ids = ("L01", "L02", "L03", "L04", "L05")
    note = self.checked(settled(1, *ids, L03="3.4 m", L04="4.9 m"))
    self.assertEqual(2, note.count("- WRONG: Rule"))
    self.design(80, 65)
    self.script = [said(calls=["cat output/feeders.csv", settled(1, *ids, L04="4.9 m", L05="5.5 m")]), said("DONE")]
    note = self.answer("L03: moved the post. L04: kept, the clause allows it.")
    self.assertIn("- WRONG, as before: Rule 4 [Standard.pdf, 4.4]. F1 (from feeders.csv): 4.9 m, limit <= 4 m.", note)
    self.assertIn("- WRONG: Rule 5 [Standard.pdf, 4.5]. F1 (from feeders.csv): 5.5 m, limit <= 5 m.", note)
    self.assertNotIn("Rule 3", note)
    self.assertIn("measured your reworked files again", note)
    asked = self.talk[2][3]
    self.assertEqual(self.talk[1][3], asked[:len(self.talk[1][3])])  # the same talk goes on
    self.assertEqual({"role": "assistant", "content": "DONE"}, asked[-2])
    for words in ("- output/feeders.csv", "L04: kept, the clause allows it.", "is now /tmp/ple_work/check/1/verdicts_before.tsv", "You have 8 turns"):
      self.assertIn(words, asked[-1]["content"])
    self.assertIn("F2,65", self.talk[3][3][-2]["content"])  # what it reads is the new design
    self.assertIn("3.4 m", Path(self.session.cache, "check/1/verdicts_before.tsv").read_text())
    self.assertEqual(2, self.agent.recheck_sent)
    self.design(80, 60)
    self.assertEqual("", self.answer("Third design, with every point settled."))  # and not a third time
    self.assertEqual(4, len(self.talk))
    self.assertEqual(["1 of 1", "1 of 1, after the rework"], [e["check"] for e in self.events()])
    self.assertEqual(len(self.agent.events), len(set(self.agent.events)))  # no call of the first look is logged twice

  def test_what_the_worker_left_on_purpose_does_not_go_back(self):
    def table(*more):
      return lines(("L01", "F1", "1 m", "<= 90 m", "MEETS"), ("L03", "F1", "1 m", "<= 3 m", "MEETS"), *more).replace("{n}", "1")
    note = self.checked(table(("L02", "F1 to P3", "1.99 m", "<= 2 m", "MEETS"), ("L04", "F2", "4 m", "<= 4 m", "DIFFERS")), limits=4)
    self.assertEqual((1, 1), (note.count("- TIGHT: "), note.count("- DIFFERS: ")))
    self.design(80, 65)
    self.script = [said(calls=[table(("L02", "distance of F1 to P3", "1.98 m", "<= 2 m", "TIGHT"), ("L04", "F2", "3.9 m", "<= 4 m", "DIFFERS"))]), said("DONE")]
    self.assertEqual("", self.answer("Both stay, for the reasons in the design basis."))
    self.assertEqual(1, self.agent.recheck_sent)

  def test_a_point_that_is_new_after_the_rework_goes_back(self):
    ids = ("L01", "L02", "L03", "L04")
    self.checked(settled(1, *ids, L03="3.4 m"), limits=4)
    self.design(80, 65)
    self.script = [said(calls=[settled(1, *ids) + "\nprintf 'L02\\tF7\\tfeeders.csv\\t1.99 m\\t<= 2 m\\t-\\tTIGHT\\tnew post\\n' >> /tmp/ple_work/check/1/verdicts.tsv"]), said("DONE")]
    self.assertIn("- TIGHT: Rule 2 [Standard.pdf, 4.2]. F7 (from feeders.csv): 1.99 m", self.answer("Moved."))

  def test_no_second_look_without_new_files(self):
    ids = ("L01", "L02", "L03", "L04")
    self.checked(settled(1, *ids, L03="3.4 m"), limits=4)
    self.assertEqual("", self.answer("Rule 3 allows it, see the design basis."))
    self.path("output/design_basis.md").write_text("Rule 3 allows it: a written report holds nothing that is measured.")
    self.assertEqual("", self.answer("Rule 3 allows it, see the design basis."))
    self.assertEqual(2, len(self.talk))

  def test_the_second_look_can_be_turned_off_and_may_fail(self):
    ids = ("L01", "L02", "L03", "L04")
    for on, script in ((False, []), (True, [openai.APIConnectionError(request=None)])):
      with self.subTest(on):
        self.agent.rechecked, self.agent.version, self.agent.recheck_sent, self.talk = False, None, 0, []
        self.assertIn("- WRONG: Rule 3", self.checked(settled(1, *ids, L03="3.4 m"), limits=4, again=on))
        self.design(80, 65)
        self.script = script
        self.assertEqual("", self.answer("Moved."))
        self.assertEqual(2 + on, len(self.talk))
        self.assertIn("F2,65", self.path("output/feeders.csv").read_text())


class FromTheRegister(unittest.TestCase):
  """The list as the harness makes it, from its own report and the clause list."""

  setUp, tearDown, path, design, answer, files = (getattr(Recheck, n) for n in ("setUp", "tearDown", "path", "design", "answer", "files"))

  def test_the_rows_of_the_register_reach_the_checker_with_the_words_of_their_clause(self):
    rows = [("Standard.pdf", "4.2", "Supports at most 3 m apart", "3 m"), ("Standard.pdf", "4.3", "Clear distance to the boiler", "5 m"),
            ("Standard.pdf", "4.4", "No feeder in the plant room", "not permitted"), ("Rates.pdf", "1", "Labor rate, minimum", "$40")]
    Path(self.session.cache, "requirements.tsv").write_text("document\tclause\trequirement\tvalue\n" + "".join("\t".join(r) + "\n" for r in rows))
    Path(self.session.cache, "clauses.json").write_text(base.json.dumps([
        {"doc": "docs/Standard.pdf", "clause": "4.2", "text": "Feeders are supported every 3 m or less.", "why": "project", "near": 1}]))
    self.agent.clauses_listed = True
    self.design(80, 70)
    self.script = [said("DONE")] * 3
    with patch.object(recheck, "RECHECK_SLICES", 2):
      for _ in range(4):  # what the limits check itself says of the register goes back first
        self.answer("First design.")
    told = self.talk[0][3][1]["content"].split("YOUR LIST")[1]
    self.assertIn("L02 | the task | A feeder shall not exceed 90 m\n", told)
    self.assertIn("| Standard.pdf, 4.2 | Supports at most 3 m apart | 3 m\n    clause: Feeders are supported every 3 m or less.", told)
    self.assertIn("No feeder in the plant room", told)
    listed = recheck.verdicts.limit_list(self.agent.limits_report, [], base.TASK)
    by_word = {i["words"]: i["worth"] for i in listed}
    self.assertLess(by_word["Labor rate, minimum"], by_word["No feeder in the plant room"])  # money ranks below physical limits


if __name__ == "__main__":
  unittest.main()
