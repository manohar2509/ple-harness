# ple-harness: a task-completion agent harness for PLE

> Competition requirements and submission checklist: [COMPETITION_BRIEF.md](COMPETITION_BRIEF.md).
> Model setup for local, personal API, proxy, and competition models: [MODEL_SETUP.md](MODEL_SETUP.md).
> Where development stands: [DEV_STATUS.md](DEV_STATUS.md).

An agent harness for Physical-Engineering's Last Exam (PLE). It serves the PLE
task protocol (`taskbridge.py`), drives one model through tools that run in the
task container, and adds code-enforced stages around the model: a workspace scan,
a requirement ledger, deliverable checks, an independent reviewer, and rollbacks.
These stages check delivery and evidence integrity. They do not prove engineering
correctness or a competitive benchmark score.

It talks to the model through the OpenAI Chat Completions API (the Responses API
for the models that need it) using `MODEL_BASE_URL`, `MODEL_API_KEY` and
`MODEL_NAME`. A submission declares a `google-cloud/<id>` model in
`submission.yaml` (currently the placeholder `google-cloud/gpt-oss-120b`; the final
model is not chosen). Development runs use `openai-compatible/...` models through
the files in `local/`.

It began as Google's `google-research/ple` `sample_submissions/custom-openai`
(PLE checkout commit `5cf736f8b6e6f28eea71cae52de0c3bedaa88fa2`).
The protocol client and dependencies have also been revised. The sample's agent
loop, streaming, MCP discovery, compaction
and deadline handling remain the base, and the stages and checks below are new.

| Path | Purpose |
|---|---|
| `serve.py` | Entry point (`solve`), the protocol server |
| `harness.py`, `config.py`, `core/`, `stages/` | The agent, its settings and its stages (see Code layout) |
| `intake.py`, `checks.py` | Scripts that run inside the task container: workspace scan, deliverable checks |
| `taskbridge.py` | Serve protocol implementation (shared across Python samples) |
| `local/` | Development configs (`submission.qwen.yaml`, `submission.bedrock.yaml`) and `turn_summary.py` |
| `tests/` | Offline scenario tests against a fake model and a fake task protocol (see `tests/README.md`) |
| `requirements.txt` | Pinned `openai`, `websockets` and `pillow` dependencies |
| `submission.yaml` | Model declaration, build command, and server startup command |

## How it works

### Tools and MCP discovery
The model gets six core tools that work on the task container: `bash`,
`read_file`, `write_file` (with `append` support for large files),
`edit_file` (exact string replacement), `view_image` and
`record_requirements`.

`view_image` shows the model an image file or a PDF page, optionally zoomed to a
region. PDF pages are rendered in the task container with PyMuPDF or `pdftoppm`,
whichever it has. Images past a limit are dropped from history with retrieval
references. Explicitly unsupported vision disables the tool; an image removed
before the model sees it is not credited as inspected. Unviewed sources remain
an explicit verification limitation.

When a task provides MCP servers (documents, spreadsheets, email, CAD, etc.),
the harness freezes a relevant native subset of at most 16 tools and 24,000
schema characters, further bounded by the known context window. `mcp_find` and
`mcp_call` keep the whole discovered registry accessible. Exact schemas and
complete name enumeration are paged; the prompt overview is bounded at 6,000
characters. Catalog and provider failures are disclosed, rather than treated as
an empty successful discovery. These limits are configurable, not measured optima.

### GPT-6 on the Responses API
In a local run on `openai/<model>`, OpenAI's GPT-6 models (such as
`gpt-6-astra`) reject requests that combine function tools with
`reasoning_effort` on `/v1/chat/completions`, so `serve.py` calls them through
the Responses API at `max` effort (and automatically falls back to the Responses
API if any other model returns that `400`). The harness keeps its internal
message history in Chat Completions format and converts it on each call, passing
`store: false` and round-tripping output items (including encrypted reasoning
items) across turns. Other models use Chat Completions.

### Streaming and deadline handling
Every model call is streamed. Tool calls execute and return results along with
the remaining time from `limits.agent_timeout_sec`. If a response is truncated
at the token limit or empty, the harness prompts the model to continue and
stitches truncated replies together.

`serve.py` caps every `bash` command's timeout so it ends before the wrap-up
window. Three minutes before the task deadline, it interrupts any in-flight
stream and asks the model for its final summary. Interrupted fragments and
externally cancelled runs explicitly mark completion and verification unconfirmed.
Known tool-turn progress cannot replace the saved candidate answer; useful prior
text is preserved with an interruption caveat when completion fails.

### Retries and context compaction
Assistant messages preserve provider-specific fields (such as Gemini thought
signatures and Claude signed thinking blocks), and Claude calls mark the system
prompt and newest message with `cache_control` for prompt caching. Timeouts,
`429` rate limits, `5xx` errors, dropped connections, mid-stream errors, and
streams that end without a finish reason are retried with backoff
(`RETRY_WAITS`, 5 seconds to 2 minutes, then every 2 minutes until the wrap-up
window) without adding failed partial responses to the conversation. If an
endpoint rejects `max_completion_tokens`, the harness falls back to `max_tokens`
or lowers the requested limit automatically.

