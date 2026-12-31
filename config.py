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

"""Settings, regular expressions and prompts.

Only a few settings come from the environment: the model (`MODEL_NAME`, with
`MODEL_BASE_URL` and `MODEL_API_KEY`), `REASONING_EFFORT`, `MAX_OUTPUT_TOKENS`,
`MODEL_CONTEXT_TOKENS`, `COMPACT_AT_TOKENS`, `VIEW_IMAGES` and `TEXT_CALLS`.
Everything else is a constant.
"""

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
from openai._streaming import SSEDecoder
import checks
import intake
import taskbridge

try:
  from PIL import Image
except ImportError:  # without Pillow the harness runs, but cannot view images
  Image = None

# ---------------------------------------------------------------- the model

MODEL = os.environ.get("MODEL_NAME", "")
# The model's highest reasoning level: max for Claude, GLM, GPT-6 and
# DeepSeek-V4, high for the others (Gemini refuses max). REASONING_EFFORT
# overrides it ("off" sends none).
MAX_EFFORT_MODELS = ("claude", "glm", "gpt-6", "deepseek-v4")
EFFORT_SETTING = os.environ.get("REASONING_EFFORT")
EFFORT = (
    None
    if EFFORT_SETTING == "off"
    else EFFORT_SETTING
    or ("max" if any(m in MODEL.lower() for m in MAX_EFFORT_MODELS) else "high")
)
# The closing summary needs little thinking. Claude keeps its own effort: a changed
# effort can make its prompt cache miss.
SIDE_EFFORT = "" if "claude" in MODEL.lower() else "low"
# The notes replace all that was read, and are written once in a long run.
NOTES_EFFORT = SIDE_EFFORT and "medium"
# A reply cut off at the output limit before it wrote anything (all of it went to
# thinking) is asked for again, in one small step: first at the worker's own effort,
# since the decision it was working on still needs the thought, then at these lower ones.
LENGTH_EFFORTS = (None, "medium", "low")
EFFORT_ORDER = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
# a visible reply cut off at the limit is continued this many times in a row
CONTINUE_ROUNDS = 4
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
# A tool call a model writes as text is run: "auto" only for a model on this
# machine (TEXT_CALLS=1: always, 0: never).
TEXT_CALLS = os.environ.get("TEXT_CALLS", "auto")

class _Events(SSEDecoder):
  """The SDK's reader of stream events, but for the empty ones that proxies send to keep a silent stream open."""

  def decode(self, line: str):
    event = super().decode(line)
    return None if event is not None and not event.data.strip() else event


class _Client(openai.AsyncOpenAI):
  def _make_sse_decoder(self):
    return _Events()


client = _Client(
    base_url=os.environ.get("MODEL_BASE_URL"),
    api_key=os.environ.get("MODEL_API_KEY") or "none",
    max_retries=0,
    timeout=openai.Timeout(connect=30.0, read=1200.0, write=60.0, pool=30.0),
)

RETRY_WAITS = (5, 15, 30, 60, 120)
# with a deadline, the most retries of one call (about an hour at the longest wait)
MAX_RETRIES = 30

# ---------------------------------------------------------------- context

# Each model's context window in tokens, the prompt size at which compaction starts and
# the most output tokens to ask for, by the first name its MODEL_NAME contains. Compaction replaces turns with
# notes, losing detail and the prompt cache, so a model with a window of a million
# tokens does it late: Gemini (the window as models.md gives it) at 800k, since its
# cached tokens cost a twentieth of new ones and a history read again costs more than
# one kept; Claude Opus 5.5 (as the hermes sample gives it) at 400k.
# Any other model's window is unknown until an endpoint reports it
# (its context-length error is read) and it compacts at 150k. Gemini's output limit
# (models.md) covers its thinking too, which at high effort can pass 32,000 tokens on one
# decision. MODEL_CONTEXT_TOKENS, COMPACT_AT_TOKENS and MAX_OUTPUT_TOKENS override these;
# compaction never starts below a quarter of a known window, so a cheaper test of a 1M
# model lowers both.
MODEL_PROFILES = (
    ("gpt-oss", 131072, 82000, 32000),
    ("gemini", 1048576, 800000, 65536),
    ("claude", 1000000, 400000, 32000),
)
DEFAULT_CONTEXT_TOKENS, _DEFAULT_COMPACT_AT, _DEFAULT_OUTPUT = next(
    (profile[1:] for profile in MODEL_PROFILES if profile[0] in MODEL.lower()), (0, 150000, 32000))
MAX_OUTPUT_TOKENS = int(os.environ.get("MAX_OUTPUT_TOKENS") or _DEFAULT_OUTPUT)
COMPACT_AT_TOKENS = int(os.environ.get("COMPACT_AT_TOKENS") or _DEFAULT_COMPACT_AT)
# the model's context window in tokens (0: unknown until an endpoint reports it)
CONTEXT_TOKENS = int(os.environ.get("MODEL_CONTEXT_TOKENS") or DEFAULT_CONTEXT_TOKENS)


# room for a history of several hundred thousand tokens, with its pictures and long notes
WIDE = CONTEXT_TOKENS >= 900_000

# The tokens one run may use, input and output of all its calls together. The contest stops a
# task at 100 million and does not say whether cached tokens count, so all of them do here. The
# gap to its cap is for what a broken-off call used beyond its estimate. TOKEN_BUDGET overrides
# it (0: no limit). The largest of 80 recorded runs used 38 million, the next one 27.
TOKEN_BUDGET = int(os.environ.get("TOKEN_BUDGET") or 95_000_000)
# The history is condensed early enough that this many calls of its size still fit in the budget:
# with 800,000 tokens of history this starts when 47 million are used.
TOKEN_CALLS = 60
# With room for fewer calls than this the model is told how many are left.
TOKEN_WARN_CALLS = 40
# A checker leaves room for this many calls of its worker: the repairs after its report.
TOKEN_REWORK_CALLS = 25


