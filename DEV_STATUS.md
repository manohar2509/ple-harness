# Development status

**17 December follow-up:** local repairs after run 16 address warning-corrupted
check JSON, an oversized ZIP omitted by export, audit acceptance of UNKNOWN/open
requirements, mixed-repair rollback, and reviewer loops. The full historical
inventory covers 62 runs and 802 logs; see
`../review-evidence-2026-12-17/FORENSIC_FINDINGS.md` and section 11 of
`../HARNESS_WORK_LOG_2026-12-17.md`. These changes have no new paid score result.
Run 16 measured the earlier read guard, with mean 0.023974. The current saved
spend estimate is $56.33/$57; no additional paid call is authorized by this review.

Earlier review snapshot: commit `1012ee6943fd2d4fe0048b631eaa20ee56192031`. The
follow-up edits above are committed on top of `84e323a`. This is a reliability-focused
development harness with unresolved task-solving performance, not a validated
competition-ready entry.

## Evidence and models

- Based on Google's `custom-openai` sample at PLE commit
  `5cf736f8b6e6f28eea71cae52de0c3bedaa88fa2`; protocol, dependencies and agent
  stages have since changed.
- The entry declares `google-cloud/gpt-oss-120b`. Confirm the currently supported
  final model before release. Local Qwen, Bedrock gpt-oss, and GLM-5 trials are
  development evidence; GLM-5 trials do not validate a different final model.
- The original 29-task baseline mixed 14 measured cases, 12 image-build failures
  and three not-run tasks. Its mean was 0.007964. The measured subset still had
  11 zeros and a mean of about 0.01650.
- Memo trials improved from zero to 0.201923 with gpt-oss and 0.259615 with GLM-5,
  using a gpt-oss judge. These mostly single-task, bundled comparisons do not
  establish a general improvement or official-judge performance.
- The cross-task A/B comparison scored zero on cooling, wind and specifications
  in both arms; cable scored zero versus 0.022409. Application-image failures
  prevented live MCP quality comparisons. The two run-13 tasks were cancelled
  without a verifier result.
- The workspace's detailed report and evidence are next to this repository:
  `../HARNESS_REAL_RUN_REVIEW.md` and `../review-evidence-2026-12-16/`.

## 2026-12-17: fixes from the run-14 review

