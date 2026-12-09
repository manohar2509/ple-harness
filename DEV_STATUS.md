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

Only `wind-diaphragm-shear` has been run; the remaining 28 dev tasks have no
artifacts yet. Two runs scored **0.000**: `custom-openai-20261209-210842`
(397 seconds) and `custom-openai-20261209-212503` (155 seconds). The latest
trajectory shows Qwen guessed template names instead of reading the requested
`task.md`, created placeholder output files, and stopped. The evaluator's runs
and trajectories are under `ple/runs/` using those run IDs.

The first trajectory showed Qwen copying template files without renaming them,
then ending with a code plan; the second showed it guessing template filenames,
then ending with another plan. The 8k context fixed the earlier 4k
prompt-capacity bottleneck but did not by itself improve the score. `serve.py`
now pre-reads and inventories the task folder when the task explicitly says to
read `task.md` first, catches incomplete final plans, and rejects obvious
placeholder and invalid binary writes. These changes still need a fresh task
evaluation.

## Before calling the entry submission-ready

1. Commit the current `serve.py` safeguards and status note on `working`.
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
