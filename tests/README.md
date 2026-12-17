# Tests

They run the real `serve.py` and the real OpenAI client against a fake model
server, with a real shell and real task-side scripts. No paid model or key;
the scenarios use loopback HTTP/WebSocket servers.

```bash
python3 tests/run_all.py            # all suites serially; exits nonzero on a failure
python3 tests/run_scenarios.py      # 506 scripted checks of the whole loop, MCP and the completion audit included
python3 tests/test_checks.py        # checks.py on small generated files
python3 tests/test_intake.py        # intake.py (needs pypdf, python-docx, openpyxl for some cases)
python3 tests/test_tool_broker.py   # adversarial discovery, evidence, JSON and mutation outcomes
python3 tests/test_context.py       # archival, compaction, images and request admission
python3 tests/test_correctness.py   # evidence versions, snapshots, reviewer and final claims
python3 tests/test_gateway_budget.py
python3 tests/test_source_coverage.py
python3 tests/test_interrupted_final.py # cancellation, stream fragments and truthful final state
python3 tests/test_content_checks.py   # zip members, placeholders, repeated rows, stubs, item coverage; replays run 14
python3 tests/test_prompt.py           # the system and review prompts, the task-folder pattern, reference documents
python3 tests/test_completion_lifecycle.py # unknown checks, source coverage, seeded asks, repair ordering and bounded review
python3 tests/test_run_telemetry.py     # visible replies, truncation, malformed Unicode and logging-independent usage
python3 tests/test_stream_cleanup.py    # both provider APIs: success, failure, deadline and external cancellation
python3 tests/test_snapshot_restore.py  # 4 checks: selective rollback, unchanged inode/ctime, types/links/modes/times, cap admission
```

`run_scenarios.py` needs no environment variables. The first scripted runs were
recorded before the ledger gate and the reviewer's shell guard existed, so it
starts with `LEDGER_REQUIRED` and `REVIEW_BASH_GUARD` off; every later scenario
sets the flags it needs. `PROFILE=production` leaves the harness defaults on
instead (the oldest runs then differ, by design). `GOLDEN_OUT=file.json` writes
every request and answer, to compare two versions of the harness.

The completion audit replaces the separate finish gates. The scenarios of those
gates call `old_gates()` (`AUDIT=0`) and `new_gates()` around themselves, so both
profiles still test them. `scenarios_audit.py` (run by `run_scenarios.py`) tests the
task folder, the start nudge, the audit (no deficits, deficits fixed, deficits
ignored twice, notes sent once, the task's asks), the kept summary with a missing
file named, and the tool-call robustness items. `test_content_checks.py` replays the
checks on the saved run-14 outputs in `../ple/runs/real14-gptoss` when they are
present, and skips those cases otherwise.

Fixtures that isolate folder or format checks explicitly disable requirement
seeding. Separate fixtures require open seeded asks to remain unverified; the
production full-flow fixtures read back their files and record current evidence.
Passing tests do not establish engineering correctness or score improvement.
The pinned Linux runtime also runs offline with networking disabled; host
development dependencies differ, so record the versions with each receipt.

`scenarios_mcp.py` (run by `run_scenarios.py`) puts a fake MCP server behind the session's `http` call and runs the real client over it: handshake order, paged and SSE `tools/list`, small and large catalogs, two servers, a server that fails to start, `mcp_find` and `mcp_call`, and a mutation that times out or overflows after it was sent.
