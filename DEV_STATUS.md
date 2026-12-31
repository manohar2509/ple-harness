# Development status

## 31 December 2026: the third review (cards N01-N26, branch fixes2-2026-12-30)

All 67 suites pass under a test model and under `gemini-4-hydrogen` (2 tests skipped), and the free start test
passes. None of the changes since `b1d3c5f` has run on a real model.

A paid check of `b1d3c5f` on gpt-oss with a 3 million token cap ran 8 tasks: all reached the cap and 3 delivered
a file. From that: the draft reminder now goes by tokens as well as time, and the closing answer says which
asked files do not exist. A side call now ends after 900 s at most (`SIDE_CALL_SEC`), and checker calls end by the
checker's deadline; both can cut a slow but useful call, which only a run can show.

- Done, offline: N02, N04, N06, N08, N07 (not yet tried against the model endpoint). Their tests cover the main cases of
  each card's acceptance list, not every one (for example recursive objects, an adopted older revision).
- Partly: N03, N05, N09, N13, N14, N16, N17, N18, N20, N22, N23, N24.
- Not done: N01 (contest rules), N10, N11, N19, N21, N26 (paid runs), N12, N25 (evidence and writeup), N15 (needs
  an IFC library).

Later that day: limit states now decide what the worker is told; the request list, image choice, app ranking and
limit rules read the task brief; the file checks took a 1 GB document bomb, a 75 MB drawing and 5,000 files in a 4 GB
container in seconds, at 1.9 GB peak.

Also tested: a required file hidden in an inner zip, patterned zip names, and 12,000 x 9,000 pictures. On a
completely full `/tmp` the file checks cannot start at all. A checker that returns an empty table is still only
logged, as two tests require: it does not send the worker back.

Failure cases for N16, N17, N18 and N23 found two faults in the limits check, now fixed: a rewrite that kept size
and time was not put back, and a process the checker left running could change files afterwards. A 200 MB drawing
was scanned in 4.6 s at 1.1 GB (on the Mac, not in the container). The start test passed after this, once the images were
rebuilt (the egress helper image had to be built for linux/amd64 by hand).

The file's other parts are not done either: the counterexample tests for the rules listed in its section 8 cover
only a few of them, and its open questions (section 12) on cost rates, the token cap and task-side libraries stand.

## 30 December 2026: fixes from the second review (branch fixes2-2026-12-30)

Not run on any model since these changes. All 56 suites pass (1 test skipped) and the free start test in the kit passes.

- Error classing reads the first 4,000 characters with an anchored pattern (a long error stalled the event loop for seconds).
- Tool schemas: a private mark, not the description, says which text stands for an object; a schema that cannot be read
  leaves its tool to `mcp_call` instead of hiding the application.
- `R1`/`R2` rank as revisions; dates do not; a tie tags nothing. A one-line instruction keeps its scan terms.
- A failure in per-turn bookkeeping is logged once and never ends the run.
- A reply cut by a content filter is written again, not joined to its continuation.
- Fallback ladder: effort is dropped last, and the worker's record no longer says the work is over.
- Clash test: more wordings switch it on; a stated tolerance excuses nothing; a connection counts as a joint only
  between structural members. The new wording rules were not scored on a corpus written by someone else.
- Not taken: always appending the closing summary (it would set an answer from before a rework beside the new one).

## 30 December: the task cards (branch `final-2026-12-29`)

The offline gaps found by checking TASKS.md card by card are closed, except those below. 56 of 56 suites pass
(1 test skipped). Nothing since `f18d0f3` has run on a real model.

Left on purpose: the checker keeps 3 GB of address space (T20; 2 GB may fail CAD libraries); a verb after an
unknown first word still reads, as it cannot be told from an application prefix (T12); prompt wording pins stay
until the wording changes (T38); big files are bounded by the scan's own memory cap, not a child process (T25).
Not written: a synthetic IFC contact test (T15; no ifcopenshell here), a `WORK_DIR` setting (T39), a 200 MB
drawing test (T25), and only part of the 32 fake-application cases (T13).

Later, by the user's choice: paid runs (T03, T23, T24), artifacts, entry name and freeze (T10), writeup tooling
and dead-code removal (T35, T36), and the writeup draft.

## 29 December: eleven fixes from the audit of b297e96 (branch final-2026-12-29)

The fixes were made offline; **no task has been scored with them.** One `kit check --cancel-test` of this branch on
gemini-4-hydrogen (29 December, about $0.07 at list price) passed model, listen, smoke, MCP and cancel, with no request refused.
It shows that Gemini takes the tool list for a one-tool application with no parameters, not for richer application schemas. 44/44 suites pass on Python 3.12; `import serve` works.

