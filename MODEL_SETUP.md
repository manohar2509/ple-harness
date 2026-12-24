# Model setup and local runs

> The Ollama sections below (qwen2.5-coder:14b, 8k context) are the original setup and are no longer used for development; see `local/submission.*.yaml` for the current Qwen and Bedrock configs.

This repository uses two checked-in model configurations:

- `main` is the competition-facing configuration and uses the sponsored
  `google-cloud/gpt-oss-120b` model.
- `working` is for local development: Qwen3.6-35B (`local/submission.qwen.yaml`) or
  gpt-oss-120b on Bedrock (`local/submission.bedrock.yaml`).

Use `working` for local runs. `main` is configured for the sponsored model
selected for competition. The evaluator supplies the sponsored model endpoint
and key for competition execution; do not commit a local API key.

## Prerequisites

- Docker Desktop is running. For this benchmark, allocate at least 6 CPUs,
  16.25 GB memory, and enough disk space for task and world images.
- `uv` is installed. In the PLE checkout, install the required Harbor version:
  `uv tool install harbor==0.20.0 --with websockets`. Make sure uv's tool
  executables are on `PATH` in the same shell before running `eval/run.py`:
  `export PATH="$(uv tool dir --bin):$PATH"`. To persist this for zsh, add
  that export line to `~/.zshrc`, then run `source ~/.zshrc`.
- Ollama is installed for the local Qwen path below. Other paths need access to
  the corresponding provider or model server.
- For gated task data, Hugging Face access is required; see the dataset section
  below. If `HF_TOKEN` is stored in `~/.zshrc`, load it in the shell with
  `source ~/.zshrc`.
- On a Mac with Apple silicon, the first run after Docker's images were deleted can stop
  before the task starts: "image with reference harbor-prebuilt:... was found but does not
  provide the specified platform (linux/amd64)". Harbor builds its network helper for the
  Mac's own processor, while the kit runs everything as `linux/amd64`. Build the helper once
  for both, with the tag from the message, then run again:

  ```bash
  docker buildx build --platform linux/amd64,linux/arm64 --load -t "<tag from the message>" "$(uv tool dir)"/harbor/lib/python3*/site-packages/harbor/environments/docker/harbor-docker-egress-control-sidecar
  ```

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
launchctl setenv OLLAMA_CONTEXT_LENGTH "8192"
launchctl setenv OLLAMA_NUM_PARALLEL "1"
```

The default Ollama context on this Mac was 4,096 tokens, while the task prompt
alone used about 3,569 tokens. That left too little room to inspect files or
work through deliverables. The 8,192-token setting is a measured, moderate
increase; keep parallel requests at one to limit memory use. Quit Ollama
completely, then open it again to apply these settings. Confirm the loaded
context with `ollama ps` while the model is running. Alternatively, if you run
Ollama from the terminal, quit the macOS app first and run this in a dedicated
terminal tab:

```bash
OLLAMA_HOST=0.0.0.0:11434 OLLAMA_CONTEXT_LENGTH=8192 OLLAMA_NUM_PARALLEL=1 ollama serve
```

Ollama does not provide built-in API authentication. Binding to `0.0.0.0`
makes the endpoint reachable to other devices on networks that can reach this
Mac. Use this only on a trusted network and stop the server when local testing
is done; for a protected endpoint, follow the PLE
[local-model auth-gate setup](https://github.com/google-research/ple/tree/main/sample_submissions/local-model).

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
`openai-compatible/qwen2.5-coder:14b` and a placeholder
`model_base_url: https://llm.example.org/v1` because the kit requires a public
HTTPS URL in the config. The `--model-base-url` flag replaces that placeholder
for local test commands. Keep the competition-facing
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

## Model choices and credentials

PLE has four practical model paths. Provider model IDs and prices can change;
check the provider account and the PLE model list before changing configuration.

### Local models you run yourself

Ollama is the current choice on `working`. Other OpenAI-compatible serving
options include vLLM, SGLang, and llama.cpp. The server must support OpenAI Chat
Completions and tool calling in both streamed and non-streamed responses.
Configure `model_api` as `openai-compatible/<exact-model-name>`; the suffix
must match a name reported by the endpoint's `/v1/models` API. For a server on
this Mac, pass its base URL with `--model-base-url` when running the kit. The
local example uses `MODEL_API_KEY=local`; for servers that require a real key,
store it in your shell environment or an env file outside the entry repository.

Local inference has no model-provider API charge, but requires enough memory,
disk, and compute on the Mac. The 14B Qwen model is the setup documented above;
select another model only after confirming its exact server model name and
tool-call support. Ollama does not require a model API key; this harness still
sends the placeholder `MODEL_API_KEY=local` so the request has the expected
authentication header.

### Personal cloud API keys (local experiments only)

The PLE kit can run models you pay for through these provider IDs:

| `model_api` form | Key variable | Provider endpoint |
|---|---|---|
| `openai/<provider-model-id>` | `OPENAI_API_KEY` | OpenAI API |
| `gemini/<provider-model-id>` | `GEMINI_API_KEY` | Google AI Studio OpenAI-compatible endpoint |
| `anthropic/<provider-model-id>` | `ANTHROPIC_API_KEY` | Anthropic Messages API |
| `openai-compatible/<provider-model-id>` plus `model_base_url` | `MODEL_API_KEY` | Any hosted OpenAI-compatible API that supports tool calls |

