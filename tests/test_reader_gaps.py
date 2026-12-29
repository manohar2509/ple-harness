"""Reader and scan gaps. Synthetic files, no model."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import checks  # noqa: E402
import intake  # noqa: E402
import readers  # noqa: E402

SPACE = {}
exec(readers.source(), SPACE)


def scan(files, task):
  """The index the real scan script writes for `files`, run by this Python."""
  with tempfile.TemporaryDirectory() as root:
    for name, text in files.items():
      path = Path(root, name)
      path.parent.mkdir(parents=True, exist_ok=True)
      path.write_text(text)
    out = tempfile.mkdtemp()
    made = subprocess.run([sys.executable, "-c", intake.SCRIPT, root, out, json.dumps(intake.terms_of(task)), "10000000",
                           "60", task, "full", "[]"], capture_output=True, text=True, timeout=120, check=True)
    return json.loads(made.stdout)


class Scan(unittest.TestCase):
  def test_an_earlier_issue_is_tagged_and_a_drawing_is_read(self):
    dxf = "0\nSECTION\n2\nENTITIES\n0\nTEXT\n8\nNOTES\n10\n0\n20\n0\n1\nPUMP ROOM\n0\nENDSEC\n0\nEOF\n"
    index = scan({"spec_rev1.txt": "The pump room wall.\n", "spec_rev2.txt": "The pump room wall, revised.\n",
                  "plan.dxf": dxf}, "Check the pump room.")
    by = {d["path"]: d for d in index["docs"]}
    self.assertEqual("spec_rev2.txt", by["spec_rev1.txt"].get("older_of"))
    self.assertNotIn("older_of", by["spec_rev2.txt"])
    self.assertIn("PUMP ROOM", by["plan.dxf"]["passage"] + str(by["plan.dxf"]))


class Outline(unittest.TestCase):
  def test_a_long_document_lists_its_sections(self):
    body = "".join(f"{n}. Section Heading {n}\n" + "The pump room wall is described here at length. \n" * 200 for n in range(1, 9))
    index = scan({"spec.txt": body}, "Check the pump room.")
    self.assertIn("1. Section Heading 1", index["docs"][0]["outline"])


class Readers(unittest.TestCase):
  def test_a_pdf_with_no_library_at_all(self):
    with tempfile.NamedTemporaryFile(suffix=".pdf") as made:
      made.write(b"%PDF-1.4\n1 0 obj<<>>stream\nBT /F1 12 Tf (Design load 5 kPa) Tj ET\nendstream\nendobj\n")
      made.flush()
      self.assertIn("Design load 5 kPa", SPACE["pdf_bare"](made.name))

  def test_an_optional_member_is_not_demanded(self):
    said = ("Zip these into `output/submission.zip`, containing:\n\n- `a.csv`\n- `b.md` (optional)\n- `c.txt`\n")
    specs = checks.archive_specs(said)
    self.assertTrue(specs)
    self.assertNotIn("b.md", specs[0]["members"])


if __name__ == "__main__":
  unittest.main(verbosity=2)
