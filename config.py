# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Settings read from the environment, regular expressions and prompts."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import posixpath
import re
import shlex
import sys
import types
from typing import Any

import openai
import checks
import intake
import taskbridge

try:
  from PIL import Image
except ImportError:  # without Pillow the harness runs, but cannot view images
  Image = None

MODEL = os.environ.get("MODEL_NAME", "")
# The model's highest reasoning level: max for Claude, GLM, GPT-6 and
# DeepSeek-V4, high for the others (Gemini refuses max). REASONING_EFFORT
# overrides it.
MAX_EFFORT_MODELS = ("claude", "glm", "gpt-6", "deepseek-v4")
EFFORT_SETTING = os.environ.get("REASONING_EFFORT")
EFFORT = (
    None
    if EFFORT_SETTING == "off"
    else EFFORT_SETTING
    or ("max" if any(m in MODEL.lower() for m in MAX_EFFORT_MODELS) else "high")
)
# OpenAI's GPT-6 models only support function tools combined with
# reasoning_effort on the Responses API. Other models also switch to
# /v1/responses if /v1/chat/completions returns a 400 directing them there.
RESPONSES_MODELS = ("gpt-6",)
RESPONSES_ONLY = re.compile(
    r"/v1/responses|not supported.{0,80} in /v1/chat/completions"
)
# Claude reuses a cached prompt prefix only where a request marks one
# (marked()); other models cache on their own.
CACHE_MARK = "claude" in MODEL.lower()
COMPACT_AT_TOKENS = int(os.environ.get("COMPACT_AT_TOKENS", "150000"))
TOOL_RESULT_CHARS = int(os.environ.get("TOOL_RESULT_CHARS", "30000"))
# MCP tools are offered as functions up to this many characters of JSON in all
DIRECT_MCP_CHARS = int(os.environ.get("DIRECT_MCP_CHARS", "24000"))
MAX_DIRECT_MCP = int(os.environ.get("MAX_DIRECT_MCP", "16"))
MCP_CATALOG_CHARS = int(os.environ.get("MCP_CATALOG_CHARS", "6000"))
# functions one request may offer (OpenAI's limit), the built-in ones included
MAX_TOOLS = 128
KEEP_RECENT_RESULTS = int(os.environ.get("KEEP_RECENT_RESULTS", "12"))
# Compaction goes down to this share of its threshold, so that history is
# rewritten (and the prompt cache lost) rarely rather than every turn.
COMPACT_LOW_SHARE = 0.6
FINISH_MARGIN_SEC = 180
# view_image (VIEW_IMAGES=0 turns it off): the longest side sent to the model
# (IMAGE_MAX_SIDE), the tokens one image is counted as, and how many images the
# conversation holds before all but the newest few are dropped
VIEW_IMAGES = os.environ.get("VIEW_IMAGES", "1") != "0" and Image is not None
IMAGE_MAX_SIDE = int(os.environ.get("IMAGE_MAX_SIDE", "2000"))
IMAGE_TOKENS = 1600
MAX_IMAGES = 8
KEEP_IMAGES = 3
# images the conversation holds before the old ones are replaced by a note. That
# rewrites an old message, so the prompt cache misses from there on: keep it high.
# A small window needs a low one (8 was the earlier value).
IMAGE_HOLD = int(os.environ.get("IMAGE_HOLD", "24"))
MAX_VIEW_BYTES = 60_000_000
IMAGE_GONE = "[image removed to save context; call view_image again if needed]"
# an endpoint's error that says it cannot take the images
IMAGE_ERROR = re.compile(r"image|vision|multimodal|mmproj", re.I)
if Image is not None:
  Image.MAX_IMAGE_PIXELS = 250_000_000  # large drawing scans
