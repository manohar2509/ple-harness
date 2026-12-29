"""Required files, register rules and clause numbers, as differently worded tasks state them."""

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import checks  # noqa: E402
from core.util import named_outputs  # noqa: E402


class Paraphrases(unittest.TestCase):
  def test_at_least_95_percent_are_detected(self):
    rows = [json.loads(line) for line in
            (Path(__file__).parent / "data" / "paraphrase_instructions.jsonl").read_text().splitlines()]
    missed = [(r["text"], named_outputs(r["text"]), checks.register_rules(r["text"])) for r in rows
              if named_outputs(r["text"]) != r["outputs"] or
              any(checks.register_rules(r["text"]).get(k) != v for k, v in r["rules"].items())]
    self.assertGreaterEqual(1 - len(missed) / len(rows), 0.95, missed)


if __name__ == "__main__":
  unittest.main(verbosity=2)