Later on 29 December, offline and after that check (so not part of it): a hash-pinned requirements.lock and an import test
(T10, without renaming the entry); one read/write classifier in classify.py (T12); prompt cleanup (T17); purpose labels on
model calls (T27 item 6 only). 47 suites pass. The image builds. Not run on any model.

Then, still offline: the gaps in T01, T02, T05, T06 and T17, and cards T13 to T16, T18 and T20 to T22, each in its own
commit. Parts left out: T13 has 8 tests of my own, not the research's T1-T32 list, which is not on this machine; T15's joint
logic ran on stand-in objects only (no IFC library here); T18 has no ROW_RULES line, precision rule, input-file exclusion or
20-instruction corpus; T21 reads no annex letters; T14 adds no outline. Not run on any model.

29 December, after these commits: a second `kit check --cancel-test` on Gemini 4 Hydrogen (approved by the user, guard at
$0.95, about $0.07) passed model, listen, smoke, MCP and cancel; the guard refused no call. It shows the harness starts and
answers, not that any card changes a score.

29 December, after an audit of all 40 cards: seven gaps closed offline (T01 crash before the first reply, T14 a standard title
over a project name, T15 the task's own clash tolerance, T16 the model's scored sentence preferred, T17 one margin figure,
T18 the scan reads task.md, T27.7 no model call in a mechanical cleanup). Not run on any model, so the last kit check does
not cover them. The audit: 10 cards done, 14 partly, 16 not started.
Each fix has a test that failed before it.

- A refused request no longer ends the run: task tool schemas are declared in the subset endpoints take, the broker's arguments are a string, an unknown 400 gets a fixed fallback ladder (T01).
- Neither does an unreadable stream event, a crashing stage or tool (T02), or repeated malformed tool calls (T11).
- Supplied inputs no longer count as delivered in a nested task folder (T04). Long command output shows about 59,000 characters again (T06).
- The coverage check survives a missing output at the first finish (T19). An exit that cannot verify keeps the newer files (T07).
- The graded message stays the latest complete answer (T05). Not done: comparing answers after a long rewrite.
- Task applications: no stale session id, a late server is reached (T08). A change refused for its session is still not resent by itself, unlike the card: an existing test guards that.
- Large scans are viewed within memory (T09). Writing long content no longer stalls the event loop (T33).
- Not done from T06: a saved output can still be pruned past 100 MB while a message names it.

## 26 December: what the second whole runs changed

Two whole runs without a paid model (roof deck 0.369, cable sizing 0.86 to 0.90 with its written criteria not yet judged) each lost points to the harness itself:

- The reviewer asked for the finer model of a report, although the task's own text lists what the model holds. The worker followed, and two reported forces left the range
  that the task's method gives. Reviewer, checker and worker are now told that the method in the task's text is settled and that what it lists is the whole of it (`config.py`).
  The same request answered again by fresh reviewers: one of two still asked for the other model with a first wording, none of one with the final wording.
- The checker set a motor current of the project's own schedule aside for a code table that it knew from memory, and the worker gave in when the point came back. Now a figure
  that a document of the project prints for an item stands, and a standard that is not among the documents breaks no limit. Tested on wording only.
- A row that a rewrite dropped is named by its value where the register has no column for its words (`checks.py`).

- **Limits that share a row (after the fourth roof-deck run, 0.386).** The design met every rule; the gate closed for one row, "max 14 rectangles; 6 ft module": the grader does
  not take the 14, and one such figure costs the whole row. Where the task's own words judge a row whole (`register_rules`, "whole": 3 of the 29 public tasks), the audit
  names the rows that join limits and asks for a row for each (`name_joined`, at the first look at the list and once at the finish); in a full register the room comes from
  joining rows that only give data. Nothing is said elsewhere: on 13 saved registers of five other tasks joined rows cost nothing, and splitting all of them lowered one
  task's agreement from 0.88 to 0.78. Two fresh agents with this note alone took the same package from 0.386 to 0.857.
  **Confirmed by a fifth whole run (26 December, 15:12 to 19:46, free, Claude in the model's place): 0.836 officially.** Every hard rule met, every hard requirement
  found in the register, 223,062 USD; one point missed (the governing load case of one zone). Before its independent check the same package had 0.371: 28 deck cells lay
  over framed openings, the checker found them, and the worker laid the zones out again. This is the version to go on with; no Gemini run has been made with it yet.
- **After the paid Gemini run of 26 December (0.329, $8.40).** The design missed one point; the register gate closed for two rows. The formula's coefficient 0.43 had been
  named only inside a list of 370 figures, and a row citing "2-4.4, Table E-1" was credited to neither. Two short notes now: formulas whose decimal coefficient no row
  holds, and (where the task judges a row whole) rows that cite a table beside another clause. Both applied by script to the paid package: 0.83. 34/34 suites on both
  Pythons, start test passed. NOT shown: that a model acts on the notes; no run since.

**25 December, evening: figures that a register leaves out (uncommitted).** Four whole runs of this branch with Claude agents in the
model's place (`pilot-runs-2026-12-25/whole-runs-standins`) ended in a draw with the earlier versions: 0.683 against 0.686 on average
(roof deck 0.357 against 0.271, fire-test memo 0.702 against 0.625, cable sizing 0.856 against 0.893, permission memo 0.818 against 0.955;
one run each). The roof deck met every hard rule of the design and still got nothing for them, because three figures had no row in its
requirements register: a design task counts a hard rule only where its row is there too. The paid electrical run of 24 December had lost
its gate the same way, by one row. So the register audit (`checks.py`) now also reads from the document to the row:

- `open_figures`: the figures that a cited clause of the project's own documents prints and no value on that document holds (a coefficient
  beside its result, a capacity beside the one that governs). They are named at the first look at the worker's list, and once more at the
  finish, when the design is settled; `/tmp/ple_work/figures_open.tsv` has them all.