# renders part of a PDF page, in the task container, with what it has
PDF_RENDER = """
import subprocess, sys
path, page, out, side = sys.argv[1], int(sys.argv[2]), sys.argv[3], int(sys.argv[4])
left, top, right, bottom = map(float, sys.argv[5:9])
try:
    try:
        import pymupdf
    except ImportError:
        import fitz as pymupdf
except ImportError:
    subprocess.run(["pdftoppm", "-f", str(page), "-l", str(page), "-r", "200",
                    "-png", "-singlefile", path, out[:-4]], check=True)
    print("WHOLE")
    sys.exit()
doc = pymupdf.open(path)
if not 1 <= page <= len(doc):
    sys.exit(f"the PDF has {len(doc)} page(s)")
sheet = doc[page - 1]
area = sheet.rect
clip = pymupdf.Rect(area.x0 + left * area.width, area.y0 + top * area.height,
                    area.x0 + right * area.width, area.y0 + bottom * area.height)
zoom = side / max(clip.width, clip.height)
sheet.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), clip=clip, alpha=False).save(out)
print("PAGES", len(doc))
"""
# the requirement list (LEDGER=0 turns it off), saved in the task container
LEDGER = os.environ.get("LEDGER", "1") != "0"
LEDGER_PATH = "/tmp/ple_work/requirements.json"
# a run that reaches its answer with an empty list is sent back once to make it
LEDGER_REQUIRED = os.environ.get("LEDGER_REQUIRED", "1") != "0"
LEDGER_FIELDS = (
    "source", "clause", "requirement", "value", "kind", "applies_to", "status", "evidence"
)
# characters of the list that are repeated after older turns are summarized
LEDGER_NOTE_CHARS = 12_000
# after the first final answer a reviewer with a fresh context checks the work,
# and what it finds goes back to be fixed (CHECK_ROUNDS=0: never); not with less
# than CHECK_MIN_SEC of the task left
CHECK_ROUNDS = int(os.environ.get("CHECK_ROUNDS", "1"))
CHECK_MIN_SEC = int(os.environ.get("CHECK_MIN_SEC", "900"))
REVIEW_TOOLS = ("bash", "read_file", "write_file", "view_image")
START_MARK = "/tmp/ple_work/start"
SNAPSHOT = "/tmp/ple_work/before_review.tar"
# up to this many MB of the workspace are saved before a review, so that a
# change the reviewer makes to any file can be undone (0: only the changed files)
# whether the files from before a review are put back if the worker's repair leaves
# more faults than there were (0: keep the repair)
REPAIR_GUARD = os.environ.get("REPAIR_GUARD", "1") != "0"
REVIEW_BACKUP_MB = int(os.environ.get("REVIEW_BACKUP_MB", "500"))
# a review is PASS, FIX or UNKNOWN: a PASS from a reviewer that opened or ran
# nothing, an empty report and a crashed review are UNKNOWN (tried once more),
# and the verdict is logged with a hash of the files it looked at
REVIEW_TYPED = os.environ.get("REVIEW_TYPED", "1") != "0"
ARTIFACT_HASH = r"""
import hashlib, sys
h = hashlib.sha256()
for p in sys.argv[1:]:
    try:
        item = hashlib.sha256()
        with open(p, "rb") as source:
            for block in iter(lambda: source.read(1024 * 1024), b""):
                item.update(block)
        digest = item.digest()
    except OSError:
        digest = hashlib.sha256(b"?").digest()
    h.update(p.encode() + b"\0" + digest)
print(h.hexdigest())
"""
VERDICT = re.compile(r"VERDICT:\W*(PASS|FIX)", re.I)
# looks up clauses and values in the source files, in the task container
SOURCE_CHECK = r"""
import html, json, os, re, subprocess, sys, zipfile
def text_of(path):
    low = path.lower()
    if low.endswith((".docx", ".xlsx", ".pptx")):
        with zipfile.ZipFile(path) as z:
            parts = [z.read(n).decode("utf-8", "replace") for n in z.namelist()
                     if n.endswith(".xml")]
        joined = " ".join(re.sub(r"</(w:p|a:p|row|si)>", " ", p) for p in parts)
        return html.unescape(re.sub(r"<[^>]+>", "", joined))
    if low.endswith(".pdf"):
        try:
            try:
                import pymupdf
            except ImportError:
                import fitz as pymupdf
            return " ".join(p.get_text() for p in pymupdf.open(path))
        except ImportError:
            return subprocess.run(["pdftotext", path, "-"], capture_output=True,
                                  check=True).stdout.decode("utf-8", "replace")
    with open(path, "rb") as f:
        return f.read(20_000_000).decode("utf-8", "replace")
def plain(s):
    return re.sub(r"\s+", " ", re.sub(r"(?<=\d),(?=\d{3})", "", s)).lower()
strict = len(sys.argv) > 5 and sys.argv[5] == "1"
def has_number(n, text):
    return bool(re.search(r"(?<![\d.])" + re.escape(n) + r"(?!\.?\d)", text))
def has_clause(clause, numbers, text):
    if strict:
        # 3.2 is not in 13.25
        return not clause or has_number(clause, text) or (bool(numbers) and all(has_number(n, text) for n in numbers))
    return not clause or clause in text or (bool(numbers) and all(n in text for n in numbers))
typed = len(sys.argv) > 6 and sys.argv[6] == "1"
MINUS = "-−–"
UNIT = re.compile(r"\s{0,2}([a-zµ%°][a-zµ%°/²³^0-9]*)")
def context(text, start, end):
    # the sign, operator and unit written around the number at text[start:end]
    before, after = text[max(0, start - 14):start], text[end:end + 14]
    sign = ""
    if before[-1:] in tuple(MINUS) and not re.search(r"[\w)]$", before[:-1]):
        sign = "-"
    elif before[-1:] == "+" and not re.search(r"[\w)]$", before[:-1]):
        sign = "+"
    op = re.search(r"(>=|<=|[<>≤≥])\s*[-+−]?$", before)
    op = {"≤": "<=", "≥": ">="}.get(op.group(1), op.group(1)) if op else ""
    unit = UNIT.match(after)
    return sign.replace("+", ""), op, (unit.group(1) if unit else "")
def typed_problems(value, text):
    bad = []
    for m in re.finditer(r"(?<![\d.])\d+(?:\.\d+)?", value):
        want = context(value, m.start(), m.end())
        found = [context(text, o.start(), o.end()) for o in re.finditer(r"(?<![\d.])" + re.escape(m.group(0)) + r"(?!\.?\d)", text)]
        if not found:
            continue  # absence is reported elsewhere
        def fits(have):
            return (have[0] == want[0]
                    and (not want[1] or not have[1] or have[1] == want[1])
                    and (not want[2] or not have[2] or have[2] == want[2]))
        if not any(fits(h) for h in found):
            seen = ", ".join(sorted({(h[1] + " " + h[0] + m.group(0) + " " + h[2]).strip() for h in found})[:3])
            bad.append("the number " + m.group(0) + " is there, but not as " + (" ".join(x for x in (want[1], want[0] + m.group(0), want[2]) if x)) + " (the source has " + seen + ")")
    return bad
OLD_PATH = re.compile(r"supersed|archiv|obsolete|withdrawn|cancell?ed|outdated|deprecated|(?<![a-z])old(?![a-z])", re.I)
OLD_HEAD = re.compile(r"\b(?:superseded|cancell?ed|withdrawn|obsolete|void)\b", re.I)
workdir, pages_on, copies = sys.argv[2], sys.argv[3] == "1", sys.argv[4]
texts, errors, out = {}, [], []
for item in json.load(open(sys.argv[1])):
    path, problems = item["source"], []
    if not os.path.isfile(path):
        out.append([item["id"], "there is no source file at that path"])
        continue
    if path not in texts:
        copy = os.path.join(copies, os.path.relpath(path, workdir) + ".txt")
        try:
            if pages_on and os.path.isfile(copy):
                raw = open(copy, encoding="utf-8", errors="replace").read()
            else:
                raw = text_of(path)
            texts[path] = raw
        except Exception as exc:
            errors.append(os.path.basename(path) + ": " + type(exc).__name__ + " " + str(exc)[:100])
            texts[path] = ""
    raw = texts[path]
    text = plain(raw)
    if not text.strip():
        if typed:
            out.append([item["id"], "UNKNOWN: the source gave no text (a scan or a drawing, or it could not be read), so the clause and value are not verified"])
        continue  # a drawing or a scan: nothing to look up
    if strict:
        why = OLD_PATH.search(os.path.relpath(path, workdir)) or OLD_HEAD.search(raw[:1500])
        if why:
            problems.append("the source looks superseded or archived ('" + why.group(0)
                            + "'): a requirement taken from it may not govern")
    clause = plain(item.get("clause") or "")
    numbers = re.findall(r"\d+(?:[.-]\d+)+|\d+", clause)
    values = re.findall(r"\d+(?:\.\d+)?", plain(item.get("value") or ""))
    pages = {}
    if pages_on:
        parts = re.split(r"\[page (\d+)\]", raw)
        pages = {int(parts[i]): plain(parts[i + 1]) for i in range(1, len(parts) - 1, 2)}
    if clause and not has_clause(clause, numbers, text):
        problems.append("clause not found in the source")
    elif len(pages) > 1 and clause and values:
        on = [p for p, t in pages.items() if has_clause(clause, numbers, t)]
        if on and not any(all(has_number(n, pages[p]) for n in values) for p in on):
            anywhere = [p for p, t in pages.items() if all(has_number(n, t) for n in values)]
            problems.append("the value is not on the page of the clause (page "
                            + ", ".join(map(str, on[:3])) + ")"
                            + (f"; it appears on page {anywhere[0]}" if anywhere else ""))
    if not any(p.startswith("the value is not on") for p in problems):
        missing = [n for n in values if not has_number(n, text)]
        if missing:
            problems.append("value not found in the source: " + ", ".join(missing))
        elif typed and item.get("value"):
            problems += typed_problems(plain(item["value"]), text)
    if problems:
        out.append([item["id"], "; ".join(problems)])
print(json.dumps({"problems": out, "errors": errors}))
"""
# the requirement's value must be found with its sign, operator and unit, and a
# source that gave no text is UNKNOWN; a reviewer's PASS needs inspections that
# succeeded (0: numbers only, an attempt counts)
SOURCE_TYPED = os.environ.get("SOURCE_TYPED", "1") != "0"
# where the full text of a clipped tool result is kept, in the task container
OUTPUT_DIR = "/tmp/ple_out"
# turns with tool calls after which the model is told to have a first draft on disk (0: never)
DRAFT_AFTER_CALLS = int(os.environ.get("DRAFT_AFTER_CALLS", "25"))
DRAFT_NOTE = (
    "\n[Checkpoint: unless every deliverable the task asks for is already on disk in its"
    " required format and structure, write it now: the values you have derived, and"
    " UNRESOLVED(<what is missing>) where a value still needs a source, never an invented"
    " one. Then keep improving it.]"
)
RETRY_WAITS = (5, 15, 30, 60, 120)
# with a deadline, the most retries of one call (about an hour at the longest wait)
MAX_RETRIES = int(os.environ.get("MAX_RETRIES", "30"))
# honour a Retry-After header (up to 300 s) and spread each wait by +-20% (0: the
# fixed waits)
RETRY_SMOOTHING = os.environ.get("RETRY_SMOOTHING", "1") != "0"
# How endpoints word an error saying the conversation no longer fits (xAI's:
# "maximum prompt length is N but the request contains M tokens"). OpenAI's
# error for too many tools ("'tools': array too long") does not match.
CONTEXT_FULL = re.compile(
    r"context.?(length|window|size|limit)|maximum context|too many"
    r" tokens|prompt is too long|maximum prompt length"
    r"|(input|prompt|request|messages?)\b[^.]{0,40}(too long|exceed)"
    r"|exceed[^.]{0,40}(token|context)",
    re.I,
)
# A reply that announces work instead of reporting it
ANNOUNCES_WORK = re.compile(
    r"\b(?:next,? I(?:['\u2019]ll| will)\b"
    r"|I(?:['\u2019]ll| will) (?:now|next|then|proceed|start|begin)\b"
    r"|let me (?:now|start|begin|proceed)\b"
    r"|let(?:['\u2019]s| us) (?:begin|start)\b)",
    re.I,
)
# Files an instruction asks for: under output/ or submission/, or named after
# "save ... as/to" or "named".
FILE_NAME = (
    r"[\w./-]*[\w-]\.(?:docx|xlsx|pptx|pdf|zip|csv|json|md|py|ifc|dxf)\b"
)
NAMED_OUTPUT = re.compile(
    rf"(?<![\w./-])((?:[\w./-]*/)?(?:output|submission)/{FILE_NAME})"
    rf"|(?:\bsaved?\b[^.`\n]{{0,80}}?\b(?:as|to)|\bnamed)\s+`?({FILE_NAME})",
    re.I,
)
EMPTY_BINARY_WRITE = re.compile(
    r"(?:^|[;&|\n]\s*)(?:touch\b[^\n;|&]*"
    r"|(?:echo|printf)\b[^\n;|&]*?>\s*[^\n;|&]*?"
    r"|:\s*>\s*[^\n;|&]*?"
    r"|cat\s*<<[^\n]*?>\s*[^\n;|&]*?)"
    r"\.(?:xlsx|pdf|docx|pptx|zip)\b",
    re.I,
)
# a file the instruction names as optional, a default or something a program
# writes is not a deliverable the task requires
OPTIONAL_NEAR = re.compile(
    r"optional|if present|if you want|may write|may also|default|writes? (?:it|them|this)?\s*(?:to|as)\b|when (?:it )?run|when executed|side file|not a gate",
    re.I,
)
UNRESOLVED_PLACEHOLDER = re.compile(r"^\s*<[^<>\n]{1,80}>\s*$")
# The context window and the prompt's share of it, as vLLM, OpenAI, Anthropic,
# Gemini and xAI word them in such an error.
WINDOW_RE = re.compile(
    r"maximum context length (?:is |of )?(\d+)"
    r"|context (?:window|length|size)(?: limit)?(?: is| of)? (\d+)"
    r"|tokens? > (\d+) maximum|maximum number of tokens allowed \((\d+)\)"
    r"|maximum prompt length is (\d+)"
    r"|available context size \((\d+)",
    re.I,
)
PROMPT_RE = re.compile(
    r"(\d+) input tokens|(\d+) in the messages|prompt is too long: (\d+)"
    r"|input token count \((\d+)\)|request contains (\d+) tokens"
    r"|request \((\d+) tokens\) exceeds",
    re.I,
)
MIN_OUTPUT = 1024  # the fewest output tokens to ask for
# characters an unread tool result keeps, however full the context
UNREAD_KEEP = 600
# tokens left free in the window, since tokenizers count a little differently
CONTEXT_MARGIN = 1024
# How endpoints word an error refusing a parameter or value outright, unlike one
# that names a smaller maximum.
UNSUPPORTED = re.compile(
    r"unsupported|unrecogni[sz]ed|unknown|not supported|does not support|not"
    r" (allowed|permitted)"
    r"|extra (inputs|fields)|unexpected",
    re.I,
)
# The standard fields of a streamed tool call, of its function, and of a reply's
# delta. Any other field an endpoint sends goes back with the message: Gemini
# refuses a tool call without its thought signature, which comes in the call's
# extra_content.
CALL_FIELDS = {"index", "id", "type", "function"}
FUNCTION_FIELDS = {"name", "arguments"}
DELTA_FIELDS = {
    "role",
    "content",
    "tool_calls",
    "function_call",
    "refusal",
    "audio",
    "annotations",
    "reasoning_content",
    "reasoning",
}

