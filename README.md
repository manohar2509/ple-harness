# ple-harness: a task-completion agent harness for PLE

> Competition requirements and submission checklist: [COMPETITION_BRIEF.md](COMPETITION_BRIEF.md).
> Model setup for local, personal API, proxy, and competition models: [MODEL_SETUP.md](MODEL_SETUP.md).
> Where development stands: [DEV_STATUS.md](DEV_STATUS.md).

An agent harness for Physical-Engineering's Last Exam (PLE). It serves the PLE
task protocol (`taskbridge.py`) and drives one model through one tool-calling
loop. The tools run in the task container. Around the loop, code does three
things the model does badly on its own:

- it reads the workspace before the first call;
- it keeps the model's own checklist in view across context compaction;
- it checks the deliverables when the model says it is done.

It talks to the model through the OpenAI Chat Completions API (the Responses API
for the models that need it) using `MODEL_BASE_URL`, `MODEL_API_KEY` and
`MODEL_NAME`. A submission declares a `google-cloud/<id>` model in
`submission.yaml`. Development runs use the files in `local/`.

It began as Google's `google-research/ple` `sample_submissions/custom-openai`
(PLE checkout commit `5cf736f8b6e6f28eea71cae52de0c3bedaa88fa2`). That sample's
loop, streaming, MCP discovery, compaction and deadline handling remain the base.

| Path | Purpose |
|---|---|
| `serve.py` | Entry point (`solve`), the protocol server |
| `harness.py`, `config.py`, `core/`, `stages/` | The agent, its settings and its parts (see Code layout) |
| `intake.py`, `readers.py`, `checks.py`, `clauses.py`, `solids.py` | Scripts that run inside the task container: the workspace scan, the file reader, the deliverable checks, the list of requirements and the contact test |
| `taskbridge.py` | Serve protocol implementation (shared across Python samples) |
| `local/` | Development configs (`submission.qwen.yaml`, `submission.bedrock.yaml`) and `turn_summary.py` |
| `tests/` | Offline tests against a fake model and a fake task protocol (see `tests/README.md`) |
| `requirements.txt` | Pinned `openai`, `websockets` and `pillow` dependencies |
| `submission.yaml` | Model declaration, build command, and server startup command |

## How it works

### The loop
`Agent.run()` in `harness.py` is one loop:

1. Ask the model.
2. Run its tool calls. Calls that only read run side by side.
3. Add the results, followed by the minutes left.
4. Compact the history when the next request would pass the threshold.

A reply without a tool call is the model's answer. It goes through the finish
check (see Finishing). If the check finds nothing, the run ends with that answer.
Every way out goes through `leave()`, which settles the final message and logs
the run's closing status.

### The system prompt
`SYSTEM` in `config.py` is short and is about the work the graders score:

- read the task and every file it points to; grep the extracted text of long
  standards instead of reading them whole;
- work from the governing revision of a document;
- keep a checklist with the `todo` tool;
- compute every number with code, never invent a value, and leave no placeholder;
- write each deliverable early, where and in the format the task asks;
- fill a template's copy rather than rewrite it;
- give each register row its source document, clause and value, in plain digits;
- for a design, data, a drawing, a model or code, write a limits checker that opens
  the delivered files, and change the design until no limit fails;
- search before concluding that something is absent;
- reopen and check every deliverable before finishing.

The final reply is graded with the files, so the prompt asks for a complete
answer, not a list of the last changes.

### Tools and MCP
The core tools are:

- `bash`;
- `read_file`, with optional `start_line` and `end_line` so a long file is read in parts. A part
  ends at a whole line and says which lines it showed and where the next one starts;
- `write_file`, with `append` for large files;
- `edit_file`, an exact string replacement;
- `view_image`, which shows an image or a PDF page, optionally zoomed to a region;
- `todo`.

A result longer than `READ_CHARS` (60,000 characters on a wide window) is saved in the task
container. The part shown names the lines it leaves out and the call that shows them.

When a task provides MCP servers, its tools are offered directly up to 128 tools
in all and 40,000 schema characters, the most relevant first. `mcp_find` (ranked
search, paged) and `mcp_call` reach the rest. Arguments are checked against each
tool's schema before they are sent.

A tool that changes something is logged in `/tmp/ple_work/actions.jsonl`. A
repeat of a call that went through returns the earlier result. A call whose
outcome is unknown (a timeout, a dropped connection) is not repeated until the
model has looked at its effect. Images a task tool returns are shown to the
model and saved.

Tool errors are classed `error[permanent]`, `error[transient]` or
`error[unknown outcome]`, and the prompt says what each means.

### Reading the workspace first
Before the first model call:

- `task.md` and small text files the instruction names are shown;
- the files are listed by folder;
- `intake.py` writes a text copy of every document to
  `/tmp/ple_work/text/<path>.txt` and lists what has none, with the reason.

The copies come from `readers.py`. Engineering files say much through form, so each
kind keeps what its readers rely on:

| Kind | What the text copy keeps |
|---|---|
| PDF | tables row by row, blank cells blank; raised digits; form values; on a drawing sheet the place of each label; pages that are pictures are named |
| Spreadsheet | dates, percentages and units as shown; formulas; hidden rows and sheets; comments; cell colours and struck-out values |
| Word, mail, slides, old Office files | table rows on one line; automatic clause numbers; comments; deleted text; To, Cc and attachments |
| CAD drawing (DXF) | units; each text and shape with its layer and position; layer states; measured dimensions; hatches |
| Solid or mesh (STEP, FreeCAD, STL, OBJ, PLY) | units, parts, the box of each solid, where the assembly puts them |
| Building model (IFC) | storeys; the place, section and length of each element; property sets |
| Anything else | read by what it holds, not by its name: solver decks, specifications, code, archives, databases. Formats without a reader (DWG, HDF5) are named with the tool that opens them |

The same reader serves the `read_file` tool and the view of the delivered files that the
checks get. `view_image` shows the drawing itself, whole or a part of it.

The documents are ranked by the task's own terms, with long documents normalized
and archived or superseded copies ranked lower. A note names the key ones. Long
standards and library folders are marked as reference material to search. Images
the task speaks of (a drawing, a plan) are listed among the documents to open.

### The register first
Where the task asks for a register of the requirements, `clauses.py` lists the clauses that set one:
those of the project's documents and those it cites (`clauses.tsv`, up to 1,000 characters each), then
the closest clauses of the long standards (`clauses_more.tsv`, 220 characters). A cut text ends with "…".
Tables and figures of a standard count as clauses, also where a paper cites them by a short number
("UFC 3-301-01 Table E-1").

The start notes then ask for the register as a step of its own, before the design, in
`/tmp/ple_work/requirements.tsv`. `stages/basis.py` follows that file:

- as soon as it is written, the harness compares it with the documents and says what it found, with the
  results of that turn: faults, and at the first look the clauses of the first list that have no row;
- at that first look it also names figures without a row: those that a cited clause of the project prints and
  no value on that document holds, and rows that put words ("as scheduled") where the figure stands in another
  document. The list comes once more at the finish, when the design is settled;
- after 10, 20 and 40 turns without the file it asks for it;
- with the first check and with each reminder it names the current documents that use the task's words and
  that no call has opened yet;
- it looks at four versions at most, and not after the first finish check.

The design, the limits checker and the delivered register are then made from this file, and its path is
in the notes that replace older turns at compaction.

### The checklist (short-term memory)
The model keeps its plan with the `todo` tool: each deliverable with its path and
format, each requirement the task and its documents set, and the steps left. The
checklist is repeated in the notes that replace older turns at compaction, so it
survives any number of compactions. Items still open are named at the finish.

### Context compaction
When the next request would pass `COMPACT_AT_TOKENS` (lowered to fit a known
window, and late in a very long run to fit `TOKEN_BUDGET`), older tool results are cut first. Each cut result is saved in the task
container, and its stub names the file. If that is not enough, the model writes
notes on the older turns in one side call. That call runs at low effort,
except on Claude, where a changed effort would miss the prompt cache. The notes
replace those turns only if all of these hold:

- they were not cut off at the output limit;
- they are at least 200 characters;
- they make the request smaller.

Otherwise the history is kept. The message that replaces the turns holds:

- the latest notes, which carry the earlier notes forward;
- the files the task asks for;
- the checklist.

Every set of notes is saved in `/tmp/ple_work/notes.md`, and the exact removed
history is archived. The instruction and the opening reads are pinned and never
compacted.

### Finishing
When the model answers without a tool call:

- An answer before any tool has run is sent back, twice at most.
- Otherwise the finish check looks, in code, for:
  - deliverables the task names that do not exist, and where a file of that name
    was written instead;
  - faults in the files the task created (see Deliverable checks);
  - files the answer names that do not exist;
  - checklist items not marked done;
  - an answer that announces work still to be done.
- The check also passes on notes worth a look, such as rows that repeat one
  another, or a pole that one table lists on a line which another table gives without
  a point there. A note goes back once: again only when it says something new.
- When the check finds nothing else, an answer given within 5% of the time is
  asked once to recheck the task item by item.