Use a model ID accepted by your provider account. The current custom-openai
`serve.py` sends OpenAI Chat Completions requests. OpenAI and Gemini's
OpenAI-compatible endpoint fit that interface; direct Anthropic Messages API
does not. To use a personal Anthropic key with this harness, route it through
an OpenAI-compatible proxy that supports tool calls, or use a harness that
calls Anthropic Messages natively. The PLE kit's support for a provider does
not by itself guarantee compatibility with every harness implementation.
Personal provider API usage may incur charges under that provider's account.

For a hosted OpenAI-compatible service, add its public HTTPS endpoint to
`working/submission.yaml` (the key stays outside Git):

```yaml
model_api: openai-compatible/<provider-model-id>
model_base_url: https://<provider-host>/v1
```

For a local or private-network service, retain a valid public HTTPS placeholder
in `model_base_url` and supply `--model-base-url http://<host>:<port>/v1` on
the kit command; that flag overrides the placeholder for the run. A key for
this provider type is passed as `MODEL_API_KEY`.

The key is read from the environment (or an env file outside this repo), never
from `submission.yaml`, `README.md`, or Git. Example for a personal OpenAI API
run from the PLE checkout:

```bash
export OPENAI_API_KEY="<your-key>"
# First change working/submission.yaml to model_api: openai/<provider-model-id>
uv run python -m kit check ../ple-harness
uv run python eval/run.py ../ple-harness --tasks wind-diaphragm-shear
```

Use the matching key variable from the table for Gemini or Anthropic. For a
local server or compatible proxy, use `MODEL_API_KEY` instead.

### Google-sponsored competition models

These are the eleven models currently listed by the PLE kit. In
`submission.yaml`, use the exact `google-cloud/<id>` value:

Print the kit's installed model list from the PLE checkout with
`uv run python -m kit models`.

| `model_api` | Model |
|---|---|
| `google-cloud/gemini-4-argon` | Gemini 4 Argon |
| `google-cloud/gemini-4-carbon` | Gemini 4 Carbon |
| `google-cloud/gemini-4-neon` | Gemini 4 Neon |
| `google-cloud/gemini-4-hydrogen` | Gemini 4 Hydrogen |
| `google-cloud/gemini-3.8-flash` | Gemini 3.8 Flash |
| `google-cloud/gemini-3.1-pro-preview` | Gemini 3.1 Pro Preview |
| `google-cloud/claude-opus-5-5` | Claude Opus 5.5 |
| `google-cloud/gpt-oss-120b` | gpt-oss 120B (current `main` setting) |
| `google-cloud/glm-5.2` | GLM 5.2 |
| `google-cloud/gemma-4-26b` | Gemma 4 26B A4B |
| `google-cloud/llama-4-maverick` | Llama 4 Maverick 17B 128E |

For the actual competition, do not add an API key or model URL: the evaluator
injects them, and only the declared model is allowed. A local run of a
`google-cloud/*` model is different: it needs a local model proxy backed by
your own Vertex AI project and is billed to that project. The kit's proxy
setup is documented in the
[PLE model guide](https://github.com/google-research/ple/blob/main/docs/models.md#running-google-cloud-models-on-your-machine):

```bash
gcloud auth application-default login
export VERTEXAI_PROJECT="<your-gcp-project>"
export MODEL_PROXY_KEY="$(openssl rand -hex 24)"
kit/model_proxy/start.sh &
export MODEL_PROXY_URL=http://localhost:4000
```

Then run `kit check` or `eval/run.py` from the PLE checkout. This local proxy
path is optional and may incur Google Cloud charges; competition-provided model
access is separate.

## Judges, dataset access, and evaluation

The single `wind-diaphragm-shear` task uses deterministic checks, so it does
not need an LLM judge. A full dev-set run includes rubric/judge-graded tasks.
`eval/run.py` resolves a judge in this order: `JUDGE_BASE_URL` with
`JUDGE_API_KEY`, then `MODEL_PROXY_URL` with `MODEL_PROXY_KEY`, then the
local-only entry's own model. `JUDGE_MODEL` defaults to `claude-opus-5-5` for a
configured proxy or to the local-only entry model when that model is used as
the judge. Other judge models can produce different scores; record the judge
model in experiment notes and in the Kaggle Writeup when required.

For the gated Hugging Face dataset, obtain read access while signed in, then
authenticate with `uv run hf auth login` or set `HF_TOKEN` in your shell or an
external env file. Never add the token to this repository. Once task data is
cached, later runs can reuse it.

For a single local Qwen run from the PLE checkout:

```bash
MODEL_API_KEY=local uv run python eval/run.py ../ple-harness \
  --model-base-url http://localhost:11434/v1 \
  --tasks wind-diaphragm-shear
```

For the full 29-task dev set, configure the judge and dataset access first,
then run:

```bash
MODEL_API_KEY=local uv run python eval/run.py ../ple-harness \
  --model-base-url http://localhost:11434/v1
uv run python -m kit artifacts ../ple-harness
```

Keep run outputs and experiment records. Compare at least two model families
for the cross-model Writeup criterion, and record the model, judge, run ID,
score, runtime, and any compute/token-cost measure used.

## Branch/model matrix

| Use | Branch/configuration | Model setting |
|---|---|---|
| Local development | `working` | `openai-compatible/qwen2.5-coder:14b`, Ollama at `http://localhost:11434/v1` |
| Personal API experiments | `working` | `openai/<id>`, `gemini/<id>`, or a compatible endpoint, with the matching key kept outside Git |
| Competition submission | `main` | One of the eleven `google-cloud/<id>` entries above; the evaluator supplies its endpoint and key |

Before submitting, generate and validate the required dev artifacts, set `main`
to the chosen official model, and run both kit checks described in
[`COMPETITION_BRIEF.md`](COMPETITION_BRIEF.md).
