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

  def test_it_has_to_report_after_its_last_turn(self):
    self.design(80, 70)
    self.script = [said(calls=["true"]), said(calls=["true"]), said(REPORT)]
    with patch.object(recheck, "RECHECK_TURNS", 2):
      self.assertIn("WRONG", self.answer("First design."))
    self.assertEqual(["auto", "auto", "none"], [t[1] for t in self.talk])
    self.assertEqual(config.RECHECK_STOP, self.talk[-1][3][-1]["content"])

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
    self.assertEqual("none", self.talk[-1][1])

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


if __name__ == "__main__":
  unittest.main()
