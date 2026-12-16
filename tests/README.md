# Tests

They run the real `serve.py` and the real OpenAI client against a fake model
server, with a real shell and real task-side scripts. No paid model or key;
the scenarios use loopback HTTP/WebSocket servers.

```bash
python3 tests/run_all.py            # all suites serially; exits nonzero on a failure
python3 tests/run_scenarios.py      # 467 scripted checks of the whole loop, MCP included
python3 tests/test_checks.py        # checks.py on small generated files
python3 tests/test_intake.py        # intake.py (needs pypdf, python-docx, openpyxl for some cases)
python3 tests/test_tool_broker.py   # adversarial discovery, evidence, JSON and mutation outcomes
python3 tests/test_context.py       # archival, compaction, images and request admission
python3 tests/test_correctness.py   # evidence versions, snapshots, reviewer and final claims
python3 tests/test_gateway_budget.py
python3 tests/test_source_coverage.py
python3 tests/test_interrupted_final.py # cancellation, stream fragments and truthful final state
```

`run_scenarios.py` needs no environment variables. The first scripted runs were
recorded before the ledger gate and the reviewer's shell guard existed, so it
starts with `LEDGER_REQUIRED` and `REVIEW_BASH_GUARD` off; every later scenario
sets the flags it needs. `PROFILE=production` leaves the harness defaults on
instead (the oldest runs then differ, by design). `GOLDEN_OUT=file.json` writes
every request and answer, to compare two versions of the harness.

`scenarios_mcp.py` (run by `run_scenarios.py`) puts a fake MCP server behind the session's `http` call and runs the real client over it: handshake order, paged and SSE `tools/list`, small and large catalogs, two servers, a server that fails to start, `mcp_find` and `mcp_call`, and a mutation that times out or overflows after it was sent.