What the check finds goes back in one message, at most `FINISH_ROUNDS` (2) times,
and once more after the limits check or the reviewer has sent the work back, or when
a rewrite took rows or figures out of the register (at most twice). A fault in the files
goes back at most `FAULT_ROUNDS` (2) times running: then the worker keeps it on purpose, or
the check is wrong. An answer to a note with no tool run in between stands. With under five minutes left, the answer
stands.

More checks follow, each with its own rounds:

- **The limits check** (`stages/limits.py`), for tasks that deliver more than
  prose. The model writes `/tmp/ple_work/limits.py`, which opens the delivered files
  and prints one JSON line per limit: the source's words, how many items it tested,
  the worst one, what fails and what it left out. The harness runs it at the finish
  and sends the work back, at most `LIMITS_ROUNDS` (3) times (limits that stay broken go back once more, in short), when:
  - there is no checker, it gives no result, or it opens none of the delivered files;
  - a limit is broken, or was tested on nothing;
  - something is left out without words that stand in the task or in a document.
  Points worth one look are sent once: limits of the run's own register whose clause no
  line cites, a line that quotes several bounds and tests one, or prints only yes or no for
  a limit with a figure, a length exactly on its bound, an item that meets its limit only by
  an exception, a limit that is not in its source's words, a delivered file never opened, and
  a checker that never compares the parts of the delivery with each other (a line and the
  points on it, an outline and its area). What comes up later goes along with the next note.
  While each note leaves fewer points open than the last, up to `LIMITS_MOST` (6) go out.
- **The contact test** (`solids.py`), part of the limits check, for tasks that deliver a
  3D model free of clashes. It lists every pair of solids that touch or overlap, by any
  amount, in a model or in what a script writes. The worker has the same test as
  `/tmp/ple_work/contacts.py`.
- **The saved version** (`stages/improve.py`). The harness keeps the last version that passed, with its
  answer. It is handed over when a later change breaks a limit that it met, or when the time runs
  out in the middle of a change.
- **A scored quantity** (a cost, a length, a weight on top of the limits). A fixed wording finds the
  sentence that says so; where it finds none, the call that lists the task's requests may name one,
  and it counts only when it stands in the task. The worker is then told to compare clearly
  different designs before it builds anything, and to take none that needs an exception.
- **The improvement round** (`stages/improve.py`, off unless `IMPROVE=1`) asks for a better design
  again, at the finish. The worker's own newest checker judges the saved version and the new one,
  and the better one is handed over. It is off because it has not paid: in the seven runs and tests
  where it took place, the best measured gain was 0.004, and twice a design that saved 6 to 10% broke
  a limit that the worker's checker did not see, which cost 0.06. The rule behind it: where a broken limit forfeits the
  design, saving 10% pays only with less than a 10% chance of breaking one. Totals within
  `IMPROVE_GAIN` (5%) decide nothing.
- **The independent check** (`stages/recheck.py`, `stages/verdicts.py`), once, on the design
  that passed the checks above. The worker's checker shares each reading of the worker, so a
  rule that both misread passes there. A second agent with a context of its own gets the task,
  the scan and the delivered files, not the worker's notes or programs, and settles a list of
  limits that code makes:
  - The list holds the task's own rules, the rows of the worker's register that limit or
    forbid something, each with the words of its clause, and what only the worker's checker
    knows. The most telling come first, 64 at most; the log says how many fell off. What is
    about money comes last or is left out. One limit is the harness's own: the parts of the delivery agree.
  - The checker measures the delivery with its own scripts and fills in a table with a line
    for each bound: item, value, bound, verdict, the words that decide. It works results out
    by the method that the documents give, with nothing added: the worker and the note to it
    hold to the same rule, since a value with extras of its own fits no other calculation.
  - Code reads the table. While the check runs, it tells the checker whenever no limit got a
    new line. At the end it sends back limits and figures without a line, verdicts that their
    own numbers contradict, and spacings that stand exactly on their bound, twice at most.
  - The worker gets what is broken, what holds only in the easier of two readings, by an
    exception or with hardly any room, and what the delivery reports otherwise. It settles
    each point by the words of the document.

  It takes at most 8 calls and one more for every two limits, and a quarter of the time left.
  `RECHECK=0` turns it off. `RECHECK_SLICES` (1) deals the list out to several
  checkers, each with about `RECHECK_SLICE` (48) limits. With 0, or where fewer than four
  limits are known, the second agent makes its own list and writes a report instead
  (`RECHECK_TURNS`, 40 calls).

  A rework can break what held before, or repair a limit at one place of two. So the same
  checkers measure the reworked files once more, and what is still broken or new goes back.
  In a free trial a second check took a repaired study from 0.585 to 0.669: it named a line
  that all repairs had turned away from its wall, and a structure that one end still lacked.
  `RECHECK_AGAIN=0` turns it off.
