"""Run suites serially: task-side fixtures share /tmp/ple_work paths."""

import os
from pathlib import Path
import subprocess
import sys

root = Path(__file__).resolve().parents[1]
env = dict(os.environ)
env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")
suites = ["run_scenarios.py", "test_checks.py", "test_intake.py", "test_context.py",
          "test_tool_broker.py", "test_correctness.py", "test_gateway_budget.py", "test_source_coverage.py",
          "test_interrupted_final.py", "test_content_checks.py", "test_prompt.py"]
failures = []
for name in suites:
  print(f"Running {name}", flush=True)
  result = subprocess.run([sys.executable, str(root / "tests" / name)], cwd=root, env=env)
  if result.returncode:
    failures.append(name)
print(f"{len(suites) - len(failures)}/{len(suites)} suites passed", flush=True)
if failures:
  print("Failed suites: " + ", ".join(failures), flush=True)
raise SystemExit(bool(failures))