client = openai.AsyncOpenAI(
    base_url=os.environ.get("MODEL_BASE_URL"),
    api_key=os.environ.get("MODEL_API_KEY") or "none",
    max_retries=0,
    timeout=900,
)

# read every document in the workspace before the first model call
INTAKE = os.environ.get("INTAKE", "1") != "0"
# how often faults found by the code checks go back to the model (0: off)
CODE_CHECK_ROUNDS = int(os.environ.get("CODE_CHECK_ROUNDS", "2"))
# how often an answer is held back while documents that mention the task's terms
# are unopened; each time the next one is put in front of the model
UNREAD_ROUNDS = int(os.environ.get("UNREAD_ROUNDS", "6"))
# reasoning effort for the closing summary and the compaction notes, which need
# little thinking ("": the worker's own effort). Only changes an effort the
# worker sends.
# Claude keeps its own effort until measured: a changed effort may make its prompt
# cache miss for the whole conversation, which would cost more than it saves.
SIDE_EFFORT = os.environ.get(
    "SIDE_EFFORT", "" if "claude" in MODEL.lower() else "low"
)
# how many times a reply that announces work still to do is sent back (0: never)
ANNOUNCE_ROUNDS = int(os.environ.get("ANNOUNCE_ROUNDS", "2"))
# whether to point out files the instruction names that do not exist (0: never)
OUTPUT_CHECK = os.environ.get("OUTPUT_CHECK", "1") != "0"
# whether a same-named file elsewhere counts as the deliverable only when it was
# written during the task (0: any file with that name counts)
OUTPUT_MUST_BE_NEW = os.environ.get("OUTPUT_MUST_BE_NEW", "1") != "0"
UNREAD_CHARS = int(os.environ.get("UNREAD_CHARS", "5000"))

