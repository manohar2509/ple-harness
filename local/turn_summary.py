"""Sums the per-call and per-tool log lines of a run's serve.log.

Usage: python3 local/turn_summary.py path/to/serve.log
"""
import re
import sys
from collections import defaultdict

calls = defaultdict(lambda: defaultdict(float))
tools = defaultdict(lambda: [0, 0.0, 0])
for line in open(sys.argv[1], errors="replace"):
  m = re.search(r"call \d+ (\w+): prompt (\d+), cached (\d+).*?, out (\d+), effort (\S+), finish (\S+), ([\d.]+)s", line)
  if m:
    who = m.group(1)
    for key, val in zip(("n", "prompt", "cached", "out", "seconds"),
                        (1, int(m.group(2)), int(m.group(3)), int(m.group(4)), float(m.group(7)))):
      calls[who][key] += val
    continue
  m = re.search(r"tool (\w+): ([\d.]+)s, (ok|error)", line)
  if m:
    row = tools[m.group(1)]
    row[0] += 1
    row[1] += float(m.group(2))
    row[2] += m.group(3) == "error"
for who, c in calls.items():
  share = 100 * c["cached"] / c["prompt"] if c["prompt"] else 0
  print(f"{who:8} {int(c['n']):4} calls  prompt {int(c['prompt']):9}  cached {int(c['cached']):9} ({share:.0f}%)  out {int(c['out']):7}  {c['seconds']:.0f}s")
for name, (n, secs, errs) in sorted(tools.items()):
  print(f"tool {name:18} {n:4} calls  {secs:7.1f}s  {errs} error(s)")