- `words_for_figures`: rows that put words where their clause takes the figure from another document ("fault current as scheduled").
- A register at the task's limit of rows is no longer asked for more: agents then merged rows, and a row with two rules is judged as one.
- `closest`, `in_short`: the note on clauses without a row named 20 of them, those with a figure first. A whole free run of the electrical
  study lost its gate to a rule without a figure (where underground is required) that stood on line 333 of 924 of the full list, though the
  clauses beside it had rows. The note now names 100 by number and first words, and what stands beside clauses with rows, or in a chapter
  that a row cites, comes first. Leaving out one hard requirement at a time on four recorded registers: 88% named, 39% before.
- `headings_cited`: a row on "Chapter 4 (area cost factors)" is told the clause that says it, 4-1.1 (the other lost row of that run).
- `TABLED`, `named` (`clauses.py`): the second whole run of the roof deck met every hard rule again and lost its gate to two other rows. One
  was the table with the roof's live load: the project cites it as "UFC 3-301-01 Table E-1", and the list followed only numbers like 2-4.5.
  Tables and figures with a short number are followed now, and a clause that the papers cite by its very number is named among the first
  ("Table 3-1" is not paragraph 3-1): 98% of the left-out requirements are among the hundred named (88% without this), 88% among the first
  forty (67%).
- Among rules, a numbered clause counts without a figure or a "shall" too (`rules` in `clauses.py`): a method such as "9.6 Recovery. The unit
  shear of an element is ...". Checked against the graders of nine public tasks with a register, six of them never used before (outside the
  harness, `whole-runs-standins/checks/coverage.py`): 136 of their 143 hard requirements and 375 of all 405 stand on the list with the
  document and number that a row would copy. The rest are scans, data tables and steps of worked examples.