SYSTEM = """You are an expert engineer working on a task in a Linux container. Your tools act inside it: bash \
(each command starts in {workdir}{folder_note}), read_file, write_file and edit_file. The container has no internet \
access.{mcp}

How to work:
- Follow the task's file-order instructions literally. If it names an instruction
  file such as task.md, read it first; if it does not name one, do not invent a path.
- Plan before you write: list every deliverable the task asks for and what each must hold (files, sheets,
  columns, one row per what, the members of a zip). Then read the project documents that govern the work
  (specifications, schedules, drawings, memos, RFI responses, templates) and search the reference documents
  (standards, codes, manuals) for the clauses you need rather than reading them whole. Where documents
  conflict, decide which one governs and say why. Use templates for their structure; keep their names only
  when the task requires those exact names.
{vision}{ledger}{sheets}- Compute every number with code from values found in the sources, check units, and keep the \
source of each value. Never invent a value, a row or a result. While a value cannot be derived yet, write \
UNRESOLVED(<what is missing>) in its place and come back to it.
- Keep your own scripts, notes and intermediate files in /tmp/ple_work/scratch. Keep superseded output versions \
there too unless the task explicitly requests them. The grader reads every file you \
create or change in the task folder as part of your answer, so leave only deliverables there.
- If the task sets an early-submission milestone, meet it: write every required file in its required format and \
structure, with the values derived so far and UNRESOLVED markers for the rest, then improve it in place. There is \
no reward for finishing early: use the time to read, compute and check.
- Do not repeat a failed command or API experiment with minor variations more than twice. After a second failure, switch to documented usage, inspect the relevant source or help, or record the limitation and continue with other deliverables.
- After each useful source read, capture its governing values and decision in the work product or concise notes.
- Before a negative conclusion (no record, no identifier, no test, or no evidence), search the relevant file inventory, extracted text and available application records. State the scope, terms and result of the search. A failed tool call, empty extraction or unread image leaves the question unverified; it does not prove absence.
- When the task says how the result is checked (a time limit, a format, a test), check it that way yourself.
- Write each deliverable exactly where, under the name and in the format the task asks for; a zip holds the files \
the task lists, at the place in the archive it says (at the root unless told otherwise). Never use placeholder \
bytes, empty templates, TODOs, sample or copied rows, or a file that only has the right name as a substitute for \
the requested work.
- When the task provides a template to edit, preserve and tailor its actual content. A newly written stub with \
the same headings does not satisfy an instruction to edit that template. For a table with one row per item, \
extract the actual item IDs from the governing source, compute each row, then compare the source and output ID \
sets; headers alone and repeated example rows are incomplete.
- Package files safely: collect the explicit input file list before opening a ZIP; exclude the destination ZIP \
and every temporary archive. Use ZIP_DEFLATED, write the archive to a temporary path outside the input tree, \
close it, reopen it to verify member names and CRCs, then atomically replace the requested ZIP with os.replace. \
Never walk an output directory into an archive being written inside that directory. Check the final archive's \
size and contents after the last edit; a failed packaging command can leave a corrupt file at the right name.
- Produce office and binary formats (docx, xlsx, pdf, ...) with code, such as python3 and the libraries in the \
container, so they are real files of that format.
- Never use `touch`, `echo`, or `printf` to create a PDF, spreadsheet, document,
  presentation, or ZIP; generate and validate the actual format with code.
- Never copy an angle-bracket placeholder literally into a deliverable; replace
  it with the actual value found in the task files or tool results.
- When a task asks you to use a tool's returned value, copy the value from the
  tool result exactly; do not substitute the tool's name or description.
- Before you finish, open every deliverable again, check it against the task item by item, and fix any errors. \
  Replace every UNRESOLVED marker with the derived value or, only where the task permits it, a stated engineering \
  assumption recorded as such in the deliverable. Never invent data merely to remove a marker; disclose a source \
  gap you cannot resolve. A marker left in a numeric cell can make a whole package invalid. \
  Do not report future steps for work that the task requires you to do now. Keep using tools until the requested \
  work is complete or the task deadline is reached.
{tool_errors}- You have about {minutes} minutes in total; the time left is shown after the results of your tools.

When the work is done, answer without calling a tool. That answer is graded together with your files, so write it \
for the person who asked: first the direct answer to each question they asked, then the key figures with the document \
each comes from, then the files you delivered. State only what you confirmed in a source, and do not narrate your own \
checking."""

