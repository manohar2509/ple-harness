"""The scored-quantity sentences, Python 3.8 syntax in the container's scripts, the scan's deadline."""

import ast
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import checks  # noqa: E402
import clauses  # noqa: E402
import intake  # noqa: E402
import solids  # noqa: E402
from stages import improve, limits  # noqa: E402


class Objectives(unittest.TestCase):
  def test_thirty_sentences(self):
    rows = (ROOT / "tests" / "data" / "objective_phrases.txt").read_text().splitlines()
    wrong = [r for r in rows if bool(limits.scored_quantity(r[2:])) != (r[0] == "+")]
    self.assertEqual(30, len(rows))
    self.assertLessEqual(len(wrong), 1, wrong)


class OldPython(unittest.TestCase):
  def test_what_runs_in_the_task_container_parses_as_python_3_8(self):
    scripts = {f"{m.__name__}.{k}": v for m in (checks, clauses, intake, solids, limits, improve) for k, v in vars(m).items()
               if k.endswith("SCRIPT") and isinstance(v, str)}
    self.assertGreaterEqual(len(scripts), 5)
    for name, text in scripts.items():
      with self.subTest(script=name):
        ast.parse(text, feature_version=(3, 8))
        for word in (".removeprefix(", ".removesuffix("):
          self.assertNotIn(word, text)


class Deadline(unittest.TestCase):
  def test_a_scan_out_of_time_still_lists_every_file(self):
    with tempfile.TemporaryDirectory() as root:
      for n in range(3):
        Path(root, f"f{n}.txt").write_text("pump room")
      made = subprocess.run([sys.executable, "-c", intake.SCRIPT, root, tempfile.mkdtemp(), "[]", "10000000", "0", "x", "full", "[]"],
                            capture_output=True, text=True, timeout=60, check=True)
      index = json.loads(made.stdout)
      self.assertEqual(3, len(index["other"]))
      self.assertIn("ran out of time", index["kinds"]["f0.txt"])


if __name__ == "__main__":
  unittest.main(verbosity=2)
