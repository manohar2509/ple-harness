"""Project-folder hints narrow compulsory source reads without hiding files."""

import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import intake


ACTIVE = "Projects/PRJ-2042-041_Larkspur_Fire/Validation/results.csv"
OTHER = "Projects/PRJ-2041-018_Dunewash_Aero/Contracts/scope.txt"
SHARED = "Firm/QA/validation_procedure.txt"
REFERENCE = "Firm/Standards/validation_standard.txt"


def scan(instruction, *, named=(), paths=None, key_docs=12):
  paths = paths or [ACTIVE, OTHER, SHARED, REFERENCE]
  docs = [{"path": p, "copies": [], "chars": 1000, "score": i + 1,
           "hits": ["phase", "validation"], "title": "Source", "passage": "Evidence"}
          for i, p in enumerate(paths)]
  return intake.Intake(json.dumps({"docs": docs, "other": [], "scope_instruction": instruction}),
                       key_docs=key_docs, reference=(60000, re.compile(r"/Standards/")), named=named)


class SourceScope(unittest.TestCase):
  def test_unique_named_project_word_does_not_force_other_sibling(self):
    index = scan("Prepare the validation memo for Larkspur.")
    keys = {d["path"] for d in index.key}
    self.assertIn(ACTIVE, keys)
    self.assertNotIn(OTHER, keys)
    self.assertEqual(4, len(index.docs))
    self.assertIn(OTHER, index.note())
    self.assertIn("does not establish that they are irrelevant", index.note())

  def test_shared_firm_and_reference_files_are_unaffected(self):
    index = scan("Larkspur needs a validation memo.")
    self.assertTrue({SHARED, REFERENCE}.issubset({d["path"] for d in index.key}))

  def test_cross_project_request_selects_both(self):
    index = scan("Compare Larkspur against Dunewash.")
    self.assertTrue({ACTIVE, OTHER}.issubset({d["path"] for d in index.key}))
    self.assertEqual({"PRJ-2042-041_Larkspur_Fire", "PRJ-2041-018_Dunewash_Aero"},
                     index.project_scopes["Projects"])

  def test_explicit_named_file_outside_selected_project_remains_key(self):
    index = scan("Use Larkspur and the separate contract supplied by the task.", named=[OTHER])
    self.assertIn(OTHER, {d["path"] for d in index.key})

  def test_ambiguous_whole_folder_word_preserves_prior_ranking(self):
    paths = [ACTIVE.replace("_Fire", "_Aero"), OTHER, SHARED]
    before = scan("Validate the results.", paths=paths)
    after = scan("Validate the Aero project.", paths=paths)
    self.assertFalse(after.project_scopes)
    self.assertEqual([d["path"] for d in before.key], [d["path"] for d in after.key])

  def test_no_projects_segment_preserves_prior_ranking(self):
    paths = [ACTIVE.replace("Projects/", "Archive/"), OTHER.replace("Projects/", "Archive/")]
    index = scan("Larkspur validation", paths=paths)
    self.assertFalse(index.project_scopes)
    self.assertEqual(set(paths), {d["path"] for d in index.key})

  def test_explicit_project_id_and_full_folder_are_anchors(self):
    for instruction in ("Use project PRJ-2042-041.", "Read Projects/PRJ-2042-041_Larkspur_Fire/ first."):
      with self.subTest(instruction=instruction):
        index = scan(instruction)
        self.assertIn(ACTIVE, {d["path"] for d in index.key})
        self.assertNotIn(OTHER, {d["path"] for d in index.key})

  def test_partial_word_and_short_common_label_are_not_anchors(self):
    for instruction in ("The Larkspurish results need a memo.", "Use the PRJ files."):
      with self.subTest(instruction=instruction):
        self.assertFalse(scan(instruction).project_scopes)

  def test_only_key_reads_are_narrowed_not_the_top_n_filled_by_other_project(self):
    index = scan("Larkspur validation", paths=[ACTIVE, OTHER], key_docs=12)
    self.assertEqual([ACTIVE], [d["path"] for d in index.key])

  def test_image_key_selection_obeys_scope_but_keeps_shared_images(self):
    index = scan("Larkspur's dimensioned assembly drawing")
    image, other = ACTIVE.rsplit("/", 1)[0] + "/section.png", OTHER.rsplit("/", 1)[0] + "/section.png"
    index.other = [image, other, "Firm/QA/diagram.png"]
    index.add_images("Inspect the assembly drawing")
    keys = {d["path"] for d in index.key}
    self.assertIn(image, keys)
    self.assertIn("Firm/QA/diagram.png", keys)
    self.assertNotIn(other, keys)
    self.assertIn(other, index.other)

  def test_explicit_named_image_in_other_project_is_still_shown(self):
    other = OTHER.rsplit("/", 1)[0] + "/wind_tunnel.png"
    index = scan("Larkspur comparison drawing", named=[other])
    index.other = [other]
    index.add_images("Inspect the comparison drawing")
    self.assertIn(other, {d["path"] for d in index.key})

  def test_scan_command_carries_scope_evidence_without_shared_tmp_files(self):
    with tempfile.TemporaryDirectory(prefix="ple-source-scope-") as tmp:
      root = Path(tmp) / "workspace"
      for relative in (ACTIVE, OTHER):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("A validation memo for the phase review: " + relative)
      instruction = "Larkspur's validation memo\nUse the issued source."
      with patch.object(intake, "TEXT_DIR", str(Path(tmp) / "text")), patch.object(intake, "INDEX_PATH", str(Path(tmp) / "index.json")):
        command = intake.command(str(root), instruction).replace("python3", sys.executable, 1)
        result = subprocess.run(command, shell=True, capture_output=True, text=True)
        self.assertEqual(0, result.returncode, result.stderr)
        data = json.loads(Path(intake.INDEX_PATH).read_text())
      self.assertEqual(instruction, data["scope_instruction"])
      self.assertEqual({ACTIVE, OTHER}, {d["path"] for d in data["docs"]})
      index = intake.Intake(json.dumps(data))
      self.assertNotIn(OTHER, {d["path"] for d in index.key})


if __name__ == "__main__":
  unittest.main()