- `names_two`: the other lost row was right, but its document cell also held the number of another file (the stock list prints the maker's
  "B-36", which is the catalogue's name), and a row that names two documents is credited to neither. Told only where the task allows a row
  one document (`register_rules`).

The same free run of the electrical study (0.333 as delivered, 0.428 with those two rows) showed three more things, changed since:

- A rule that has something provided (a manhole near every riser pole) was tested by worker and checker alike on "the nearest structure or
  terminal", so two circuits have none. Both instructions (`config.py`) now ask for the very thing at every such place. A checker with the
  new sentence, on the same files, reports the missing ones; the one in the run had passed them.
- Two false alarms went back 8 and 10 times. A file of the task folder that the text goes on to name after the zip's list is an input
  (`archive_specs`, `later`); a row of the register that stands as it was has lost nothing, and "EB20-5" is no figure of -5 (`rows_lost`).
- `FAULT_ROUNDS`: a fault in the files goes back at most twice running. One that goes away and comes back counts anew.

Tried on the saved roof-deck package, with an agent that saw only the harness's message: 0.357 -> **0.841** on the task's own grader, the
design unchanged. The wind package's register went from 28 to 32 of its 33 hard rows (its design fails other rules). Also new since these runs: rules that set a size by a method rank with
those that set a figure on the checker's list, and a row read from two files is one entry (`stages/verdicts.py`).

**25 December, afternoon: a guard for the contest's token cap (uncommitted).** The contest stops a hidden task at 100 million tokens,
input and output, and does not say whether cached ones count. All of them count here (`core/budget.py`, `TOKEN_BUDGET`, 95 million):

- the calls of the checkers and the side calls count too, and a stream that breaks off counts by estimate;
- the history is condensed earlier once 60 more calls of its size no longer fit, which starts at 47 million used;
- with room for fewer than 40 calls the model is told how many are left;
- a call that would take what the closing summary needs is not sent, and the run ends with that summary;
- a checker leaves room for 25 calls of its worker: the repairs after its report.

The largest of 80 recorded runs used 38 million, so none of them would have met the guard. In a simulation of a model that never stops, at the
real sizes, the run ends at 94.5 million after 250 to 340 calls, with an answer. `tests/test_token_budget.py`; 34 of 34 suites pass.

**25 December, after review 8 (branch `review-8-2026-12-25`, uncommitted): the independent check settles a list.** The
review and the results of the trial are in `../DEEP_REVIEW_8_2026-12-24.md` (section 8). One paid call of the check alone on Gemini
($0.95) ended without a verdict, see "Open". Changed, each generic (no grader is read, nothing knows a task):

- **A list and a table** (`stages/verdicts.py`, new; `stages/recheck.py`): code makes the list of limits (the task's own rules,
  the rows of the register that limit or forbid something, what only the worker's checker knows, and that the parts of the
  delivery agree), 64 at most. The second agent measures the delivery and fills in a line for each bound. Code sends back
  limits and figures without a line, verdicts that their own numbers contradict, and spacings that stand exactly on their
  bound. The broad check without a list stays for work with fewer than four known limits.
- **One checker, not four.** `RECHECK_SLICES` can deal the list out to four agents. In the trial they found no more of the known
  faults than one, for three times the tokens. So the default is 1.
- **The documents' own method.** Worker, checker and the note between them now say: report what the method of the documents
  gives, with nothing added. In three of the saved packages a pull calculation with extras of its own no longer counted as the one the
  standard asks for, which cost a hard limit each time; and a first version of our note made a worker add such extras.
- **Points on lines** (`points_on_lines` in `checks.py`): a note where one table lists poles, supports or joints on a line that
  another table gives without a point there.
- **Agreement of the parts** (`apart` in `stages/limits.py`): a checker that never compares two parts of the delivery is told so.
- **A look after the rework** (`RECHECK_AGAIN`, on by default): the same checker measures the reworked files once more, 8 calls and
  one more for every 8 limits. What is still broken, or was not named before, goes back once.
- **The table is read while the check runs** (`converse` in `stages/recheck.py`): from a third of the turns on, each time that no limit
  got a new line, the checker hears which ones have none. On Gemini a check that was cut off at call 21 had measured a lot and written
  nothing. It is also asked to work in portions of ten limits.
- **The last call of a check keeps the tools.** With tool choice "none" in the middle of a talk Gemini read the whole prompt uncached, six
  of six times in the paid runs, for up to $0.48 (tools stand at the front of its prompt). The saving is not proven on Gemini yet. The
  compaction notes (`core/context.py`) still use "none".
- **No money on the list** (`about_money` in `stages/verdicts.py`): a row whose clause is full of wages and prices goes too. One such row
  sent Gemini through the price papers for half of its reading.
- **Every item keeps its reason** (`findings` in `stages/verdicts.py`): a point with several items carried only the first one's.
- **Rules without a figure** (`WORDED` in `checks.py`): how something is placed or meets what stands beside it, and bounds that are
  another quantity. The list and the note on untested rows both dropped them before.
- **Documents told apart** (`cites` in `checks.py`): clause 1.3 of one document is not clause 1.3 of another.
- **Ranking** (`limit_list`): rows on a part that the task names, and the project's own rulings, come before general rules.
- **An error inside the check** no longer ends the run: it is logged, and the delivered files go back to what they were.
- **The entry did not start with the contest's packages.** `config.py` imported `httpx`, which the pinned `openai` 3.26.1 no longer
  brings (it has `httpx2`). **The commit `aa2a207` has this fault: every task would score 0.** It was never pushed. Fixed with
  `openai.Timeout`; `tests/test_packages.py` compares all imports with `requirements.txt`.
- **A pattern that did not end** on a long word without a digit (item names in `stages/verdicts.py`, new and never committed).
  `tests/test_patterns.py` tries every pattern of the entry and of its scripts. Two slow ones in `checks.py` are gone as well.

Results, with Claude Sonnet standing in for Gemini, one run each: 15 of 17 known faults found on five saved deliveries, and a new code
check names a 16th. A repair from the same start (0.467) scored 0.585 after the new check, 0.568 after the broad one, 0.547 with a first
wording. All three repairs skewed the entry of one line, against a clause that no list had. A second check of the 0.585 package with the
completed list named that and the other fault that was left, and the next repair scored **0.669** (the grader's reference design: 0.641).

33 of 33 suites pass, on the Mac's Python and on Python 3.12 with only the packages of `requirements.txt` (and `pypdf`, which the
tests read their files with). The real entry starts and ends cleanly in the contest's kit with a free stand-in for the model
(`bash ../start-test/start_test.sh`, two minutes; it fails on `aa2a207`). Run both before a commit, not only the suites with the Mac's Python:

```bash
uv run --no-project --python 3.12 --with-requirements requirements.txt --with pypdf python tests/run_all.py
```

**Open:** whether Gemini finds the faults. The one test (25 December, the check alone on the saved package of the paid run) hit its cost
stop at $0.95, after 21 of 26 turns, before Gemini had written a line. The approval is used up. A full check takes $1.20 to $1.70, and $0.30
more for each call that misses the cache by chance (3% of them). Evidence: `../pilot-runs-2026-12-25/gemini-check/`.

**24 December, after review 7 (uncommitted): the outside edits checked, and hard limits that slipped through.** The review is
in `../DEEP_REVIEW_7_2026-12-24.md`. No paid call was made for it. Another tool edited most modules at 20:24; its sound
changes stay, its regressions are repaired. Changed since, each generic:

- **Scripts for the container** (`LIMITS_SCRIPT`): they cannot import harness modules. Constants go in with `repr(...)`.
- **The task's own rules** (`rules` in `stages/limits.py`): a sentence of the task that orders or forbids something, is not about
  the papers to hand in, and that no line of the checker holds, is named once.
- **A broken limit that stays** goes back once more, in short (`LIMITS_STILL`), then the answer stands.
- **A checker that tests less than before** is told so (`weaker_tests`).
- **Clause numbers** (`clause_words`, `same_clause` in `checks.py`): the number of a revision is no clause.
- **Prompts:** coverage both ways, one requirement to a register row, the document's own figure.

30 of 30 suites pass. Not measured on Gemini.

**24 December, after review 6 (uncommitted): why the scores stay below 0.4.** The review is in
`../DEEP_REVIEW_6_2026-12-24.md`. No paid call was made for it. Changed, each generic:

- **The register first** (`stages/basis.py`, new; `BASIS_FIRST=0` turns it off): where the task asks for a
  register, the start notes ask for it as a step of its own before the design, in
  `/tmp/ple_work/requirements.tsv`. The harness compares the file with the documents as soon as it is written
  (four versions at most) and asks for it after 10, 20 and 40 turns without it. Both notes also name the current
  documents that use the task's words and that no call has opened yet. In the paid run the model wrote
  the register inside its build script and had 26 of the 39 must-have rows.
- **Long results** (`page` in `core/tools.py`, `guard` in `core/context.py`, `clip_lines` in `core/util.py`): 60,000
  characters each and 160,000 a turn on a wide window (24,000 before). A read ends at a whole line and says where to go
  on; the output of a command or an app tool names the lines it leaves out and the call that shows them. In the paid run
  11 results were cut and the model opened none of the saved copies.
- **Clause texts** (`clauses.py`): up to 1,000 characters in the first list (220 before), " …" where a text is cut.
- **Regulations** (`regulation` in `clauses.py`): marks that run on in the line of a heading, appendices, roman
  numerals, headings of PDF pages, codes with their own numbers inside a section. Paragraph letters out of order in
  the regulation files of the development tasks: 24% before, 8% now, nearly all of them in PDFs with two columns. A
  paragraph that a paper cites by its number is on the first list.
- **Register check** (`checks.py`): a document is recognized by its number ("SDC-02 Rev 2"), one section of a
  specification is not taken for the next one, exponents, shares, circuit names and pairs of coordinates are read as
  what they are, and each piece of advice goes out only with the fault it belongs to.

Tested without a paid model: 30 of 30 suites (`tests/test_basis.py` is new). A whole run on
`roof-deck-design` with a Sonnet stand-in scored 0.27: one hard limit failed (zones over roof openings) and six met
limits had no accepted register row (review 6, section 6). Not measured on Gemini.

**24 December, after the paid run of review 5 (uncommitted).** One run of the electrical routing
study on Gemini 4 Hydrogen: **0.361** (0.336 before), $10.24. The best version on the way scored 0.479
offline. Causes and numbers: `../DEEP_REVIEW_5_2026-12-24.md`, section 7. Changed since, each generic:

- **Register hints** (`checks.py`): a hint never asks to replace a figure by words. It did, and the
  worker damaged 21 right rows.
- **Register guard** (`checks.py`, `rows_lost`): the finish check compares the register with what the
  last check saw, and names rows and figures that a rewrite took out. That earns up to two more finish
  rounds (`takebacks` in `stages/quality.py`). The whole list of open clauses goes out only until the
  register has grown from it.
- **Limits check** (`stages/limits.py`): a listed limit counts as tested only when a line of the
  checker cites its clause, or holds its number in the same words. A line that quotes several bounds and
  tests one is sent back, unless another line of the same clause tests the rest. A line that prints only
  yes or no measures none of the figures in its words. `LIMITS_FORM` asks for one line for each bound, and
  for a test of each part alone where two parts of the delivery describe the same thing. The words that
  allow an exception count wherever the line quotes them, a worst item beyond its bound is also seen in
  the value/bound form that Gemini writes, and a chosen length exactly on its bound gets a hint. What meets
  its limit only by an exception is named once, to be avoided where that costs little. Points on lines that
  the worker adds later go along with the next note.
- **Improvement round** (`stages/improve.py`): **off by default now** (`IMPROVE=1` turns it on). In the
  seven runs and tests where it took place, the best measured gain was 0.004, and twice a cheaper design
  broke a limit that the worker's checker did not see (-0.06 each, also with a note that weighs the saving
  against the risk). The hint at
  the start (`OBJECTIVE_HINT`) still asks to compare designs before building, and to take none that needs
  an exception.
