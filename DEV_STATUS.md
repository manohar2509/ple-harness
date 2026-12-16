# Development status

Review snapshot: commit `1012ee6943fd2d4fe0048b631eaa20ee56192031` and the
subsequent reviewer-guard/finalization fixes. This remains a reliability-focused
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

`tests/run_all.py` serializes nine suites. Both the default fixture profile and
`PROFILE=production` pass the 467 scripted scenarios and focused adversarial
tests in the review snapshot. The final validation receipt records exact source
hashes and any subsequent finalization tests. Fake models establish control-flow
properties; they do not establish engineering quality or real MCP success.

The declared entry passed `kit validate`; its pinned Python 3.12 runtime built
and imported with networking disabled and a read-only filesystem under the
competition CPU/memory limits. This is not a completed `kit check` or a new paid
benchmark run.

No paid inference was started by this review. The local spend estimate was about
$53.38 against the current $57 development ceiling. Unknown prices and interrupted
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
