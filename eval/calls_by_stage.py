"""Sums the model calls of one or more harness logs by the purpose of each call.

usage: python3 eval/calls_by_stage.py LOG [LOG ...]

Reads the lines "harness: call 92 worker: prompt 23019, cached 0 (0%), out 1302, ..., 7.4s" that a run writes.
It counts what the endpoint reported; a call that was cut off and reported nothing is not in the sums.
"""

import collections
import re
import sys

CALL = re.compile(r"call \d+ ([\w-]+): prompt (\d+), cached (\d+) .*?out (\d+).*?, ([\d.]+)s")


def summed(lines):
  """{purpose: [calls, prompt, cached, out, seconds]} of the log lines."""
  held = collections.defaultdict(lambda: [0, 0, 0, 0, 0.0])
  for line in lines:
    m = CALL.search(line)
    if m:
      row = held[m[1]]
      for i, add in enumerate((1, int(m[2]), int(m[3]), int(m[4]), float(m[5]))):
        row[i] += add
  return dict(held)


def main(paths):
  lines = []
  for path in paths:
    with open(path, encoding="utf-8", errors="replace") as f:
      lines += f.readlines()
  held = summed(lines)
  if not held:
    print("no call lines found")
    return 1
  total = sum(r[1] + r[3] for r in held.values())
  print(f"{'purpose':<12}{'calls':>7}{'prompt':>12}{'cached':>12}{'out':>10}{'minutes':>9}{'share':>7}")
  for name, (calls, prompt, cached, out, seconds) in sorted(held.items(), key=lambda kv: -(kv[1][1] + kv[1][3])):
    print(f"{name:<12}{calls:>7}{prompt:>12}{cached:>12}{out:>10}{seconds / 60:>9.1f}{(prompt + out) / total:>7.0%}")
  return 0


if __name__ == "__main__":
  sys.exit(main(sys.argv[1:]) if sys.argv[1:] else print(__doc__) or 2)
