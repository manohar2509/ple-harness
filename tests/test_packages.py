# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Every package that the entry imports is one that its requirements.txt installs.

The evaluation server installs requirements.txt and nothing else. A package that another one happened to
bring along on a developer's machine is missing there, and the entry ends before its first call.
"""

import ast
from pathlib import Path
import re
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
IMPORTED_AS = {"pillow": "PIL"}  # where a package is imported under another name than it is installed


def modules():
  """The files of the entry, without the tests."""
  return [p for p in sorted(ROOT.rglob("*.py")) if not {"tests", "artifacts", ".venv", "venv"} & set(p.relative_to(ROOT).parts)]


def imports(tree):
  """The top-level names that a module imports, without those it can do without (inside a try that catches the error)."""
  spared = set()
  for node in ast.walk(tree):
    if isinstance(node, ast.Try) and any(re.search(r"ImportError|ModuleNotFoundError", ast.dump(h.type)) for h in node.handlers if h.type):
      spared |= {id(inner) for part in node.body for inner in ast.walk(part)}
  for node in ast.walk(tree):
    if id(node) in spared:
      continue
    if isinstance(node, ast.Import):
      yield from (alias.name.split(".")[0] for alias in node.names)
    elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
      yield node.module.split(".")[0]


class Packages(unittest.TestCase):

  def test_the_entry_imports_only_what_its_requirements_install(self):
    named = re.findall(r"(?m)^\s*([A-Za-z0-9_.-]+)", (ROOT / "requirements.txt").read_text(encoding="utf-8"))
    installed = {IMPORTED_AS.get(name.lower(), name.lower().replace("-", "_")) for name in named}
    own = {p.stem for p in ROOT.glob("*.py")} | {p.name for p in ROOT.iterdir() if p.is_dir()}
    known = installed | own | set(sys.stdlib_module_names)
    files = modules()
    self.assertGreater(len(files), 15)
    lacking = {f"{p.relative_to(ROOT)}: {name}" for p in files for name in imports(ast.parse(p.read_text(encoding="utf-8"))) if name not in known}
    self.assertEqual(set(), lacking)

  def test_a_package_that_only_came_along_is_noticed(self):
    tree = ast.parse("import httpx\nimport os\ntry:\n  import fitz\nexcept ImportError:\n  fitz = None\nfrom PIL import Image")
    self.assertEqual({"httpx", "os", "PIL"}, set(imports(tree)))


if __name__ == "__main__":
  unittest.main()