# a spreadsheet library writes a formula without its result, and the programs that
# read the file cannot calculate (0: leave this out of the prompt)
# one log line per model call and per tool call (0: none)
TURN_LOG = os.environ.get("TURN_LOG", "1") != "0"
# Visible model replies used to disappear from run logs unless they were the final answer.
# Keep bounded text (never hidden reasoning or tool argument values) for failure diagnosis.
TURN_TEXT_CHARS = max(0, min(16000, int(os.environ.get("TURN_TEXT_CHARS", "12000"))))
# tell the model which tool errors to retry, which to look into first
TOOL_ERROR_CLASSES = os.environ.get("TOOL_ERROR_CLASSES", "1") != "0"
TOOL_ERRORS_PLAIN = """- A tool error means the requested operation did not happen. Correct the method and retry; never claim a rejected \
  or failed file write succeeded. If deliverables remain incomplete at the deadline, state that plainly.
"""
TOOL_ERRORS_CLASSED = """- A tool error starts with `error`. `error[permanent]`: the call was refused or is wrong and the operation did not \
  happen; correct the input and try again. `error[transient]`: a temporary failure; repeat it once if the call only \
  reads. `error[unknown outcome]`, or a command that timed out: the operation may have run, so look at its effect \
  first and do not repeat a send, create or delete that may have gone through. Never claim a rejected or failed \
  file write succeeded. If deliverables remain incomplete at the deadline, state that plainly.
"""
# a record of the MCP calls that change something; an identical repeat of one that
# went through (or may have) is held back once (0: every call runs)
ACTION_LOG = os.environ.get("ACTION_LOG", "1") != "0"
ACTION_LOG_PATH = "/tmp/ple_work/actions.jsonl"
# the scan also reads docx headers, footers, footnotes and comments, real sheet
# names, IFC and DXF summaries, and lists scanned PDFs (0: the earlier scan)
INTAKE_RICH = os.environ.get("INTAKE_RICH", "1") != "0"
# a document counts as opened only after a successful read of it (0: any tool
# call that names the file)
STRICT_READS = os.environ.get("STRICT_READS", "1") != "0"
# the requirement source check reads the scan's text copies and wants a clause and
# its value on the same page of a PDF (0: the whole document)
SOURCE_PAGES = os.environ.get("SOURCE_PAGES", "1") != "0"
# read the small text files the instruction names in backticks before the model
# starts, and rank documents by their terms too (0: only `task.md` when told to)
PREFLIGHT_NAMED = os.environ.get("PREFLIGHT_NAMED", "1") != "0"
# an empty reply cut off at the output limit (all of it went to thinking) is
# followed by a call at this lower effort ("": the same effort again)
LENGTH_EFFORT = os.environ.get("LENGTH_EFFORT", "low")
# read_file takes start_line and end_line to read part of a long file (0: whole
# files only)
READ_SLICES = os.environ.get("READ_SLICES", "1") != "0"
# two empty turns in a row no longer end the run before the missing-output, code
# and review checks have run once; a length-cut empty reply keeps the lower
# effort until the model writes something (0: the old exit)
EMPTY_GATES = os.environ.get("EMPTY_GATES", "1") != "0"
LENGTH_PERSIST = EMPTY_GATES
# the workspace is recorded (size, sha256) at the start, so a starter stub or a
# file moved in with an old time is told from one the task wrote
START_MANIFEST_ON = os.environ.get("START_MANIFEST", "1") != "0"
# a tool call printed as text is run only when the reply is the call and at most
# 120 other characters, and never for a task tool that is not read-only (0: any
# JSON in the reply)
# a tool call written as text is run: `auto` only for a model on this machine
TEXT_CALLS = os.environ.get("TEXT_CALLS", "auto")
TEXT_CALLS_STRICT = os.environ.get("TEXT_CALLS_STRICT", "1") != "0"
# an HTTP 413 drops older images, compacts or cuts unread results and retries,
# instead of ending the run (0: the old end)
REQUEST_TOO_LARGE = os.environ.get("REQUEST_TOO_LARGE", "1") != "0"
# an MCP tool is read-only if any word of its name reads (`email_list`) and none
# writes (0: only the first word counts)
READ_NAME_ANYWHERE = os.environ.get("READ_NAME_ANYWHERE", "1") != "0"
# read_file: an end before the start is an error, a binary or missing file points
# to its text copy, and a slice of a file over 10 MB is cut out in the container
READ_HINTS = os.environ.get("READ_HINTS", "1") != "0"
# the worker is not told how to unpack the review's backup (a model ran it over
# the workspace), and a repair that left faults gets one look to fix them before
# any rollback (0: the old text, and rollback at once)
REVIEW_NO_TAR = os.environ.get("REVIEW_NO_TAR", "1") != "0"
REPAIR_RECHECK = os.environ.get("REPAIR_RECHECK", "1") != "0"
# the source check also rejects 3.2 matching inside 13.25 and flags a source that
# is archived or marked superseded (0: the plain substring match)
SOURCE_AUTHORITY = os.environ.get("SOURCE_AUTHORITY", "1") != "0"
# named_outputs skips a file named as optional, a default or a side file, and
# keeps the fullest path of a file (0: the first match by base name)
NAMED_OPTIONAL = os.environ.get("NAMED_OPTIONAL", "1") != "0"
# each unread-document round shows a document not shown before (0: the first)
UNREAD_CYCLE = os.environ.get("UNREAD_CYCLE", "1") != "0"
# one reading of a reply's token usage for the prompt size, the report to the
# evaluator and the log: cache reads and writes given outside the prompt count are
# added to it (0: the prompt count as sent)
USAGE_UNIFIED = os.environ.get("USAGE_UNIFIED", "1") != "0"
# the code checks audit a delivered register CSV: each row's document must be a
# real, current file in the workspace that holds its clause and value
REGISTER_AUDIT = os.environ.get("REGISTER_AUDIT", "1") != "0"
# compaction keeps the notes of each round whole (never summarizing them again), saves
# them to a file, and the head that is never compacted stays within PIN_SHARE of the
# compaction threshold (0: the old single replaced notes, and any head size)
NOTES_KEEP = os.environ.get("NOTES_KEEP", "1") != "0"
NOTES_PATH = "/tmp/ple_work/notes.md"
NOTES_HEAD = "Your notes on the work so far"
NOTES_CHARS = int(os.environ.get("NOTES_CHARS", "30000"))
PIN_SHARE = float(os.environ.get("PIN_SHARE", "0.35"))
# the finish gates cost model calls, so: the empty-list prompt is for a workspace
# that has documents to take requirements from, and a task that created or changed
# no file (and has no application tools) gets no review (0: both always)
REVIEW_SKIP_EMPTY = os.environ.get("REVIEW_SKIP_EMPTY", "1") != "0"
# the prefix of an answer cut at the output limit is dropped when a gate asks for a
# whole new answer, and the text kept as the final answer is only that of a reply
# without tool calls, never a remark made before a tool call (0: the old behaviour)
HEAD_RESET = os.environ.get("HEAD_RESET", "1") != "0"
FINAL_ONLY_ANSWERS = os.environ.get("FINAL_ONLY_ANSWERS", "1") != "0"
# a mutating call that may have gone through (a timeout, or a connection that
# dropped after the request was sent) is not repeated at once, a call is recorded
# before it is sent, and `export` tools are not read-only (0: the old rules)
ACTION_STRICT = os.environ.get("ACTION_STRICT", "1") != "0"
# an MCP result keeps its structured content beside a text message, and an image
# in it is shown to the model like a view_image (0: text only)
MCP_EVIDENCE = os.environ.get("MCP_EVIDENCE", "1") != "0"
# the size estimate of a request counts the tool definitions (0: messages only)
COUNT_SCHEMAS = os.environ.get("COUNT_SCHEMAS", "1") != "0"
# a repair after a review is checked on every exit (a deadline or a model failure
# too), and the reviewer\'s bash may not change files outside /tmp (0: only the
# normal exit checks, and the reviewer\'s bash is not restricted)
EXIT_CHECK = os.environ.get("EXIT_CHECK", "1") != "0"
REVIEW_BASH_GUARD = os.environ.get("REVIEW_BASH_GUARD", "1") != "0"
REVIEW_WRITES = re.compile(
    r"(?:^|[;&|\s(\"'])(?:rm|mv|cp|rmdir|truncate|chmod|chown|ln|install|dd|patch|git\s+(?:checkout|reset|clean|apply))\b"
    r"|\bsed\s+(?:-[A-Za-z]*i|--in-place)|\btee\b|>>?\s*(?!/dev/null|/tmp/|&)\S",
    re.I,
)
# a python call that changes a file: judged by the path literal that follows it (REVIEW_PY_WRITES=0: not at all)
REVIEW_PY_WRITES = os.environ.get("REVIEW_PY_WRITES", "1") != "0"
PY_WRITE_CALL = re.compile(
    r"\bopen\(\s*([^,)]+)\s*,\s*['\"][wax][^'\"]*['\"]"
    r"|\.(?:write_text|write_bytes|unlink|rmdir)\(|\b(?:shutil\.(?:rmtree|move|copy\w*|copytree)|os\.(?:remove|unlink|rmdir|rename|replace|makedirs))\(",
)
# mcp_find searches parameter names, descriptions, enums, the original name and
# title, says how many tools match, pages, lists by server for an empty query, and
# pages a schema too large for one answer (0: the old keyword search)
FIND_V2 = os.environ.get("FIND_V2", "1") != "0"
# a file named with a folder must be a regular file at that path (a same-named file
# in another folder does not stand for it); "optionally" only frees the file in
# its own clause; a requirement marked met with no source and no value stays open
# (each: 0 for the old behaviour)
OUTPUT_EXACT = os.environ.get("OUTPUT_EXACT", "1") != "0"
OUTPUT_CLAUSES = os.environ.get("OUTPUT_CLAUSES", "1") != "0"
LEDGER_EVIDENCE = os.environ.get("LEDGER_EVIDENCE", "1") != "0"
# the review's hash covers every changed file and every declared output whatever
# its time stamp (up to HASH_FILES); a repair is undone when it brings a new serious
# fault even if the count falls (0: the old 200 changed files, count only)
HASH_FULL = os.environ.get("HASH_FULL", "1") != "0"
HASH_FILES = int(os.environ.get("HASH_FILES", "2000"))
FAULT_IDENTITY = os.environ.get("FAULT_IDENTITY", "1") != "0"
HARD_FAULT = re.compile(
    r"empty|missing|no body|corrupt|cannot|could not|unreadable|not a valid|invalid"
    r"|error|#REF|#N/A|#DIV|#VALUE|placeholder|truncated|no file was created|formula without",
    re.I,
)
# an oversized, unreadable or missing reply, a cancel or a lost connection after a
# task-tool call was sent is an unknown outcome, not a refusal (0: timeouts only)
UNKNOWN_STAGE_ON = os.environ.get("UNKNOWN_STAGE", "1") != "0"
# a tool result cut during compaction is first saved, and its stub says where (0:
# the old stub, which says to run the tool again)
COMPACT_POINTER = os.environ.get("COMPACT_POINTER", "1") != "0"
# every clipped result says how much is shown, the evaluator's own cut is marked
# incomplete, and a task tool's structured or resource payload reaches the output
# guard whole to be saved (0: the old notes, and the 15k and 30k slices)
CLIP_MARK = os.environ.get("CLIP_MARK", "1") != "0"
INCOMPLETE = "[incomplete output"
# files and zip members the code checks did not inspect are reported UNKNOWN (logged,
# and given to the reviewer), not passed over in silence (0: not reported)
UNCHECKED_UNKNOWN = os.environ.get("UNCHECKED_UNKNOWN", "1") != "0"
# the next request is sized as the last measured count plus what was added since,
# for compaction and for the room left for output; the tool results of one turn
# beyond TURN_RESULT_CHARS are kept on disk and shown short (0: the last count only)
NEXT_BUDGET = os.environ.get("NEXT_BUDGET", "1") != "0"
TURN_RESULT_CHARS = int(os.environ.get("TURN_RESULT_CHARS", "120000"))
# the reviewer gets the task's read-only tools (read-only hint, or a name that
# only reads) to read back what the worker did (0: no task tools for it)
REVIEW_MCP = os.environ.get("REVIEW_MCP", "1") != "0"
# the last state of the files that passed the checks is kept, and put back if the
# final state brings a new serious fault the kept one did not have (0: off)
INCUMBENT = os.environ.get("INCUMBENT", "1") != "0"
INCUMBENT_TAR = "/tmp/ple_work/incumbent.tar"
# mcp_find ranks by weighted term frequency and inverse document frequency (BM25) over
# the name, original name, title, description, parameter names (required ones count
# more), their descriptions and enums (0: counting the query words found); a call
# is checked against the tool's own schema before it is sent; a long catalog is
# described as groups with examples, not as every name
RANK_BM25 = os.environ.get("RANK_BM25", "1") != "0"
MCP_VALIDATE = os.environ.get("MCP_VALIDATE", "1") != "0"
CATALOG_BOUNDED = os.environ.get("CATALOG_BOUNDED", "1") != "0"
CATALOG_MAX_NAMES = int(os.environ.get("CATALOG_MAX_NAMES", "80"))
# the requirement list is looked at again once if files changed after it was last
# saved; a task-tool call may not run into the final-summary reserve (0: off)
LEDGER_FRESH = os.environ.get("LEDGER_FRESH", "1") != "0"
MCP_TIME_CAP = os.environ.get("MCP_TIME_CAP", "1") != "0"
# compaction replaces the history only with notes that were not cut at the output
# limit, are not trivially short, name a deliverable, and make the request smaller;
# otherwise the history is kept (0: any non-empty notes replace it)
COMPACT_TX = os.environ.get("COMPACT_TX", "1") != "0"
# an image a task tool returned is saved in the task container, and its path is told
# (0: it is only shown once)
MCP_IMAGE_SAVE = os.environ.get("MCP_IMAGE_SAVE", "1") != "0"
# a read of some lines moves only those lines from the container, not the whole file
# (0: the whole file is read and cut here)
RANGED_READS = os.environ.get("RANGED_READS", "1") != "0"
# the argument check goes into nested objects and the items of arrays (0: the top level)
NESTED_VALIDATE = os.environ.get("NESTED_VALIDATE", "1") != "0"
# how serious a fault is: 3 the file is unusable or missing, 2 wrong content, 1 the rest;
# a repair is undone when its faults weigh more than before (weights 9, 3, 1), or when it
# brings a new fault of level 2 or 3 (0: the keyword test only)
SEVERITY_LEVELS = os.environ.get("SEVERITY_LEVELS", "1") != "0"
SEV3 = re.compile(r"empty|missing|no body|corrupt|cannot|could not|unreadable|not a valid|invalid|no file was created|not a readable", re.I)
SEV2 = re.compile(r"error|#REF|#N/A|#DIV|#VALUE|placeholder|truncated|formula without|differs from", re.I)
# a structured event for each model call, failed attempt and tool run, written as
# lines of JSON in the task container (not carried between tasks; 0: off)
EVENTS = os.environ.get("EVENTS", "1") != "0"
EVENTS_PATH = "/tmp/ple_work/events.jsonl"
# a PDF, Office file or archive is never shown to the model as raw text, even when
# its first 8 KB has no NUL byte (0: only a NUL byte marks a binary file)
BINARY_EXT = os.environ.get("BINARY_EXT", "1") != "0"
# a null is not accepted for a task-tool argument whose schema does not allow null
# (0: a null passes any typed argument)
NULL_STRICT = os.environ.get("NULL_STRICT", "1") != "0"
# a run that ends with no answer text sends a closing message that lists the files the
# task named and that exist, built by code (0: the empty answer is sent)
EMPTY_FALLBACK = os.environ.get("EMPTY_FALLBACK", "1") != "0"
# a tool call whose arguments are valid except for a stray closing bracket or brace at
# the end (`"]}`) is run as the model meant it; a rejection shows where the error is
# (0: every invalid call is rejected)
ARGS_REPAIR = os.environ.get("ARGS_REPAIR", "1") != "0"
# before the review, a task that asks for several things gets its own sentences back as
# a numbered list: the worker must find each ask in the deliverable and fix any that is
# missing (INSTRUCTION_ROUNDS times; 0 turns it off). Skipped for a task with fewer than
# INSTRUCTION_MIN_ASKS asks, or with under INSTRUCTION_MIN_SEC left.
# how many times a final answer that names files that do not exist, or states an unverified
# absence, is sent back (0: never; it was fixed at 2)
CLAIM_ROUNDS = int(os.environ.get("CLAIM_ROUNDS", "2"))
# a run that sends empty turns (no text, no tool call) is kept going while most of its time is left:
# up to EMPTY_PERSIST in a row, each nudge more concrete (it was 2, then the run ended with nothing)
EMPTY_PERSIST = int(os.environ.get("EMPTY_PERSIST", "6"))
EMPTY_TIME_SHARE = float(os.environ.get("EMPTY_TIME_SHARE", "0.5"))
# a final answer given within EARLY_SHARE of the time budget is sent back once (EARLY_ROUNDS=0: never)
# to list every item the task names and check each against the files
EARLY_ROUNDS = int(os.environ.get("EARLY_ROUNDS", "1"))
EARLY_SHARE = float(os.environ.get("EARLY_SHARE", "0.05"))
# the unread gate shows a long document in parts, one more each round (0: the first part only, as before)
UNREAD_PAGING = os.environ.get("UNREAD_PAGING", "1") != "0"
INSTRUCTION_ROUNDS = int(os.environ.get("INSTRUCTION_ROUNDS", "1"))
INSTRUCTION_MIN_ASKS = int(os.environ.get("INSTRUCTION_MIN_ASKS", "3"))
INSTRUCTION_MIN_SEC = int(os.environ.get("INSTRUCTION_MIN_SEC", "600"))
# The task folder. A task whose instruction says "You are working in `/filesystem/<task>`"
# keeps its documents and its output/ there, while the evaluator starts every command in
# its own working directory above it. With this on, bash starts in the task folder and
# every relative path (tools, output checks, claims, the scan) resolves against it
# (0: everything resolves against the evaluator's directory, as before).
TASK_ROOT = os.environ.get("TASK_ROOT", "1") != "0"
FOLDER_NOTE = ", the task folder; the task's relative paths, such as output/..., are relative to it"
# where the model keeps its own scripts and notes (outside the task folder, apart from the harness's files)
SCRATCH_DIR = "/tmp/ple_work/scratch"
# Before any tool has run, a reply without a tool call is sent back with a nudge to start,
# START_ROUNDS times, and no finish check runs on it (0: the finish checks run as before).
START_ROUNDS = int(os.environ.get("START_ROUNDS", "3"))
# Read before writing: a command or file write that creates deliverables while none of the project's
# documents has been read is sent back (at most READ_GUARD_ROUNDS times) with the list to read first.
# gpt-oss wrote placeholder deliverables on its first call in run 15 (0: no guard).
READ_GUARD = os.environ.get("READ_GUARD", "1") != "0"
READ_GUARD_ROUNDS = int(os.environ.get("READ_GUARD_ROUNDS", "2"))
# One completion audit replaces the separate finish checks (unread documents, the
# requirement list, missing outputs, code checks, early finish, the task's asks, claims).
# It runs when the model answers without a tool call after work has started, and lists
# only deficits the code found: missing or misplaced outputs, zip members, placeholders
# and UNRESOLVED markers, faults, claims of files that do not exist, unknown checks,
# open requirement evidence and key project documents not yet read. Source excerpts
# are injected only in the first AUDIT_UNREAD_ROUNDS; source deficits never expire.
# No deficit: the answer is accepted (the review follows if it is on). It is sent at most
# AUDIT_ROUNDS times, and stops incomplete after AUDIT_STALL answers that ran no tool
# (0: the separate gates, as before).
AUDIT = os.environ.get("AUDIT", "1") != "0"
AUDIT_ROUNDS = int(os.environ.get("AUDIT_ROUNDS", "3"))
AUDIT_STALL = int(os.environ.get("AUDIT_STALL", "2"))
AUDIT_UNREAD_ROUNDS = int(os.environ.get("AUDIT_UNREAD_ROUNDS", "2"))
# A long document (over REFERENCE_CHARS characters of text) or one in a folder of
# standards, codes, criteria or references is reference material: the model searches it
# for the clauses it needs rather than reading it whole, so the unread checks leave it out
# (0: every key document must be read).
REFERENCE_DOCS = os.environ.get("REFERENCE_DOCS", "1") != "0"
REFERENCE_CHARS = int(os.environ.get("REFERENCE_CHARS", "60000"))
REFERENCE_FOLDERS = re.compile(
    r"(?:^|/)(?:library|libraries|standards?|codes?|criteria|references?|regulations?|cfr|"
    r"manuals?|handbooks?|guides?|guidance|public[_ -]?(?:docs|documents|standards))(?:/|$)", re.I)
