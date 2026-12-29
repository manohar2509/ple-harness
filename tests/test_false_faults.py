"""What the checks no longer call a fault. No model is used."""

from pathlib import Path
import re
import sys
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


if __name__ == "__main__":
  unittest.main(verbosity=2)