- **The reviewer** (`second_look`), one call with no other context, at the worker's
  own effort. It reads the task, the delivered files, the limits checker with its
  output, and the answer. With a window of 900,000 tokens or more it also reads the
  project's own documents, the drawings the worker looked at and the requirements that
  the delivered register leaves open. It gives two lists: concerns, to settle, and answers
  that are missing or only implied, to write out.
- **The comparison** (`answers_kept`), after the rework that a review asks for: one call
  compares the answers before and after, and names what the rework dropped or watered down
  without a reason.

The graded final message is the model's own answer. A short follow-up to a full
answer is added to it rather than replacing it. When files have changed since that full
answer, the complete answer is asked for once. What the checks still found, an endpoint
without vision, and why a run stopped early go to the run log only.

The run also ends in these cases:

- **Empty replies.** A model that answers with nothing is nudged to call a tool.
  The limit is six nudges in a row, or two once half the time is gone. If the
  model still answers with nothing, the finish check gets one look; if it finds
  nothing to fix, the run ends.
- **No words.** A run that ends with no answer text gets a closing message,
  built by code, that lists the named files that exist.
- **Time almost up.** Five to six minutes before the deadline (less on a short
  task), any stream in flight is cut and a closing call asks for the summary;
  only if it calls tools or says nothing is a second one made with tools off. Shell commands are capped so they end before that.

### Streaming, retries and providers
Every model call is streamed. The following are retried with backoff (5 s to
2 min, then every 2 min until the wrap-up window), and a wait never undercuts the
server's `Retry-After`:

- timeouts and `429` rate limits;
- `5xx` errors and dropped connections;
- streams that end without a finish reason.

Endpoint refusals are fixed and the call repeated:

- `max_completion_tokens` falls back to `max_tokens`;
- a smaller output cap;
- no `cache_control`;
- no reasoning effort;
- no images when the endpoint has no vision;
- a context-length error leads to compaction.

Provider-specific fields survive the round trip: Claude's signed thinking and
cache marks, and Gemini's thought signatures. GPT-6 models use the Responses
API. A tool call that a local model prints as text is run only when the reply is
just the call, and never for a task tool that changes something.

## Deliverable checks

`checks.py` runs in the task container. It opens every file the task created or
changed, including one copied in with an old time stamp. It reports:

- unreadable or empty files, and leftover placeholders;
- a template's unfilled `[_____]` blanks;
- `UNRESOLVED` markers, spreadsheet error values, and formulas with no stored value
  (a note where the task asks for formulas, nothing where it accepts them so);
- a named deliverable identical to its starter file;
- stub functions;
- by file type:
  - IFC headers and entities;
  - DXF sections and an empty modelspace;
  - header-only CSV files;
  - near-empty PDF and DOCX reports;
- for a zip: the members the task lists, plus unsafe or duplicate names and
  stale copies inside it;