def window_share(chars: int, share: int) -> int:
  """`chars`, cut on a small window to 1/`share` of it (about 4 characters a token)."""
  return chars if not CONTEXT_TOKENS else max(4000, min(chars, CONTEXT_TOKENS * 4 // share))


# Compaction goes down to this share of its threshold, so that history is
# rewritten (and the prompt cache lost) rarely rather than every turn.
COMPACT_LOW_SHARE = 0.72
# tool results compaction leaves whole, newest first
KEEP_RECENT_RESULTS = 6
# characters of a tool's schemas shown at once (a sixteenth of a small window)
TOOL_RESULT_CHARS = window_share(24000, 16)
# the tool results of one turn beyond this many characters are kept on disk and shown short
TURN_RESULT_CHARS = 160_000 if WIDE else window_share(48000, 8)
# characters of one tool result shown to the model: of a text file as many whole lines as fit, of a command's
# output its first and last lines. The whole of a longer output is saved in the task container (OUTPUT_DIR), and
# the shown part names the lines that are left out. Models read documents with commands too, several at once, and
# do not open the saved copy afterwards, so a wide window shows ten pages more before it cuts.
READ_CHARS = 60_000 if WIDE else TOOL_RESULT_CHARS
OUTPUT_DIR = "/tmp/ple_work/saved"
INCOMPLETE = "[incomplete output"
# characters an unread tool result keeps, however full the context
UNREAD_KEEP = 600
# the head of the conversation that compaction never removes stays within this
# share of the compaction threshold
PIN_SHARE = 0.35
# the notes of each compaction are kept whole and saved to a file
NOTES_PATH = "/tmp/ple_work/notes.md"
NOTES_HEAD = "Your notes on the work so far"
NOTES_CHARS = 60000 if WIDE else 12000
KEEP_NOTES = 3 if WIDE else 1  # how many of the latest notes stay in view, while they fit in NOTES_CHARS
SUMMARY_PROMPT = f"""The conversation is getting long, so earlier turns will be replaced with one consolidated note, and \
you will no longer see what it leaves out. Write a complete, factual engineering handoff of at most {NOTES_CHARS} \
characters, covering ONLY verified facts:
1. Required deliverables (exact paths, formats, zip members/root).
2. Every limit, tolerance and requirement seen so far, one per line: what it applies to, the number with its unit, \
whether it is a least, a most or an exact value, its document and clause or sheet, and whether the work meets it, breaks \
it or has not applied it yet. Leave none out because it looks minor or settled.
3. Governing sources read vs superseded/excluded sources.
4. What the drawings, photos and scans show that the work needs, by sheet (dimensions, coordinates, notes): the pictures \
go too.
5. Exact derived numbers, units, and design decisions already made (with source document and clause/page), and the \
alternatives compared, with their results.
6. Current files/scripts written in workspace, `/tmp/ple_work/scratch`, `/tmp/ple_work/limits.py`, and exact `/tmp/ple_work/saved/` paths; exact MCP mutation receipts/IDs, sent emails, and uploaded paths; checks passed/failed; and remaining steps (a source you still have to read is one of these steps).
7. Any `"as of"` cutoff dates and explicit out-of-scope exclusions.
8. Open questions, with what the record says for and against each. Settle none of them here: the notes are a record, \
and a conclusion reached while writing them has been checked against no source.
Write the notes now as plain prose, from what is shown above: nothing more can be read first, no tool can run in this \
reply, and a tool call written as text is discarded."""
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
# How endpoints word an error saying the conversation no longer fits (xAI's:
# "maximum prompt length is N but the request contains M tokens"). OpenAI's
# error for too many tools ("'tools': array too long") does not match.
CONTEXT_FULL = re.compile(
    # a limit on the rate of calls or tokens passes by itself: the size of the request did not cause it
    r"\A(?!.*(?:rate.?limit|quota|throttl|resource.?exhausted|(?:tokens?|requests?) per (?:second|minute|hour|day)"
    r"|wait before|try again (?:later|in)))"
    r"(?=.*(?:context.?(?:length|window|size|limit)|maximum context|too many tokens|prompt is too long|maximum prompt length"
    r"|(?:input|prompt|request|messages?)\b[^.]{0,40}(?:too long|exceed)"
    r"|exceed[^.]{0,40}(?:token|context)))",
    re.I | re.S,
)
# of these, the errors about the length asked for the reply alone
OUTPUT_FULL = re.compile(
    r"\A(?!.*(?:context|prompt|input|messages))"
    r"(?=.*(?:max_?(?:completion_|output_)?tokens|maxOutputTokens|(?:output|completion) tokens))",
    re.I | re.S,
)
# The request holds too many bytes, whatever its number of tokens: pictures are what fills it.
BODY_FULL = re.compile(
    r"\b(?:payload|request body|request entity|content length)\b[^.]{0,30}(?:too large|exceed|larger)"
    r"|\bexceed[^.]{0,30}\bbytes\b", re.I)
MIN_OUTPUT = 1024  # the fewest output tokens to ask for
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

# ---------------------------------------------------------------- images

# view_image (VIEW_IMAGES=0 turns it off): the longest side sent to the model,
# the tokens one image is counted as, and how many images the conversation holds
VIEW_IMAGES = os.environ.get("VIEW_IMAGES", "1") != "0" and Image is not None
IMAGE_MAX_SIDE = 2000
IMAGE_TOKENS = 1600
MAX_IMAGES = 8
KEEP_IMAGES = 8 if WIDE else 3
# Pictures the conversation holds, by number and by the characters of their data, before
# the older ones are replaced by a note, down to half of both limits. That rewrites old
# messages, so the prompt cache misses from there on, and the worker loses its drawings:
# keep both high. A request also carries its text, below REQUEST_BYTES in all.
IMAGE_HOLD = 90 if WIDE else 24
IMAGE_HOLD_CHARS = (14 << 20) if WIDE else (10 << 20)
MAX_VIEW_BYTES = 60_000_000
IMAGE_GONE = "[image removed to save context; call view_image again if needed]"
# an endpoint's error that says it cannot take the images
IMAGE_ERROR = re.compile(r"image|vision|multimodal|mmproj", re.I)
if Image is not None:
  Image.MAX_IMAGE_PIXELS = 250_000_000  # large drawing scans
# renders part of a PDF page, in the task container, with what it has
PDF_RENDER = r"""
import re, subprocess, sys
path, page, out, side = sys.argv[1], int(sys.argv[2]), sys.argv[3], int(sys.argv[4])
left, top, right, bottom = map(float, sys.argv[5:9])
span_w, span_h = max(right - left, 1e-6), max(bottom - top, 1e-6)
try:
    try:
        import pymupdf
    except ImportError:
        import fitz as pymupdf
except ImportError:
    def info(*of):
        try:
            return subprocess.run(["pdfinfo", *of, path], capture_output=True, text=True).stdout
        except (FileNotFoundError, OSError):
            return ""
    m_pages = re.search(r"(?m)^Pages:\s+(\d+)", info())
    count = int(m_pages[1]) if m_pages else 0
    if count and not 1 <= page <= count:
        sys.exit(f"the PDF has {count} page(s)")
    told = info("-f", str(page), "-l", str(page))
    size = re.search(r"(?m)^Page.* size:\s+([\d.]+) x ([\d.]+)", told)
    cut = ["-r", "200"]
    if size:  # only the region, as large as a picture may be, clamped to safe DPI and >=1 px
        wide, high = float(size[1]), float(size[2])
        if re.search(r"(?m)^Page.* rot:\s+(?:90|270)", told):
            wide, high = high, wide
        raw_dots = side / max(span_w * wide, span_h * high, 1e-6)
        dpi = min(600.0, max(1.0, 72.0 * raw_dots))
        dots = dpi / 72.0
        cut = ["-r", f"{dpi:.3f}"]
        cut += ["-x", str(max(0, round(left * wide * dots)))]
        cut += ["-y", str(max(0, round(top * high * dots)))]
        cut += ["-W", str(max(1, round(span_w * wide * dots)))]
        cut += ["-H", str(max(1, round(span_h * high * dots)))]
    subprocess.run(["pdftoppm", "-f", str(page), "-l", str(page), *cut, "-png", "-singlefile", path, out[:-4]], check=True)
    print("" if size else "WHOLE", f"PAGES {count}" if count else "")
    sys.exit()
doc = pymupdf.open(path)
if not 1 <= page <= len(doc):
    sys.exit(f"the PDF has {len(doc)} page(s)")
sheet = doc[page - 1]
area = sheet.rect
clip = pymupdf.Rect(area.x0 + left * area.width, area.y0 + top * area.height,
                    area.x0 + max(right, left + 1e-6) * area.width,
                    area.y0 + max(bottom, top + 1e-6) * area.height)
zoom = min(600.0 / 72.0, side / max(clip.width, clip.height, 1e-6))
sheet.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), clip=clip, alpha=False).save(out)
print("PAGES", len(doc))
"""

# ---------------------------------------------------------------- task tools (MCP)

# functions one request may offer (OpenAI's limit), the built-in ones included
MAX_TOOLS = 128
# Task tools are offered as functions while their schemas fit in this many
# characters of JSON; past that the most relevant ones are, and every tool stays
# reachable through mcp_find and mcp_call.
DIRECT_MCP_CHARS = 40000
MCP_CATALOG_CHARS = 6000
CATALOG_MAX_NAMES = 80
# one gateway can front many applications, each a group of tools with one prefix
# (13 in the app tasks); an application left out of the overview is one the model
# does not know of
CATALOG_MAX_GROUPS = 24
# a record of the task-tool calls that change something; an identical repeat of
# one that went through (or may have) is held back once
ACTION_LOG_PATH = "/tmp/ple_work/actions.jsonl"
# a task often names an application by what it holds, not by the name of its tools
MCP_APPS = """ The task may name an \
application by what it holds (case tracking, a document store, a wiki, a mailbox): find it and read its records on the \
subject. A file to be filed there also stays in the task folder; file the final version."""
# added to a tool parameter that takes a file's bytes as base64
FILE_ARGUMENT = 'To send a file, give "@" and its path instead, such as "@/path/report.docx": its bytes are encoded for you.'
# the largest file sent this way (the bridge carries an HTTP body of 10 MB; 6 MB raw -> 8 MB base64)
FILE_ARGUMENT_BYTES = 6_000_000
MCP_DIRECT = """

The task also offers its own tools (the functions named <server>__<tool>). A tool that sends, creates or changes \
something acts on the task's application: your final reply names each such change (what, where, its id).""" + MCP_APPS
MCP_CATALOG = """

The task also offers its own tools, listed below by server. Call mcp_find to see a tool's parameters, then mcp_call \
to run it. A tool that sends, creates or changes something acts on the task's application: your final reply names \
each such change (what, where, its id).""" + MCP_APPS + """
{catalog}"""

# ---------------------------------------------------------------- the workspace

# The task folder: a task whose instruction says "You are working in
# `/filesystem/<task>`" keeps its documents and its output/ there, while the
# evaluator starts every command in its own working directory above it. bash
# starts in the task folder and relative paths resolve against it.
FOLDER_NOTE = ", the task folder; the task's relative paths, such as output/..., are relative to it"
# where the model keeps its own scripts and notes (outside the task folder)
SCRATCH_DIR = "/tmp/ple_work/scratch"
# touched when the run starts: files newer than it were written by the run
START_MARK = "/tmp/ple_work/start"
# Makes the harness's own folder in the container. Where /tmp has no room (a full disk, a small mount), the
# folder is a link to a place that has.
SETUP = r"""room() { mkdir -p "$1/scratch" 2>/dev/null && head -c 4000000 /dev/zero > "$1/room" 2>/dev/null; ok=$?; rm -f "$1/room"; return $ok; }
room /tmp/ple_work || for d in /dev/shm /var/tmp "$HOME"; do
  room "$d/ple_work" && { rmdir /tmp/ple_work/scratch /tmp/ple_work; ln -s "$d/ple_work" /tmp/ple_work; } 2>/dev/null && echo "work folder: $d/ple_work" && break
done
mkdir -p """ + SCRATCH_DIR + " && touch " + START_MARK
# The delivered files as text, for the side checks: read from here when the evaluator
# cuts the printed copy (it keeps 100 KB of a command's output and drops the middle).
DELIVERED_PATH = "/tmp/ple_work/delivered.txt"
EVENTS_PATH = "/tmp/ple_work/events.jsonl"
# how many documents the workspace scan names as key, with their matching lines
KEY_DOCS = 12
NOTE_CHARS = 40_000 if WIDE else 18_000  # the longest list of the workspace that the model is given
# Reference material is what the document is, not where it is filed or how long it is: a published standard
# (its title or file name starts with the body and number) or a file in a library of standards. The model
# searches such a file. A long project document (over REFERENCE_CHARS characters) is read section by section.
REFERENCE_CHARS = 60000
REFERENCE_FOLDERS = re.compile(
    r"(?:^|/)(?:library|libraries|standards?|cfr|regulations?|public[_ -]?(?:docs|documents|standards))(?:/|$)", re.I)
# documents are ranked by the task's terms per this many characters of text, so a
# long regulation that mentions every term ranks below a short project document
RANK_NORM_CHARS = 20000
# characters of the file inventory shown before the first call
INVENTORY_CHARS = window_share(14000, 32)
# characters of a run's own visible text kept in the run log per reply
TURN_TEXT_CHARS = 12000

# Files an instruction asks for: under output/ or submission/, or named after
# "save ... as/to" or "named".
FILE_NAME = (
    r"[\w./-]*[\w-]\.(?:docx|docm|xlsx|xlsm|pptx|pptm|pdf|zip|csv|json|md|txt|yml|yaml|html|xml|xls|geojson|kml|inp|shp|png|py|ifc|dxf|dwg|fcstd|step|stp|stl|obj|ply|svg)\b"
)
NAMED_OUTPUT = re.compile(
    rf"(?<![\w./-])((?:[\w./-]*/)?(?:outputs?|submission|deliverables?|results?)/[\w./-]*[\w-]\.[A-Za-z0-9]{{1,8}}\b)"
    rf"|(?:\bsaved?\b[^.`\n]{{0,80}}?\b(?:as|to)|\bnamed)\s+`?({FILE_NAME})",
    re.I,
)
# a file the instruction names as optional, a default or something a program
# writes is not a deliverable the task requires
OPTIONAL_NEAR = re.compile(
    r"optional|if present|if you want|may write|may also|by default|default (?:file|name|output|path)|writes? (?:it|them|this)?\s*(?:to|as)\b|when (?:it )?run|when executed|side file|not a gate",
    re.I,
)
# a shell command that makes an empty "office file" (touch, echo > x.xlsx)
EMPTY_BINARY_WRITE = re.compile(
    r"(?:^|[;&|\n])[ \t]*(?:touch\b[^\n;|&]*"
    r"|(?:echo|printf)\b[^\n;|&]*?>\s*[^\n;|&]*?"
    r"|:\s*>\s*[^\n;|&]*?"
    r"|cat\s*<<[^\n]*?>\s*[^\n;|&]*?)"
    r"\.(?:xlsx|pdf|docx|pptx|zip)(?=['\"]?(?:\s|$|[;|&)]))",
    re.I,
)
UNRESOLVED_PLACEHOLDER = re.compile(r"^\s*<[^<>\n]{1,80}>\s*$")

# ---------------------------------------------------------------- finishing

FINISH_MARGIN_SEC = 300
# the closing summary is written from the prompt as the model last saw it, which the
# cache still holds: old results are cut before it only when the window has less room
CLOSING_TOKENS = 4096
# shares of the time budget after which a run that still misses a file it must write
# is told so, once each
DRAFT_SHARES = (1 / 3, 1 / 2, 2 / 3, 5 / 6)
# The finish check: when the model answers without a tool call, the code looks
# for what is unfinished (missing deliverables, faults in the files, files the
# answer names that do not exist, open checklist items) and sends it back, at most
# FINISH_ROUNDS times, never with less than FINISH_CHECK_MIN_SEC left.
FINISH_ROUNDS = 2
FAULT_ROUNDS = 2  # times running that a fault in the files goes back, unless it goes away in between
FINISH_CHECK_MIN_SEC = 300
# replies that only announce work, sent on before they can count as the answer
NARRATE_ROUNDS = 3
# an answer before any tool ran is sent back this many times
START_ROUNDS = 2
# an answer within this share of the time budget is checked once against the task
EARLY_SHARE = 0.05  # not where the second look follows: it asks the same with points to settle
# empty turns (no text, no tool call) are sent back up to EMPTY_PERSIST times in a
# row while more than EMPTY_TIME_SHARE of the time is left, else twice
EMPTY_PERSIST = 6
EMPTY_TIME_SHARE = 0.5
# A reply that announces work instead of doing it
ANNOUNCES_WORK = re.compile(
    r"\b(?:next,? I(?:['’]ll| will)\b"
    r"|I(?:['’]ll| will) (?:now|next|then|proceed|start|begin)\b"
    r"|let me (?:now|start|begin|proceed)\b"
    r"|let(?:['’]s| us) (?:begin|start)\b)",
    re.I,
)
# but not where the step waits for someone else: "once you approve, I will proceed"
WAITS_FOR_OTHERS = re.compile(
    r"\b(?:if|once|when|upon|after|unless|until|as soon as|should|on)\b[^.!?\n]*"
    r"\b(?:you|your|approv\w*|confirm\w*|receipt|receiv\w*|owner|client|engineer|manager|team|permits?|sign\w*)\b", re.I)
ANNOUNCE_CHARS = 1500  # in a reply longer than this, a full answer, only the end can announce work
ANNOUNCE_TAIL = 400
# A short reply after a full answer adds to it. When files have changed since that answer, the whole is asked for once.
FULL_ANSWER_NOTE = (
    "The work is accepted as it stands. Your last reply only adds to an earlier answer, and files have changed since that"
    " answer. Reply now, with no tool call, with your complete final answer: every result, file and open point as they"
    " stand now. It replaces everything you wrote before."
)

# ---------------------------------------------------------------- the scored quantity
# The words with which a task says that it scores a quantity on top of its limits: "at the
# lowest cost", "as short as practical", "a cheaper design scores higher". A limit ("the
# minimum cover") or an aim without a quantity ("minimise disruption") is not one.
_QUANTITY = (r"(?:costs?|prices?|weight|tonnage|mass|lengths?|routes?|paths?|quantity|quantities|volume|footprint|energy"
             r"|savings?|cables?|pipes?|piping|steel|concrete|materials?)")
_OPT_QUANTITY = (r"(?:" + _QUANTITY[3:-1] + r"|life[- ]?cycle|npv|lcoe|emissions?|fuel|waste|downtime|throughput|yield)")
_SAME_SENTENCE = r"(?:[^.;\n]|\.(?=\d))"
OBJECTIVE = re.compile(
    rf"\b(?:minimi[sz]|maximi[sz]|optimi[sz])(?:e|es|ing|ed)\b{_SAME_SENTENCE}{{0,90}}?\b{_OPT_QUANTITY}\b"
    r"|\bas (?:short|light|cheap|low|small|compact|economical|few)(?:ly)? as (?:is )?(?:practica\w+|possible|reasonabl\w+)"
    rf"|\b(?:lowest|least|cheapest|smallest|shortest|highest|greatest)[- ](?:[\w*-]+ ){{0,3}}?\**{_QUANTITY}\b"
    rf"|\b(?:cheap|light|short|small|low|high)(?:er|est)\b(?! bound){_SAME_SENTENCE}{{0,90}}\b(?:scores?|wins?|prefer\w*|credit\w*|better|best)\b"
    rf"|\b(?:divided by|ratio of)\b{_SAME_SENTENCE}{{0,60}}?\b(?:costs?|prices?|weight|tonnage|mass|lengths?)\b"
    r"|\bobjective (?:credit|score|function|value|term)\b"
    rf"|\b(?:ranked|judged|scored) (?:by|on)\b{_SAME_SENTENCE}{{0,60}}?\b{_OPT_QUANTITY}\b"
    r"|\bproportional to [A-Za-z_]+ ?/ ?[A-Za-z_]+"
    r"|\bmin\(1(?:\.0)?,[^()\n]{1,60}/ ?[A-Za-z_][^()\n]{0,60}\)", re.I)
LIMIT_WORDS = re.compile(r"\b(?:shall|must|not exceed|at most|at least|satisf\w+|governs?)\b", re.I)
SCORE_CUE = re.compile(
    r"\bscor\w+|\bcredit|\brank\w*|\bwins?\b|\bobjective\b|\bbetter\b|\bmin\(1|\bproportional to\b|\boptimi[sz]|\bminimi[sz]|\bmaximi[sz]"
    r"|\bas \w+ as (?:is )?(?:practica|possible|reasonabl)|\b(?:lowest|least|cheapest)[- ](?:[\w-]+ ){0,3}?(?:cost|price|weight|tonnage)", re.I)
# how the worker's limits checker prints the total of the delivered design (stages/limits.py reads it)
OBJECTIVE_LINE = '{{"objective": "what the task counts", "value": 1234.5, "unit": "m", "better": "lower"}}'

# ---------------------------------------------------------------- the prompt

ROOM_PCT = 3
MARGIN_RULE = (f"Leave about {ROOM_PCT} % room on values you estimate or measure; a value calculated exactly by the"
               " task's method, a catalogue size or a count may sit on its bound.")
# the two sections that only some forms of task use (harness.prompt_sections)
REGISTER_HINT = """- Where the task asks for a register, matrix or compliance list, give each row one requirement: its governing \
document, and no other in that cell (named as the task asks, or else its printed title and revision, then the file \
name in brackets), the clause as that document numbers it, and its value (or the referenced drawing/table figure), \
every number of it, in plain digits (310000, not $310,000), as the document states it, never a result you computed. \
A clause that sets several requirements gets a row for each. Register every requirement applied or checked and what \
your inputs come from (drawing notes, catalogue tables, surveys, prices, model properties with the file's values): a limit \
met but not registered usually counts as missed. Stay within any limit the task sets (rows read, clauses or numbers in \
a row), and do not cite superseded documents as governing.
"""
LIMITS_HINT = """- Where you deliver a design, data, a drawing, a model or code, write a limits checker early, /tmp/ple_work/limits.py, \
and run it after every change; the harness runs it when you finish. It opens the delivered files themselves, by \
absolute path (it runs delivered code as the task says and opens what that writes), never the variables that made \
them, and tests every limit in the task and in your register on every item, pair and case. For each limit it prints \
one JSON line: limit (the source's own words), source, tested (how many items), worst (the item, its value and the \
bound), fails (a list) and left_out (a list of {{"item", "words"}}: whatever it skips, tolerates or counts apart, with \
the source's exact words that allow it). The rules in the task's own text count too: how it says the \
work is checked, and which places must stay clear. Test coverage both ways: what must be there is there, and nothing is \
where none may be (openings, gaps, edges, zones left out). Where a rule has something provided near a place, check \
that it is there. Where a limit can be read two ways, meet the stricter reading. """ + MARGIN_RULE + """ Of catalogue sizes take the smallest that passes the stricter reading. Confirm each value read off a drawing a second way (its schedule, a dimension, the text copy or a zoomed view). Change the design until nothing fails.
"""
SYSTEM = """You are an expert engineer working on a task in a Linux container with no internet access. Your tools act \
inside it: bash (each command starts in {workdir}{folder_note}), read_file, write_file, edit_file{image_tool}, todo, \
mcp_find and mcp_call (when task tools are listed).{mcp}

How to work:
- Read the task and every file it points to before you design anything: the project's own documents whole; in a long \
standard, grep for the clauses you need and read the whole section around each hit, as exceptions, notes and \
tables can change the value. /tmp/ple_work/text/<path>.txt holds each document's text. Where documents disagree or come \
in several revisions, work from the governing one (the latest issued, or the one the project adopts) and say which. Keep to the date and the \
scope the task sets: what came later, or is under another review, is not used as if it were known or asked.
- Keep a checklist with the todo tool: each deliverable with its exact path and format, each requirement of the task \
and its governing documents, and the steps left.
- Compute every number with code (scripts in /tmp/ple_work/scratch), from inputs in the documents, units \
checked. Where the task, or else its documents, give the method for a result (a model, a formula, the parts it counts), report \
what it gives, with nothing added or left out: an effect that you think it misses is a second number, named as yours. \
Invent no clause or table. A named but unsupplied standard may be recalled, marked so; project-printed item figures override recalled tables. \
Time a sample before slow scripts (timeout_sec<=600). \
Never invent a value or leave a placeholder, TODO or blank in a deliverable.
- Write each deliverable early, exactly where and in the format the task asks (for a zip, its member names and \
folders too), then improve it. Build files with code; write computed values into spreadsheet cells, not only \
formulas, unless the task asks for live formulas (then recalculate the workbook with LibreOffice, so that each \
formula has its stored value, and look for #REF!, #DIV/0!, #VALUE! and #NAME?). Where the workspace holds a template, guide specification or form for \
a deliverable, edit a copy of it at the deliverable's path: keep its structure, numbering and wording, fill every blank, \
and choose among its options with the project's values.
- When the task says how it is graded, that text is your specification: make each term of it (each \
scored family, hard constraint, column, section and file) an item on your checklist, and meet the hard ones first, \
since one missed hard item can forfeit most of the score.
{register}- Answer every question and request explicitly, each in its own sentence or section; an implied answer is not \
credited. Say of each finding and each decision what is the case (value, source), the rule or limit behind it \
(clause), why it is so, what follows (for the decision and all other work it reaches, done or planned), and what has to \
be done and by whom. Where the record supports an answer without proving it, give it first, then its basis and what \
could change it; "cannot be verified" settles nothing.
- Produce all deliverables from one script and one set of computed data, so every number agrees across files, and \
compute declared totals from the line items and the selections, never as estimates.
- Work out each stage's figures for its own arrangement (a part bypassed or put back); take both ends of a range \
from one source for that item.
- Before you conclude that something is absent, search for it (the file list, /tmp/ple_work/text, the task's tools) \
and say where you looked.
- A tool error means the operation did not happen; `error[unknown outcome]` or a timeout means it may have, so look \
before you repeat a change or a send. Before a step in an application that cannot be undone, check that it is right; \
after it, read back what it left.
{limits}{vision}{solids}{objective}- Before you finish, reopen each deliverable with code and check it against every item on your checklist; fix \
what fails.
- You have about {minutes} minutes; tool results show the time left.

When you are done, reply without a tool call. That reply is graded with your files: first the direct answers and key \
results with their sources, then each deliverable and where it is, then any real gap. Write it complete, not as a \
list of your last changes."""

VISION_HINT = """- Drawings, scanned pages and figures carry information that text extraction misses: look at them \
with view_image, and zoom with region to read small text. Look at each drawing, figure and PDF you deliver the same \
way, and fix what is cut off, overlapping, unreadable or missing.
"""


# for a task that wants a 3D model free of clashes (solids.py)
SOLIDS_HINT = """- The solids of the 3D model must keep clear of one another. `python3 /tmp/ple_work/contacts.py <file>` lists \
every pair that touches or overlaps, by any amount, in a model (.ifc) or in what a script (.py) writes: run it on \
every version, and deliver a model with no such pair. A stated tolerance is for rounding, not room to design in, and a \
clash test may count the slightest contact. Where two solids meet (two segments at a bend or a branch, a part on its \
support), leave a real gap of 1 to 3 mm, unless the source says that they must touch, and record the connection in \
the way the task asks.
"""


# for a task that scores a quantity on top of its limits (scored_quantity in stages/improve.py)
OBJECTIVE_HINT = """- The task scores a quantity on top of its limits: {quote} The layout decides most of that total, and \
the first one that works is rarely the best. Before you build, compare several clearly different designs with a script \
that applies every limit to each (shared/omitted parts, positions, spacings, spans, sizes, products or sequences), \
work out their totals as the task counts them, and build the best that keeps clear of every limit and needs no exception: \
one broken limit costs more than any saving. Print the total as one JSON line: """ + OBJECTIVE_LINE + """.
"""


# ---------------------------------------------------------------- the requirements first
# Where the task wants a register, the worker writes the requirements down before it designs
# (stages/basis.py): the harness compares that file with the clauses of the documents as soon as
# it is there, and asks for it after so many turns without it. BASIS_FIRST=0 leaves the
# clause list as reading matter and the comparison to the finish check.
BASIS_FIRST = os.environ.get("BASIS_FIRST", "1") != "0"
BASIS_PATH = "/tmp/ple_work/requirements.tsv"
BASIS_CHECKS = 4  # versions of the file that are checked
BASIS_UNOPENED = 8  # current documents not opened yet that are named with the first check and with each reminder
BASIS_ASKS = (10, 20, 40)  # turns with tool calls; both models watched began to design after about ten
# characters shown of a clause in the list of the project's clauses, and in that of the long standards: half of
# the clauses hold a number or a limit after their first 220
CLAUSE_CHARS = "1000,220" if WIDE else "220,220"
# follows the note on the clause lists (clauses.py)
BASIS_NOTE = f"""
Write the register first, as a step of its own before you design. Read the first list whole, and in the second the part \
of each standard that your work uses, with the drawings, tables and models beside them. Then go through both again and \
write {BASIS_PATH} (tab-separated, first line: document, clause, requirement, value, applies_to): each clause that your \
work will apply, meet or check gets a row of its own, and so does what fixes your inputs (drawing notes, tables, surveys, \
prices, model properties). The harness looks at the file as soon as it is there. A rough first version of the \
deliverables that the task wants early may come before it. Unless the task words its register differently:
- clause: as the document numbers it; in a data file the field, record or object that holds the figure. Of a table or a \
file, only the lines that your work uses.
- one requirement to a row: a clause that sets several gets a row for each, with its own value.
- value: the figure that the clause sets and the factor on it, as it writes them, in plain digits with the unit. With a \
result that it prints also what the result is made of, a coefficient, a strength, a thickness, and with a capacity that \
governs the others beside it ("factor 0.6; 45 kPa", not "45 kPa"). Where it leaves the figure to a drawing, a survey, a \
table or a formula, the one that applies here (15.5 ft, not "as built"). Where it prescribes a method or an option, that \
one's name in the words of the clause. What your design reaches is not a requirement.
Then design to it: a candidate has to pass every row that limits what is built, the limits checker tests these rows on \
the delivered files, and your code builds the delivered register from this file, so that no row is lost in a rebuild."""
BASIS_REPORT = "\n[The harness looked at {path}: {size}.{points}{next}]"
BASIS_NEXT = """
Then settle the design against the file before you build: a script applies each row that limits what is built to every \
item of every candidate, also at its ends, crossings and supports. Build the best candidate that passes them all."""
BASIS_ASK = (f"\n[{BASIS_PATH} is not there yet. Do the reading it still needs, then write it before you go on with the design:"
             " it holds what the design has to meet and the rows of your register.{unread}]")
BASIS_UNREAD = " Documents that use the task's words and that you have not opened yet: {names}."

# ---------------------------------------------------------------- the ask list
# One side call splits a long instruction into its separate requests; they are
# pinned under the instruction, and at the first finish a second side call, with
# no other context, names the ones the files and answer do not answer.
ASK_LIST = os.environ.get("ASK_LIST", "1") != "0"
ASK_MIN_CHARS = 600  # shorter instructions are their own list
ASK_MAX = 40
ASKS_PROMPT = """Split the task below into the separate things it asks the worker to deliver, answer or state. \
One line per item, numbered "1. ", in the task's own terms, at most {limit} items. Include every question, every \
"I need / tell me / say / state / give" request, every action to take in an application (reply, file, update, close), every judgement or interpretation asked for (what something means, \
why, where a fix belongs, what follows), every required file, section, sheet, column group and stated format rule, \
and every scored or hard requirement in any grading section. Merge only true duplicates. If the task ranks valid \
results by a quantity (the cheaper, shorter, lighter or less costly to run of two that comply is the better one), add \
one last line: "SCORED: " and the task's own sentence that says so, word for word. A limit or a budget ranks nothing. \
If the task names files to write, add a line "OUTPUTS: " and one JSON list, [{{"path": "as the task writes it", "optional": false}}]. \
If the task states limits on its register or table rows, add a line "ROW_RULES: " and one JSON list of \
[{{"rule": "whole|documents|clauses|numbers|rows|precision", "value": 1, "quote": "the task's words"}}] (whole: one wrong \
value voids the row; documents, clauses, numbers: the most one row may carry; rows: the most rows read; precision: \
wrong rows void the register). \
If the task requires that the parts of a model do not clash or share space, add a line "CLASH: " and the task's own \
sentence that says so. \
No preamble, no commentary."""
ASKS_NOTE = ("\n\n---\nHarness note: the separate requests in this task, listed so that none is missed. Answer"
             " each one explicitly in your deliverables (and the key ones in your final answer):\n")
COVERAGE_PROMPT = """You check a submission against the task's list of requests. Below are the numbered requests, \
then the text of the submitted files and the final answer. For each request that the submission does not answer \
explicitly and specifically (an answer that is only implied, generic, missing a number or unit the request asks \
for, or missing altogether), output one line: "N: what is missing" (at most 25 words). \
Judge only presence and explicitness, not engineering correctness. A request met by a confirmed (ok) action in the task's \
applications (listed under ACTIONS) counts as answered; an action marked unknown may not have committed and does NOT count \
until verified. A part marked as cut to fit, as the same content or as not shown here is delivered in \
full: do not report it as missing. Output nothing else; if every request is answered, output "NONE"."""
COVER_CHARS = 90000  # text of the delivered files sent to the coverage check

# ---------------------------------------------------------------- the limits check
# Much of a design's score hangs on every hard limit holding in the delivered files. In
# two of the pilot runs the broken limit was known to the worker: overlaps its own check
# printed as "joints", a cover its own register asked for. So the worker writes a checker,
# LIMITS_PATH, that prints one JSON line per limit, and the harness runs it on the
# delivered files at every finish. The work goes back, at most LIMITS_ROUNDS times (apart
# from the rounds of the file checks), while the checker is missing, a limit is broken, or
# something is left out without the source's words for it. A task that delivers only prose
# has no such check. LIMITS_CHECK=0 turns it off.
LIMITS_CHECK = os.environ.get("LIMITS_CHECK", "1") != "0"
LIMITS_PATH = "/tmp/ple_work/limits.py"
LIMITS_REPORT = "/tmp/ple_work/limits.json"
LIMITS_ROUNDS = 3
LIMITS_MOST = 6  # rounds while each one leaves fewer points open than the one before
LIMITS_MIN_SEC = 900  # least seconds left: guarantees >= 8 min after limits.py for repair + closing summary
LIMITS_RUN_SEC = 420  # the longest the checker may run (leaves ample repair time under LIMITS_MIN_SEC)
# files that hold prose or pictures, not values a program can test
LIMITS_PROSE = (".docx", ".doc", ".md", ".pdf", ".txt", ".rtf", ".html", ".htm", ".eml", ".pptx", ".log", ".png",
                ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".tif", ".tiff", ".bak", ".tmp", ".keep", ".gitkeep")
# what makes the parts of a delivery agree; the independent check asks for it in the same words
LIMITS_AGREE = """every support, structure, joint or corner that one part lists on a line is itself one of the points that \
the line is given by, not only a place between two of them (a reader who has the line alone must find it there); an \
outline covers just the area that the quantities count, with each opening cut out of it; and a number that stands in two \
places is the same in both."""
LIMITS_FORM = """- It opens the delivered files from disk, by absolute path ({files}). Where a deliverable is code, it runs the code as the \
task says, in a temporary folder, and opens what that writes. It never imports or repeats the script that made the \
files, and it changes no delivered file.
- It tests every limit the task text sets and every limit in your own register or design basis: each minimum, maximum, \
clearance, tolerance, capacity, fill, cover, spacing, count, date and budget. It tests all items, every pair, segment, \
circuit and case the files hold, whatever their class, not only the ones you expect to matter.
- For each limit it prints one line, a JSON object:
{{"limit": "the limit in the source's own words, with its number", "source": "the document and clause, or: task", \
"tested": 120, "worst": "the worst item, its value and the bound", "fails": ["item: value against bound"], \
"left_out": [{{"item": "what is skipped, tolerated or counted apart", "words": "the source's exact words that allow it"}}]}}
- One bound, one line: a clause that sets several gets a line for each. What it permits only under a condition ("up to \
... where ...") is an exception: the line tests the base limit, and each item beyond it goes in left_out, with those \
words, the condition included, and how it is met.
- What two parts of the delivery describe (a line and the points on it, a drawing and its schedule) is tested from each of \
them alone: a reader may go by either. One line, {{"limit": "the parts of the delivery agree", "source": "the harness", ...}}, tests \
that they do: """ + LIMITS_AGREE + """
- Nothing is left out quietly. An item the code skips, tolerates or reports under another name goes in left_out, and \
if no words in the source allow it, it is a failure to fix.
- Where a limit can be read two ways, it tests the stricter reading, and an item between two cases of a rule (a line that \
runs neither along another nor straight across it) the stricter case. A value exactly on its bound, or two solids whose \
faces touch, can fail by rounding or in another tool. """ + MARGIN_RULE + """
- A limit this work cannot touch gets "tested": 0 and "why". If no measurable limit applies at all, it prints one line \
with "limit": "none" and "why"."""
# added to the form where the task scores a quantity
LIMITS_OBJECTIVE = """
- The task also scores a quantity, so it prints the total of the delivered design, worked out from the files as the task \
counts it, as one more JSON line: """ + OBJECTIVE_LINE
LIMITS_ASK = """Before you finish, prove the limits on the delivered files. One hard limit missed in one place can \
forfeit most of the score, and your limits checker, {path}, does not exist. Write it now:
{form}
Run it, change the design (not the checker) until nothing fails, and rebuild every file and zip that depends on the \
change. The harness runs the checker again when you finish. Then reply with your complete final answer: it replaces \
the earlier one."""
# the second question about limits that stay broken as they were
LIMITS_STILL = """The harness ran your limits checker again. These are open as before:
{items}
If a change of the design, or a right reading of the source, can settle one, do it now, and rebuild every file that \
depends on it. If none can, change no file: say for each which limit it is, why it cannot be met and the closest value \
reached. Either way, reply with your complete final answer: it replaces the earlier one. This is not asked again."""
LIMITS_BACK = """Before you finish: the harness ran your limits checker, {path}, on the delivered files. It printed \
{lines} limit(s). Still open:
{items}
Change the design, not the checker (correct the checker only where it misreads a file or a limit), rebuild every file \
and zip that depends on the change, and run the checker again. Where a limit cannot be met, say so in the design basis \
and in your answer, with the reason and the closest value reached. Then reply with your complete final answer: it \
replaces the earlier one."""

# ---------------------------------------------------------------- the independent check
# The worker's limits checker cannot find a rule that the worker misread, as both share the
# reading. So a version that passes goes once to a second agent with a context of its own: it
# takes only the choices from the delivered files and works the deciding results out again from
# the documents (stages/recheck.py). It runs on the design that the search for a better one has
# ended with, which stands closest to its limits. RECHECK=0 turns it off.
# The one room an estimated or measured value is given: the worker and both checkers are told the same figure.
RECHECK = os.environ.get("RECHECK", "1") != "0"
RECHECK_TURNS = 40  # calls after which it must report
RECHECK_SHARE = 0.25  # of the time left that it may use
RECHECK_SEC = 2700  # and no more than this
RECHECK_MIN_SEC = 2400  # least seconds left: the check and the rework both need time
RECHECK_MAX = 14  # points taken from it
RECHECK_TOOLS = ("bash", "read_file", "view_image")
RECHECK_PROMPT = """You are the checking engineer for a piece of engineering work that another engineer has finished. You get \
the task, its documents and the delivered files, not how they were made. Your check is worth something only because it \
is independent: a mistake that you share with them passes unseen.

You work in a container through your tools (bash, read_file{image_tool}). The task folder is {workdir}. Put your own \
scripts in /tmp/ple_work/check. Change nothing in the task folder, and leave {scratch} and {limits} closed: they hold \
the other engineer's notes and programs.

1. From the task and the documents that govern it, list what decides whether this delivery is accepted: each limit, \
count, factor, load, permitted type, step of a prescribed method, required option and reported result, with its clause, \
and what a rule asks for beyond the item itself, at its ends, edges, crossings and supports.{clauses}
2. Take from the delivery only its choices (types, routes, positions, sizes, spacings, counts). Where two parts of it \
describe the same thing (a line and the points on it, a drawing and its schedule), test each of them alone. From these and the \
documents work out, with your own script, the value of every limit for every item it applies to, then the counts and \
totals, and a few of each kind of reported result, not only the largest.
3. Compare them with the limits and with the delivered values. Where yours differ by more than 2 %, or by less but across a limit or a whole number, read the clause \
again and find the reading that gives each value. Check your own before you call theirs wrong. Measure each stage in its \
own arrangement (a part bypassed or put back), and take a stated range for wrong when its two ends come from different \
sources.
4. Where the words of a rule allow two readings, work out both: a quantity for each item or averaged over its group; \
gross or net; to the face or to the centre; the pieces that a spacing asks for, with or without the one at the end; \
before or after a factor; a limit on each part or on the whole; an item between two cases of a rule, under each case.
You have {turns} turns, and one turn can hold several look-ups or a whole script. Go in this order: first the limits on \
what is built or arranged, for every item, as one missed there can forfeit most of the score, with the rules in the \
task's own text, the openings, gaps and edges where nothing may stand, and each exception that the worker allowed \
itself; then the results of \
prescribed calculations; last, by a sample, the totals and what was copied in (prices, rates, survey values). Report \
when the first two are done.

That another design would be cheaper, lighter or shorter is no fault: leave it out.
Your last message has at most {limit} lines, the most serious first, each in one of these forms, and nothing else:
WRONG: the item, the delivered value or choice, yours, the limit. WHY: the clause, in its own words.
TIGHT: a limit that the delivery meets only in the easier of two readings, only by an exception or, for an estimated or measured value, by less than """ + str(ROOM_PCT) + """ %: \
the item, both values, the limit. WHY: the clause.
AGREES: what you worked out again and found right (one line in all)."""
RECHECK_CLAUSES = " {path} lists the numbered clauses that set a requirement, below the path of their document: start there."
RECHECK_HALF = """{used} of your {turns} turns are used. Which limits on what is built or arranged have you not yet worked out \
for every item they apply to? Do these next; prices, rates and other copied values come last."""
RECHECK_NEAR = 6  # turns before the last at which it is told to come to its report
SIDE_CALL_SEC = 900  # the longest one side call (reviewer, asks, coverage) may run: the repairs come after it
RECHECK_GRACE_SEC = 45  # how far the last call of a check may run past its end: the report has to come out
RECHECK_SOON = "{left} turns are left. Finish the limit you are on, then report in the form asked for."
RECHECK_STOP = "Stop here. Report now what you have found so far, in the form asked for, and nothing else."
RECHECK_NOTE = """Before you finish: a checking engineer who has seen none of your notes or programs took the choices in your \
delivered files and worked out the deciding results again from the documents. These points came of it:
{items}
Settle each one by the words of the document, not by your earlier result.
- Where they are right, correct the method in your scripts and in the limits checker, change the design, and rebuild \
every file, table and number that depends on it. If you searched for the design, search again with the corrected limits. \
What you move or resize for one limit can break another that held: test it on every rule that names it, also on those \
without a figure (where it starts and ends, how it meets what stands beside it).
- Where a limit holds only in one of two readings, only by an exception, or with less room than your analysis is sure of, \
change the design so that it holds in both, with room, also where you find the easier reading more likely: one missed \
limit costs the whole design, the stricter reading a few percent of the scored quantity. Work out what it costs at all \
the places of a design that need it, and change all of them or none: a design that misses a limit at one place has \
missed it. Keep the easier reading alone only where the documents rule the stricter one out in so many words (that they \
allow an exception does not), or where the stricter one breaks another limit or costs more than about 10 % of the scored \
quantity, unless the task states its own trade-off.
- Report the results of the reading that the words support better, the same in every file, and name the other with \
its values in the design basis.
- Where a point says DIFFERS, the limit holds and only the value that you report is in doubt. Work it out again by the \
method that the documents give, with nothing added and nothing left out, and correct it wherever it stands. An effect \
that this method does not name, whoever added it, gets a number of its own in the design basis.
- Where a point sets aside a figure that the project's own documents print for this very item, or rests on a standard or a \
table that is not among them, keep the documents' figure and the result that it gives, however often the point comes back, \
and name the other in the design basis.
- Where they are wrong, keep your result and give the reason, with the clause, in the design basis.
- Where a point is marked UNVERIFIED, the checker could not settle it; it is NOT a confirmed fault. Verify it yourself \
against the governing documents and update the files only if wrong.
Then reply with your complete final answer: it replaces the earlier one."""

# The check settles a list that code makes: the task's rules, the rows of the register that limit or
# forbid something and what only the worker's checker knows, most telling first. The checker fills in
# a table with a line for each bound. Code reads it, sends back the limits and figures that have no
# line, the verdicts that their own numbers contradict and the spacings that stand exactly on their
# bound, and makes one list of what is left (stages/verdicts.py). A checker that was only asked to
# look at the limits spent its calls on prices and settled none of them (the paid run of 24 December).
# RECHECK_SLICES: 1 is one checker for the whole list; up to 4 deals it out to several, one after
# another, each with a context of its own; 0 is the broad check without a list. In free trials four
# checkers with a slice of 16 found no more of the known faults than one with 64, for three times the tokens.
RECHECK_SLICES = int(os.environ.get("RECHECK_SLICES", "1"))
RECHECK_SLICE = int(os.environ.get("RECHECK_SLICE", "48"))  # limits in a slice; a third more where the list is long
RECHECK_SLICE_LEAST = 4  # a shorter list gets the broad check
RECHECK_SLICE_MAX = 20  # points taken from the tables
RECHECK_SLICE_TURNS = 8  # calls of one such check, and one more for every two limits of its list
RECHECK_BACK_ROUNDS = 2  # times that a table goes back for what it lacks
RECHECK_BACK_TURNS = 4  # calls of such a round, and one more for every two points
# The rework that a check asks for can break what held before, or repair a limit at one place of two. So the same
# checkers measure the reworked files once more, with the scripts and the reading of the clauses that they have, and
# only what is broken, or was not named before, goes back. In a free trial all three repairs of one delivery had turned
# a line away from the wall that it has to meet at a right angle, and the best of them had left one end of another line
# without its structure. A new checker with the whole list named both in 22 calls, and the rework took the score from
# 0.585 to 0.669, more than the grader's own reference design has. The same checker then measured that result again as
# this look does: 6 calls, no false alarm among the broken limits. One trial, no Gemini. RECHECK_AGAIN=0 turns it off.
RECHECK_AGAIN = os.environ.get("RECHECK_AGAIN", "1") != "0"
RECHECK_AGAIN_SEC = 1500  # least seconds left for it
RECHECK_AGAIN_TURNS = 8  # calls of this second look, and one more for every eight limits
RECHECK_REPLY = 8000  # characters of the worker's answer that a checker gets to read
RECHECK_DIR = "/tmp/ple_work/check"  # a folder for each checker, with its scripts and its table
RECHECK_STORE = "/tmp/ple_work/check_copy"  # the delivered files before the check, where no saved version stands in
RECHECK_SLICE_PROMPT = """You are a checking engineer for a piece of engineering work that another engineer has finished. \
You get the task, its documents, the delivered files and a list of limits to settle, not how the work was made. Your check \
is worth something only because it is independent: a mistake that you share with them passes unseen.{others}

You work in a container through your tools (bash, read_file{image_tool}). The task folder is {workdir}. Change nothing in \
it, and leave {scratch} and {limits} closed: they hold the other engineer's notes and programs.

How to settle a limit:
1. Go by the clause. Where its words are not on the list, or are cut, read it in the document, with the tables, figures \
and definitions that it points to.{clauses} The short form on the list is the other engineer's own: it may be wrong, or \
leave out a condition, an exception or a second bound.
2. Take from the delivery only its choices (types, routes, positions, sizes, spacings, counts), and measure each of them \
with your own script for every item that the clause covers, not for a sample. Test limits at every workflow stage or \
operating state, and confirm each chosen value satisfies all governing bands simultaneously. Where a stage changes the \
arrangement (a part bypassed or put back, a valve turned), measure it with that arrangement, also where the delivery \
repeats another stage's figures. A stated range must be one that a source gives for that very material or product, or the \
overlap of those that all apply: ends joined from different sources BREAK it. What the delivery says of itself, in a note, \
a check or a result column, is no measurement.
3. Where several parts of the delivery describe one thing (a line and the points or supports listed along it, an outline \
and its area, a drawing and its schedule), measure each part as if it were the only one handed over, and give each a line \
of its own. A fault in one of them is enough: an outline that covers what must stay free BREAKS the limit, whatever a \
note, a quantity or another file takes out again.
4. Test what the clause asks for beyond the item itself: at its ends, edges, bends, crossings and supports, beside the \
things that it names, and where nothing may stand. Where it has something provided (an ancillary item within the required distance of every protected unit), \
look for that very thing at each such place: an end or a part of another kind is none, and a place without it BREAKS the \
limit. An exception counts only where the delivery shows that each of its conditions is met.
5. Where the words allow two readings (each item or its group, gross or net, face or centre, before or after a factor, \
along the line or straight, the pieces that a spacing asks for with or without the one at the end, a load where it acts or \
averaged), work out both. An item that lies between two cases of a rule (a line that runs neither along another nor \
straight across it) is held to each of them.
6. Work a result out by the method that the task's own text gives for it, or else the documents: the model, the formula, the \
steps, the parts that it counts, with nothing added or left out. An effect that this method does not name is no error of the delivery: give the value of \
the method, and name the effect in why.
7. What a document of the project prints for this very item (the current of a motor in the project's schedule, the size that \
a terminal takes) is the item's figure, also where a standard has a table of its own for it. A standard, table or figure \
that is not among the documents, and that you only know, breaks no limit and makes no fault: settle the limit without it, \
and name it in why.

Your result is a table, a file separated by tabs with this first line, and a line for each bound of each limit:
limit\titem\tfrom\tvalue\tbound\tstated\tverdict\twhy
- limit: its number on the list. item: what was measured. from: the file and the part of it that the value comes from.
- value: your own measured value, one number with its unit. bound: the sign, the figure and the same unit, such as <= 9.0 \
m; for a rule without a figure, the rule in a few words. stated: the value that the delivery itself gives for it, or -.
- verdict: MEETS (one line, with the item that comes closest, and in why how many you measured); BREAKS (a line for each \
item that breaks it, up to 8, then one line with the number of the others); TIGHT (it holds only in the easier reading, \
only by an exception, or, for an estimated or measured value, with less than """ + str(ROOM_PCT) + """ % to spare; a count or a standard size that \
equals its bound MEETS it); DIFFERS (it holds, but for this very quantity the delivery reports a value more than 2 % off \
what the method of the documents gives); NONE (the delivery has nothing that the bound applies to; why says what you looked for); OPEN (you could not \
settle it; why says what is missing).
- why: for BREAKS and TIGHT the words of the clause that decide, and for TIGHT what the stricter reading asks for, and where.
For example: L07\titem B-14\tmodel.csv, rows 14 and 15\t9.42 m\t<= 9.0 m\t8.95 m\tBREAKS\t"the free length shall not \
exceed 9.0 m"

You have {turns} turns, and one turn can hold a whole script for several limits. Work in portions, the limits on what is \
built or arranged first: read what some ten limits need, measure them with a script that writes their lines into the \
table itself, then take the next ten. The harness reads the table, not your messages, and it does so while you work: it \
looks for a line on every limit and on every figure of the list, compares your values with your bounds, and sends back \
what is missing. That another design would be cheaper or lighter is no fault.
When the table is complete, reply with DONE. Add at most 5 lines for faults that you came across and that are not on your \
list, each in this form: WRONG: the item, the delivered value or choice, yours, the limit. WHY: the clause of a document \
that you have here, in its own words."""
RECHECK_SLICE_OTHERS = " Other checkers settle the other limits: keep to your list."
RECHECK_SLICE_TABLE = "YOUR TABLE: {table} (keep your scripts beside it)"
RECHECK_SLICE_LIST = """YOUR LIST: number | document, clause | the other engineer's short form | figures, and under it the \
words of the clause:
{limits}"""
RECHECK_SLICE_LOOK = """The harness has read {table} after {used} of your {turns} turns: {state}. With your next command \
write the lines of all that you have measured so far, and from now on let each script write the lines of the limits that \
it measures: what is only printed does not count. Without a line: {without}."""
RECHECK_SLICE_SOON = """{left} turns are left. Finish the limit you are on, write its lines into the table, and give every \
limit that is left its line, OPEN if need be."""
RECHECK_SLICE_STOP = """Stop here, and measure nothing more: this is your last turn. Give the lines of the table that are \
not yet in the file: write them into it with one command, or reply with them in the same columns separated by |, and \
nothing else. A limit that you could not settle gets OPEN."""
RECHECK_BACK = """The harness has read {table}. This is still missing or contradicts itself:
{points}
Settle these and correct the table; the other lines stand. A figure of the list that is no bound here gets a line with \
NONE and the reason. Then reply with DONE."""
RECHECK_AGAIN_ASK = """The other engineer has worked on your points and delivered the files again:
{files}

What they say about it. Their word is no measurement; where they give a reason from the documents, judge it by the words \
of the clause:
{reply}

Measure the files as they are now, with the scripts that you have: every limit, not only your points. What you unpacked or \
copied of them before is out of date: read them again from these paths. A repair can break what held before: a line that \
moved turns too sharply or comes close to something else, a piece that was added needs what the others have, a length or a \
number that stands in another place no longer fits. Your first table is now {aside}. Write the new one to {table}, with \
the same columns, the same names for the same items and a line for every limit; lines on what has not changed can be \
copied by a script. You have {turns} turns. When the table is complete, reply with DONE."""
RECHECK_AGAIN_NOTE = """The checking engineer has measured your reworked files again. These points are left or new:
{items}
Settle each one by the words of the document, as before. Change only what a point touches, keep what holds, and rebuild \
every file, table and number that depends on it. Where you keep your result on purpose, the design basis has to give the \
reason, with the clause; then leave it, also where the point has come before. Reply with your complete final answer: it \
replaces the earlier one."""

# ---------------------------------------------------------------- the improvement round
# The harness keeps a copy of the last version of the delivered files that passed its checks
# (VERSION_DIR), with the answer that belongs to it. It stands in when a later correction breaks a
# limit, or when the time runs out in the middle of a change.
# With IMPROVE=1, where the task scores a quantity, the work then goes back for clearly different
# designs, and the worker's own newest checker judges both versions: the better one is handed over.
# The round is off by default. Where the score is a share of the best total and a broken limit
# forfeits it, a design that saves g is worth it only while it breaks a limit with a chance below g.
# In the seven runs and tests where it took place, the best measured gain was 0.004, and twice a
# design that saved 6 to 10 percent broke a limit that the worker's checker did not see, which cost
# 0.06. The designs are compared before anything is built instead (OBJECTIVE_HINT), so that every
# check follows.
# Below IMPROVE_GAIN a total decides nothing: no second round follows, and a version that costs a
# little more, for wider margins, stands.
IMPROVE = os.environ.get("IMPROVE", "0") != "0"
IMPROVE_ROUNDS = 2
IMPROVE_GAIN = 0.05  # the share of the total that is worth a risk
IMPROVE_MIN_SHARE = 0.25  # least share of the time budget that must be left
IMPROVE_MIN_SEC = 1800
IMPROVE_ENOUGH_SEC = 3600  # and with this much left there is time for it, whatever the share
VERSION_DIR = "/tmp/ple_work/best"
IMPROVE_NOTE = """{gain}Your work passes the checks, and the files as they stand{total} are saved with your answer. The task also \
scores how good the design is:
{quotes}
Where every design that meets the rules earns the full score, leave the design as it is: widen the margins that are thin \
or that rest on one reading of a rule, and answer again. Otherwise, the first layout that works is rarely the best one, \
so look for a clearly better one now. Nothing can be lost by it: at \
the end the harness runs your checker on the saved version and on the new one, and hands over the better of the two (the \
saved files are in {folder}; copy them back to give an attempt up).
1. Read again what the task counts in this quantity and what it leaves out, and list the few items that carry most of \
the total.
2. Ask of each of them what would make it much smaller: one part that serves two needs, a shared or a shorter path, \
another position, spacing, span, sequence, product, grade or size that the documents allow, or doing without it. Name \
the limit that stops each idea, with its clause and number: an idea that no limit stops is a candidate.
3. Work out the totals of at least two clearly different designs, not the same one with other numbers, with a script \
that applies every limit and searches over the choices that are free.
4. Weigh each saving against its risk. One broken limit usually costs the whole score of the design, so a change that \
saves 10 percent pays only if you are more than 90 percent sure that it breaks none. Take no change that holds only by \
an exception, in the easier of two readings or by a calculation of your own where the saved version does without it, and \
keep the margins you left there. A part that moves gets new neighbours, crossings, supports and ground: test it again \
for every limit and with every input of its new place, also where the checker does not.
5. If the total is still at least 5 percent better, rebuild every file, table and number with it and run your checker. \
If not, leave the files as they are.
{line}Then reply with your complete final answer, with the designs you compared and their totals. Write it for a reader who \
has seen no earlier version: say what is delivered and why, with no word of saved files, rounds or changes. It replaces \
the earlier answer."""
IMPROVE_LINE = "6. Let the checker print the total of the delivered design as well, as one JSON line: " + OBJECTIVE_LINE.format() + ".\n"
PUT_BACK_NOTE = """The harness ran your checker on your last version and on the one saved before it: {new} against {old}. The \
saved one is better, so its files, your scripts of that time and its answer are back in place, and what you changed \
since is gone. Work from these."""

# ---------------------------------------------------------------- the second look
# When the other checks send nothing back and much of the time is left, one reviewer call
# with no other context tries to break the work. It gets the task, the delivered files and the
# answer; with a wide window also the text of the project's own documents (not of the long
# standards), the drawings the worker looked at and the requirements its register leaves open.
# Its doubts go back to the worker once, as questions to settle against the record.
# REVIEW_PASS=0 turns it off.
REVIEW_PASS = os.environ.get("REVIEW_PASS", "1") != "0"
REVIEW_MIN_SHARE = 0.30  # least share of the time budget that must be left
REVIEW_MIN_SEC = 900  # least seconds left: the call and the rework both need time
REVIEW_ENOUGH_SEC = 2700  # and with this much left there is time for both, whatever the share
REVIEW_MAX = 10 if WIDE else 6  # doubts taken from the reviewer
REVIEW_UNOPENED = 14  # unopened documents named to the reviewer and the worker
REVIEW_DOCS_CHARS = 300_000 if WIDE else 0  # text of the project's documents shown to the reviewer
REVIEW_DOC_CHARS = 40_000  # of one document
REVIEW_DOCS_PATH = "/tmp/ple_work/review_docs.txt"
REVIEW_IMAGES = 10 if WIDE else 0  # drawings shown to it
REVIEW_IMAGE_CHARS = 8 << 20  # the data of these in all
REVIEW_OPEN_CHARS = 8000  # requirements that the register leaves open
REVIEW_PROMPT = """You are a senior engineer who must sign the work below, and you try to break it before you do. {seen}

First ask, for each main conclusion, what must already be true at the moment it takes effect for it to hold \
(something energised, live, signed, built, delivered, in force or in a given state), and whether anything in the \
work, or the name of an unopened document, puts that in doubt. Then find the most serious ways the main \
conclusions, decisions and numbers could be wrong:
{sources}- a condition the conclusion silently depends on, including one that only fails at the moment that matters (a \
step that is complete on paper but cannot be true yet, or two requirements that need each other);
- a premise taken from a summary, a checklist, a status line or the requester's own wording instead of the \
source it points to;
- two parts of the work that cannot both hold, or a figure that is used but never recomputed;
- something the task asks for that is answered with a general statement where a specific one is needed;
- a limit in the task that the worker's limits checker does not test, tests on only part of the items, tests in the \
easier of two readings (the number of pieces that a spacing asks for, gross or net, to the face or to the centre, a \
sign), or excuses (a skipped class, a tolerance, a case reported under another name) without words in the task that \
allow it, or that the design meets only by using up a tolerance, or by less than the doubt in the analysis behind it;
- a term of the task's own scoring that this work loses or leaves open: a condition, a column, a file, a scored \
quantity for which a plainly better design exists;
- a document in the list of unopened documents whose name or title suggests that it bears on a conclusion.
How the task's own text says that a result is modelled, calculated, counted or checked is settled, and what it lists there \
is the whole of it, also where it points to a document that says more. Ask whether the work follows it, never for another \
or a finer method, or for a part that only the document adds: that is at most a remark to put beside the result (MISSING), \
no CONCERN. Where a project document prints a specific figure for an item, that figure governs over a generic table recalled \
from memory; do not raise a CONCERN solely from a standard that neither the task nor the workspace names. Keep each item concise (at most two sentences).
Judge substance only, not format or style. Do not praise. Do not repeat a doubt the delivered work already \
answers with evidence. The work has to settle what the task asks, so do not ask for an answer to be withdrawn or \
softened because the record does not prove it: name what is wrong in it, the answer that the record supports better, \
or the condition that belongs beside it. A part marked as cut to fit, as the same content or as not shown here is \
delivered in full: its absence from the text below is not a doubt. A picture of a delivered file \
can be older than the file: where the two differ, the text counts.

Then read the work once more as the person who asked for it and who has nothing else to go by. A finding or a decision is \
complete when it says what is the case (with its value and source), the rule or limit behind it (with its clause), why \
it is so, what follows from it (for the decision, and for all other work it reaches, done or planned), and what has to \
be done and by whom. Find what the task or the documents call for and the work leaves unsaid or only implies: a part of \
a main finding that is missing; what a number, a comparison or a gap in the record means, where the work gives it \
without saying so; a record, input or approval that a rule asks for and that is not there; a fact in the documents that \
bears on a conclusion and goes unused.

Write two lists, the most important first, at most {limit} lines in each, every line in its form:
CONCERN: one sentence naming what could be wrong. CHECK: the document (or kind of document) and the clause or \
figure, or the calculation, that would settle it{quote}.
MISSING: the sentence that the work should hold, with its values and names. BASIS: the document and the clause, figure \
or calculation that carries it.
Leave out a list that has nothing serious. If both have nothing, write NONE and nothing else."""
# what the reviewer holds: the project's documents, or only the work
REVIEW_SEEN = ("You have the task, the text of the project's own documents (the long standards are only named), the files that were"
               " delivered and the final answer{pictures}. Check the work against these documents. What depends on a document that is"
               " only named, or on a part that was cut, is a question that this document must settle.")
REVIEW_BLIND = ("You have the task, the files that were delivered and the final answer{pictures}. You have NOT read the project"
                " documents, so you cannot say what they contain: every doubt is a question that the documents must settle.")
# a task whose documents are drawings: the reviewer sees these, and no text beside them
REVIEW_DRAWN = ("You have the task, the drawings the worker looked at, the files that were delivered and the final answer. Check the"
                " work against these drawings. Any other document of the project you have not read: what depends on one is a question"
                " that it must settle.")
REVIEW_PICTURES = ", and the drawings the worker looked at"
REVIEW_SOURCES = """- a value, unit, quantity, date, name, revision or clause number in the work that differs from what a \
document or drawing below says, or a requirement there that binds this work and that the work neither meets nor mentions;
"""
REVIEW_QUOTE = ", with the words or the number it holds"
REVIEW_HEAD = "Before you finish: a reviewer who read {read} went through your work.\n"
REVIEW_NOTE = """The reviewer doubts the points below. They are questions, not findings. \
Settle each one against the documents now (open the file named, or search the text copies with grep), and change your \
files and your answer where the record shows them wrong or incomplete. Where a doubt does not hold, leave the work as \
it is. A result that the task's own text says how to model, calculate or count keeps the value of that method, with the parts \
that the text lists and no others, whatever a doubt or a document adds: what another method gives goes beside it, named \
as yours. \
A doubt takes no answer away: the task wants its questions settled. Where a doubt only shows that the record does \
not prove an answer, or sets a condition on it, keep that answer in the same words, first, and put the condition after \
it. Replace an answer only by another one that the record supports better. An inference that the task asks for (what \
follows, what to expect, where a fix belongs) stays, named as your engineering judgement, also where a rule keeps it out \
of a formal finding.

Then reply with your complete final answer: it replaces the earlier one.
"""
REVIEW_GAPS = """The reviewer finds the points below unsaid, or only implied. Where the record bears one out, state it in the \
deliverable where it belongs, in full and in a sentence of its own: what is only implied does not count. Leave out what \
the record does not carry and what the task puts outside the work.

Then reply with your complete final answer: it replaces the earlier one.
"""
# A rework that settles doubts can take back answers that the task asked for: in a test run it did so
# three times in one memo. So one side call compares the work before and after it, and what was given
# up goes back to the worker once. KEPT_CHECK=0 turns it off.
KEPT_CHECK = os.environ.get("KEPT_CHECK", "1") != "0"
KEPT_CHARS = 60_000  # text of each of the two versions sent to that call
KEPT_PROMPT = """Two versions of one submission follow, an earlier (BEFORE) and a later one (AFTER), with the requests of its task. \
Find each direct answer to a request (a decision, a yes or no, a cause, a direction, a value, a name, what follows or \
what to expect) that BEFORE gives and that AFTER no longer gives: it is gone, or has become "unknown", "not stated" or \
"cannot be verified". An answer that a different direct answer has replaced, or that now has a condition beside it, still \
stands. A figure that the review had corrected, a design that was not chosen and a remark that answers no request are no \
loss either: leave them all out. Do NOT flag answers removed because they are out of scope, under separate review, after \
an "as of" cutoff date, fabricated without basis, or contradicted by source records (keep reasoned engineering judgements \
the task asks for). A part marked as cut to fit, as the same content or as not \
shown here is delivered in full: what may stand in it is no loss. One line for each, the most important first, at most 8 lines:
N: "the words of BEFORE that gave the answer" (at most 40 words, N being the number of the request)
Output nothing else; if no answer is gone, output "NONE"."""
KEPT_NOTE = """Before you finish: your work was compared with an earlier version of it. These answers, which the \
task asks for, stood there and are gone now:
{items}
Put each one back where it stood, first on its point: as a finding if the record carries it, or else named as your \
engineering judgement. Its condition comes after it, and nothing beside it may take it back ("unknown", "untested"). \
Leave one out if the record shows it to be wrong (and give the right answer instead of none), OR if it is out of scope, \
under separate review, after an "as of" cutoff date, or fabricated without basis (keep reasoned engineering judgements \
the task asks for). Keep everything \
else the review improved. Then reply with your complete final answer: it replaces the earlier one."""