- **Scored quantity** (`stages/limits.py`, `scored_words`): the first side call also names the sentence
  that ranks valid results by a quantity. Code takes it only when it stands in the task. It starts the
  improvement round where the fixed wording (`OBJECTIVE`) sees nothing.
- **Independent check** (`stages/recheck.py`): limits on what is built first, copied values last; it
  starts from the requirements list and is told when half of its calls are used and when six are left. It
  also names what passes only by an exception, and leaves out that another design would be cheaper.

Tested without a paid model: 29 of 29 suites. The new tests for the first three fail on the old code. On
the 29 public instructions the wider wording changes one result, the one that was missed. Free tests with
Sonnet stand-ins, which got the package of the paid run and the harness's new notes, graded offline:
0.361 to **0.568**, four of five graded circuits inside every limit (two before). One task, one run for
each way. Not measured on Gemini.

**24 December, after review 5 (uncommitted):** the review is in
`../DEEP_REVIEW_5_2026-12-24.md`. No paid call was made for it. Built, each generic (nothing reads a
grader or knows a task):

- **File reader** (`readers.py`): text copies that keep the form of each kind of engineering
  file: tables row by row, layers and positions on drawings, sections and storeys in building
  models, solids and assemblies, real dates and units in workbooks, form values, comments. The
  scan, `read_file` and the finish checks share it. Blind test on copies alone: 65 of 104
  questions before, 93 after.
