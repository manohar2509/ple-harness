"""Second-review cards for the finish checks: T41, T51, T58, T59, T60. No model is used."""

import asyncio
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("MODEL_NAME", "test-model")

import checks  # noqa: E402
import clauses  # noqa: E402
import config  # noqa: E402
from core import util  # noqa: E402
from harness import Agent  # noqa: E402
from stages import limits, quality, verdicts  # noqa: E402
from test_tool_broker import MemorySession  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def script_part(script, start, end):
  """The names that one part of a script for the container defines."""
  names: dict = {}
  exec("import re\n" + script[script.index("\n" + start):script.index("\n" + end)], names)  # pylint: disable=exec-used
  return names


def line(value, bound, verdict="MEETS"):
  return {"limit": "L", "item": "x", "from": "-", "value": value, "bound": bound, "stated": "-", "verdict": verdict, "why": ""}


class Margin(unittest.TestCase):
  def test_one_rule(self):
    self.assertEqual("", verdicts._kind(line("0.98", "<= 1.0")))
    self.assertEqual("TIGHT", verdicts._kind(line("9.8 m", "<= 10 m", "TIGHT")))
    for text in (config.SYSTEM, config.LIMITS_FORM, config.RECHECK_NOTE):
      self.assertNotIn("measured or calculated", text)
    self.assertIn(config.MARGIN_RULE, config.LIMITS_HINT)


class Outputs(unittest.TestCase):
  def test_any_extension_under_an_output_folder(self):
    for name in ("deliverables/report.bcf", "results/run.ipynb", "output/plan.xer", "submission/site.gpkg"):
      self.assertEqual([name], util.named_outputs(f"Write {name} with the results."))

  def test_a_precision_of_a_share_is_a_rule(self):
    said = '[{"rule": "precision", "value": 0.6, "quote": "rows below sixty percent correct void it"}]'
    self.assertEqual({"precision": 1}, quality.rules_said(said, "Note: rows below sixty percent correct void it."))

  def test_at_least_is_not_a_cap(self):
    said = '[{"rule": "rows", "value": 150, "quote": "give at least 150 rows"}]'
    self.assertEqual({}, quality.rules_said(said, "Please give at least 150 rows."))

  def test_an_input_criteria_file_asks_for_no_register(self):
    self.assertFalse(clauses.applies("Read input/criteria.xlsx and write output/memo.md."))
    self.assertTrue(clauses.applies("Write output/criteria.csv."))

  def test_a_wrapped_task_file_is_not_appended_twice(self):
    agent = Agent(MemorySession([]))
    agent.session.instruction = "Size the beam for the roof\nand report the deflection."
    agent.brief_text = "Size the beam for the roof and report the deflection."
    self.assertEqual(agent.session.instruction, util.task_brief(agent))

  def test_ranked_results_are_a_scored_quantity(self):
    self.assertTrue(limits.scored_quantity("Of two compliant layouts, the one with less cable is preferred."))
    self.assertFalse(limits.scored_quantity("The cable shall be less than 90 m long."))


class Clash(unittest.TestCase):
  def test_the_side_call_can_turn_the_contact_test_on(self):
    agent = Agent(MemorySession([]))
    agent.messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "t"}]
    words = "Nothing in the plant room model is allowed to occupy the same space as anything else."
    agent.session.instruction = words + " Model it in IFC. " + "Context. " * 80

    async def side_text(system, user, **kwargs):
      return f"1. Model the room.\n2. Export it.\nCLASH: {words}"

    agent.side_text = side_text
    asyncio.run(agent.list_asks())
    self.assertTrue(agent.clash_said)


class Small(unittest.TestCase):
  def test_members_with_capital_placeholders(self):
    for member, name in (("pier_ID.csv", "pier_3.csv"), ("feeder_TAG.csv", "feeder_a1.csv"),
                         ("site_SITE_YYYY.json", "site_north_2026.json"), ("pier_N.csv", "pier_2.csv")):
      self.assertTrue(script_part(checks.SCRIPT, "PER_ITEM = ", "def is_pattern_member")["item_match"](member, [name]), member)

  def test_an_annex_has_an_id_however_it_is_written(self):
    for text in ("ANNEX B (normative) Loads", "Annex  C  Materials"):
      self.assertTrue(script_part(clauses.SCRIPT, "KIND = ", "DATE_ID = ")["HEAD"].match(text), text)


class Formats(unittest.TestCase):
  def faults(self, name, data, instruction="Write the memo."):
    with tempfile.TemporaryDirectory() as work:
      path = Path(work) / "output" / name
      path.parent.mkdir()
      path.write_bytes(data)
      mark = Path(work) / "mark"
      mark.write_text("")
      os.utime(mark, (0, 0))
      manifest = Path(work) / "manifest.json"
      manifest.write_text("{}")
      env = dict(os.environ, CHECK_EXTS=checks.named_extensions(instruction), CHECK_CONTENT="1")
      ran = subprocess.run([sys.executable, "-c", checks.SCRIPT, work, str(mark), str(manifest), f"output/{name}"],
                           capture_output=True, text=True, env=env, timeout=60)
      return ran.stdout + ran.stderr

  def test_a_format_that_is_only_listed_by_name(self):
    self.assertIn(".docx", self.faults("summary.doc", b"text"))
    self.assertNotIn("listed only by", self.faults("report.rtf", b"{\\rtf1 text}", "Write output/report.rtf."))

  def test_utf16_is_named_as_such(self):
    self.assertIn("UTF-8", self.faults("a.csv", "a,b\n1,2\n".encode("utf-16")))

  def test_guide_specification_leftovers(self):
    spec = b"SECTION 26 05 19\nPART 1 GENERAL\nConductors: [Copper] [Aluminum].\nRetain paragraph below if required.\n"
    self.assertIn("guide", self.faults("spec.md", spec))
    self.assertNotIn("guide", self.faults("memo.md", b"The pump [sic] was tested."))


class Values(unittest.TestCase):
  def test_the_helper_stores_formula_values(self):
    with tempfile.TemporaryDirectory() as work:
      book = Path(work) / "a.xlsx"
      with zipfile.ZipFile(book, "w") as z:
        z.writestr("xl/worksheets/sheet1.xml",
                   '<worksheet><sheetData><row r="1"><c r="A1"><v>2</v></c><c r="B1"><f>A1*3</f></c>'
                   '<c r="C1"><f>SUM(A1:B1)</f></c><c r="D1"><f>VLOOKUP(A1,A1:B1,2)</f></c></row></sheetData></worksheet>')
        z.writestr("xl/workbook.xml", "<workbook><sheets/></workbook>")
      tool = Path(work) / "xlsx_values.py"
      tool.write_text(checks.XLSX_VALUES)
      ran = subprocess.run([sys.executable, str(tool), str(book)], capture_output=True, text=True, timeout=60)
      xml = zipfile.ZipFile(book).read("xl/worksheets/sheet1.xml").decode()
      self.assertIn("<v>6</v>", xml, ran.stderr)
      self.assertIn("<v>8</v>", xml)
      self.assertIn("D1", ran.stdout)


if __name__ == "__main__":
  unittest.main(verbosity=2)
