"""Run suites serially: task-side fixtures share /tmp/ple_work paths."""

import os
import re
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
          "test_tool_broker.py", "test_correctness.py", "test_gateway_budget.py", "test_source_scope.py",
          "test_interrupted_final.py", "test_content_checks.py", "test_prompt.py",
          "test_run_telemetry.py", "test_stream_cleanup.py", "test_completion_lifecycle.py", "test_visible_transcript.py", "test_improvements.py", "test_compaction_retries.py", "test_asks.py", "test_profiles.py", "test_slow_runs.py", "test_review.py", "test_limits.py",
          "test_solids.py", "test_clauses.py", "test_improve.py", "test_faults.py", "test_readers.py",
          "test_formats.py", "test_recheck.py", "test_verdicts.py", "test_basis.py", "test_packages.py", "test_patterns.py", "test_token_budget.py", "test_general_fixes.py", "test_bad_request.py", "test_stage_crash.py", "test_manifest_base.py", "test_coverage_rounds.py", "test_malformed.py", "test_final_answer.py", "test_mcp_sessions.py", "test_image_memory.py", "test_touched_speed.py", "test_import_clean.py", "test_classify.py", "test_call_labels.py", "test_reading_choices.py", "test_mcp_apps.py", "test_outages.py", "test_context_mcp.py", "test_false_faults.py", "test_reader_gaps.py", "test_paraphrases.py", "test_protocol.py", "test_health.py", "test_review_round2.py", "test_round2_loop.py", "test_round2_mcp.py", "test_round2_checks.py",
          "test_round2_reading.py", "test_round2_prompt.py", "test_round2_deploy.py", "test_round2_gaps.py", "test_third_round.py", "test_offline_cards.py", "test_card_gaps.py"]
failures, skipped = [], 0
# two runs would write over each other's files in /tmp/ple_work, and neither result would mean anything
lock = open(os.path.join(tempfile.gettempdir(), "ple_suites.lock"), "w")  # noqa: SIM115 - held for the whole run
try:
  import fcntl
  fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
except ImportError:
  pass
except OSError:
  shutil.rmtree(scratch, ignore_errors=True)
  raise SystemExit("another run of these suites is going on; wait for it to end")
# the suites write to /tmp/ple_work: what a run left there is set aside and put back
WORK, KEPT = Path("/tmp/ple_work"), Path(scratch + "_kept")
if WORK.exists() or WORK.is_symlink():
  shutil.move(str(WORK), str(KEPT))
try:
  for name in suites:
    print(f"Running {name}", flush=True)
    result = subprocess.run([sys.executable, str(root / "tests" / name)], cwd=root, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    sys.stdout.buffer.write(result.stdout)
    sys.stdout.flush()
    skipped += sum(int(a or b) for a, b in re.findall(rb"\bskipped=(\d+)|(?m:^SKIPPED (\d+))", result.stdout))
    if result.returncode:
      failures.append(name)
finally:
  shutil.rmtree(scratch, ignore_errors=True)
  if KEPT.exists() or KEPT.is_symlink():
    shutil.rmtree(WORK, ignore_errors=True)
    shutil.move(str(KEPT), str(WORK))
print(f"{len(suites) - len(failures)}/{len(suites)} suites passed, {skipped} tests skipped", flush=True)
if failures:
  print("Failed suites: " + ", ".join(failures), flush=True)
raise SystemExit(bool(failures))