- **Drawings to look at:** `view_image` also takes DXF, Office files, SVG and a picture inside a
  Word file, and a part of a page (`region`).
- **Independent check** (`stages/recheck.py`): once, after the search for a better design, a
  second agent with a context of its own takes only the delivered choices and works the deciding
  results out again. `RECHECK=0` turns it off.
- **Reviewer:** two lists (doubts, and answers that are missing or only implied), then a
  comparison of the answers before and after (`KEPT_CHECK`). On the fire-test memo the old
  reviewer lowered the score from 0.77 to 0.63; the new one keeps it at 0.77.
- **Two readings of a rule:** the note after the independent check says what to do: meet both
  unless the documents rule the stricter one out, it breaks another limit, or it costs more than a
  fifth.
- **Prompt:** each answer in its own sentence; of each finding and decision the rule, why, what
  follows, and who has to do what.
- **Improvement round:** leaves a design alone where every design that meets the rules earns the
  full score, and keeps margins on limits that rest on the worker's own analysis.
- **Requirements list:** a document's own title is no clause, nor is a sentence that wraps just
  before a number ("specified in UFC" / "3-501-01. The ..."); words in a clause's title count more
  when a long standard is searched. Every numbered note of a drawing and the property sets of
  building models are on it. It holds 254 of the 281 hard rows of ten development tasks (90%).
- **Register check:** names rows with a thousands comma ("$310,000" can be read as 310 and 0) and
  rows on a model without a value, and takes "Note 1" and "Table 1" for two clauses.
- **Limits check:** a limit restated in short words passes when its figure and words stand
  together in the source.
- **Small ones:** a note that quotes a building model is no longer cut as one; the harness's own
  files moved to `/tmp/ple_work/saved`, since a worker chose the old name for its delivery.

Tested without a paid model: 29 of 29 suites, scans of 23 workspaces in six container families,
and whole runs by isolated subagents (Sonnet as the worker): electrical wire schedule 0.893, civil
site model 1.000, structural diaphragm 0.305, fire-test memo 0.769, permission memo 12 of 13
criteria. The register check came after these runs. The paid run above is the only one of this version
on Gemini.

The structural development task cannot show progress: its grader gives wall line E2 a normal that
points into the building, so a correct analysis fails its reaction checks (review 5, section 4).

