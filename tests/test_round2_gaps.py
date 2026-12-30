"""Second-review leftovers: T56 item 8, T59 rows 2-6 and 8-10, T60 item 3. No model is used."""

import ast
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("MODEL_NAME", "test-model")

import checks  # noqa: E402
import clauses  # noqa: E402
import core.tools as tool_module  # noqa: E402
from harness import Agent  # noqa: E402
from stages import limits  # noqa: E402
from fake_mcp import Apps  # noqa: E402
import test_limits  # noqa: E402
import test_solids  # noqa: E402
from test_tool_broker import MemorySession  # noqa: E402


def functions(script):
  """What a script for the container defines, without running what it does."""
  tree = ast.parse(script)
  held: dict = {}
  for node in tree.body:
    if isinstance(node, (ast.Import, ast.ImportFrom, ast.FunctionDef, ast.Assign)):
      try:
        exec(compile(ast.Module([node], []), "script", "exec"), held)  # pylint: disable=exec-used
      except Exception:  # pylint: disable=broad-exception-caught  # it reads what only a run has
        pass
  return held


class Gate(test_limits.LimitsCheck):
  """The checks of the finish, with the fixtures of the limits suite."""

  def test_a_rewrite_that_was_put_back_is_no_reason_to_go_back_a_version(self):
    self.file("output/feeders.csv")
    self.checker(test_limits.line(), "open('output/feeders.csv', 'a').write('x')\n")
    self.assertIn("your checker changed delivered files", self.note())
    self.assertEqual([], list(self.agent.limits_left))

  def test_a_look_is_not_sent_with_every_round(self):
    self.file("output/feeders.csv")
    bound = test_limits.line(limit="The encasement extends at least 5 ft beyond the paving", tested=1,
                             worst={"item": "F1", "value": 5.0, "bound": 5})
    broken = lambda n: test_limits.line(fails=[f"F{i}" for i in range(n)])
    self.checker(broken(3), bound)
    self.assertIn("exactly on their bound", self.note())
    self.checker(broken(1), bound)
    second = self.note()
    self.assertIn("BROKEN", second)
    self.assertNotIn("exactly on their bound", second)

  def test_a_file_that_cannot_be_copied_does_not_turn_the_check_off(self):
    self.file("output/feeders.csv")
    os.makedirs(os.path.join(self.session.workdir, "output"), exist_ok=True)
    locked = self.file("output/locked.csv", "a\n1\n")
    os.chmod(locked, 0)
    try:
      self.checker(test_limits.line(fails=["F2"]))
      self.assertIn("BROKEN", self.note())
    finally:
      os.chmod(locked, 0o600)


class Contacts(test_solids.Solids):
  def test_a_changed_input_of_the_model_is_tested_again(self):
    agent = self.agent()
    self.report({"pairs": [test_solids.pair("routed")] * 3})
    agent.tool_calls_run += 1
    self.assertIn("3 pair(s)", self.note(agent))
    self.report_only({"pairs": [test_solids.pair("routed")]})
    (self.root / "output/route.json").write_text("[1]")
    agent.tool_calls_run += 1
    self.assertIn("1 pair(s)", self.note(agent))

  def report_only(self, *models):
    full = [{"file": "output/solution.py", "solids": 281, "pairs": [], "error": "", **m} for m in models]
    (self.root / "wanted.json").write_text(json.dumps({"state": "ran", "models": full}))
    os.utime(self.root / "wanted.json", (1, 1))


class Units(unittest.TestCase):
  def test_three_millimetres_is_not_half_an_inch(self):
    held = functions(limits.LIMITS_SCRIPT)
    self.assertFalse(held["beyond"]("<= 0.5 in", "duct D1: 5 mm <= 3 mm"))
    self.assertTrue(held["beyond"]("<= 0.5 in", "duct D1: 15 mm <= 12.7 mm"))


class Restore(unittest.TestCase):
  def test_a_file_that_cannot_be_put_back_is_logged(self):
    session = MemorySession([])
    agent = Agent(session)
    said = []

    async def log(text):
      said.append(text)

    async def read_file(path):
      raise OSError("gone")

    session.log, session.read_file = log, read_file
    asyncio.run(agent.restore_files({"/tmp/ple_work/limits.py": b"x"}))
    self.assertIn("could not be restored", said[0])


class Regulation(unittest.TestCase):
  def test_bare_marks_nest_in_the_order_they_first_appear(self):
    text = ("29 CFR 1926.451\n\u00a7 1926.451 General requirements.\n(a) Capacity of each scaffold.\n(1) Each scaffold shall hold its load.\n"
            "(i) Each part shall hold four times the load.\n(2) Direct connections shall hold too.\n")
    with tempfile.TemporaryDirectory() as root:
      Path(root, "text", "rules").mkdir(parents=True)
      Path(root, "text", "rules", "29_CFR_1926_451.txt.txt").write_text(text)
      out = [str(Path(root, n)) for n in ("a.json", "a.txt", "b.txt")]
      subprocess.run([sys.executable, "-c", clauses.SCRIPT, str(Path(root, "text")), *out, "[]", "Check the scaffold."],
                     check=True, capture_output=True)
      ids = [r["clause"] for r in json.loads(Path(out[0]).read_text())]
    self.assertIn("1926.451(a)(1)(i)", ids)
    self.assertIn("1926.451(a)(2)", ids)


