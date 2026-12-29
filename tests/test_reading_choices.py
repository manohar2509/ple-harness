"""What is reference material, and which sentences say that a quantity is scored."""

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import config  # noqa: E402
import intake  # noqa: E402
from stages.limits import scored_quantity  # noqa: E402


def doc(path, chars, title="t"):
  return {"path": path, "chars": chars, "score": 30.0, "hits": ["x"], "passage": "x", "title": title, "copies": [], "cut": False}


class Reference(unittest.TestCase):
  def test_what_the_document_is_decides(self):
    docs = [doc("project/specs/26_05_00.docx", 90000, "Project specification"),
            doc("criteria/Structural_Design_Criteria.docx", 90000, "Structural design criteria"),
            doc("library/NFPA_70.pdf", 20000, "NFPA 70 National Electrical Code"),
            doc("criteria/UFC_3-501-01.pdf", 900000, "UFC 3-501-01")]
    made = intake.Intake(json.dumps({"docs": docs, "other": [], "scanned": []}), 8, config.RANK_NORM_CHARS,
                         (config.REFERENCE_CHARS, config.REFERENCE_FOLDERS))
    self.assertEqual({"library/NFPA_70.pdf", "criteria/UFC_3-501-01.pdf"}, {d["path"] for d in made.docs if d["reference"]})
    self.assertIn("[long: read by section] project/specs/26_05_00.docx", made.note())


class Scored(unittest.TestCase):
  def test_a_limit_is_not_a_score(self):
    for text in ("Select the smallest cable size that satisfies ampacity, voltage drop and short-circuit withstand.",
                 "The highest pipe velocity shall not exceed 2.4 m/s."):
      self.assertEqual([], scored_quantity(text), text)

  def test_scores_in_other_words(self):
    for text in ("Credit is proportional to C_min / C_yours.", "Designs are ranked by their life-cycle cost.",
                 "Optimise for minimum steel weight.", "Among designs that satisfy every limit, the lowest cost is wanted."):
      self.assertTrue(scored_quantity(text), text)


if __name__ == "__main__":
  unittest.main(verbosity=2)