To keep long runs within the context window, large tool outputs are head/tail
projected into a shorter working view after exact task-local archival. Failed
archival keeps the original. Once the next request exceeds `COMPACT_AT_TOKENS` (or if the
endpoint returns a context-length error), the harness compacts well below that
threshold, so history is rewritten rarely. It trims older tool outputs that the
model has already seen; if that is not enough, it asks the model to summarize
older turns into concise notes while preserving Claude's signed thinking blocks
on the recent turns kept in history. Removed history also has an exact archive;
truncated, empty or nonshrinking notes cannot replace it. Archive storage shares
a configurable 256 MiB task-session quota. Token/window admission and the local
serialized request-byte limit are separate checks.

### Requirement list
`record_requirements` keeps each requirement with its source file, clause, value
and status in `/tmp/ple_work/requirements.json`. Clauses and values are looked up
in the source (text, DOCX, XLSX, PDF with a text layer), and mismatches are
reported back. Evidence marked met is bound to source/output bytes and becomes
stale when those change. Source matching does not establish compliance. The
internal list is repeated after history is summarized; a delivered register is
generated only when the task requests one. With `LEDGER_SEED` (default on) the
list starts with the task's own asks as rows T01, T02, ..., all open; the model
marks each met with its evidence. Open rows are named in the completion audit and
are not counted as faults (`FAULTS_CONTENT_ONLY`).

### Independent check
After the first final answer a second agent with a fresh context checks the
deliverables against the task and its sources. It has no write tools for the task's applications (with `REVIEW_MCP` it gets their read-only tools),
is instructed to write only under `/tmp`, and has a heuristic shell-write guard.
Complete file snapshots and verified restores protect workspace files; these do
not reverse external application changes.
A PASS needs a successful inspection and applies only to the reviewed artifact
and answer versions. Review starts only with a complete recoverable snapshot;
restores are verified. A repair that adds faults without removing a baseline
fault can be rolled back. Mixed improvements and regressions are retained for
targeted repair, since counts alone cannot rank engineering quality. These are
consistency safeguards, not a proof of compliance.
If it finds problems, they go back to the worker to confirm and fix. It may use
half of the remaining time, and is skipped when little is left. It runs one
reasoning-effort level above the worker (`REVIEW_EFFORT`, default `auto`: low
becomes medium, medium becomes high), is given the members each zip is to hold
and what the last completion audit still found, and is asked for the command and
output behind each finding. The fault score that judges a repair counts the code
checks' faults and missing outputs, not open requirement rows. Inspection is
bounded by `REVIEW_MAX_CALLS` (24; zero disables the cap). Repeated failed or
duplicate observations trigger a different-method prompt after
`REVIEW_STALL_CALLS` (3), then a tool-free findings report. Missing verdicts get
one tool-free format repair, rather than a full repeated review. Incomplete
inspection remains UNKNOWN.

### Task folder
Many tasks say "You are working in `/filesystem/<task>`" while the evaluator starts
every command in `/filesystem`, and the grader collects `output/` from the task
folder. With `TASK_ROOT` (default on) the harness takes that folder from the
instruction when it exists: bash commands start in it, relative paths in the file
tools resolve against it, and the scan, the output check, the claim check and the
code checks use it; the system prompt names it. An instruction without such a
sentence changes nothing.

### Finishing
A reply that announces further work is sent back. An answer before any tool has
run is sent back up to `START_ROUNDS` (3) times. After that, every answer without a
tool call goes through the completion audit (`AUDIT`, default on). Code finds what
is still wrong and sends it in one message:
- required outputs that do not exist, and where a file of that name was written
  instead (for example the working directory's `output/` rather than the task's);
- faults in the files (a zip's missing members, placeholder values, `UNRESOLVED`
  markers, near-empty reports, unreadable files);
- files the answer claims that do not exist;
- notes worth a look, each sent once (rows that repeat one another, items a source
  table lists that a "one row per X" table lacks);
- key project documents not yet read (source excerpts only in the first two rounds);
- unchecked requirement rows and failed or incomplete automatic checks;
- in the first round, the task's own asks.

With no unresolved deficits the answer stands. Open task requirements cannot
be dismissed by replacing their identity or marking them n/a. There are at most `AUDIT_ROUNDS` (3) rounds,
and two answers in a row that run no tool end them (`AUDIT_STALL`); the final
answer then says what is still open. A summary line that claims a missing file is
removed only when most of the summary remains; the missing file is named. The
separate gates the audit replaces (unread documents, requirement list, output
check, code checks, early finish, instruction check, claim check) run only with
`AUDIT=0`. The system prompt tells the model to keep its scripts in
`/tmp/ple_work/scratch`, because graders read workspace files.

## Configuring the model

```yaml
model_api: google-cloud/gpt-oss-120b
```

