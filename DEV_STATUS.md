# Development status

Last verified: 2026-12-09. Active development branch: `working`.

## Repo and upstream

- This repository is a standalone harness repo, based on Google's
  `google-research/ple/sample_submissions/custom-openai` at PLE commit
  `5cf736f8b6e6f28eea71cae52de0c3bedaa88fa2` (2026-11-23).
- `taskbridge.py` and `requirements.txt` match that upstream sample. `serve.py`
  retains the sample's WebSocket agent loop, streaming, MCP discovery, context
  compaction, retries, and deadline handling, with local Qwen support and task
  completion safeguards added here.
- The competition-facing `main` config uses a Google-sponsored model;
  `working` uses local Ollama Qwen and is for development only.

## Verified setup

- Docker Desktop: running; kit check built the 115 MiB server image.
- Ollama: `qwen2.5-coder:14b` is available at `http://localhost:11434/v1`.
- Ollama context: 8,192 tokens, one parallel request (confirmed with `ollama
  ps` after restarting the Ollama service).
- Harbor 0.20.0 is installed. Add uv's tool directory to PATH in the shell
  before `eval/run.py`: `export PATH="$(uv tool dir --bin):$PATH"`.
- `kit check` passes config, build, model response, WebSocket smoke test, and
  MCP handshake. It correctly warns that Qwen is local-only, so this config is
  not ready for competition submission.

## Evaluation status

Only `wind-diaphragm-shear` has been run; the committed `artifacts/` has one
task at **0.000**, and the remaining 28 dev tasks are missing. Its manifest
references an earlier harness commit, so it is stale for the current branch.
Three runs scored **0.000**: `custom-openai-20261209-210842`
(397 seconds), `custom-openai-20261209-212503` (155 seconds), and
`custom-openai-20261209-213143` (328 seconds). The evaluator's runs and
trajectories are under `ple/runs/` using those run IDs.

The first trajectory showed Qwen copying template files without renaming them;
the second showed it guessing template filenames. The third run verified the
preflight: the harness read `task.md` and listed the actual files. Qwen then
copied the templates, guessed nonexistent `scripts/generate_*.py` paths, and
left the substantive calculations and required files unfinished while its
final message claimed they were complete. The 8k context and preflight improved
the setup and task discovery, but the Qwen run still produced no gradable
engineering result. The current safeguards catch obvious placeholder and
binary writes, incomplete final plans, and incorrect MCP tool-name outputs;
none of these runs scored above zero.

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

1. Replace or augment the local Qwen setup with a stronger tool-using model for
   development. The current Qwen 14B has scored 0 on three single-task trials.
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
