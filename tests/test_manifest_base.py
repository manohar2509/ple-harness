"""A supplied input is not a delivery, also when the task folder lies below the listed folder."""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import checks
import solids
from stages import limits


def embedded(script, names):
  """The named functions of a container script, to run them here."""
  out = []
  for name in names:
    found = re.search(rf"^def {name}\(.*?(?=^\S|\Z)", script, re.M | re.S)
    out.append(found.group(0))
  return "\n".join(out)


def script_with(module, marker):
  return next(v for v in vars(module).values() if isinstance(v, str) and marker in v)


class Lookups(unittest.TestCase):
  def layout(self, nested):
    directory = tempfile.TemporaryDirectory(prefix="ple-base-")
    self.addCleanup(directory.cleanup)
    workdir = Path(directory.name, "work")
    root = workdir / "task" if nested else workdir
    root.mkdir(parents=True)
    (root / "site.ifc").write_text("supplied")
    os.utime(root / "site.ifc", (time.time() - 100,) * 2)
    out = Path(directory.name, "manifest.json")
    subprocess.run([sys.executable, "-c", checks.MANIFEST_SCRIPT, str(workdir), str(out)], check=True)
    (root / "output.csv").write_text("delivered")
    os.utime(root / "output.csv", (time.time() - 100,) * 2)  # moved in: an old time, but not listed at the start
    return str(root), json.loads(out.read_text())

  def test_the_model_contact_lookup(self):
    script = script_with(solids, "def _moved_in(")
    for nested in (True, False):
      root, manifest = self.layout(nested)
      names = {"os": os}
      exec(embedded(script, ["came_after_the_start", "_moved_in"]), names)
      self.assertFalse(names["_moved_in"](os.path.join(root, "site.ifc"), root, manifest), nested)
      self.assertTrue(names["_moved_in"](os.path.join(root, "output.csv"), root, manifest), nested)

  def test_the_lookups_of_the_checks_and_the_limits_scripts(self):
    for module, marker in ((checks, "PLACEHOLDER = re.compile("), (limits, "def moved_in(path):")):
      script = script_with(module, marker)
      for nested in (True, False):
        with self.subTest(module=module.__name__, nested=nested):
          root, manifest = self.layout(nested)
          names = {"os": os, "hashlib": __import__("hashlib"), "root": root, "start": manifest,
                   "start_files": manifest["files"]}
          exec(embedded(script, ["digest", "came_after_the_start", "moved_in"]), names)
          self.assertFalse(names["moved_in"](os.path.join(root, "site.ifc")))
          self.assertTrue(names["moved_in"](os.path.join(root, "output.csv")))


if __name__ == "__main__":
  unittest.main(verbosity=2)