A `google-cloud/<id>` entry contains no API key; the harness reads the key from
environment variables. To switch models, set `model_api` to another
`google-cloud/<id>` model. For a local run on your own OpenAI key, set
`model_api: openai/<model>` and put `OPENAI_API_KEY` in your environment or
`--env-file`; such an entry is not accepted for submission
([the PLE model guide](https://github.com/google-research/ple/blob/main/docs/models.md#your-own-model-local-runs-only)).

Optional settings under `env:` in `submission.yaml`:

| Variable | Default | Description |
|---|---|---|
| `MAX_OUTPUT_TOKENS` | `32000` | Max completion tokens per call (lowered automatically if the endpoint enforces a smaller cap). For GPT 6 Astra in a local run, whose reasoning counts toward it, set its maximum, `128000` |
| `COMPACT_AT_TOKENS` | `150000` | Soft threshold; the declared gpt-oss profile sets `82000` and a `131072` context hint, reserving room for output and estimation error |
| `MODEL_CONTEXT_TOKENS` | unset | Known window hint; provider usage and errors refine request accounting |
| `MODEL_REQUEST_BYTES` | `16777216` | Local serialized request ceiling, independent of taskbridge limits and provider limits |
| `REASONING_EFFORT` | model-dependent | `max` for Claude, GLM, GPT-6 and DeepSeek-V4, `high` otherwise; the local Bedrock gpt-oss profile uses `low` after expensive single-task high-effort trials failed to improve its score |
| `TOOL_RESULT_CHARS` | `30000` | Longest tool result kept in history; the full text of a longer one is saved under `/tmp/ple_out` |
| `KEEP_RECENT_RESULTS` | `12` | Tool results compaction leaves whole |
| `DRAFT_AFTER_CALLS` | `25` | Turns with tool calls after which the model is reminded to have a draft on disk (`0`: never) |
| `VIEW_IMAGES` | `1` | `0` removes `view_image` |
| `LEDGER` | `1` | `0` removes `record_requirements` |
| `CHECK_ROUNDS` | `1` | Reviews of the work by a fresh checker (`0`: none) |
| `CHECK_MIN_SEC` | `900` | No review with less than this left of the task |
| `IMAGE_MAX_SIDE` | `2000` | Longest side, in pixels, of an image sent to the model |
| `CODE_CHECK_ROUNDS` | `2` | Times the code checks' faults go back to the model (`0`: none) |

Further switches are listed below. Tests: `python3 tests/run_all.py` (fake model
and task servers over loopback; no paid model or key). See `tests/README.md` for
suite scope and profiles.

## Debugging on your host

To run `serve.py` directly on your host outside Docker:

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
MODEL_BASE_URL=http://localhost:4000/v1 MODEL_API_KEY=$MODEL_PROXY_KEY MODEL_NAME=gpt-oss-120b PORT=8765 \
    .venv/bin/python serve.py
```

Then connect `eval/run.py` to it from the competition repository:

```bash
uv run python eval/run.py --url ws://127.0.0.1:8765 --name custom-openai --tasks data-center-site-model
```

## Workspace scan

Before the first model call `intake.py` writes a text copy of every document under `/tmp/ple_work/text`, ranks the documents by the task's own terms, and reminds the model once about ranked documents it never opened. The reviewer gets the same list. `INTAKE=0` turns it off.

Documents over `REFERENCE_CHARS` (60,000) characters, or in a folder such as `library/`, `standards/`, `codes/`, `criteria/` or `references/` (`REFERENCE_FOLDERS`), are reference material (`REFERENCE_DOCS`, default on): the note says to search them rather than read them whole, and they are not asked for as unread. The key list holds the best project documents plus a few reference ones. With `RANK_NORM` (default on) a document longer than `RANK_NORM_CHARS` (20,000) ranks by its score times the square root of `RANK_NORM_CHARS` over its length, so a long standard does not outrank the project's own memo, and the documents the task names come first. The preflight lists every file by folder (`INVENTORY_FULL`, up to `INVENTORY_CHARS`, 14,000, then a count per folder), and a file it showed whole counts as read and is not quoted again; a `task.md` whose text the instruction already holds (whatever its spacing) is not repeated. A name in backticks that is not a file is skipped without a failed read.

## Deliverable checks

Before the work is accepted `checks.py` opens every file the task created or changed and reports unreadable or empty files, leftover placeholders, spreadsheet error values and out-of-date copies inside a zip. Faults go back to the model up to `CODE_CHECK_ROUNDS` times (default 2; 0 turns it off). It also reads files by type (xlsx, docx, pdf, csv, zip, IFC, DXF, a register CSV); the limits are `CHECK_MAX_FILES`, `CHECK_MAX_MB` and `CHECK_MAX_MEMBERS` below. There are no unit checks.

`CONTENT_CHECKS` (default on) adds checks driven by the instruction and the file contents:
- the members a zip the task lists is to hold, read from the numbered items, headings or table around the zip's sentence and checked against the count the task states. A member the zip lacks, a member inside a folder when the task wants the archive root, and (for "exactly these") extra files are reported; a list the code is unsure of gives notes, not faults;
- placeholder values where a value belongs ("(computed)", "(value from ...)", "(see ...)", "TBC", "nan", "PLACEHOLDER", "dummy data") and `UNRESOLVED(...)` markers, which the prompt tells the model to write in place of a value it cannot derive yet;
- a PDF or DOCX with under 300 characters of text (a fault) or under 1,500 (a note).

Notes, not faults: a table whose rows repeat one another, drawing text rows that differ only in their first word, and for a "one row per X" table, the X IDs a source table (CSV or XLSX in the task folder) lists that the output lacks, or output IDs that appear nowhere in a source column of the same name. Paths in the report are relative to the task folder.

## Code layout

`serve.py` is the entry point (`solve`). The work is split into plain Python
modules, with no framework. `Agent` in `harness.py` is built from one mixin per
concern, so the code reads `self` as before:

| Module | What it holds |
| --- | --- |
| `config.py` | settings read from the environment, regular expressions, prompts |
| `harness.py` | `Agent`: setup and the phase loop in `run()` |
| `core/gateway.py` | model calls: streaming, retries, fixes for endpoint refusals |
| `core/context.py` | prompt size, compaction, images, output guard |
| `core/tools.py` | the model's tools and the task's MCP servers |
| `core/budget.py` | early-draft reminder and the closing summary |
| `core/util.py` | pure helpers |
| `stages/intake.py` | workspace scan, unread-document tracking |
| `stages/ledger.py` | requirement ledger and its source check |
| `stages/quality.py` | the completion audit and the gates on the final answer (missing outputs, code checks, claims) |
| `stages/review.py` | the independent reviewer, repair rollback, incumbent |
| `stages/snapshot.py` | workspace save and restore around a review |
| `core/actions.py` | log of changing task-tool calls, tool error classes, text-call policy |
| `core/telemetry.py` | turn log and structured events |
| `core/errors.py` | endpoint error handling |

## Switches

Each stage has an environment switch for ablations (all default to on):
`INTAKE=0`, `UNREAD_ROUNDS=0`, `LEDGER=0`, `ANNOUNCE_ROUNDS=0`, `OUTPUT_CHECK=0`, `OUTPUT_MUST_BE_NEW=0` (a same-named file elsewhere then counts even if it shipped with the task),
`CODE_CHECK_ROUNDS=0`, `CHECK_ROUNDS=0` (reviewer), `DRAFT_AFTER_CALLS=0`.
`REVIEW_BACKUP_MB` (default 500) is how much of the workspace is saved before a review so that anything the reviewer changes or deletes is put back (0: only the files the worker changed; damage to others is then logged). The put-back runs even if the reviewer fails, and a review is skipped if the files cannot be saved.
`REPAIR_GUARD` (default on): after a reviewer's FIX and the worker's repair, the code checks and missing-output check run once more without using up a round; if they find more faults than before the review, the saved files are put back and the answer from before the review is kept.
`SHEET_VALUES` (default on) adds a prompt rule to write computed values into spreadsheets, since a library like openpyxl stores formulas without results. The code check flags `.xlsx` formula cells with no stored value, and flags error values only in real error cells.
`TURN_LOG` (default on) logs one line per model call (prompt tokens, cached share, cache written, output tokens, effort, finish reason, seconds) and one per tool call (seconds, ok or error). Visible intermediate replies are retained up to `TURN_TEXT_CHARS` (12,000; zero disables text), with full length, a digest and an explicit truncation flag. Hidden reasoning and tool argument values are excluded. Structured usage events and call IDs do not depend on `TURN_LOG`. `python3 local/turn_summary.py <serve.log>` adds costs up per role; include checker calls when comparing runs.
`TOOL_ERROR_CLASSES` (default on) marks a failed tool call `error[permanent]` (fix the input), `error[transient]` (repeat once if it only reads) or `error[unknown outcome]` (a timeout: look at the effect before repeating), and a timed-out command says it may have partly run. The prompt rule about errors matches. `0` restores the plain `error:` text and the old rule.
`ACTION_LOG` (default on) records changing MCP calls in task-local `/tmp/ple_work/actions.jsonl`. A repeated call that succeeded returns the earlier result; an unknown outcome requires an observation on the same server and an explicit retry. The observation must still refer to the intended object. Pre-send refusals can be corrected immediately. This does not undo application changes.
`IMAGE_HOLD` (default 24) is how many images the conversation keeps before the old ones are replaced by a note. Replacing one rewrites an old message, which makes the prompt cache miss from that message on, so the limit is high; a small window needs a low one (the Qwen settings use 8).
`INTAKE_RICH` (default on) makes the workspace scan also read `.docx` headers, footers, footnotes and comments, name spreadsheet sheets as the workbook does, summarize `.ifc` and ASCII `.dxf` files (entity counts, layers, names, drawing text), and list scanned PDFs so the model looks at the pages. One unreadable sheet or cell no longer drops a workbook.
`STRICT_READS` (default on): a document counts as opened for the unread-document gate only after a successful read of it (`read_file`, `view_image`, or a command like `cat` or `grep` that exited 0). A listing, a failed call or a write does not count. `0` counts any call that names the file.
`SOURCE_PAGES` (default on): the requirement source check reads the scan's text copy, and for a PDF it wants a clause and its value on the same page; a failing check is now logged. `0` checks the whole document.
`PREFLIGHT_NAMED` (default on): small text files the instruction names in backticks (`.md`, `.txt`, `.json`, `.csv`, `.yaml`), other than files it asks to be written, are read before the model starts (up to three) and their words also rank documents in the scan. No file name is special.
`LENGTH_EFFORT` (default `low`): when a reply is empty because it hit the output limit while thinking, the next call runs at this lower effort, with a nudge to think briefly. Empty keeps the old nudge and the same effort.
`RETRY_SMOOTHING` (default on): a retry waits what a `Retry-After` header asks (up to 300 s) if that is longer than the list's wait, and every wait is spread by +-20% so that parallel runs do not retry together. `0` uses the fixed waits.
`READ_SLICES` (default on): `read_file` takes `start_line` and `end_line`, so a long text file can be read in parts instead of being cut by the output guard. `0` removes them from the tool.
`EMPTY_GATES` (default on): two empty turns in a row no longer end the run before the missing-file, code and review checks have run once; a length-cut empty reply keeps the lower effort until the model writes something. `0` is the old exit.
`START_MANIFEST` (default on): the size and sha256 of every workspace file are recorded at the start (`/tmp/ple_work/start_manifest.json`). The code checks then also inspect a file that was copied or moved in with an old time, check named deliverables even when untouched, and flag a named deliverable that is identical to the starter file. `0` records nothing.
`TEXT_CALLS_STRICT` (default on): a tool call a model prints as text is run only when the reply is the call and at most 120 other characters, and never for a task (MCP) tool that is not read-only. `0` runs any JSON in the reply, as before.
`LEDGER_REQUIRED` (default on): a run that reaches its answer with an empty requirement list is sent back once to record the requirements and check each against the deliverables (skipped with under 10 minutes left). `0` accepts the answer.
The code checks (`checks.py`) also read each file by its type: IFC (STEP header and footer, project/site/building, units, entity count, `ifcopenshell` if installed), DXF (sections, EOF, `$INSUNITS`, empty modelspace, `ezdxf` audit if installed), `.py` (compiles, stub functions), CSV (header only, ragged rows) and zip layout (duplicate or unsafe names, stray system files). Each file is checked on its own, so one that cannot be read is reported and the rest still are.
`REVIEW_TYPED` (default on): a review is PASS, FIX or UNKNOWN. A PASS from a reviewer that opened or ran nothing, an empty report and a crashed review are UNKNOWN, not a pass, and an UNKNOWN review is run once more. The log has `checker: result <state> for artifacts <hash>` (a sha256 over the files the reviewer was shown) and, at the end, `verification:` saying whether the files are still those it looked at. `0` is the old rule (an empty or PASS report is accepted).
`REQUEST_TOO_LARGE` (default on): an HTTP 413 from the endpoint drops older images, compacts or cuts unread results and retries instead of ending the run. `0` is the old end.
The scan marks a text copy cut at 400,000 characters, `INTAKE_RICH` adds PDF comments and markups (PyMuPDF), a review's restore leaves a symlink that was in the workspace alone, and the finish checks' commands are cut to end before the deadline.
`MAX_RETRIES` (default 30): with a deadline, the most retries of one failing model call. A retry wait is never shorter than the server's `Retry-After`, and a last wait is clamped to end before the cut-off.
`READ_NAME_ANYWHERE` (default on): an MCP tool counts as read-only if any word of its name reads (`email_list`) and none writes.
`READ_HINTS` (default on): `read_file` rejects an end line before the start, points a binary or missing file to the scan's text copy, and cuts a slice out of a file over 10 MB in the container.
`REPAIR_RECHECK` (default on, part of `REPAIR_GUARD`): after the worker answers a review's findings, it gets one look for faults the repair left (missing files, code checks) and is sent back to fix them, instead of the repair being rolled back at once. `REVIEW_NO_TAR` (default on): the worker is not told how to unpack the review's backup (a model ran it over the workspace). The reviewer's wrap-up uses `SIDE_EFFORT`, and a cancelled task skips the restore.
`SOURCE_AUTHORITY` (default on): the source check matches a clause on number boundaries (3.2 is not in 13.25) and flags a source whose path or header says archived, superseded, cancelled or withdrawn. `NAMED_OPTIONAL` (default on): a file named as optional, a default, or a side file is not a required output, and the fullest path of a file is kept. `UNREAD_CYCLE` (default on): each unread-document round shows a document not shown before. The scan keeps up to 5,000,000 characters of each text copy (ranking still uses the first 400,000), scans up to 2,000 files, matches short identifiers as whole words, ranks an archived or superseded file lower, and `TERMS_NO_HEADINGS` (default on) leaves markdown headings out of the task's terms. The empty-binary-write guard now matches only at the start of a command.
`USAGE_UNIFIED` (default on): one reading of a reply's token usage (`usage_counts`) feeds the prompt size, the report to the evaluator and the turn log. Cache reads and writes that a Claude proxy gives outside the prompt count are added to it, so the compaction threshold does not see a small prompt. `0` uses the prompt count as sent.
`REGISTER_AUDIT` (default on): the code checks audit a delivered register CSV (a file with `register` in its name and a `document` column). Each row's document must be a file in the workspace, not archived or marked superseded, and must hold the row's clause and the numbers of its value; a cell naming two documents is reported. It reads the scan's text copies. `0` turns it off.
`NOTES_KEEP` (default on): the notes of each compaction are kept whole instead of being summarized again by the next one (`NOTES_CHARS`, default 30,000, bounds what stays in the conversation; the newest are kept whole and the oldest cut first), and all of them are saved in `/tmp/ple_work/notes.md`. `PIN_SHARE` (default 0.35): the head of the conversation that is never compacted (the instruction, preflight, named files and the scan) stays within this share of `COMPACT_AT_TOKENS`; a message past it is added but not pinned. `NOTES_KEEP=0` and `PIN_SHARE=0` restore the old behaviour.
`REVIEW_SKIP_EMPTY` (default on): a task that created or changed no file, and has no application tools, gets no review. The empty-requirement-list prompt (`LEDGER_REQUIRED`) is sent only when the workspace has documents to take requirements from. `read_file`'s text-copy hint reads the scan's own list and asks the container nothing.
`HEAD_RESET` (default on): the prefix of an answer cut at the output limit is dropped when a gate asks for a whole new answer, so it is not stitched onto the new one. `FINAL_ONLY_ANSWERS` (default on): the text kept as the final answer is only that of a reply without tool calls, never a remark made before a tool call. `0` restores the old behaviour.
`ACTION_STRICT` (default on): a mutating task-tool call that may have gone through is not repeated at once. A timeout, post-send connection failure or application error that may follow partial execution is unknown. A known pre-send validation refusal is safe to correct. `export` tools do not count as read-only. `0` restores the old rules.
`MCP_EVIDENCE` (default on): a task-tool result keeps its structured content beside a text message (a returned id or object), and an image in it is shown to the model after the tool results like a `view_image` (if the model can view images and the image is within the size limit). Audio is noted, not played. `0` is text only.
`READ_RECEIPTS` (default on): a document counts as read only when a call names its own path (relative, under the workspace, or its text copy), not just a file of the same name in another folder. A bare name counts only when one document has it. A binary-file notice is not a read, and `read_file` slices count once they cover half of a file over 80 lines. `0` is the old base-name match.
`COUNT_SCHEMAS` (default on): the estimate of a request's size counts the tool definitions too, which matters for a large task-tool catalog. `0` counts messages only.
`EXIT_CHECK` (default on): every way out of the loop (a deadline, a model that stops answering, a failed model call) runs the repair check and the final verification, not only the normal final answer. `REVIEW_BASH_GUARD` (default on): the reviewer's bash is refused when it would remove, move, copy over, redirect into or edit a file outside `/tmp`. `0` turns each off. The reviewer's shell guard judges what the shell itself runs: heredoc bodies and quoted strings are left out before the redirect and `rm`/`mv` rules apply (run 12: a `>` in python code was refused three times). `REVIEW_PY_WRITES` (default on): a python command in the reviewer's bash is refused only when it opens a file for writing, or removes or moves one, outside `/tmp` (it blocked every `open(` before, so a reviewer could not run its own checks; run 10: 19 refusals, then PASS). A picture the unread gate cannot show (`view_image` fails) is named once as not viewed and not asked for again; the task's asks are split at sentence ends only, and the output-location text is not one of them.
`TEXT_CALLS` (default `auto`): a tool call written as plain text is run only for a model reached on this machine (the local Qwen); `1` always, `0` never. With `TEXT_CALLS_STRICT` on, the recovered call can use only the harness's own tools and read-only task tools, and `mcp_call` only when the tool it names is read-only; a mutating task tool, direct or through `mcp_call`, is never run from text.
`FIND_V2` (default on): `mcp_find` also searches parameter names, descriptions and enum values, the tool's original name and title; says how many tools match and how to see the next ones (`cursor`); lists the tools by server for an empty or `*` query; and pages a schema too large for one answer (`part`). `0` is the old keyword search.
`OUTPUT_EXACT` (default on): a file the task names with a folder must be a regular file at that path; a same-named file in another folder does not stand for it. `OUTPUT_CLAUSES` (default on): "optionally" and the like free only the file in their own clause. `LEDGER_EVIDENCE` (default on): a requirement marked met with neither a source nor a value stays open. `0` restores each.
`SOURCE_TYPED` (default on): the value of a recorded requirement must be found in its source with the same sign, operator and unit (-5.0 MPa does not pass against +5.0 kPa); a source that gave no text is reported UNKNOWN, not clean; and a reviewer's PASS needs at least one inspection call that did not fail. `0` is numbers only, and an attempted call counts.
`HASH_FULL` (default on): the review's artifact hash covers every file changed since the start and every file under `output/`, `submission/` or named by the task, whatever its time stamp, up to `HASH_FILES` (2000), not the first 200 changed ones. `FAULT_IDENTITY` (default on): a repair is judged by which faults it leaves, not how many: a new serious fault (empty, missing, invalid, error, placeholder...) undoes it even when the count falls. `0` restores each.
`UNKNOWN_STAGE` (default on): a task-tool error that says the reply was too large for the protocol, unreadable or missing, or that the call was cancelled, is an unknown outcome (look at its effect before repeating), not a refusal. `0`: timeouts only.
`COMPACT_POINTER` (default on): an old tool result cut during compaction is first saved in the task container, and its stub names the file; it never says to run the tool again, since that would repeat a change. `0` is the old stub.
`CLIP_MARK` (default on): a clipped result says how many of its characters are shown and where the whole is saved; an output the evaluator itself cut (bash, or the large-file line fallback) is marked incomplete, and a saved copy of it says it is incomplete too; a task tool's structured or resource payload reaches the output guard whole (up to 5M characters) instead of being sliced at 15k or 30k. `0` restores the old notes and slices.
`READ_CLIPPED` (default on): a read the output guard clipped is not credited for the part hidden: a whole read counts only if at least half was shown, and a slice counts only the share shown, whatever its header says. `0` trusts the header.
`UNCHECKED_UNKNOWN` (default on): files the code checks did not inspect (past `CHECK_MAX_FILES`, over `CHECK_MAX_MB`, or past a zip's first `CHECK_MAX_MEMBERS` members) are named as UNKNOWN in the log and given to the reviewer, and are not counted as faults. `0` puts them in the fault list.
`DEDUP_SAFE` (default on): the intake scan treats two documents as copies only if their whole text matches, not just the first 400k characters. `COPY_QUOTA` (default 400000000): the characters of text copies written for all documents; past it each copy is cut. `DEDUP_SAFE=0` is the old hash.
`NEXT_BUDGET` (default on): compaction and the room left for output are decided on the next request's size: the last measured count plus what was added since (tool results, notes), not the last count alone. `TURN_RESULT_CHARS` (default 120000): the tool results of one turn past this many characters are saved in the task container and shown as their first 4000 characters with the file name. `NEXT_BUDGET=0` restores the old trigger.
`REVIEW_MCP` (default on): on a task with application tools, the reviewer connects to them itself and is offered only the read-only ones (a read-only hint, or a name that only reads), so it can read back recipients, fields, status and saved objects. A mutating tool is refused to it. `0`: the reviewer has no task tools.
`INCUMBENT` (default on): each time a final answer reaches the checks with no serious fault in the files (and no named output missing), those files and the answer are saved as the incumbent. On every exit, if the final state has a serious fault the incumbent did not have, the incumbent's files and answer are put back. This covers a deadline or a model failure after a bad edit, not only a review's repair. `0` keeps no incumbent.
`RANK_BM25` (default on): `mcp_find` ranks by weighted term frequency and inverse document frequency over the name, original name, title, description, parameter names (required ones count more) and their descriptions and enums, with camelCase split and plurals folded; no model call, no embeddings. `MCP_VALIDATE` (default on): a task-tool call is checked against the tool's own schema (required fields, types, enums, unknown fields when the schema forbids them) before it is sent; a refusal says nothing was sent. `CATALOG_BOUNDED` (default on, `CATALOG_MAX_NAMES` 80): a catalog of more tools than that is described in the prompt as groups with examples, and `mcp_find` with `*` lists the names. `0` restores each.
`UNREAD_CHARS` (default 5000): how many characters of the first unread document's text copy the unread-documents gate quotes in its note. `LEDGER_FRESH` (default on): once, at the final answer, if files changed after the requirement list was last saved, the model is sent back to check the affected requirements. `MCP_TIME_CAP` (default on): a task-tool call is given at most the time left less the final-summary reserve (between 5 and 300 seconds). `0` turns the last two off. The per-call log now says `failed (exit N)` or `timed out` for a shell command, says when the endpoint reported no usage, and the call counter no longer depends on `TURN_LOG`.
`COMPACT_TX` (default on): compaction replaces the history only with notes that were not cut at the output limit, are at least 200 characters, and make the request smaller (the files the task asks for are listed by code after the notes, so the model need not name them); otherwise the history is kept and only old results are cut. The kept turns still start at the newest assistant turn, so its thinking block is never stripped inside a tool cycle. `0`: any non-empty notes replace the history.
`MCP_IMAGE_SAVE` (default on): an image a task tool returned is also saved in the task container, and the tool result gives its path (`view_image` can open it again after it leaves the context). `0`: shown once, not kept.
`RANGED_READS` (default on): `read_file` with a line range runs a small script in the task container that returns only those lines and the file's line count, so a large file is not transferred to read a few lines. A binary file, an image or a failed command falls back to the whole-file read. `0` reads the whole file and cuts it here.
`CHECK_MAX_FILES` (400), `CHECK_MAX_MB` (200) and `CHECK_MAX_MEMBERS` (1000), set in `checks.py` or the environment: how many files one run of the code checks looks at, the largest file it opens, and how many members of a zip it inspects. Whatever is past them is reported UNKNOWN (see `UNCHECKED_UNKNOWN`). The old limits were 100, 50 MB and 200.
`NESTED_VALIDATE` (default on): the argument check of `MCP_VALIDATE` also goes into nested objects and the items of arrays (required fields, types, enums, to a depth of 4). `0`: top level only.
`SEVERITY_LEVELS` (default on): faults carry a weight (9 for an unusable or missing file, 3 for wrong content, 1 for the rest, patterns `SEV3` and `SEV2` in `config.py`), and a worse repair is undone only when it has not also resolved a baseline fault. Mixed improvements and regressions remain available for targeted repair. `0`: compare counts rather than weights, with the same protection for mixed improvements.
`EVENTS` (default on): a structured event for each model call (tokens, cache read and written, effort, finish, seconds; a call whose endpoint reported no usage says so and carries no counts), each failed attempt (error, retry-after, wait, attempt number) and each tool run (name, seconds, ok, error, `exit N` or timed out, size) is written as a line of JSON to `/tmp/ple_work/events.jsonl` in the task container. It stays in that task's container only. `0`: off.
`BINARY_EXT` (default on): a PDF, Office file or archive is never shown by `read_file` as raw text, even when its first 8 KB has no NUL byte; a text extraction is returned when both source and extraction hashes match the workspace scan, including duplicate aliases. Otherwise the result gives format guidance and a text-copy path when available. `NULL_STRICT` (default on): a null is refused for a task-tool argument whose schema does not allow null. `EMPTY_FALLBACK` (default on): a run that ends with no answer text sends a closing message, built by code, that lists the files the task named and that exist (and those not found). `0` for each restores the old behaviour. A cache mark is no longer put beside the content of a message that has no text; read-only tool names now exclude more write words (lock, commit, push, deploy, ...); `read_file` ranges are capped to fit the evaluator's output limit; paths are trimmed and normalized; `TBA` and 'to be determined' count as placeholders.
`ARGS_REPAIR` (default on): only stray closing brackets after an otherwise complete valid JSON object can be repaired. Duplicate keys, nonfinite numbers, invalid Unicode and internal structural errors are refused. The model sees parse details in its tool result; retained logs contain only rejection metadata, not raw arguments. `0`: reject every invalid call.
`INSTRUCTION_ROUNDS` (default 1): after a final answer and the code checks, before the review, a task that asks for at least `INSTRUCTION_MIN_ASKS` (3) things gets its own asking sentences back as a numbered list. The worker must open the deliverable, find where each ask is stated, and fix what is missing. Skipped with under `INSTRUCTION_MIN_SEC` (600) left. `0` turns it off. Found on a real run: the model stopped after 3 minutes of a 6-hour budget with rubric items about wording the task asked for left out.
`KEY_DOCS` (default 12, was 8) and `UNREAD_ROUNDS` (default 6, was 3): the unread-documents gate tracks more ranked documents and sends the model back more times. `INTAKE_IMAGES` (default on): the code itself shows up to three such images (the model, told to look, did not on a real run); when the task speaks of a drawing, figure, photo, sheet, plan, diagram or the like, the image files in the workspace (none under `output/`) count as key documents and the model is sent back until it has looked at each with `view_image`. Found on a real run: the model never opened the assembly drawing the task named, the QA checklist it needed, or the test report, and the gate gave up after 3 rounds with 3 ranked documents unread.
`SIDE_EFFORT` (default `low`) sets the reasoning effort of the closing summary and the compaction notes; empty keeps the worker's effort. It only changes an effort the worker already sends. For Claude models the default is empty, because a changed effort may make the prompt cache miss for the whole conversation; set it to `low` once a measurement shows the saving is larger than that cost.
For Claude models the cache mark goes on the last text part of the system prompt and newest message, never on an image part. If an endpoint refuses `cache_control`, marking stops for the rest of the run.

`local/submission.qwen.yaml` holds the settings for the 32k-window Qwen server used in development (copy it over `submission.yaml` for a Qwen run). `local/submission.bedrock.yaml` is the same for gpt-oss-120b on a Bedrock endpoint. `submission.yaml` itself is for the declared `google-cloud/<id>` model; a local run of it needs `MODEL_PROXY_URL` and `MODEL_PROXY_KEY` pointing at your own server, because `--model-base-url` only works with openai-compatible models.

### From the review of run 14 (2026-12-17)

Each is on by default; `0` restores the earlier behaviour.
`TASK_ROOT`: the task folder (see Task folder). `READ_GUARD`, `READ_GUARD_ROUNDS` (2): a command or file write that creates deliverables while no project document has been read is sent back with the list to read first (found in run 15). `START_ROUNDS` (3): an answer before any tool ran is sent back. `AUDIT`, `AUDIT_ROUNDS` (3), `AUDIT_STALL` (2), `AUDIT_UNREAD_ROUNDS` (2): the completion audit (see Finishing). `CONTENT_CHECKS`: the content checks (see Deliverable checks). `REFERENCE_DOCS`, `RANK_NORM`, `INVENTORY_FULL`: the scan's reference documents, length-aware ranking and full inventory (see Workspace scan). `LEDGER_SEED`: the requirement list starts with the task's asks. `FAULTS_CONTENT_ONLY`: open requirement rows are not faults. `REVIEW_EFFORT` (`auto`; a level name sets it, `same` keeps the worker's). `ARGS_LENIENT`: tool-call arguments with a raw newline or tab inside a string are read (`json.loads(strict=False)`), and a rejected call's log line gives the parse error. An unknown tool's error lists the tools. When the endpoint has no vision, the final answer names the source images that were not viewed.
The system prompt now says: plan the deliverables, read the project documents and search the reference ones, compute every number with code from the sources, never invent a value or a row, and write `UNRESOLVED(<what is missing>)` until a value is derived; an early package may hold those markers, never invented values; before the end every marker is replaced by a derived value or a task-permitted stated assumption; unresolved source gaps are disclosed. The lines that said to limit discovery and not to reread the instructions are gone.

### Follow-up review of run 16 (2026-12-17)

Checks and intake reserve stdout for their machine-readable report; PDF-library
notices go to stderr. A failed or incomplete check remains UNKNOWN through the
completion audit and final status. Source deficits do not expire when excerpt
injection ends, and seeded task identities cannot be replaced to close the list.

Deliverable checks enforce the public capture limits (95 MiB per file, 256 MiB
per task), stream ZIP metadata and bound member expansion, validate CRCs, and
detect recursive archive members or an Office package masquerading as a ZIP.
Explicit workbook sheet/header and per-entity row requirements come from task
instructions. Formatting language and conditional logs do not impose a minimum
record count. Safe ZIP construction is explained in the worker prompt; the
harness does not silently rewrite the worker's archive or solve its calculations.

Oversized evidence and snapshots are rejected before expensive hashing or tar
creation. Source-instruction evidence is written once per check batch. Task-folder
`cd` failure stops the command. Deadline summaries retain an unconfirmed-completion
receipt, and provider streams close on success, failure and cancellation.

The historical review and reproducible inventory are in
`../review-evidence-2026-12-17/`. No development grader, expected answer or prior
candidate is consulted by the runtime harness. Score changes remain unmeasured.

### Empty turns, early finish and long documents (found on runs of other dev tasks)

`EMPTY_PERSIST` (default 6) and `EMPTY_TIME_SHARE` (0.5): a model that answers with nothing (no text, no tool call) is no longer let go after 2 empty turns while more than half the time is left; each further nudge says to call a tool, and the effort goes to `medium` once (`EMPTY_PERSIST=2` restores the old limit). On `wind-diaphragm-shear` gpt-oss sent 6 empty replies and the run ended after 22 seconds with no file.
`EARLY_ROUNDS` (default 1) and `EARLY_SHARE` (0.05): a final answer given within 5% of the time budget is sent back once, to list every item the task names and check each in the files (`0`: never). On `cooling-water-flush-plan` the worker filled 2 of 8 circuits and said all was met after 343 s of 6 hours.
`UNREAD_PAGING` (default on): the unread-documents gate shows a long document in parts, the next part each round, and counts it read when its end has been shown. Before, the same first 20,000 characters were shown and the document stayed unread for all 6 rounds (`0`: as before).
