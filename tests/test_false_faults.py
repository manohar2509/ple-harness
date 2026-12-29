"""What the checks no longer call a fault. No model is used."""

from pathlib import Path
import re
import sys
import asyncio
from unittest.mock import patch
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import checks  # noqa: E402
from stages.quality import changed_files  # noqa: E402


def pieces(*marks):
  """The definitions of the checks script that start at `marks`, run by themselves."""
  space = {"re": re}
  for start, end in marks:
    exec(checks.SCRIPT[checks.SCRIPT.index(start):checks.SCRIPT.index(end)], space)
  return space


class Pieces(unittest.TestCase):
  def test_a_member_per_item_needs_one_of_its_shape(self):
    space = pieces(("PER_ITEM = re.compile", "def check_zip_spec"))
    for member, name in (("pier_N.csv", "pier_3.csv"), ("pier_X.csv", "calcs/pier_b.csv"), ("<tag>.json", "p-101.json")):
      self.assertTrue(space["item_match"](member, [name]), member)
    self.assertFalse(space["item_match"]("pier_N.csv", ["beam_1.csv"]))

  def test_only_changed_files_are_compared(self):
    before = "=== a.md\nsame\n=== b.md\nold\n"
    now = "=== a.md\nsame\n=== b.md\nnew\n"
    self.assertEqual(("=== b.md\nold\n", "=== b.md\nnew\n"), changed_files(before, now))


class Delivered(unittest.TestCase):
  def test_the_checker_hears_of_data_files_the_report_does_not_name(self):
    from stages.recheck import Recheck
    agent = Recheck.__new__(Recheck)
    agent.limits_report = {"paths": ["/app/output/feeders.csv"]}
    agent.tree_files = ["output/feeders.csv", "output/model.ifc", "output/memo.md"]
    self.assertEqual("- /app/output/feeders.csv\n- output/model.ifc", agent.delivered())


class ContactCache(unittest.TestCase):
  def test_unchanged_models_are_not_tested_twice(self):
    from stages.limits import Limits
    ran = []

    class Session:
      async def exec(self, command, timeout=120):
        ran.append(command)
        return {"exit_code": 0, "output": "123 45 /app/a.ifc"}

      async def read_file(self, path):
        return b'{"models": []}'

      async def log(self, text):
        pass

    async def placed():
      return True

    agent = Limits.__new__(Limits)
    agent.session, agent.place_contact_test = Session(), placed
    agent.gate_timeout, agent.root = (lambda s: s), (lambda: "/app")
    with patch("stages.limits.task_brief", lambda a: ""), patch("stages.limits.solids.report_command", lambda *a: "RUN"):
      asyncio.run(agent.contacts_open())
      agent.contacts_report = agent.contacts_report or {"models": []}
      asyncio.run(agent.contacts_open())
    self.assertEqual(1, ran.count("RUN"))


if __name__ == "__main__":
  unittest.main(verbosity=2)