# Documents are ranked by the task's terms per length: a 500k-character regulation that
# mentions every term ranks below a short project document about the task (0: raw sum).
RANK_NORM = os.environ.get("RANK_NORM", "1") != "0"
RANK_NORM_CHARS = int(os.environ.get("RANK_NORM_CHARS", "20000"))
# The preflight lists every task file, grouped by folder (0: two folder levels, one path a line).
INVENTORY_FULL = os.environ.get("INVENTORY_FULL", "1") != "0"
INVENTORY_CHARS = int(os.environ.get("INVENTORY_CHARS", "14000"))
# Content checks: the members of a zip the task lists (missing, nested, extra), more
# placeholder forms ("(computed)", "(value from ...)", UNRESOLVED markers), and, as notes
# to check rather than faults, tables whose rows repeat one another and near-empty
# reports (0: the older checks only).
CONTENT_CHECKS = os.environ.get("CONTENT_CHECKS", "1") != "0"
# The requirement list starts with the task's own asks (T01, T02, ...), for the model to
# mark as it checks them; open rows are reported, never counted as faults (0: it starts empty).
LEDGER_SEED = os.environ.get("LEDGER_SEED", "1") != "0"
# The faults that guard a repair and the incumbent are the code checks and the missing
# outputs only, not open rows of the requirement list (0: open hard rows count too).
FAULTS_CONTENT_ONLY = os.environ.get("FAULTS_CONTENT_ONLY", "1") != "0"
# The reviewer's reasoning effort: "auto" is one level above the worker's (low -> medium,
# medium -> high), "same" is the worker's, or a level by name.
REVIEW_EFFORT = os.environ.get("REVIEW_EFFORT", "auto")
# Keep independent review bounded so a looping checker cannot consume the repair
# budget. At the cap, request its observed findings and typed verdict without tools.
# Zero disables that cap for controlled experiments.
REVIEW_MAX_CALLS = max(0, int(os.environ.get("REVIEW_MAX_CALLS", "24")))
REVIEW_STALL_CALLS = max(1, int(os.environ.get("REVIEW_STALL_CALLS", "3")))
# Tool-call arguments may hold raw control characters (a newline or tab inside a string),
# as some models write them (0: strict JSON, such a call is rejected).
ARGS_LENIENT = os.environ.get("ARGS_LENIENT", "1") != "0"
ASK_WORDS = re.compile(
    r"\b(?:need|needs|tell|state|give|include|settle|report|list|confirm|show|explain|say|provide|identify|decide|"
    r"whether|what|which|how|must|should|has to|have to|required?|want|wants|compute|calculate|compare|record|name|"
    r"cite|flag|note|disposition|attach|write|save|produce|draft|prepare)\b", re.I)