**23 December, after review 4 (uncommitted):** the review is in
`../DEEP_REVIEW_4_2026-12-23.md`. All of its fixes are built, each generic (no task's
grader is read, and nothing is tuned to one development task):

- **Contact test** (`solids.py`): for tasks that want a 3D model free of clashes. It lists
  every pair of solids that touch or overlap by any amount. The worker has the same test,
  and the harness runs it at the finish. On the two zero-scoring packages it finds 15 and
  22 pairs, and none on the same designs with 3 mm gaps.
- **Requirements list** (`clauses.py`): the clauses that set a requirement, from the
  project's documents and the standards the register cites. A register that leaves some out
  is sent back with their names. It holds 242 of the 281 rows (86%) that the graders of ten
  development tasks look for.
- **Long history:** Gemini compacts at 800,000 tokens instead of 400,000, thought signatures
  are no longer counted as text, up to 90 pictures stay in view, and the notes carry every
  limit and what the drawings show.
- **Replies cut off at the output limit:** the limit is 65,536 tokens on Gemini; a reply that
  went to thinking alone is asked for again in one small step.
- **Limits check:** stricter on exceptions, on checkers that stop early and on delivered files
  that were never opened; it goes on while each round leaves fewer points open.
- **Improvement round** (`stages/improve.py`): where the task scores a quantity, the passing
  version is saved, clearly different designs are asked for, and the worker's own checker picks
  the better one. (Off by default since 24 December.)
- **Reviewer:** with a wide window it reads the project's documents, the drawings and the
  requirements the register leaves open.
- **Reading:** IFC text, deleted Word text, sheet names in prefixed workbooks, picture pages
  inside text PDFs, more DXF text.
- **Runtime faults:** repeated tool-call ids, refused effort levels, over-long requests, clean
  403/404 results that may be sent again, loops of the same call, an outdated final answer.

Tested without a model: 29 of 29 parts of the test suite (382 scenario checks), `kit check`
with a stand-in, the limits check on four saved packages in their own containers, and a whole
scripted run of the mechanical task, where a broken last version was replaced by the saved one.

**Paid run of that version (mechanical, 23 December): 0.9255**, after 0.000 twice. About $3.77 at
Google's listed prices, 33 minutes, 81 model calls. One run of one task; the files are in
`../pilot-runs-2026-12-23/mechanical-after-review4-fixes/`.

| Run | Score | Overlapping pairs | Route | Rule violations | Cost |
|---|---:|---:|---:|---:|---:|
| Pilot | 0.000 | 15 | 226.5 m | 6.7% | $2.66 |
| Rerun | 0.000 | 22 | 393.0 m | 8.2% | $3.14 |
| After review 4 | 0.9255 | 0 | 193.7 m | 7.4% | $3.77 |

- The first complete version already graded 0.922 offline: no overlaps (1.5 mm gaps, and the
  contact test inside the model's own checker) and shared branches, 244.8 m.
- Improvement round 1 found one branch for each pair of rows: 193.7 m. Round 2 found nothing
  better and changed no file. The two rounds cost $0.56, the reviewer $0.26 (no doubt raised).
- What is left cannot be won from the task text: 16 of the 21 violations are sprinkler heads that the
  drawings place low, 5 are a 300 mm access rule that the task does not state.
- Since that run only the wording of the improvement note changed: the final answer is to be
  written for a reader who has seen no earlier version.

Not measured with this version: the electrical (0.336) and structural (0.257) pilots, which the
requirements list is meant to help, and any rubric or application task.

**23 December, after the four Gemini 4 Hydrogen pilots (uncommitted):** the pilots
scored 0.257 (structural), 1.000 (civil), 0.336 (electrical) and 0.000 (mechanical),
mean 0.398. The review of those runs is in `../DEEP_REVIEW_3_2026-12-23.md`. Built since:

- **Limits check** (`stages/limits.py`): the model writes a checker that opens the
  delivered files; the harness runs it at the finish and sends broken, untested and
  unexplained limits back.
- **Register:** the prompt asks for title plus file name and plain digits; the check
  compares values as numbers and lists current files that no row cites.
- **Finish rounds:** formulas are judged by what the task asks, a note goes back once,
  and a leftover file fault no longer keeps the reviewer from running.
- **Workbooks:** every value stays under its own header, and a formula without a stored
  value is shown as the formula (0 of 211,000 rows misplaced on the development inputs).
- **What the side checks see:** every sheet and file once, PDFs included, with any cut
  stated. Before, the electrical workbook lost four sheets and each zipped file showed twice.
- **Entry:** `submission.yaml` declares `google-cloud/gemini-4-hydrogen`.
- **Small ones:** an effort level refused for a side call no longer turns effort off for
  the whole run, and images the task names are opened first.

Tested without a model: all suites, `kit check` with a scripted stand-in, and replays on
the four saved packages.

**One paid rerun since (mechanical, 23 December): 0.000 again**, about $3.14 at Google's listed prices. The model's
checker was honest and every limit passed, but its 22 joints overlap by 1 mm, inside the
task's 2 mm allowance, and the grader counts any contact. With 3 mm gaps the same design
scores 0.609. The three causes found then (no contact test, no search for a better design,
history summarised too early) are fixed; see above.

**18 December lean redesign (uncommitted):** the harness is now one loop. Removed:

- the reviewer;
- the requirement ledger and the state store;
- snapshots and the incumbent;
- the completion audit;
- the separate finish gates (unread documents, instruction, read guard, claims);
- about 130 environment switches.

Six model settings remain, plus the endpoint's three (`MODEL_NAME`,
`MODEL_BASE_URL`, `MODEL_API_KEY`). Added:

