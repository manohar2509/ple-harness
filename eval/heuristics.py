"""Lists the harness's word patterns and thresholds with their places, for a review of where each comes from.

usage: python3 eval/heuristics.py > heuristics.tsv

It only lists. Whether a rule holds outside the tasks that led to it takes new examples and a comparison of runs.
"""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FOLDERS = ("", "core", "stages")


def listed():
  """(file, line, kind, name, start of the definition) of every named pattern and upper-case number."""
  for folder in FOLDERS:
    for path in sorted((ROOT / folder).glob("*.py")):
      source = path.read_text(encoding="utf-8")
      for node in ast.parse(source).body:
        if not isinstance(node, ast.Assign) or not isinstance(node.targets[0], ast.Name):
          continue
        name, text = node.targets[0].id, ast.get_source_segment(source, node.value) or ""
        number = isinstance(node.value, ast.Constant) and type(node.value.value) in (int, float)
        kind = "pattern" if text.startswith("re.compile") else "threshold" if number and name.isupper() else ""
        if kind:
          yield str(path.relative_to(ROOT)), node.lineno, kind, name, " ".join(text.split())[:120]


if __name__ == "__main__":
  print("file\tline\tkind\tname\tdefinition")
  for row in listed():
    print("\t".join(map(str, row)))