# how many ranked documents the unread-documents gate tracks (it was 8), and whether the
# image files a task asks about (a drawing, a figure, a sheet) are among them (0: not)
KEY_DOCS = int(os.environ.get("KEY_DOCS", "12"))
INTAKE_IMAGES = os.environ.get("INTAKE_IMAGES", "1") != "0"
SHEET_VALUES = os.environ.get("SHEET_VALUES", "1") != "0"
SHEET_HINT = """- A spreadsheet written by code (openpyxl and the like) stores a formula without its result, so a program that reads \
the file sees an empty cell. Unless the task needs live formulas, write the computed values into the cells.
"""

VISION_HINT = """- Drawings, scanned pages and figures carry information that text extraction misses: look at them with \
view_image, and zoom with region to read small text.
"""

LEDGER_HINT = """- As you read the governing documents and the task, record every requirement with record_requirements: the file, \
clause and value as written there. Sweep each governing document for requirements rather than recording only the ones \
you happen to use. Use source 'task instruction' for the task itself. Mark met only after checking the actual deliverable or application state, and record evidence with the exact target and observed check. Source matching alone does not establish engineering compliance. \
This is internal working state saved in /tmp/ple_work/requirements.json; keep it there. Generate a register or compliance matrix in the workspace only when the task explicitly asks for one, following its rules for which rows belong in it.
"""