`../HARNESS_DEEP_REVIEW_2026-12-17.md` traced run 14 (mean 0.033, five tasks) to
causes in the harness. All of its fixes (D1 to D13) are in. Most have a switch
whose `0` restores the earlier behaviour (README, "From the review of run 14");
the few that have none only take effect with a task folder or fix a plain error
(a final-answer line is removed only when it names the missing file's whole path
and most of the summary stays; an unknown tool's error lists the tools):
- **Task folder (D1).** The folder the instruction names ("You are working in
  `/filesystem/<task>`") is where bash starts and relative paths, outputs, claims
  and checks resolve. Run 14 wrote and checked `/filesystem/output/...` instead.
- **No finish checks before work (D2).** An answer before any tool ran gets a
  short nudge (3 at most), not source pastes.
- **Inventory and reading (D3, D4, D5).** The preflight lists every file by
  folder (a count per folder past its bound); long standards and library folders
  are searched, not demanded as unread; ranking is length-aware and puts the
  documents the task names first; files shown whole count as read and are not
  quoted again (a `task.md` the instruction already holds is not repeated: about
  14,000 characters saved per call on lv-cable); a name that is not a file costs
  no failed read.
- **Content checks (D7).** Zip members against the task's list and count,
  placeholder values, `UNRESOLVED` markers, near-empty reports; notes for repeated
  rows and for "one row per X" tables that miss items a source table lists.
  Replayed on the saved run-14 outputs they flag the lv zip (4 of 5 members
  missing, the schedule nested under `output/`, 32 identical rows, invented
  circuit IDs), the wind placeholders and stub PDF, the division near-empty
  specifications and cooling's 1 of 8 circuits. Runs 9, 12, 13, base29 and abl2A
  show no false alarms. Workbook sheets are named as the workbook names them.
- **Prompt (D8).** Plan, read, search, compute; never invent;
  `UNRESOLVED(...)` until derived; scratch in `/tmp/ple_work/scratch`.
- **One completion audit (D9)** in place of the separate finish gates; at most 3
  rounds, ended by 2 answers in a row with no tool; honest final status.
- **Reviewer (D10), requirement list (D11), tool calls (D12), vision (D13).**
  Reviewer one effort level up with the zip list and audit findings; the list is
  seeded from the task's asks and its open rows are not faults; lenient JSON
  strings and a tool list for an unknown tool; unviewed images named.

**Run 15 (2026-12-17, first run with these fixes):** mean 0.023 (run 14: 0.033); all five
tasks wrote their files to the graded path, but gpt-oss wrote placeholder deliverables on its
first call without reading any project document, and the audit only patched surface faults.
Added `READ_GUARD` (a write before any project document is read is sent back, twice at most;
`READ_GUARD=0` turns it off). Run 16 measured this version: mean 0.023974, cooling
0.033333, memo 0.086538, and the other three tasks zero. The follow-up above
explains delivery and completion failures that the guard did not solve.

The test suites now remove the temporary folders they make (each scenario run
used to leave about 500 behind).

Runs 15 and 16 used the earlier fixes. The subsequent follow-up repairs remain
unmeasured on paid tasks. Correct engineering values and the final model remain
unresolved.

## Implemented safeguards

- Exact task-local archives for projected results and removed history, bounded
  archive storage, transactional compaction, source/version-bound extraction,
  image uncertainty, and next-request token/byte admission.
- Bounded native MCP schemas with complete deferred discovery, exact rich-result
  receipts, strict JSON parsing and same-server observation before explicitly
  retrying an unknown mutation.
- Version-bound requirement evidence, UNKNOWN for incomplete checks, complete
  reviewer snapshots, verified restores, matching incumbent/ledger restoration,
  and invalidation of stale reviews after artifact or answer edits.
- Reviewer shell checks distinguish read-only Python/data from shell writes.
  These heuristic guards and file snapshots cannot undo application changes.

## Verification and its limits

`tests/run_all.py` serializes fourteen suites, including the completion lifecycle,
visible-reply telemetry and stream cleanup regressions. Host default and
production profiles exercise 506 scripted scenarios plus focused suites. The
follow-up validation receipt in `../review-evidence-2026-12-17/` records final
results, source hashes, runtime versions and any skipped cases. Fake models
establish control-flow properties; they do not establish engineering quality or
real MCP success.

The final frozen-source pinned-runtime pass is **14/14 suites**, including 505
available scenarios and 20 lifecycle regressions, with networking disabled and
read-only source. The host production profile passed 506 scenarios and all
fourteen suites. Optional external fixtures account for the count differences;
the receipt lists skipped cases and earlier corrected failures.

The declared entry passed `kit validate`; its pinned Python 3.12 runtime built
and imported with networking disabled and a read-only filesystem under the
competition CPU/memory limits. This is not a completed `kit check` or a new paid
benchmark run.

No paid inference was started by this review. The local spend estimate is about
$56.33 against the current $57 development ceiling (`spend.py`). Unknown prices and interrupted
runs make that an estimate, not a billing guarantee. Reconcile costs and build
readiness before another paid run.

## Remaining work

1. Prebuild and start the selected task images; distinguish infrastructure,
   usable-output, verifier and solver outcomes.
2. Add generic execution receipts for requested runnable deliverables, schema
   and numeric validation, and complete entity/file/action coverage.
3. Connect governing criteria and computed evidence to explicit decisions;
   generate repeated numerical content from one canonical result and verify all
   surviving sections after repair.
4. Measure reviewer/recovery progress, compaction fidelity and live MCP readback.
   A smaller prompt or longer run is not itself a quality improvement.
5. Run matched heterogeneous evaluations at fixed model, judge, task revision,
   effort and budget; expand to all development tasks and another model family.
6. Run full current `kit check`, regenerate matching artifacts through the
   evaluator, and validate the exact final tree. The current artifact structure
   is accepted, but 28/29 task directories are missing, the historical recorded
   task claimed zero, and the harness has changed since export.
7. Verify the live competition deadline, model list, submission and Writeup
   requirements. Historical saved deadline/model lists are not authoritative.

The live competition guide and local fair-play rules govern release. Keep grader,
reference and prior-artifact analysis outside runtime; add no task-ID branches or
expected answers. Do not present the entry as fully evaluated until the evidence
above exists.
