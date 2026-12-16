"""Adversarial source coverage: visible evidence and stalled-source injection."""

import asyncio
import json
import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import intake
from stages.intake import Intake as IntakeStage


def source_index():
  docs = [{"path": name, "copies": [], "chars": 120000, "cut": False,
           "score": 3, "hits": ["limit"], "passage": "A governing limit.", "title": "spec"}
          for name in ("a.txt", "b.txt")]
  return intake.Intake(json.dumps({"docs": docs, "other": []}))


class SourceCoverage(unittest.TestCase):
  def test_requested_range_does_not_count_hidden_lines(self):
    scan = source_index()
    args = json.dumps({"path": "a.txt", "start_line": 1, "end_line": 250})
    scan.saw(args, "read_file", "[lines 1-250 of 400]\nonly one exposed line", True)
    self.assertNotIn("a.txt", scan.opened)
    self.assertEqual(scan.covered["a.txt"], [(1, 1)])

  def test_real_disjoint_slices_merge_without_double_counting(self):
    scan = source_index()
    args = json.dumps({"path": "a.txt"})
    for first, last in ((1, 100), (51, 150), (301, 350)):
      scan.saw(args, "read_file", f"[lines {first}-{last} of 400]\n" + "line\n" * (last-first+1), True)
    self.assertIn("a.txt", scan.opened)
    self.assertEqual(scan.covered["a.txt"], [(1, 150), (301, 350)])

  def test_clipped_ranges_do_not_invent_contiguous_coverage(self):
    scan = source_index()
    scan.saw('{"path":"a.txt"}', "read_file",
             "[lines 1-400 of 400]\n" + "line\n"*300 +
             "[clipped: 30000 of 40000 characters shown; full output saved to /tmp/result.txt;]", True)
    self.assertNotIn("a.txt", scan.opened)

  def test_hostile_huge_line_header_has_bounded_memory(self):
    scan = source_index()
    scan.saw('{"path":"a.txt"}', "read_file", "[lines 1-999999999999 of 999999999999]\nx", True)
    self.assertEqual(scan.covered["a.txt"], [(1, 1)])

  def test_search_excerpt_is_inspection_not_source_coverage(self):
    scan = source_index()
    scan.saw('{"command":"grep -n limit a.txt"}', "bash", "exit code 0\n5: limit=9", True)
    self.assertIn("a.txt", scan.inspected)
    self.assertNotIn("a.txt", scan.opened)
    scan.saw('{"command":"cat a.txt | head -3"}', "bash", "exit code 0\npreview", True)
    self.assertNotIn("a.txt", scan.opened)

  def test_quoted_source_paths_and_identical_copy_aliases_resolve(self):
    scan = source_index()
    scan.docs[0]["path"] = "Project docs/final spec.txt"
    scan.docs[0]["copies"] = ["archive/identical spec.txt"]
    scan.root = "/app"
    scan.saw(json.dumps({"path": "/app/Project docs/final spec.txt"}), "read_file", "full source", True)
    self.assertIn("Project docs/final spec.txt", scan.opened)
    scan.opened.clear()
    scan.saw(json.dumps({"command": "cat 'archive/identical spec.txt'"}), "bash", "exit code 0\nfull source", True)
    self.assertIn("Project docs/final spec.txt", scan.opened)

  def test_stalled_round_supplies_more_evidence_from_next_source(self):
    class Session:
      async def read_file(self, path):
        return ("governing evidence\n" * 3000).encode()
      async def log(self, text):
        pass
    class Worker(IntakeStage):
      pass
    worker = Worker()
    worker.session, worker.intake = Session(), source_index()
    worker.shown_unread, worker.unread_rounds = set(), 1
    first = asyncio.run(worker.unread_note())
    worker.unread_rounds = 2
    second = asyncio.run(worker.unread_note())
    self.assertIn("a.txt", first)
    self.assertIn("from b.txt", second)
    self.assertIn("no coverage progress", second)
    self.assertGreater(len(second), len(first)*2)
    self.assertEqual(worker.intake.opened, set())


if __name__ == "__main__":
  unittest.main()