class Zips(unittest.TestCase):
  def test_an_input_that_goes_in_later_is_found_from_a_task_folder(self):
    with tempfile.TemporaryDirectory() as root:
      task = Path(root, "task")
      (task / "output").mkdir(parents=True)
      (task / "loads.csv").write_text("a\n1\n")
      manifest, mark = str(Path(root, "manifest.json")), Path(root, "mark")
      subprocess.run([sys.executable, "-c", checks.MANIFEST_SCRIPT, root, manifest], check=True, capture_output=True)
      mark.write_text("")
      with zipfile.ZipFile(task / "output/submission.zip", "w") as z:
        z.writestr("memo.md", "The answer.")
      spec = [{"zip": str(task / "output/submission.zip"), "members": ["memo.md", "loads.csv"], "later": ["loads.csv"],
               "sure": True}]
      env = dict(os.environ, CHECK_CONTENT="1", CHECK_TASK_ROOT=str(task), CHECK_SPEC=json.dumps(spec))
      ran = subprocess.run([sys.executable, "-c", checks.SCRIPT, root, str(mark), manifest], env=env,
                           capture_output=True, text=True, check=True)
      self.assertNotIn("missing from it", ran.stdout)


class GuideSpec(unittest.TestCase):
  def test_leftovers_are_named_when_the_guide_is_in_the_task_folder(self):
    for guide, expected in (("guide_spec.md", True), ("notes.md", False)):
      with self.subTest(guide), tempfile.TemporaryDirectory() as root:
        Path(root, guide).write_text("Conductors.")
        manifest, mark = str(Path(root, "manifest.json")), Path(root, "mark")
        subprocess.run([sys.executable, "-c", checks.MANIFEST_SCRIPT, root, manifest], check=True, capture_output=True)
        mark.write_text("")
        os.utime(Path(root, guide), (0, 0))
        os.utime(mark, (1, 1))
        Path(root, "output").mkdir()
        Path(root, "output/section.md").write_text("Conductors: [Copper] [Aluminum].\n")
        ran = subprocess.run([sys.executable, "-c", checks.SCRIPT, root, str(mark), manifest], capture_output=True,
                             text=True, check=True, env=dict(os.environ, CHECK_CONTENT="1"))
        self.assertEqual(expected, "guide specification" in ran.stdout, ran.stdout[:300])


class Workbooks(unittest.TestCase):
  def test_a_workbook_keeps_one_calculation_setting_at_its_place(self):
    for tail in ('<calcPr calcId="191029"/><extLst/>', "<extLst/>", ""):
      with self.subTest(tail), tempfile.TemporaryDirectory() as root:
        path = str(Path(root, "a.xlsx"))
        with zipfile.ZipFile(path, "w") as z:
          z.writestr("xl/workbook.xml", "<workbook><sheets/>" + tail + "</workbook>")
          z.writestr("xl/worksheets/sheet1.xml",
                     '<worksheet><sheetData><row><c r="A1"><f>2*3</f></c></row></sheetData></worksheet>')
        subprocess.run([sys.executable, "-c", checks.XLSX_VALUES, path], check=True, capture_output=True)
        book = zipfile.ZipFile(path).read("xl/workbook.xml").decode()
        self.assertEqual(1, book.count("<calcPr"), book)
        self.assertIn("fullCalcOnLoad", book)
        if "extLst" in book:
          self.assertLess(book.index("<calcPr"), book.index("<extLst"), book)

  def test_numbered_citations_are_no_leftover_of_a_guide_specification(self):
    held = functions(checks.SCRIPT)["GUIDE"]
    self.assertFalse(held.search("The load follows [1][2]."))
    self.assertTrue(held.search("Conductors: [Copper][Aluminum]."))


class Resources(unittest.TestCase):
  def test_a_resource_of_a_server_can_be_read(self):
    server = Apps([])
    server.resources = {"file:///spec.txt": "Design pressure 230 psig."}
    agent = Agent(server)
    with patch.object(tool_module, "MCP_START_WAITS", (0.01,)):
      asyncio.run(agent.connect_mcp())
    said = asyncio.run(agent.run_tool("mcp_call", {"tool": "office0__read_resource",
                                                  "arguments": {"uri": "file:///spec.txt"}}))
    self.assertIn("230 psig", said)


# the two suites whose fixtures are used run on their own: here only what is added to them
for kind in (Gate, Contacts):
  for name in [n for n in dir(kind) if n.startswith("test_") and n not in vars(kind)]:
    setattr(kind, name, None)
del test_limits.LimitsCheck, test_solids.Solids

if __name__ == "__main__":
  unittest.main(verbosity=2)
