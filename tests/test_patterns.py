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

"""No regular expression of the entry takes for ever on an ordinary long word.

A pattern that repeats a repeated group, "(?:-?\\w+)*", tries every way to cut a word into pieces, so each further
letter doubles its time: a moment for 20 letters, hours for 40. Nothing in the harness can interrupt that, and the
task runs into its time limit. So every pattern that stands in the entry, also in the scripts that it sends into the
container, is tried on short awkward texts.
"""

import ast
import importlib
from pathlib import Path
import re
import signal
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
CALLS = ("compile", "search", "match", "fullmatch", "findall", "finditer", "sub", "subn", "split")
PIECES = ("a", "A-", "A-1", "a_", "1", "1.", "1,", "1 ", "1/", " ", "  \n", "\t", "-", ".", "(", ")", "[", "<a", "|", "|-", "*", "**a", "# ", "`a", "'", '"', "= ",
          "a=", "$1", "/a", "a.", "a.b/", "a@", "1 ft ", "1 ft x ", "1 1/2 ", "MH-C07-1 ", "Table 1 ", "Section 1.", "shall not ", "no more than ", "1 <= ")
SECONDS = 2.0


def literal(node, names):
  """The text of a pattern written out in the source, also in parts, or None where it is put together at run time."""
  if isinstance(node, ast.Constant):
    return node.value if isinstance(node.value, (str, bytes)) else None
  if isinstance(node, ast.Name):
    return names.get(node.id)
  if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
    parts = [literal(node.left, names), literal(node.right, names)]
    return parts[0] + parts[1] if None not in parts and type(parts[0]) is type(parts[1]) else None
  if isinstance(node, ast.JoinedStr):
    parts = [literal(v.value if isinstance(v, ast.FormattedValue) else v, names) for v in node.values]
    return "".join(parts) if all(isinstance(p, str) for p in parts) else None
  return None


def patterns(source):
  """Every pattern that a piece of source hands to the re module."""
  tree, names = ast.parse(source), {}
  for node in ast.walk(tree):
    if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
      names[node.targets[0].id] = literal(node.value, names)
  for node in ast.walk(tree):
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in CALLS and node.args
        and isinstance(node.func.value, ast.Name) and node.func.value.id == "re"):
      text = literal(node.args[0], names)
      if text is not None:
        yield text


def all_patterns():
  """{pattern: where it stands}, from the modules, from the scripts they send, and from the patterns they hold ready."""
  found = {}
  for path in [*sorted(ROOT.glob("*.py")), *sorted((ROOT / "stages").glob("*.py")), *sorted((ROOT / "core").glob("*.py"))]:
    found.update((text, path.name) for text in patterns(path.read_text(encoding="utf-8")))
    if path.stem in ("serve", "diagnostic_serve"):
      continue
    module = importlib.import_module(".".join(path.relative_to(ROOT).with_suffix("").parts))
    for name, value in list(vars(module).items()):
      if isinstance(value, re.Pattern):
        found[value.pattern] = f"{path.name}, {name}"
      elif isinstance(value, str) and value.count("\n") > 8 and "re." in value:
        try:
          found.update((text, f"{path.name}, {name}") for text in patterns(value))
        except SyntaxError:  # a prompt
          pass
  return found


def endless(pattern):
  """The text on which a pattern does not come to an end, or ""."""
  def stop(*_):
    raise TimeoutError
  before = signal.signal(signal.SIGALRM, stop)
  try:
    compiled = re.compile(pattern)
    for piece in PIECES:
      for end in ("", "!", "\n", "x."):
        text = (piece * 60)[:60] + end
        signal.setitimer(signal.ITIMER_REAL, SECONDS)
        try:
          for _ in compiled.finditer(text.encode() if isinstance(pattern, bytes) else text):
            pass
        except TimeoutError:
          return text
        finally:
          signal.setitimer(signal.ITIMER_REAL, 0)
  finally:
    signal.signal(signal.SIGALRM, before)
  return ""


@unittest.skipUnless(hasattr(signal, "setitimer"), "needs a timer that can interrupt a pattern")
class Patterns(unittest.TestCase):

  def test_no_pattern_of_the_entry_runs_for_ever(self):
    found = all_patterns()
    self.assertGreater(len(found), 400)
    self.assertEqual({}, {where + ": " + str(p)[:120]: text for p, where in found.items() if (text := endless(p))})

  def test_a_pattern_that_would_is_noticed(self):
    old, = patterns('import re\nPART = r"(?:-?\\w+)*?"\nre.findall(r"(?<![\\w.])[A-Za-z]+" + PART + r"-?\\d", item)')
    self.assertTrue(endless(old))


if __name__ == "__main__":
  unittest.main()
