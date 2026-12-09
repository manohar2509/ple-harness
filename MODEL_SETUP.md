# Model setup and local runs

This repository uses two model configurations:

- `main` is the competition-facing configuration and uses the sponsored
  `google-cloud/gpt-oss-120b` model.
- `working` is for local development with Ollama and
  `qwen2.5-coder:14b`.

Use `working` for local Qwen runs. The evaluator supplies the sponsored model
endpoint and key for competition execution; do not commit a local API key.

## 1. Download the local model

Install and open [Ollama](https://ollama.com/download), then pull the model:

```bash
ollama pull qwen2.5-coder:14b
ollama list
```

## 2. Let Docker reach Ollama on the Mac

The PLE harness runs in Docker. Ollama must listen beyond the Mac loopback
interface for the container to reach it.

For the Ollama macOS app, set the host and restart the app:

```bash
launchctl setenv OLLAMA_HOST "0.0.0.0:11434"
```

Quit Ollama completely, then open it again. Alternatively, if you run Ollama
from the terminal, quit the macOS app first and run this in a dedicated
terminal tab:

```bash
OLLAMA_HOST=0.0.0.0:11434 ollama serve
```

Keep Ollama running while checking or evaluating. Verify its API from another
terminal:

```bash
curl http://localhost:11434/v1/models
```

The response should list `qwen2.5-coder:14b`.

## 3. Select the local development branch

In the harness repository:

```bash
cd /path/to/ple-hackathon/ple-harness
git switch working
```

On `working`, `submission.yaml` selects
`openai-compatible/qwen2.5-coder:14b`. Keep the competition-facing
`google-cloud/*` setting on `main` for official submissions.

## 4. Check the harness and run a task

In a separate terminal, enter the PLE kit checkout (the `ple` directory next
to `ple-harness`):

```bash
cd /path/to/ple-hackathon/ple
```

Run the kit check, then the first deterministic single-task evaluation:

```bash
MODEL_API_KEY=local uv run python -m kit check ../ple-harness \
  --model-base-url http://localhost:11434/v1

MODEL_API_KEY=local uv run python eval/run.py ../ple-harness \
  --model-base-url http://localhost:11434/v1 \
  --tasks wind-diaphragm-shear
```

`MODEL_API_KEY=local` is a placeholder for the local Ollama endpoint; it is
not a real credential. The model base URL passed to the kit is the Mac-side
Ollama URL. The kit handles routing between its containers and the host.

After a run, inspect `ple/runs/<run-id>/attempt1/jobs/dev/` for each task's
`verifier/grade.json`, `verifier/test-stdout.txt`, and `agent/trajectory.json`.
The `artifacts/` directory in the harness repo is what will eventually be
committed for the dev set; validate it with `uv run python -m kit artifacts
../ple-harness` from the PLE checkout.

## Local and official configurations

| Use | Branch/configuration | Model setting |
|---|---|---|
| Local development | `working` | `openai-compatible/qwen2.5-coder:14b`, Ollama at `http://localhost:11434/v1` |
| Competition submission | `main` | `google-cloud/gpt-oss-120b`; the evaluator supplies its model endpoint and key |

Before submitting, generate and validate the required dev artifacts, switch
`main` to the chosen official model, and run both kit checks described in
[`COMPETITION_BRIEF.md`](COMPETITION_BRIEF.md).
