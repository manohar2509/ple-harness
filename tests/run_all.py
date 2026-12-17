"""Run suites serially: task-side fixtures share /tmp/ple_work paths."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

root = Path(__file__).resolve().parents[1]
env = dict(os.environ)
env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")
# the suites' temporary folders go in one folder, removed when the run ends
scratch = tempfile.mkdtemp(prefix="ple_suites_")
env["TMPDIR"] = scratch
suites = ["run_scenarios.py", "test_checks.py", "test_intake.py", "test_context.py",
          "test_tool_broker.py", "test_correctness.py", "test_gateway_budget.py", "test_source_coverage.py",
          "test_interrupted_final.py", "test_content_checks.py", "test_prompt.py",
          "test_run_telemetry.py", "test_stream_cleanup.py", "test_completion_lifecycle.py", "test_snapshot_restore.py", "test_visible_transcript.py"]
failures = []
try:
  for name in suites:
    print(f"Running {name}", flush=True)
    result = subprocess.run([sys.executable, str(root / "tests" / name)], cwd=root, env=env)
    if result.returncode:
      failures.append(name)
finally:
  shutil.rmtree(scratch, ignore_errors=True)
print(f"{len(suites) - len(failures)}/{len(suites)} suites passed", flush=True)
if failures:
  print("Failed suites: " + ", ".join(failures), flush=True)
raise SystemExit(bool(failures))