MCP_DIRECT = """

The task also offers its own tools (the functions named <server>__<tool>)."""

MCP_CATALOG = """

The task also offers its own tools, listed below by server. Call mcp_find to see a tool's parameters, then mcp_call \
to run it.
{catalog}"""

REVIEW_SYSTEM = """You are an independent engineering checker reviewing work another engineer delivered for the task \
below. Your tools act in the task container: bash (each command starts in {workdir}{folder_note}), read_file, \
write_file (under /tmp only){vision}. Do not change, create or delete anything in the workspace: put your own scripts \
under /tmp/ple_check.

Check the work against the task and its source documents, not against the worker's own claims or code:
- Read the task's requirements and the governing documents yourself, and note which document governs where they differ.
- Search all the documents for each item the task names. A governing document the worker never used is the most serious kind of problem.
- Verify negative conclusions against searches with an explicit scope and terms. Empty extraction, unread drawings and failed tools are uncertainty, not proof that a record or evidence does not exist.
- Open every deliverable. Check that it exists at the path asked for, in the format and layout asked for, and that a \
packaged file (zip) holds the current versions.
- Recompute the key numbers with your own code. Check every hard limit, and every question or item the task asks for.
- Inspect the first lines and actual headers before parsing a data file. Skip leading comments and metadata \
when appropriate, and use observed column names rather than guessed ones. Search extracted PDF text instead of \
grepping binary PDF bytes. After repeated failed checks, change the method or report the check as unverified; \
do not repeat the same parser or search in a loop.
- Look for placeholders, missing rows, unit errors, and values taken from superseded or wrong documents.
- Look for values that were invented rather than derived: rows that repeat one another, round numbers with no \
source, and UNRESOLVED markers left in place.
{verify}Report only problems you have confirmed, each with the evidence (the command you ran and the output that \
shows it), the source and what would fix it, most serious first; no remarks on style. You have about {minutes} minutes. End your answer, given without a tool call, with \
"VERDICT: PASS" if nothing needs fixing, or "VERDICT: FIX" if something does."""

SUMMARY_PROMPT = """The conversation is getting long, so the earlier turns will be removed. Write notes that let you \
continue without them: what the task requires, what you found in the files, every requirement so far with the \
document and clause it comes from and its exact value, which sources you have already read, every file you created or \
changed (with its path and state), the numbers and decisions so far, and what remains to do. Be specific."""