- for a delivered register CSV, row by row:
  - whether the document exists, and is not archived or superseded;
  - whether it holds the row's clause and value, compared as numbers (310,000 is
    310000);
  - whether a cell names two documents; where the task allows a row only one, also a title that carries
    the number of another file;
  - which current input files no row cites, whether the row names a document by its file, its title or
    its number (SDC-02 Rev 2);
  - which clauses that set a requirement have no row (`clauses.py` lists them from the
    project's documents and from the standards the register cites). The note names the hundred
    closest by number and first words, and forty once the register has grown from it; `clauses_open.tsv`
    has them all in the same order: clauses that the project's papers cite by their very number, and
    those whose neighbours have rows, come first. A register at the task's limit of rows is asked to
    swap a row, never to merge two;
  - which rows cite a whole chapter although the document numbers the clause;
  - which figures of the cited project clauses stand in no value (`figures_open.tsv`);
  - which rows and figures the last check saw and a rewrite has taken out since.

Rows that repeat one another and items a source table lists that a "one row per X"
table lacks are notes, not faults. Whatever the checks could not inspect (past
400 files, 200 MB, or a zip's first 1,000 members) is logged as not checked
rather than counted as a fault.

## Configuring the model

```yaml
model_api: google-cloud/gemini-4-hydrogen
```

A `google-cloud/<id>` entry contains no API key; the harness reads the key from
environment variables. Optional settings under `env:` in `submission.yaml`:

| Variable | Default | Description |
|---|---|---|
| `REASONING_EFFORT` | model-dependent | `max` for Claude, GLM, GPT-6 and DeepSeek-V4, `high` otherwise; `off` sends none |
| `MAX_OUTPUT_TOKENS` | `65536` for Gemini, else `32000` | Completion tokens per call (lowered automatically if the endpoint caps it lower) |
| `MODEL_CONTEXT_TOKENS` | `131072` for gpt-oss, `1048576` for Gemini, `1000000` for Claude, else unknown | The window; on a small one, tool results and the file inventory are shown shorter |
| `KEPT_CHECK` | `1` | `0` turns off the second look that compares the answers before and after a rework |
| `COMPACT_AT_TOKENS` | `82000` for gpt-oss, `800000` for Gemini, `400000` for Claude, `150000` otherwise | Prompt size that starts compaction; lowered to leave room for output in a known window |
| `TOKEN_BUDGET` | `95000000` | Tokens one run may use, input and output of all calls, cached ones included; `0`: no limit (the contest stops a task at 100 million) |
| `VIEW_IMAGES` | `1` | `0` removes `view_image` |
| `BASIS_FIRST` | `1` | `0` leaves the register to the end: no early list, no early check |
| `LIMITS_CHECK` | `1` | `0` turns the limits check off |
| `IMPROVE` | `0` | `1` turns the improvement round on (a passing version is saved either way) |
| `RECHECK` | `1` | `0` turns the independent check off; `RECHECK_SLICES`, `RECHECK_SLICE` and `RECHECK_AGAIN` change how it runs (see above) |
| `REVIEW_PASS` | `1` | `0` turns the reviewer call off |
| `ASK_LIST` | `1` | `0` turns off the list of the task's separate requests |
| `TEXT_CALLS` | `auto` | Run a tool call printed as text: `auto` only for a model on this machine, `1` always, `0` never |

Everything else is fixed in `config.py`. The design keeps one path through the
code rather than a switch per stage.

## Debugging on your host

To run `serve.py` directly on your host outside Docker:

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
MODEL_BASE_URL=http://localhost:4000/v1 MODEL_API_KEY=$MODEL_PROXY_KEY MODEL_NAME=gpt-oss-120b PORT=8765 \
    .venv/bin/python serve.py
```

Then connect `eval/run.py` to it from the competition repository:

```bash
uv run python eval/run.py --url ws://127.0.0.1:8765 --name proofcheck-engineer --tasks data-center-site-model
```

`diagnostic_serve.py` is a drop-in for `serve.py` in a local run. It writes a
visible transcript of every model reply and tool result; decode it with
`visible_transcript.py`. `python3 local/turn_summary.py <serve.log>` adds up a
run's model calls and costs.

## Tests

```bash
python3 tests/run_all.py
```

The tests use the real OpenAI client against fake model servers (two suites also
start the entry itself), with a real shell and the real task-side scripts. They need no key and make no
paid call (see `tests/README.md`).

## Code layout

`Agent` in `harness.py` is built from one mixin per concern:

| Module | What it holds |
| --- | --- |
| `config.py` | settings, regular expressions, the system prompt |
| `harness.py` | `Agent`: setup and the loop in `run()` |
| `core/gateway.py` | model calls: streaming, retries, fixes for endpoint refusals |
| `core/context.py` | prompt size, compaction, notes, images, the output guard |
| `core/tools.py` | the tools, the checklist and the task's MCP servers |
| `core/actions.py` | the log of changing task-tool calls, the text-call policy |
| `core/budget.py` | the closing summary when time runs out |
| `core/errors.py` | tool error classes |
| `core/schema.py` | a task server's parameter schemas as the model endpoint takes them |
| `core/telemetry.py` | the per-call log and structured events |
| `core/util.py` | pure helpers |
| `stages/intake.py` | the workspace scan and the opening reads |
| `stages/quality.py` | the finish check, the reviewer, the closing answer and `leave()` |
| `stages/basis.py` | the register first: the worker's list of the requirements, checked before it designs |
| `stages/limits.py` | the limits check: the worker's own checker, run on the delivered files |
| `stages/improve.py` | the improvement round, the saved version and the choice between two versions |
| `stages/recheck.py` | the independent check: a second agent that works the deciding results out again |
| `stages/verdicts.py` | the list of limits that it settles, and what code reads from its table |
| `classify.py` | which task tools only read |
| `snippets.py` | programs that run in the task container |

`requirements.lock` pins every package by its hash; the entry installs from it.

`local/submission.qwen.yaml` holds the settings for the 32k-window Qwen server
used in development. `local/submission.bedrock.yaml` is the same for gpt-oss-120b
on a Bedrock endpoint. `submission.yaml` itself is for the declared
`google-cloud/<id>` model.
