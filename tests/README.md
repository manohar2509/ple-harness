# Tests

They run the real harness (`harness.Agent`) and the real OpenAI client against a
fake model server, with a real shell and real task-side scripts; `test_protocol.py`
runs the evaluator's protocol through `serve_forever`. No paid model or key;
the scenarios use loopback HTTP/WebSocket servers.

```bash
python3 tests/run_all.py                    # all suites serially; exits nonzero on a failure
python3 tests/run_scenarios.py              # scripted runs of the whole loop (with scenarios_extra, _mcp and _finish)
python3 tests/test_checks.py                # checks.py on small generated files
python3 tests/test_content_checks.py        # zip members, placeholders, repeated rows, stubs, item coverage
python3 tests/test_intake.py                # intake.py (needs pypdf, python-docx, openpyxl for some cases)
python3 tests/test_source_scope.py          # project-folder hints in the scan's key documents
python3 tests/test_prompt.py                # the system prompt, the task-folder pattern, reference documents, the inventory
python3 tests/test_correctness.py           # the finish check, the checklist, claimed files and the closing answer
python3 tests/test_completion_lifecycle.py  # the loop's exits: time, model failures, bad arguments, compaction, empty replies
python3 tests/test_tool_broker.py           # MCP discovery, direct tools, evidence, JSON and mutation outcomes
python3 tests/test_context.py               # archival, compaction, images and request admission
python3 tests/test_compaction_retries.py    # compaction during retries and request-size recovery
python3 tests/test_gateway_budget.py        # request byte budget and the closing summary
python3 tests/test_interrupted_final.py     # cancellation, stream fragments and a truthful final state
python3 tests/test_run_telemetry.py         # visible replies, truncation and usage events
python3 tests/test_stream_cleanup.py        # both provider APIs: success, failure, deadline and external cancellation
python3 tests/test_visible_transcript.py    # the diagnostic transcript
python3 tests/test_improvements.py          # argument repair, cache marks, tool-free retries, parallel reads, workbook and intake text
python3 tests/test_asks.py                  # the task's requests, listed at the start and checked at the first finish
python3 tests/test_profiles.py              # each model's window, compaction point and effort; the declared model
python3 tests/test_slow_runs.py             # long runs: waits, time limits and repeated failures
python3 tests/test_review.py                # the reviewer: when it runs, what it is shown, what goes back
python3 tests/test_limits.py                # the limits check: the worker's checker, run on the delivered files
python3 tests/test_recheck.py               # the independent check: the second agent, its report and what it may not change
python3 tests/test_verdicts.py              # the list of limits that it settles, and what code reads from its table
python3 tests/test_improve.py               # the improvement round and the choice between two versions
python3 tests/test_basis.py                 # the register first: the worker's early list, its check, whole-line reads
python3 tests/test_clauses.py               # the requirements list, and the register compared with it
python3 tests/test_solids.py                # the contact test for solids that touch or overlap
python3 tests/test_readers.py               # the file reader: tables, workbooks, drawings, building models
python3 tests/test_formats.py               # the file reader on small files of many other kinds
python3 tests/test_faults.py                # small runtime faults: refused requests, streamed parts, failed calls, the last answer
python3 tests/test_packages.py              # every package the entry imports is one that requirements.txt installs
python3 tests/test_patterns.py              # no regular expression of the entry, or of its scripts, runs for ever on a long word
python3 tests/test_token_budget.py          # a run that never stops ends under the contest's 100 million tokens, with an answer
```

`run_scenarios.py` needs no environment variables. Scripted runs answer within a
second and mostly before any tool, so it runs them with the start note and the
early-finish round off (`finish_set()`); the finish check itself runs as in
production. `scenarios_finish.py` turns the start note and the early-finish round
on where it tests them, and also covers the checklist, template blanks, claimed
files, the closing answer, the deadline, parallel reads, the reviewer and the
limits check (both off in the other scenarios). `scenarios_mcp.py`
puts a fake MCP server behind the session's `http` call and runs the real client
over it: handshake order, paged and SSE `tools/list`, small and large catalogs,
two servers, a server that fails to start, `mcp_find` and `mcp_call`, and a
mutation that times out after it was sent. `GOLDEN_OUT=file.json` writes every
request and answer, to compare two versions of the harness.

`test_content_checks.py` replays the checks on saved run outputs in
`../ple/runs/real14-gptoss` when they are present, and skips those cases otherwise.

Passing tests do not establish engineering correctness or a score improvement.

Also in `tests/`, each described by its first lines: `fake_mcp.py`, `scenarios_extra.py`, `scenarios_more.py`, `test_bad_request.py`, `test_call_labels.py`, `test_classify.py`, `test_context_mcp.py`, `test_coverage_rounds.py`, `test_false_faults.py`, `test_final_answer.py`, `test_general_fixes.py`, `test_image_memory.py`, `test_import_clean.py`, `test_malformed.py`, `test_manifest_base.py`, `test_mcp_apps.py`, `test_mcp_sessions.py`, `test_outages.py`, `test_paraphrases.py`, `test_protocol.py`, `test_reader_gaps.py`, `test_reading_choices.py`, `test_stage_crash.py`, `test_touched_speed.py`.
