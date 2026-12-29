"""Sums the per-call, per-tool, and estimated USD lines of a run log.

Usage: python3 local/turn_summary.py path/to/custom-openai.txt [model_hint]
"""
import re
import sys
from collections import defaultdict

RATES = {
    "gemini-4-hydrogen": (1.50, 0.075, 7.50),
    "gpt-oss": (0.15, 0.04, 0.60),
    "gemma-4": (0.10, 0.02, 0.40),
    "glm-5": (1.00, 1.00, 3.20),
    "claude-haiku": (1.00, 0.10, 5.00),
    "claude-sonnet": (3.00, 0.30, 15.00),
    "claude-opus": (5.00, 0.50, 25.00),
}
hint = (sys.argv[2] if len(sys.argv) > 2 else "").lower()
rate = next((r for k, r in RATES.items() if k in hint), None)

calls = defaultdict(lambda: defaultdict(float))
tools = defaultdict(lambda: [0, 0.0, 0])
failed = []  # optional stages and loop passes that raised: each is a bug to read
for line in open(sys.argv[1], errors="replace"):
  if re.search(r"stage \w+ failed: |internal error \(\d+\): ", line):
    failed.append(line.strip()[:200])
  m = re.search(r"call \d+ (\w+): prompt (\d+), cached (\d+).*?, out (\d+), effort (\S+), finish (\S+), ([\d.]+)s", line)
  if m:
    who = m.group(1)
    for key, val in zip(("n", "prompt", "cached", "out", "seconds"),
                        (1, int(m.group(2)), int(m.group(3)), int(m.group(4)), float(m.group(7)))):
      calls[who][key] += val
    continue
  m = re.search(r"tool (\w+): ([\d.]+)s, (ok|error|failed[^,]*|timed out)", line)
  if m:
    row = tools[m.group(1)]
    row[0] += 1
    row[1] += float(m.group(2))
    row[2] += m.group(3) != "ok"
for who, c in calls.items():
  share = 100 * c["cached"] / c["prompt"] if c["prompt"] else 0
  usd = ""
  if rate:
    fresh = max(c["prompt"] - c["cached"], 0)
    est = (fresh * rate[0] + c["cached"] * rate[1] + c["out"] * rate[2]) / 1e6
    usd = f"  ~${est:.4f}"
  print(f"{who:8} {int(c['n']):4} calls  prompt {int(c['prompt']):9}  cached {int(c['cached']):9} ({share:.0f}%)  out {int(c['out']):7}  {c['seconds']:.0f}s{usd}")
for name, (n, secs, errs) in sorted(tools.items()):
  print(f"tool {name:18} {n:4} calls  {secs:7.1f}s  {errs} error(s)")
print(f"stage failures: {len(failed)}")
for line in failed[:20]:
  print("  " + line)