- a short system prompt;
- a `todo` checklist tool, kept across compaction and checked at the finish;
- one finish check in code, of at most 2 rounds;
- direct MCP tools up to 128;
- tool-result and inventory sizes taken from the context window.

Code is down from 10,196 lines to 6,899. Offline results: 17/17 suites pass, with
298 scenario checks. `kit check` with a scripted local model passes build, model,
listen, smoke, MCP and cancel. No paid or real-model run has been made, so the
score is unmeasured. The previous harness is saved in
`../backups/ple-harness-before-lean-20261218/`.

**18 December current review:** the user approved a $67 total estimated-spend
ceiling; the estimate before the matched sample comparison was $59.83.
Run 17 measured five tasks (mean 0.019231). Run 18 measured four tasks
(subset mean 0.003896); fire was cancelled before grading and is unmeasured.
The current uncommitted profile uses high worker effort, ledger off and reviewer
inspection cap 14, unlike run 18's medium/ledger-on/review-24 configuration.
New fixes cover stale context retries, reviewer memory namespaces, truthful
working-state checks and model-facing source coverage. See section 9 of
`../HARNESS_DEEP_REVIEW_2026-12-17.md` and the current comparison reports under
`../review-live-2026-12-17/`. The notes below are historical snapshots; their
earlier budgets, authorizations and unmeasured statements do not supersede this
update. Live comparison results will be recorded separately from offline tests.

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
- The entry declares `google-cloud/gemini-4-hydrogen` (since 2026-12-23; before that
  `google-cloud/gpt-oss-120b`). Local Qwen, Bedrock gpt-oss, and GLM-5 trials are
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

### Further work the same day (cards T41-T71 of the second review)

All offline; nothing here has run on the real model. `tests/run_all.py`: 63 of 63 suites, 2 skips counted.

Done: T41 (with a CLASH line in the asks call), T43, T44, T48 (empty keep-alive events are skipped), T49-T55,
T57-T66, T69 (all but the keep-alive ping), T56 (all but a `resources/read` fake).

Done differently from the card, on purpose:
- T41.4: `STRICT_CONTACT` is kept, so joints count where the task says that any contact counts.
- T42.3: application text is still classed, with narrower words; the card asked to class only harness text.
- T47.4: the closing summary is not always appended: it would put a stale design beside a newer one.
- T54-T55: a file under `codes/` or `references/` counts as reference unless its name says project criteria.
- T63: only the loop's recovery changed; a model that never answered is still reported as an error.
- `tests/test_general_fixes.py`: the 404 body is "not found" because a refusal that names the session is now sent once more.

Not done:
- T45, T46: paid runs and the entry name, which are the user's to approve.
- T67, T68, T70: ideas that the review says to measure with paid runs first.
- T71: dead code and merged resolvers, which the review places after the submission.
- T59.10: a failed undo after a cancel is logged, not retried through local file operations.
- T59 and T60 have tests for some rows only; T60.3 looks for a specification's headings in the delivered text,
  not for a guide specification in the task folder. T53 adds the records, not fresh copies of named documents.
- T57, T66 acceptance measurements (memory, scan time, PDF text length) were not taken.
- The review's own corpora (clash, objective, outputs) are not in the repository, and no held-out corpus was
  written for the new word lists, so their recall and false positives are unmeasured.

## 30 Dec, leftovers of T56, T59 and T60

Closed, with tests in tests/test_round2_gaps.py: a server resource can be read (T56); the T59 rows that had no test;
specification leftovers are also named when the task folder holds a guide specification (T60). 64/64 suites pass under
both model names and the start test starts. No model was used. Still open: T45, T46, T67-T71 and the T57/T66 speed
measurements.
