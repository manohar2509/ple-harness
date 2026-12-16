# Development status

Last updated: 2026-12-16. Active development branch: `working`.

## Repo and upstream

- Standalone harness repo, based on Google's `google-research/ple` `custom-openai`
  sample at PLE commit `5cf736f8b6e6f28eea71cae52de0c3bedaa88fa2`. `taskbridge.py`
  and `requirements.txt` match it; the rest is reworked (see `README.md`).
- `submission.yaml` declares the placeholder `google-cloud/gpt-oss-120b`. The final
  model is not chosen.

## Models used in development

- Qwen3.6-35B over an SSH tunnel (free, slow, 32k context): `local/submission.qwen.yaml`.
- gpt-oss-120b on AWS Bedrock: `local/submission.bedrock.yaml`. Paid runs go through
  `spend.py` with a $50 ceiling. The Google key is not used.
- `DOCKER_DEFAULT_PLATFORM=linux/amd64` is needed on this Mac. Only 5 task images are built.

## Verification

- `python3 tests/run_scenarios.py` (406 scenarios), `tests/test_checks.py` and
  `tests/test_intake.py` pass. They use a fake model and a fake task protocol.
- Nothing has run on a real frontier model. No canary (a matched run on one) has
  been approved, so there is no score or cost comparison with the original harness.
- `artifacts/` was last regenerated on 2026-12-09 and is stale.

## Not done

- A typed facts store extending the requirement ledger.
- Claude cache breakpoints, compaction-threshold and effort tuning (need a real endpoint).
- Release steps: choose the final `google-cloud/<id>`, regenerate `artifacts/`, remove
  the planning notes, set the AWS budget alert.

## Competition deadline and deliverables

Checked on 2026-12-09: the Kaggle page showed the competition closing in about
one month. Kaggle-derived listings give the final cutoff as 2027-01-05 23:59
UTC (2027-01-06 05:29 in India Standard Time). Recheck the
[live Kaggle page](https://www.kaggle.com/competitions/physical-engineerings-last-exam)
before planning a final upload because Kaggle's displayed deadline is the
authority.

The final entry is a Kaggle Writeup (up to 2,000 words) and a public GitHub
commit linked under Project Links. Include that commit's 40-character SHA at
the top of the Writeup. The Writeup needs all five rubric areas, a cover image,
and three figures: architecture, score versus cost, and dev-task failure
breakdown. The repo needs the competition `google-cloud/<id>` model config,
harness server, Apache-2.0 or MIT license, and unpacked dev artifacts. Keep
score, judge/model, runtime, token/cost records and run IDs for the cross-model
and scaling analysis.

## Before calling the entry submission-ready

1. Run a canary on a real frontier model (not yet approved). The old Qwen 14B setup
   scored 0 on three single-task trials in December; the harness has changed a lot since.
2. Re-run `wind-diaphragm-shear`; inspect the grade and trajectory, not just the
   harness check. Keep improving the harness until it creates substantive,
   valid deliverables.
3. Run the full 29-task dev set with the intended judge, record scores and
   costs, and validate `artifacts/` with `kit artifacts`.
4. Test a second model family and retain run IDs, judge model, scores, runtime,
   and token/cost data for the Kaggle Writeup.
5. Select one of the currently supported `google-cloud/<id>` models in the
   submission config and run final `kit check` and `kit artifacts` against the
   same committed harness/artifact tree.
6. Complete the Kaggle Writeup (max 2,000 words) and required figures before
   submitting. Confirm the live Kaggle deadline and requirements at that time.

Do not describe this repo as fully evaluated or submission-ready until these
steps are complete.
