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

"""Tool-calling harness for any OpenAI-compatible model endpoint.

Connects to `MODEL_BASE_URL` using `MODEL_API_KEY` and `MODEL_NAME`. The model
works in the task container through five built-in tools (`bash`, `read_file`,
`write_file`, `edit_file`, `view_image`) plus the task's own MCP tools, and finishes when it
provides a complete answer without calling a tool. That answer becomes the final
message. Calls go to the Chat Completions API, or to the Responses API for
OpenAI's GPT-6 models (`RESPONSES_MODELS`).

Optional environment variables: `MAX_OUTPUT_TOKENS` (default `32000`),
`COMPACT_AT_TOKENS` (default `150000`), and `REASONING_EFFORT` (default `max`
for Claude, GLM, GPT-6 and DeepSeek-V4, `high` for other models).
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
DIRECT_MCP_CHARS = 40_000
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
LEDGER_FIELDS = (
    "source", "clause", "requirement", "value", "kind", "applies_to", "status"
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
texts, out = {}, []
for item in json.load(open(sys.argv[1])):
    path, problems = item["source"], []
    if not os.path.isfile(path):
        out.append([item["id"], "there is no source file at that path"])
        continue
    if path not in texts:
        try:
            texts[path] = plain(text_of(path))
        except Exception:
            texts[path] = ""
    text = texts[path]
    if not text.strip():
        continue  # a drawing or a scan: nothing to look up
    clause = plain(item.get("clause") or "")
    numbers = re.findall(r"\d+(?:[.-]\d+)+|\d+", clause)
    if clause and clause not in text and not all(n in text for n in numbers):
        problems.append("clause not found in the source")
    elif clause and not numbers and clause not in text:
        problems.append("clause not found in the source")
    missing = [n for n in re.findall(r"\d+(?:\.\d+)?", plain(item.get("value") or ""))
               if not re.search(r"(?<![\d.])" + re.escape(n) + r"(?!\.?\d)", text)]
    if missing:
        problems.append("value not found in the source: " + ", ".join(missing))
    if problems:
        out.append([item["id"], "; ".join(problems)])
print(json.dumps(out))
"""
# where the full text of a clipped tool result is kept, in the task container
OUTPUT_DIR = "/tmp/ple_out"
# turns with tool calls after which the model is told to have a first draft on disk (0: never)
DRAFT_AFTER_CALLS = int(os.environ.get("DRAFT_AFTER_CALLS", "25"))
DRAFT_NOTE = (
    "\n[Checkpoint: unless a complete first version of every deliverable the task"
    " asks for is already on disk, write it now with what you know, then improve"
    " it.]"
)
RETRY_WAITS = (5, 15, 30, 60, 120)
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
    r"(?:\btouch\b[^\n;|&]*|\b(?:echo|printf)\b[^\n;|&]*?>\s*[^\n;|&]*?)"
    r"\.(?:xlsx|pdf|docx|pptx|zip)\b",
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
UNREAD_ROUNDS = int(os.environ.get("UNREAD_ROUNDS", "3"))
UNREAD_CHARS = int(os.environ.get("UNREAD_CHARS", "5000"))

SYSTEM = """You are an expert engineer working on a task in a Linux container. Your tools act inside it: bash (it \
starts in {workdir}), read_file, write_file and edit_file. The container has no internet access.{mcp}

How to work:
- Follow the task's file-order instructions literally. If it names an instruction
  file such as task.md, read it before creating deliverables; if it does not name
  one, do not invent a path. Then inventory the project files and inspect the
  governing sources and templates. Do not copy templates blindly: preserve
  their names only when the task requires those exact names.
{vision}{ledger}- Work in small, verified steps. Compute numbers with code rather than by hand, and check units.
- Keep your own scripts, notes and intermediate files in /tmp/ple_work. The grader reads every file you create \
or change in the workspace as part of your answer, so leave only deliverables there.
- For file-heavy tasks, limit initial discovery to the required instruction file, a file inventory, the templates, and the governing sources needed for the first calculation. Then start writing the requested deliverables; do not wait until every source has been explored.
- If the task sets an early-submission milestone, create a valid initial package by the stated step limit. Prioritize the required files and a real, supportable first pass over optional inspection. Improve that package as you learn more.
- Do not repeat a failed command or API experiment with minor variations more than twice. After a second failure, switch to documented usage, inspect the relevant source or help, or record the limitation and continue with other deliverables.
- After each useful source read, capture its governing values and decision in the work product or concise notes. Do not reread the task instructions unless you need a specific requirement.
- When the task says how the result is checked (a time limit, a format, a test), check it that way yourself.
- Write each deliverable exactly where, under the name and in the format the task asks for. Write a real, \
substantive first version early, then improve it. Never use placeholder bytes, empty templates, TODOs, or a file \
that only has the right name as a substitute for the requested work.
- Produce office and binary formats (docx, xlsx, pdf, ...) with code, such as python3 and the libraries in the \
container, so they are real files of that format.
- Never use `touch`, `echo`, or `printf` to create a PDF, spreadsheet, document,
  presentation, or ZIP; generate and validate the actual format with code.
- Never copy an angle-bracket placeholder literally into a deliverable; replace
  it with the actual value found in the task files or tool results.
- When a task asks you to use a tool's returned value, copy the value from the
  tool result exactly; do not substitute the tool's name or description.
- Before you finish, open every deliverable again, verify its contents and format, and fix any errors. Do not \
  report future steps for work that the task requires you to do now. Keep using tools until the requested work is \
  complete or the task deadline is reached.
- A tool error means the requested operation did not happen. Correct the method and retry; never claim a rejected \
  or failed file write succeeded. If deliverables remain incomplete at the deadline, state that plainly.
- You have about {minutes} minutes in total; the time left is shown after the results of your tools.

When the work is done, answer without calling a tool. That answer is graded together with your files, so write it \
for the person who asked: first the direct answer to each question they asked, then the key figures with the document \
each comes from, then the files you delivered. State only what you confirmed in a source, and do not narrate your own \
checking."""

VISION_HINT = """- Drawings, scanned pages and figures carry information that text extraction misses: look at them with \
view_image, and zoom with region to read small text.
"""

LEDGER_HINT = """- As you read the governing documents and the task, record every requirement with record_requirements: the file, \
clause and value as written there. Sweep each governing document for requirements rather than recording only the ones \
you happen to use. Design and check against the list, and mark each met once you have checked it in the deliverable. \
It is saved in /tmp/ple_work/requirements.json: if the task asks for a register or compliance matrix, generate it from \
that file with code, following the task's own rules for which rows belong in it.
"""

MCP_DIRECT = """

The task also offers its own tools (the functions named <server>__<tool>)."""

MCP_CATALOG = """

The task also offers its own tools, listed below by server. Call mcp_find to see a tool's parameters, then mcp_call \
to run it.
{catalog}"""

REVIEW_SYSTEM = """You are an independent engineering checker reviewing work another engineer delivered for the task \
below. Your tools act in the task container: bash (it starts in {workdir}), read_file, write_file (under /tmp only)\
{vision}. Do not change, create or delete anything in the workspace: put your own scripts under /tmp/ple_check.

Check the work against the task and its source documents, not against the worker's own claims or code:
- Read the task's requirements and the governing documents yourself, and note which document governs where they differ.
- Search all the documents for each item the task names. A governing document the worker never used is the most serious kind of problem.
- Open every deliverable. Check that it exists at the path asked for, in the format and layout asked for, and that a \
packaged file (zip) holds the current versions.
- Recompute the key numbers with your own code. Check every hard limit, and every question or item the task asks for.
- Look for placeholders, missing rows, unit errors, and values taken from superseded or wrong documents.
{verify}Report only problems you have confirmed, each with the evidence, the source and what would fix it, most serious \
first; no remarks on style. You have about {minutes} minutes. End your answer, given without a tool call, with \
"VERDICT: PASS" if nothing needs fixing, or "VERDICT: FIX" if something does."""

SUMMARY_PROMPT = """The conversation is getting long, so the earlier turns will be removed. Write notes that let you \
continue without them: what the task requires, what you found in the files, every requirement so far with the \
document and clause it comes from and its exact value, which sources you have already read, every file you created or \
changed (with its path and state), the numbers and decisions so far, and what remains to do. Be specific."""


def tool(
    name: str, description: str, required: list[str], **properties: Any
) -> dict[str, Any]:
  """Builds an OpenAI function-tool definition dictionary.

  Args:
    name: Tool function name.
    description: Human-readable tool description.
    required: List of required parameter names.
    **properties: Parameter JSON Schema definitions keyed by parameter name.

  Returns:
    An OpenAI function-tool specification dictionary.
  """
  return {
      "type": "function",
      "function": {
          "name": name,
          "description": description,
          "parameters": {
              "type": "object",
              "properties": properties,
              "required": required,
          },
      },
  }


TOOLS = [
    tool(
        "bash",
        "Run a bash command in the task container and return its exit code and"
        " output. Each call starts a new shell in the working directory: only"
        " files persist between calls.",
        ["command"],
        command={"type": "string"},
        timeout_sec={
            "type": "integer",
            "description": (
                "Stop the command after this many seconds (default 120)."
            ),
        },
    ),
    tool(
        "read_file",
        "Read a text file from the task container.",
        ["path"],
        path={"type": "string"},
    ),
    tool(
        "write_file",
        "Create or overwrite a file in the task container; parent directories"
        " are created.",
        ["path", "content"],
        path={"type": "string"},
        content={"type": "string"},
        append={
            "type": "boolean",
            "description": (
                "Add to the end of the file instead (write a large file in"
                " parts)."
            ),
        },
    ),
    tool(
        "edit_file",
        "Replace exact text in a file. old_text must occur exactly once unless"
        " replace_all is true.",
        ["path", "old_text", "new_text"],
        path={"type": "string"},
        old_text={"type": "string"},
        new_text={"type": "string"},
        replace_all={"type": "boolean"},
    ),
]
VIEW_TOOL = tool(
    "view_image",
    "Look at an image file (PNG, JPG, TIFF, ...) or one page of a PDF, such as a"
    " drawing sheet or a scanned page. Give region to see part of it in more"
    " detail.",
    ["path"],
    path={"type": "string"},
    page={
        "type": "integer",
        "description": "Page of a PDF or multi-page TIFF, from 1 (default 1).",
    },
    region={
        "type": "array",
        "items": {"type": "number"},
        "description": (
            "[left, top, right, bottom] as fractions of the width and height,"
            " each from 0 to 1."
        ),
    },
)
LEDGER_TOOL = tool(
    "record_requirements",
    "Add to, or update, the list of requirements the work has to meet. Each is"
    " checked against its source file, and the list is kept when older turns"
    " are removed.",
    ["items"],
    items={
        "type": "array",
        "items": {
            "type": "object",
            "properties": {
                "id": {
                    "type": "string",
                    "description": "Give it to update an entry already listed.",
                },
                "source": {
                    "type": "string",
                    "description": "Path of the file that states it.",
                },
                "clause": {
                    "type": "string",
                    "description": "Section, table or paragraph number as written.",
                },
                "requirement": {"type": "string"},
                "value": {"type": "string", "description": "Value and unit."},
                "kind": {"type": "string", "description": "hard or soft"},
                "applies_to": {"type": "string"},
                "status": {
                    "type": "string",
                    "description": "open, met (checked in the deliverable) or n/a",
                },
            },
        },
    },
)
MCP_TOOLS = [
    tool(
        "mcp_find",
        "Show the description and parameters of the task's own tools that match"
        " a query.",
        ["query"],
        query={
            "type": "string",
            "description": "A tool name, or words describing what you need.",
        },
    ),
    tool(
        "mcp_call",
        "Run one of the task's own tools.",
        ["tool", "arguments"],
        tool={"type": "string", "description": "The tool's name as listed."},
        arguments={"type": "object"},
    ),
]


def clip(text: str, limit: int = TOOL_RESULT_CHARS) -> str:
  """Truncates `text` in the middle if it exceeds `limit` characters.

  Args:
    text: String to clip.
    limit: Maximum character length before truncation.

  Returns:
    The original string if within `limit`, or a middle-truncated string.
  """
  if len(text) <= limit:
    return text
  head = limit * 2 // 3
  return (
      f"{text[:head]}\n[... {len(text) - limit} characters cut"
      f" ...]\n{text[-(limit - head):]}"
  )


def named_outputs(instruction: str) -> list[str]:
  """Returns the paths of the files `instruction` asks to be written."""
  found: dict[str, str] = {}  # by file name: a long and a short path are one
  for match in NAMED_OUTPUT.finditer(instruction):
    path = match.group(1) or match.group(2)
    if not re.search(r"(^|/)(input|templates?)/", path):
      found.setdefault(posixpath.basename(path), path)
  return list(found.values())


def parse_region(region: Any) -> list[float]:
  """Returns a `[left, top, right, bottom]` region in fractions, or raises."""
  if not region:
    return [0.0, 0.0, 1.0, 1.0]
  if isinstance(region, str):
    region = json.loads(region)
  box = [float(v) for v in region]
  if len(box) != 4 or not (0 <= box[0] < box[2] <= 1 and 0 <= box[1] < box[3] <= 1):
    raise ValueError(
        "region must be [left, top, right, bottom] fractions from 0 to 1"
    )
  return box


def encode_image(data: bytes, page: int, box: list[float]) -> tuple[str, str]:
  """Crops and shrinks an image into a data URL.

  Args:
    data: The image file's bytes.
    page: Frame of a multi-page image, from 1.
    box: Region to keep, as fractions of the width and height.

  Returns:
    The data URL, and a note of the original and shown pixel sizes.
  """
  image = Image.open(io.BytesIO(data))
  frames = getattr(image, "n_frames", 1)
  if not 1 <= page <= frames:
    raise ValueError(f"the image has {frames} page(s)")
  image.seek(page - 1)
  width, height = image.size
  if box != [0.0, 0.0, 1.0, 1.0]:
    image = image.crop((
        int(box[0] * width),
        int(box[1] * height),
        max(int(box[2] * width), int(box[0] * width) + 1),
        max(int(box[3] * height), int(box[1] * height) + 1),
    ))
  if image.mode in ("RGBA", "LA", "PA", "P"):  # transparent areas show white
    image = image.convert("RGBA")
    white = Image.new("RGBA", image.size, "white")
    white.alpha_composite(image)
    image = white
  image = image.convert("RGB")
  image.thumbnail((IMAGE_MAX_SIDE, IMAGE_MAX_SIDE), Image.LANCZOS)
  out, kind = io.BytesIO(), "png"
  image.save(out, "PNG", optimize=True)
  if out.tell() > 3_500_000:  # some endpoints refuse larger images
    out, kind = io.BytesIO(), "jpeg"
    image.save(out, "JPEG", quality=85)
  encoded = base64.b64encode(out.getvalue()).decode()
  note = f"{width}x{height} px, shown as {image.width}x{image.height}"
  return f"data:image/{kind};base64,{encoded}", note


def image_parts(message: dict[str, Any]) -> list[int]:
  """Returns the positions of the images in a message's content."""
  content = message.get("content")
  if not isinstance(content, list):
    return []
  return [n for n, p in enumerate(content) if p.get("type") == "image_url"]


def parse_arguments(call: dict[str, Any]) -> dict[str, Any] | str:
  """Parses a tool call's arguments into a dict or returns an error string.

  Rewrites `call["arguments"]` as canonical JSON (`"{}"` when invalid) because
  endpoints reject conversations containing malformed tool-call arguments.

  Args:
    call: Tool-call dictionary with an `arguments` JSON string field.

  Returns:
    The parsed arguments dictionary, or an error string for the model.
  """

  def reject(constant):
    raise ValueError(f"{constant} is not valid JSON")

  try:
    args = json.loads(call["arguments"] or "{}", parse_constant=reject)
    if not isinstance(args, dict):
      raise ValueError("the arguments must be a JSON object")
    call["arguments"] = (
        json.dumps(args, ensure_ascii=False)
        .encode("utf-8", "replace")
        .decode("utf-8")
    )
    return args
  except ValueError as exc:
    call["arguments"] = "{}"
    return (
        f"error: the arguments are not a valid JSON object ({exc}); send the"
        " call again"
    )


def unique_name(name: str, taken: Any) -> str:
  """Truncates `name` to 64 chars and appends `_2`, `_3`, ... if in `taken`.

  Args:
    name: Desired function name.
    taken: Collection or mapping of already-used function names.

  Returns:
    A unique function name of at most 64 characters.
  """
  candidate, n = name[:64], 1
  while candidate in taken:
    n += 1
    candidate = f"{name[:63 - len(str(n))]}_{n}"
  return candidate


def visible(text: str) -> str:
  """Strips `<think>...</think>` reasoning blocks from `text`.

  Args:
    text: Assistant response content string.

  Returns:
    The trimmed response text with inline `<think>` blocks removed.
  """
  return re.sub(r"<think>.*?(</think>|$)", "", text or "", flags=re.S).strip()


def extra_fields(part: Any, known: set[str]) -> dict[str, Any]:
  """Extracts non-null extra fields from a streamed SDK object `part`.

  The OpenAI SDK stores undeclared provider fields in `part.model_extra`.

  Args:
    part: Streamed Pydantic model object (delta, tool call, or function).
    known: Set of standard field names to exclude.

  Returns:
    Dictionary of extra fields not in `known` whose values are not `None`.
  """
  fields = getattr(part, "model_extra", None) or {}
  return {k: v for k, v in fields.items() if k not in known and v is not None}


def merged(old: Any, new: Any, key: str = "") -> Any:
  """Merges a single delta's extra field value `new` into `old`.

  Merges dictionaries key-by-key, concatenates lists, and replaces scalars.
  Delegates `thinking_blocks` lists to `thinking_blocks()`.

  Args:
    old: Accumulated field value so far.
    new: Incoming delta field value.
    key: Field name being merged.

  Returns:
    The merged field value.
  """
  if key == "thinking_blocks" and isinstance(new, list):
    return thinking_blocks(old if isinstance(old, list) else [], new)
  if isinstance(old, dict) and isinstance(new, dict):
    return {**old, **{k: merged(old.get(k), v, k) for k, v in new.items()}}
  if isinstance(old, list) and isinstance(new, list):
    return old + new
  return new


def thinking_blocks(
    blocks: list[dict[str, Any]], new: list[Any]
) -> list[dict[str, Any]]:
  """Accumulates streamed Claude `thinking_blocks` deltas.

  Joins consecutive deltas into the current block until a `signature` closes it;
  redacted blocks (containing `data`) arrive whole and are kept separate.

  Args:
    blocks: Existing list of accumulated thinking blocks.
    new: New list of thinking block deltas from the stream chunk.

  Returns:
    Updated list of thinking block dictionaries.
  """
  out = [dict(b) for b in blocks]
  for b in new:
    if not isinstance(b, dict):
      continue
    last = out[-1] if out else None
    if (
        last is None
        or last.get("signature")
        or last.get("data")
        or b.get("data")
        or last.get("type") != b.get("type")
    ):
      out.append(dict(b))
      continue
    last["thinking"] = (last.get("thinking") or "") + (b.get("thinking") or "")
    if b.get("signature"):
      last["signature"] = b["signature"]
  return out


def signed(block: Any) -> bool:
  """Returns whether `block` has a `signature` or redacted `data` field.

  Args:
    block: Candidate thinking block dictionary.

  Returns:
    `True` if Claude will accept `block` in a subsequent turn, else `False`.
  """
  return isinstance(block, dict) and bool(
      block.get("signature") or block.get("data")
  )


def drop_thinking(
    message: dict[str, Any], unless: Any = lambda block: False
) -> dict[str, Any]:
  """Filters `thinking_blocks` in `message`, keeping blocks matching `unless`.

  Args:
    message: Assistant message dictionary to modify in place.
    unless: Predicate `unless(block)` returning `True` for blocks to keep.

  Returns:
    The modified `message` dictionary.
  """
  if isinstance(message.get("thinking_blocks"), list):
    message["thinking_blocks"] = [
        b for b in message["thinking_blocks"] if unless(b)
    ]
  fields = message.get("provider_specific_fields")
  if isinstance(fields, dict) and isinstance(
      fields.get("thinking_blocks"), list
  ):
    message["provider_specific_fields"] = {
        **fields,
        "thinking_blocks": [b for b in fields["thinking_blocks"] if unless(b)],
    }
  return message


def marked(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
  """Returns the messages a Chat Completions call sends.

  For Claude, this is a copy whose system prompt and newest message carry
  `cache_control` (2 of Claude's 4 cache breakpoints), so every turn reads the
  conversation so far from the cache instead of paying for all of it again.
  The stored conversation stays as it is.

  Args:
    messages: The conversation so far.

  Returns:
    `messages` itself for other models, or the marked copy for Claude.
  """
  if not CACHE_MARK:
    return messages
  out = list(messages)
  for i in {0, len(out) - 1}:
    m, content = out[i], out[i].get("content")
    if isinstance(content, str) and content:
      out[i] = {
          **m,
          "content": [{
              "type": "text",
              "text": content,
              "cache_control": {"type": "ephemeral"},
          }],
      }
    elif isinstance(content, list) and content:
      mark = {**content[-1], "cache_control": {"type": "ephemeral"}}
      out[i] = {**m, "content": content[:-1] + [mark]}
    else:
      out[i] = {**m, "cache_control": {"type": "ephemeral"}}
  return out


def response_input(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
  """Converts Chat Completions messages into Responses API input items.

  Assistant turns produced by the Responses API are replayed using their saved
  output items (including encrypted reasoning). Each function call takes its id
  and name from the turn's stored tool call, and its arguments as
  `parse_arguments` rewrote them.

  Args:
    messages: Conversation messages in Chat Completions format.

  Returns:
    The `input` list for a Responses API call.
  """
  items = []
  for m in messages:
    if m["role"] == "tool":
      items.append({
          "type": "function_call_output",
          "call_id": m["tool_call_id"],
          "output": m["content"],
      })
    elif m["role"] != "assistant":
      content = m["content"]
      if isinstance(content, list):
        content = [
            {"type": "input_image", "image_url": p["image_url"]["url"]}
            if p["type"] == "image_url"
            else {"type": "input_text", "text": p["text"]}
            for p in content
        ]
      items.append({"role": m["role"], "content": content})
    elif "output_items" in m:
      calls = iter(m.get("tool_calls") or [])
      for item in m["output_items"]:
        call = None
        if item.get("type") == "function_call":
          call = next(calls, None)
        if call:
          item = {
              **item,
              "call_id": call["id"],
              "name": call["function"]["name"],
              "arguments": call["function"]["arguments"],
          }
        items.append(item)
    else:
      if m.get("content"):
        items.append({"role": "assistant", "content": m["content"]})
      items += [
          {
              "type": "function_call",
              "call_id": c["id"],
              "name": c["function"]["name"],
              "arguments": c["function"]["arguments"],
          }
          for c in m.get("tool_calls") or []
      ]
  return items


def chat_usage(usage: Any) -> Any:
  """Returns Responses API `usage` in the shape `record` and `report` read.

  Args:
    usage: A Responses API usage object, or None.

  Returns:
    An object with `prompt_tokens`, `completion_tokens` and
    `prompt_tokens_details.cached_tokens`, as Chat Completions reports them, or
    None.
  """
  if usage is None:
    return None
  details = getattr(usage, "input_tokens_details", None)
  return types.SimpleNamespace(
      prompt_tokens=usage.input_tokens or 0,
      completion_tokens=usage.output_tokens or 0,
      prompt_tokens_details=types.SimpleNamespace(
          cached_tokens=getattr(details, "cached_tokens", 0) or 0
      ),
  )


class MCPServer(taskbridge.MCPClient):
  """Client wrapper for a single task MCP server and its discovered tools."""

  def __init__(self, session: taskbridge.Session, spec: dict[str, Any]):
    super().__init__(session, spec["url"], client="custom-harness")
    self.name = spec["name"]
    self.tools: list[dict[str, Any]] = []

  async def start(self) -> None:
    """Initializes the MCP session and fetches the server's tool list."""
    await self.initialize()
    self.tools = await self.list_tools()

  async def call(self, name: str, arguments: dict[str, Any]) -> str:
    """Calls tool `name` on the MCP server and formats the result as text.

    Args:
      name: Unprefixed MCP tool name on this server.
      arguments: Tool input arguments dictionary.

    Returns:
      Formatted text output (prefixed with `error: ` if `isError` is set).
    """
    result = await self.call_tool(name, arguments)
    parts = []
    content = (
        result.get("content") if isinstance(result.get("content"), list) else []
    )
    for item in content:
      kind = item.get("type") if isinstance(item, dict) else None
      if kind == "text":
        parts.append(str(item.get("text", "")))
      elif kind == "resource":
        parts.append(json.dumps(item.get("resource"))[:TOOL_RESULT_CHARS])
      elif kind == "resource_link":  # its uri, name and mimeType
        parts.append(json.dumps(item)[:TOOL_RESULT_CHARS])
      else:
        parts.append(f"[{kind or 'unknown'} content not shown]")
    if not parts and result.get("structuredContent") is not None:
      parts.append(json.dumps(result["structuredContent"]))
    text = "\n".join(parts) or "(no content)"
    return f"error: {text}" if result.get("isError") else text


class Reply:
  """Accumulates a streamed chat-completion response and its tool calls."""

  def __init__(self):
    self.text, self.reasoning, self.calls, self.usage, self.finish = (
        "",
        "",
        {},
        None,
        None,
    )
    self.extra = {}  # fields beyond DELTA_FIELDS, sent back with the message
    self._by_index, self._by_id, self._last = {}, {}, None

  def add_call(self, part: Any) -> None:
    """Adds one streamed tool-call delta to the accumulated calls.

    Groups deltas by `index`, or by `id` when an endpoint omits or reuses
    `index`. Deltas with neither continue the most recent call unless
    `_another_call` detects a new call boundary. Preserves provider-specific
    extra fields on both the call and its `function`.

    Args:
      part: Streamed tool-call delta object from a completion chunk.
    """
    index, call_id = (
        getattr(part, "index", None),
        getattr(part, "id", None) or "",
    )
    function = getattr(part, "function", None)
    name = (getattr(function, "name", None) or "") if function else ""
    key = self._by_index.get(index) if index is not None else None
    if (
        key is not None
        and call_id
        and self.calls[key]["id"] not in ("", call_id)
    ):
      key = None
    if (
        key is not None
        and not call_id
        and name
        and self._another_call(self.calls[key], name)
    ):
      key = None
    if key is None and call_id:
      key = self._by_id.get(call_id)
    if (
        key is None
        and index is None
        and not call_id
        and self._last is not None
        and not (name and self._another_call(self.calls[self._last], name))
    ):
      key = self._last
    if key is None:
      key = len(self.calls)
      self.calls[key] = {
          "id": "",
          "name": "",
          "arguments": "",
          "extra": {},
          "function_extra": {},
      }
    if index is not None:
      self._by_index[index] = key
    if call_id:
      self._by_id[call_id] = key
    call = self.calls[key]
    call["id"] = call["id"] or call_id
    call["name"] = call["name"] or name
    call["arguments"] += (
        (getattr(function, "arguments", None) or "") if function else ""
    )
    call["extra"] = merged(call["extra"], extra_fields(part, CALL_FIELDS))
    if function:
      call["function_extra"] = merged(
          call["function_extra"], extra_fields(function, FUNCTION_FIELDS)
      )
    self._last = key

  @staticmethod
  def _another_call(call: dict[str, Any], name: str) -> bool:
    """Checks whether a nameless-ID delta for `name` starts a new tool call.

    Returns `True` when `call` already has a function name and either `name`
    differs or `call["arguments"]` is already a complete JSON object.

    Args:
      call: Currently accumulating tool-call dictionary.
      name: Function name on the incoming delta.

    Returns:
      `True` if the delta begins a separate tool call, else `False`.
    """
    if not call["name"]:
      return False
    if name != call["name"]:
      return True
    try:
      return isinstance(json.loads(call["arguments"]), dict)
    except ValueError:
      return False

  def message(self) -> dict[str, Any]:
    """Builds the assistant message dict for the conversation history.

    Preserves provider-specific fields while stripping unsigned thinking blocks
    that Claude would reject.

    Returns:
      The formatted assistant message dictionary.
    """
    message = {**self.extra, "role": "assistant", "content": self.text or None}
    if self.calls:
      message["tool_calls"] = [
          {
              **c["extra"],
              "id": c["id"],
              "type": "function",
              "function": {
                  **c["function_extra"],
                  "name": c["name"],
                  "arguments": c["arguments"],
              },
          }
          for c in self.calls.values()
      ]
    if self.reasoning:
      message["reasoning_content"] = self.reasoning
    return drop_thinking(message, unless=signed)


def recover_text_tool_call(reply: Reply, allowed: set[str]) -> bool:
  """Recovers JSON tool calls emitted as plain text by some local models.

  Accepts one or more JSON objects with known tool names and object arguments,
  including objects embedded in prose or Markdown code fences. This handles
  local models that describe a tool call before printing its JSON payload.
  """
  if reply.calls or not reply.text:
    return False
  text = reply.text.strip()
  decoder, cursor, recovered = json.JSONDecoder(), 0, []
  while cursor < len(text):
    start = text.find("{", cursor)
    if start < 0:
      break
    try:
      value, end = decoder.raw_decode(text, start)
    except json.JSONDecodeError:
      cursor = start + 1
      continue
    if (
        isinstance(value, dict)
        and value.get("name") in allowed
        and isinstance(value.get("arguments"), dict)
    ):
      recovered.append(value)
      cursor = end
    else:
      cursor = start + 1
  if not recovered:
    return False
  for index, value in enumerate(recovered):
    reply.calls[index] = {
        "id": f"text-tool-call-{index}",
        "name": value["name"],
        "arguments": json.dumps(value["arguments"], ensure_ascii=False),
        "extra": {},
        "function_extra": {},
    }
  reply.text = ""
  return True


class OutOfTime(Exception):  # pylint: disable=g-bad-exception-name
  """Raised when retrying a failed model call would exceed the time budget."""


class CutOff(asyncio.TimeoutError):  # pylint: disable=g-bad-exception-name
  """Raised when a streamed reply is cut off by its per-call deadline."""


class StreamBadRequest(openai.OpenAIError):  # pylint: disable=g-bad-exception-name
  """Raised when an SSE stream reports a non-retryable bad request error.

  OpenAI streams report errors via `type` and `code` strings (such as
  `invalid_request_error` or `context_length_exceeded`) instead of an HTTP 400
  status. Treating them as 400-equivalent allows `remedy()` to adjust the
  request rather than retrying it unchanged.
  """


# `type` or `code` values of an in-stream error that mark a bad request
BAD_REQUEST = frozenset({
    "invalid_request_error",
    "context_length_exceeded",
    "invalid_value",
    "invalid_prompt",
})


def stream_error(error: Any) -> openai.OpenAIError:
  """Classifies an in-stream error object as a bad request or a truncated stream.

  Args:
    error: Error object or dict reported inside an SSE stream.

  Returns:
    `StreamBadRequest` if the error type, code, or message indicates an invalid
    request or context overflow; otherwise `StreamCut` so the call is retried.
  """
  def field(name: str) -> Any:
    if isinstance(error, dict):
      return error.get(name)
    return getattr(error, name, None)

  message = str(field("message") or "")
  named = {field("type"), field("code")} & BAD_REQUEST
  if named or CONTEXT_FULL.search(message):
    return StreamBadRequest(message)
  return StreamCut(f"the stream reported an error: {message}")


class StreamCut(openai.OpenAIError):  # pylint: disable=g-bad-exception-name
  """Raised when an SSE stream ends before reporting a finish reason.

  Indicates a dropped connection, proxy timeout, or transient in-stream error.
  The partial response is discarded and the call is retried.
  """


class Agent:
  """Manages the conversation, tool execution, and context compaction loop."""

  def __init__(self, session: taskbridge.Session):
    self.session = session
    self.tools = list(TOOLS) + ([VIEW_TOOL] if VIEW_IMAGES else [])
    if LEDGER:
      self.tools.append(LEDGER_TOOL)
    self.ledger: dict[str, dict[str, str]] = {}
    self.ledger_checked = False
    self.reviews = 0
    # seconds a reviewer must leave for the repair (None: this is the worker)
    self.reserve: float | None = None
    self.extra_task = ""
    # images view_image has opened, to follow this turn's tool results
    self.pending_images: list[tuple[str, str]] = []
    self.mcp: dict[str, tuple[MCPServer, dict[str, Any]]] = {}
    self.messages: list[dict[str, Any]] = []
    self.prompt_tokens = 0
    # Each call asks for output_limit(): output_ceiling (MAX_OUTPUT_TOKENS,
    # lowered by shrink_output when the endpoint refuses that many), or less
    # when the context window has less room beside the prompt.
    self.output_ceiling = int(os.environ.get("MAX_OUTPUT_TOKENS", "32000"))
    self.context_window: int | None = None  # learned from a context-full error
    self.max_output = self.output_ceiling  # the limit the last call asked for
    # max_tokens once an endpoint refuses this one
    self.token_limit = "max_completion_tokens"
    # empty once an endpoint refuses it
    self.effort = {"reasoning_effort": EFFORT} if EFFORT else {}
    # whether calls go to the Responses API rather than Chat Completions
    self.responses = MODEL.lower().startswith(RESPONSES_MODELS)
    self.finish_margin = FINISH_MARGIN_SEC
    self.saved_outputs = 0
    self.tool_calls_run = 0
    self.half_time_noted = False
    # messages at the head of the conversation that compaction never removes
    self.pinned = 2
    self.intake = None  # what the workspace scan found
    self.unread_rounds = 0
    self.code_check_rounds = 0
    self.outputs_checked = False

  async def guard(self, text: str) -> str:
    """Clips `text`, first saving the whole of a long one in the task container.

    Args:
      text: Tool result.

    Returns:
      `text` if short, else its clipped form with the path of the full copy.
    """
    if len(text) <= TOOL_RESULT_CHARS:
      return text
    self.saved_outputs += 1
    path = f"{OUTPUT_DIR}/{self.saved_outputs:04d}.txt"
    try:
      await self.session.exec(f"mkdir -p {OUTPUT_DIR}", 30)
      await self.session.write_file(path, text.encode("utf-8", "replace"))
    except taskbridge.TaskError:
      return clip(text)
    return (
        f"{clip(text)}\n[full output saved to {path}; search it with grep or"
        " sed -n instead of running the command again]"
    )

  def draft_note(self, started_with: float | None) -> str:
    """Returns the first-draft reminder when it is due, else an empty string.

    It is due once after `DRAFT_AFTER_CALLS` turns with tool calls, and once when half of
    the task's time has gone.

    Args:
      started_with: Seconds left when the task started, or `None`.
    """
    self.tool_calls_run += 1
    left = self.session.time_left()
    if not DRAFT_AFTER_CALLS:
      return ""
    if self.tool_calls_run == DRAFT_AFTER_CALLS:
      return DRAFT_NOTE
    if started_with and left is not None and not self.half_time_noted:
      if left < started_with / 2:
        self.half_time_noted = True
        return DRAFT_NOTE
    return ""

  async def missing_outputs(self) -> list[str]:
    """Returns the files the instruction asks for that exist nowhere."""
    paths = named_outputs(self.session.instruction)
    if not paths:
      return []
    root = shlex.quote(self.session.workdir)
    checks = "; ".join(
        f"[ -e {shlex.quote(p)} ] || [ -n \"$(find {root} -type f -name"
        f" {shlex.quote(posixpath.basename(p))} -print -quit 2>/dev/null)\" ]"
        f" || echo {shlex.quote(p)}"
        for p in paths
    )
    try:
      result = await self.session.exec(checks, 60)
    except taskbridge.TaskError:
      return []
    if result.get("timed_out"):
      return []
    lines = set(result.get("output", "").splitlines())
    return [p for p in paths if p in lines]

  def review_due(self) -> bool:
    """Whether a review should follow this final answer."""
    left = self.session.time_left()
    return (
        self.reviews < CHECK_ROUNDS
        and self.tool_calls_run > 0
        and (left is None or left >= CHECK_MIN_SEC)
    )

  async def changed_files(self) -> list[str]:
    """Returns the workspace files created or changed during the task."""
    result = await self.session.exec(
        f"find {shlex.quote(self.session.workdir)} -type f -newer {START_MARK}"
        " 2>/dev/null | head -200",
        120,
    )
    return result.get("output", "").splitlines()

  async def review_messages(self, left: float | None) -> list[dict[str, Any]]:
    """Returns the opening messages of a reviewer."""
    minutes = (
        "unlimited"
        if left is None
        else int((left - self.finish_margin) / 60)
    )
    system = REVIEW_SYSTEM.format(
        workdir=self.session.workdir,
        vision=", view_image" if VIEW_IMAGES else "",
        verify=(
            "- The task's application tools are not available to you: do not"
            " report what only they could show.\n"
            if self.session.mcp_servers
            else ""
        ),
        minutes=minutes,
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": self.session.instruction + self.extra_task},
    ]

  async def review(self) -> str:
    """Has a fresh reviewer check the work, without letting it change any.

    Returns:
      The message that sends its findings back to the worker, or an empty string
      if it found nothing or could not run.
    """
    self.reviews += 1
    worker_said = self.session.final_message
    root = shlex.quote(self.session.workdir)
    listing = "/tmp/ple_work/files_before"
    try:
      changed = await self.changed_files()
      # keep the deliverables as they are now, to restore after the review
      await self.session.exec(
          f"find {root} -type f | sort > {listing}; find {root} -type f -newer"
          f" {START_MARK} -print0 | tar --null -T - -cPf {SNAPSHOT}",
          300,
      )
      reviewer = Agent(self.session)
      reviewer.saved_outputs = 1000  # leave the worker's saved outputs alone
      left = self.session.time_left()
      reviewer.reserve = 0 if left is None else left / 2
      reviewer.tools = [
          t for t in reviewer.tools if t["function"]["name"] in REVIEW_TOOLS
      ]
      reviewer.extra_task = (
          "\n\nFiles the worker created or changed:\n"
          + ("\n".join(changed) or "(none)")
          + "\n\nThe worker's final answer (graded with the files):\n"
          + clip(worker_said, 8000)
          + (f"\n\n{self.intake.note()}" if self.intake else "")
      )
      await self.session.log("checker: started")
      report = await reviewer.run()
      # undo anything it changed, and remove what it added
      await self.session.exec(
          f"tar -xPf {SNAPSHOT}; find {root} -type f | sort | comm -13"
          f" {listing} - | while IFS= read -r f; do rm -f -- \"$f\"; done",
          300,
      )
    except (openai.OpenAIError, taskbridge.TaskError) as exc:
      await self.session.log(f"checker: failed ({str(exc)[:300]})")
      return ""
    verdicts = VERDICT.findall(report)
    await self.session.log(
        f"checker: {verdicts[-1].upper() if verdicts else 'no verdict'}"
    )
    if not report or (verdicts and verdicts[-1].upper() == "PASS"):
      return ""
    return (
        "An independent checker reviewed the work and reported the following."
        " Confirm each point against the sources before changing anything, since"
        " the checker can be wrong, and fix those that hold without breaking"
        f" what already works (the files as they were are in {SNAPSHOT}, to"
        " unpack with tar -xPf if a change makes things worse). Then answer"
        " with your final summary of the deliverables, complete in itself.\n\n"
        + clip(report, TOOL_RESULT_CHARS)
    )

  async def run(self) -> str:
    """Runs the agent tool-calling loop until the task is complete.

    Returns:
      The final summary message produced by the agent.
    """
    reviewing = self.reserve is not None
    mcp = "" if reviewing else await self.connect_mcp()
    if not reviewing and (CHECK_ROUNDS or CODE_CHECK_ROUNDS):
      try:
        await self.session.exec(
            f"mkdir -p /tmp/ple_work && touch {START_MARK}", 30
        )
      except taskbridge.TaskError:
        pass
    budget = left = self.session.time_left()
    # time kept for the final summary: FINISH_MARGIN_SEC, or a quarter of a
    # short task's time
    self.finish_margin = (
        FINISH_MARGIN_SEC
        if left is None
        else min(FINISH_MARGIN_SEC, max(left, 0) / 4)
    )
    if reviewing:
      self.finish_margin = max(self.finish_margin, self.reserve)
    self.messages = [
        {
            "role": "system",
            "content": SYSTEM.format(
                workdir=self.session.workdir,
                mcp=mcp,
                vision=VISION_HINT if VIEW_IMAGES else "",
                ledger=LEDGER_HINT if LEDGER else "",
                minutes=int(left / 60) if left else "unlimited",
            ),
        },
        {"role": "user", "content": self.session.instruction},
    ]
    if reviewing:
      self.messages = await self.review_messages(left)
    else:
      await self.preflight_task_files()
      await self.scan_workspace()
    # head: the text of an answer cut off at the output limit
    nudges, head, announce_nudges = 0, "", 0
    while True:
      left = self.session.time_left()
      if left is not None and left < self.finish_margin:
        return await self.finish("Time is almost up.")
      try:
        reply = await self.complete(head=None if reviewing else head)
      except OutOfTime:
        return await self.finish(
            "Time is almost up, and the model is not answering."
        )
      # what it streamed is the answer if the summary call fails too
      except CutOff:
        return await self.finish("Time is almost up.")
      except openai.OpenAIError as exc:
        # Before the first reply, fail: the evaluator then runs the task again.
        if not any(m["role"] == "assistant" for m in self.messages):
          raise
        await self.session.log(f"model call failed for good: {str(exc)[:300]}")
        return "" if reviewing else self.session.final_message
      if not reply.calls:
        allowed = {tool["function"]["name"] for tool in self.tools}
        allowed.update(self.mcp)
        recover_text_tool_call(reply, allowed)
      arguments = [parse_arguments(call) for call in reply.calls.values()]
      if reply.text or reply.calls:
        # A turn with neither (its output went to hidden reasoning, or a content
        # filter stopped it) is not sent back: endpoints refuse an assistant
        # message with null content and no tool calls.
        self.messages.append(reply.message())
      text = visible(head + reply.text)
      if text and not reviewing:
        self.session.final_message = text
      if not reply.calls:
        if (
            reply.finish != "length"
            and ANNOUNCES_WORK.search(visible(reply.text))
            and announce_nudges < 2
        ):
          announce_nudges += 1
          self.messages.append({
              "role": "user",
              "content": (
                  "Your reply announces work that is still to be done. Do it"
                  " now with your tools, and answer without a tool call only"
                  " when the task is complete."
              ),
          })
          continue
        if (
            reply.finish != "length"
            and visible(reply.text)
            and not reviewing
            and self.intake
            and self.unread_rounds < UNREAD_ROUNDS
            and self.intake.unread()
        ):
          self.unread_rounds += 1
          unread = self.intake.unread()
          first = ""
          try:
            data = await self.session.read_file(self.intake.text_path(unread[0]))
            first = data.decode("utf-8", "replace")[:UNREAD_CHARS]
          except taskbridge.TaskError:
            pass
          await self.session.log(
              f"unread documents: {len(unread)}, round {self.unread_rounds}"
          )
          self.messages.append({
              "role": "user",
              "content": (
                  "You have not opened these documents, which mention the task's"
                  " terms:\n"
                  + "\n".join(f"- {d['path']}" for d in unread)
                  + f"\n\nThe start of {unread[0]['path']}:\n{first}\n\n"
                  "Read the documents that could bear on the work (text copies"
                  f" under {intake.TEXT_DIR}), correct your deliverables where"
                  " they change anything, then answer again with a summary that"
                  " is complete in itself. Do not answer until you have."
              ),
          })
          continue
        if (
            reply.finish != "length"
            and visible(reply.text)
            and not reviewing
            and not self.ledger_checked
            and self.open_requirements()
        ):
          self.ledger_checked = True
          open_ids = self.open_requirements()
          self.messages.append({
              "role": "user",
              "content": (
                  f"{len(open_ids)} recorded requirements are not marked met:"
                  f" {', '.join(open_ids[:60])}. See {LEDGER_PATH}. Check each"
                  " against the deliverables by opening them, fix what fails,"
                  " and update their status. Then, if the task asks for a"
                  " register, regenerate it from the list, and answer with your"
                  " summary."
              ),
          })
          continue
        if (
            reply.finish != "length"
            and visible(reply.text)
            and not reviewing
            and not self.outputs_checked
        ):
          self.outputs_checked = True
          missing = await self.missing_outputs()
          if missing:
            self.messages.append({
                "role": "user",
                "content": (
                    "These files named in the task do not exist:"
                    f" {', '.join(missing)}. If the task requires them, create"
                    " and check them now. If they are optional or delivered"
                    " another way, answer again with your summary."
                ),
            })
            continue
        if visible(reply.text) and reply.finish == "length":
          # cut off at the output limit: ask for the rest, and reset the
          # empty-turn count
          nudges, head = 0, head + reply.text
          self.messages.append({
              "role": "user",
              "content": (
                  f"Your reply was cut off at the {self.max_output}-token"
                  " output limit. Continue where it stopped, and put long"
                  " content in files with write_file rather than in a reply."
              ),
          })
          continue
        if (
            reply.finish != "length"
            and visible(reply.text)
            and not reviewing
            and self.code_check_rounds < CODE_CHECK_ROUNDS
        ):
          faults = await self.code_faults()
          if faults:
            self.code_check_rounds += 1
            self.messages.append({
                "role": "user",
                "content": (
                    "Automatic checks of the files found these faults:\n"
                    + "\n".join(f"- {f}" for f in faults)
                    + "\nFix each in the deliverables. If one is intended or"
                    " not required, leave it. Then answer again with a summary"
                    " that is complete in itself."
                ),
            })
            continue
        if (
            visible(reply.text)
            and not reviewing
            and self.review_due()
        ):
          findings = await self.review()
          if findings:
            nudges, head = 0, ""
            self.messages.append({"role": "user", "content": findings})
            continue
        if visible(reply.text) or nudges >= 2:
          return text or ("" if reviewing else self.session.final_message)
        nudges += 1  # only consecutive empty turns end the run
        self.messages.append({
            "role": "user",
            "content": (
                "Continue the task; when it is done, answer with "
                "your summary of the deliverables."
            ),
        })
        continue
      nudges, head = 0, ""
      for call, args in zip(reply.calls.values(), arguments):
        if self.intake:
          self.intake.saw(call["arguments"])
        result = (
            await self.run_tool(call["name"], args)
            if isinstance(args, dict)
            else args
        )
        if reply.finish == "length" and isinstance(args, str):
          result += (
              f" Your reply hit the {self.max_output}-token output limit; write"
              " large files in parts."
          )
        self.messages.append(
            {"role": "tool", "tool_call_id": call["id"], "content": result}
        )
      self.messages[-1]["content"] += (
          "" if reviewing else self.draft_note(budget)
      )
      left = self.session.time_left()
      if left is not None:
        if reviewing:  # its own share, not the task's
          left = max(left - self.finish_margin, 0)
        self.messages[-1]["content"] += f"\n[{int(left // 60)} minutes left]"
      self.attach_images()
      if self.prompt_tokens > self.compact_at():
        await self.compact()

  async def preflight_task_files(self) -> None:
    """Reads explicitly named task instructions and inventories the folder.

    Tasks that explicitly require reading `task.md` before work are handled
    through the evaluator protocol before the model is asked to act.
    """
    instruction = self.session.instruction
    hint = re.search(r"read\s+[`']?task\.md[`']?\s+there first", instruction, re.I)
    if not hint:
      return
    candidates = re.findall(r"`(/[^`]+)`", instruction[:hint.start()])
    task_dir = candidates[-1].rstrip("/") if candidates else self.session.workdir
    try:
      if posixpath.commonpath([self.session.workdir, task_dir]) != self.session.workdir:
        return
    except ValueError:
      return
    task_file = posixpath.join(task_dir, "task.md")
    try:
      task_text = await self.read_file(task_file)
      listing = await self.session.exec(
          f"find {shlex.quote(task_dir)} -maxdepth 2 -type f | sort", 30
      )
    except taskbridge.TaskError as exc:
      await self.session.log(f"preflight skipped: {exc}")
      return
    byte_header = re.match(r"^\d+ bytes\n", task_text)
    body = task_text[byte_header.end():] if byte_header else task_text
    if body.strip() and body.strip() in instruction:
      task_note = f"Read {task_file} before model work; its text is already included above."
    else:
      task_note = f"Read {task_file} before model work. Contents:\n{body[:24_000]}"
      if len(body) > 24_000:
        task_note += "\n[task.md truncated in preflight]"
    inventory = listing.get("output", "") if isinstance(listing, dict) else str(listing)
    self.messages.append({
        "role": "user",
        "content": (
            "Harness preflight completed before any model edits.\n"
            f"{task_note}\n\nTask files (inspect governing sources before writing):\n"
            f"{inventory[:12_000]}"
        ),
    })
    if len(self.messages[-1]["content"]) // 4 <= self.compact_at() // 4:
      self.pinned = len(self.messages)
    await self.session.log(f"preflight read {task_file}; inventoried task files")

  async def scan_workspace(self) -> None:
    """Reads every document in code and tells the model what is there."""
    if not INTAKE:
      return
    try:
      await self.session.exec(
          intake.command(self.session.workdir, self.session.instruction), 300
      )
      data = await self.session.read_file(intake.INDEX_PATH)
      self.intake = intake.Intake(data.decode("utf-8", "replace"))
    except (taskbridge.TaskError, ValueError, KeyError, IndexError) as exc:
      await self.session.log(f"workspace scan skipped: {str(exc)[:300]}")
      return
    self.messages.append({"role": "user", "content": self.intake.note()})
    if len(self.messages[-1]["content"]) // 4 <= self.compact_at() // 4:
      self.pinned = len(self.messages)
    await self.session.log(
        f"workspace scan: {len(self.intake.docs)} documents,"
        f" {len(self.intake.key)} mention the task's terms"
    )

  async def code_faults(self) -> list[str]:
    """Returns the faults the code checks find in the created files."""
    # a task done through its application tools may rightly write no file
    if self.tool_calls_run == 0 or self.session.mcp_servers:
      return []
    try:
      await self.session.exec(
          checks.command(
              self.session.workdir, START_MARK, self.session.instruction
          ), 300
      )
      faults = checks.parse(await self.session.read_file(checks.REPORT_PATH))
    except (taskbridge.TaskError, ValueError) as exc:
      await self.session.log(f"code checks skipped: {str(exc)[:300]}")
      return []
    # writing no file is a fault only where the task names a folder for them
    if not re.search(r"\boutput/", self.session.instruction):
      faults = [f for f in faults if f != checks.NO_FILES]
    await self.session.log(f"code checks: {len(faults)} fault(s)")
    return faults

  async def finish(self, why: str) -> str:
    """Prompts the model for a final summary without tools when time is up.

    Args:
      why: Reason string prepended to the wrap-up prompt.

    Returns:
      The final summary text, falling back to `self.session.final_message`.
    """
    self.messages.append({
        "role": "user",
        "content": (
            f"{why} Stop working now and answer with your final "
            "summary: what you delivered, where, and the key results."
        ),
    })
    left = self.session.time_left()
    if self.reserve is not None:
      # the reviewer's verdict, within what it may use
      try:
        return visible(
            (await self.complete(
                tool_choice="none",
                reserve=max(self.reserve - 120, 0),
                head=None,
            )).text
        )
      except (CutOff, openai.OpenAIError, OutOfTime):
        return ""
    # the summary call gets taskbridge.time_share(left, 30) seconds, and at
    # least 5
    reserve = (
        0 if left is None else left - max(5, taskbridge.time_share(left, 30))
    )
    try:
      text = visible(
          (
              await self.complete(tool_choice="none", reserve=reserve, head="")
          ).text
      )
    except (CutOff, openai.OpenAIError, OutOfTime):
      text = ""
    return text or self.session.final_message

  async def connect_mcp(self) -> str:
    """Connects to the task's MCP servers and registers their tools.

    Exposes a small set of MCP tools directly as OpenAI functions; for larger
    tool sets, lists their names in the system prompt and exposes `mcp_find`
    and `mcp_call`.

    Returns:
      The system-prompt section describing the available MCP tools.
    """
    for spec in self.session.mcp_servers:
      server = MCPServer(self.session, spec)
      try:
        await server.start()
      except (taskbridge.TaskError, RuntimeError, ValueError) as exc:
        await self.session.log(f"MCP server {server.name} unavailable: {exc}")
        continue
      for t in server.tools:
        name = re.sub(r"[^A-Za-z0-9_-]", "_", f"{server.name}__{t['name']}")
        self.mcp[unique_name(name, self.mcp)] = (server, t)
      await self.session.log(
          f"MCP server {server.name}: {len(server.tools)} tools"
      )
    if not self.mcp:
      return ""
    functions = [
        {
            "type": "function",
            "function": {
                "name": name,
                "description": (t.get("description") or t["name"])[:1024],
                "parameters": (
                    {
                        k: v
                        for k, v in (t.get("inputSchema") or {}).items()
                        if k != "$schema"
                    }
                    or {"type": "object", "properties": {}}
                ),
            },
        }
        for name, (_, t) in self.mcp.items()
    ]
    if (
        len(json.dumps(functions)) <= DIRECT_MCP_CHARS
        and len(self.tools) + len(functions) <= MAX_TOOLS
    ):
      self.tools += functions
      return MCP_DIRECT
    self.tools += MCP_TOOLS
    servers: dict[str, list[str]] = {}
    for name, (server, _) in self.mcp.items():
      servers.setdefault(server.name, []).append(name)
    return MCP_CATALOG.format(
        catalog="\n".join(
            f"{s}: {', '.join(names)}" for s, names in servers.items()
        )
    )

  def find_mcp(self, query: str) -> str:
    """Finds MCP tools matching `query` and formats their schemas.

    Returns as many matching tool schemas as fit within `TOOL_RESULT_CHARS`
    (always at least one, without truncating any individual schema).

    Args:
      query: Tool name or search keywords.

    Returns:
      Formatted descriptions and JSON parameter schemas of matching tools.
    """
    words = [w for w in re.split(r"[^a-z0-9]+", query.lower()) if w]

    def score(item):
      name, (_, t) = item
      text = f"{name} {t.get('description') or ''}".lower()
      return (
          (query == name) * 100
          + sum(w in name.lower() for w in words) * 3
          + sum(w in text for w in words)
      )

    best = [
        item
        for item in sorted(self.mcp.items(), key=score, reverse=True)[:8]
        if score(item) > 0
    ]
    if not best:
      return (
          f"no tool matches {query!r}; the names are listed in the system"
          " prompt"
      )
    found = [
        f"{name}: {(t.get('description') or '')[:400]}\nparameters:"
        f" {json.dumps(t.get('inputSchema') or {})}"
        for name, (_, t) in best
    ]
    while len(found) > 1 and len("\n\n".join(found)) > TOOL_RESULT_CHARS:
      found.pop()
    return "\n\n".join(found)

  async def complete(
      self,
      tool_choice: str = "auto",
      reserve: float | None = None,
      head: str | None = None,
  ) -> Reply:
    """Streams one model completion with retries and context-limit recovery.

    Stops streaming `reserve` seconds before the task deadline. Automatically
    adapts token limit parameters, shrinks output ceilings, or compacts the
    conversation when the endpoint reports a context-length error.

    Args:
      tool_choice: OpenAI `tool_choice` value (`"auto"` or `"none"`).
      reserve: Seconds before the task deadline at which to cut off the call.
      head: Prefix text from a prior length-truncated reply, if continuing.

    Returns:
      The completed `Reply` object.

    Raises:
      OutOfTime: If a transient error occurs and there is not enough time left
        to wait and retry.
      CutOff: If the response is still streaming when `reserve` is reached.
      openai.APIError: If a non-retryable API error occurs, or retries are
        exhausted and the task has no deadline.
      StreamCut: If every stream ends without a finish reason and the task has
        no deadline.
    """
    reserve = self.finish_margin if reserve is None else reserve
    waits = iter(RETRY_WAITS)
    while True:
      try:
        reply = await self.stream(self.messages, tool_choice, reserve, head)
        if reply.finish is None:
          raise StreamCut("the stream ended without a finish reason")
        await self.record(reply)
        return reply
      except openai.APIStatusError as exc:
        if exc.status_code in (400, 415, 422, 500, 501) and self.drop_images(
            str(exc)
        ):
          continue
        if exc.status_code == 400 and await self.remedy(str(exc)):
          continue
        if not (exc.status_code in (408, 409, 429) or exc.status_code >= 500):
          raise
        failure = exc
      except StreamBadRequest as exc:
        if self.drop_images(str(exc)) or await self.remedy(str(exc)):
          continue
        raise
      # a connection error, a timeout, or a stream that errored or ended early
      except (openai.APIError, StreamCut) as exc:
        failure = exc
      wait = next(waits, None)
      left = self.session.time_left()
      if wait is None:
        # with a deadline, keep trying at the longest wait while time remains
        if left is None:
          raise failure
        wait = RETRY_WAITS[-1]
      if left is not None and left - wait < reserve:
        await self.session.log(
            f"model call failed ({str(failure)[:300]}); no time left to wait"
            f" {wait}s"
        )
        raise OutOfTime(str(failure)[:300]) from failure
      await self.session.log(
          f"model call failed ({str(failure)[:300]}); again in {wait}s"
      )
      await asyncio.sleep(wait)

  async def remedy(self, error: str) -> bool:
    """Adjusts request parameters for the next call after a bad request.

    Args:
      error: The error message returned by a 400 response or stream failure.

    Returns:
      True if the request parameters were adjusted and the call can be retried.
    """
    if CONTEXT_FULL.search(error):
      # The conversation does not fit. Try in this order:
      # 1. fewer output tokens, when the error shows that alone makes room
      #    (restored as the prompt shrinks);
      # 2. compact() what the model has already read;
      # 3. fewer output tokens anyway, when the error did not give the
      #    prompt's size;
      # 4. cut_unread(), the tool results the model has not read yet.
      sent, measured = self.max_output, self.learn_context(error)
      if (
          measured
          and self.room() >= MIN_OUTPUT
          and self.output_limit() < sent
      ):
        return True
      return bool(
          await self.compact(force=True)
          or (not measured and self.output_limit() < sent)
          or self.cut_unread()
      )
    return (
        self.use_responses(error)
        or self.use_max_tokens(error)
        or self.drop_effort(error)
        or self.shrink_output(error)
    )

  def use_responses(self, error: str) -> bool:
    """Switches to the Responses API if a Chat Completions 400 points there.

    Args:
      error: Error message string from a 400 `APIStatusError`.

    Returns:
      `True` if calls now go to the Responses API.
    """
    if self.responses or not RESPONSES_ONLY.search(error):
      return False
    self.responses = True
    return True

  def use_max_tokens(self, error: str) -> bool:
    """Switches to `max_tokens` if `error` rejects `max_completion_tokens`.

    Args:
      error: Error message string from a 400 `APIStatusError`.

    Returns:
      `True` if the token limit parameter was switched to `max_tokens`.
    """
    if (
        self.token_limit != "max_completion_tokens"
        or "max_completion_tokens" not in error
        or not UNSUPPORTED.search(error)
    ):
      return False
    self.token_limit = "max_tokens"
    return True

  def drop_effort(self, error: str) -> bool:
    """Stops sending `reasoning_effort` once an endpoint refuses it.

    A model without reasoning, or a server that does not know the parameter,
    answers `400` naming it (`reasoning.effort` on the Responses API).

    Args:
      error: Error message string from a 400 `APIStatusError`.

    Returns:
      `True` if `reasoning_effort` was being sent and is now dropped.
    """
    if not self.effort or not re.search(r"reasoning[._]effort", error):
      return False
    self.effort = {}
    return True

  def shrink_output(self, error: str) -> bool:
    """Lowers `output_ceiling` when `error` indicates a smaller output limit.

    Args:
      error: Error message string from a 400 `APIStatusError`.

    Returns:
      `True` if `output_ceiling` was reduced, else `False`.
    """
    if UNSUPPORTED.search(error):
      return False
    limit = re.search(r"(\d+)\s*\(exclusive\)", error)
    stated = re.search(
        r"at most (\d+)|(\d+), which is the maximum|maximum (?:allowed"
        r" )?(?:number of )?(?:output|"
        r"completion) tokens (?:is |of )?(\d+)",
        error,
        re.I,
    )
    if limit:
      new = int(limit.group(1)) - 1
    elif stated:
      new = int(next(g for g in stated.groups() if g))
    elif re.search(
        r"max_?(completion_)?tokens|maxOutputTokens|output tokens", error, re.I
    ):
      new = self.max_output // 2
    else:
      return False
    if new >= self.max_output or new < MIN_OUTPUT:
      return False
    self.output_ceiling = new
    return True

  def learn_context(self, error: str) -> bool:
    """Extracts context window and prompt token counts from `error`.

    Args:
      error: Error message string from a context-length `APIStatusError`.

    Returns:
      `True` if both `context_window` and `prompt_tokens` are now known.
    """
    window, prompt = WINDOW_RE.search(error), PROMPT_RE.search(error)
    if window:
      self.context_window = int(next(g for g in window.groups() if g))
    if prompt:
      self.prompt_tokens = int(next(g for g in prompt.groups() if g))
    return bool(prompt and self.context_window)

  def room(self) -> int | None:
    """Returns remaining output token capacity in the known context window.

    Returns:
      Available tokens beside the prompt, or `None` if the window size is
      unknown.
    """
    return (
        self.context_window - self.prompt_tokens - CONTEXT_MARGIN
        if self.context_window
        else None
    )

  def output_limit(self) -> int:
    """Computes the max output tokens to request on the next completion call.

    Returns:
      `output_ceiling`, clamped down to `room()` when known (never below
      `MIN_OUTPUT`).
    """
    room = self.room()
    return (
        self.output_ceiling
        if room is None
        else max(MIN_OUTPUT, min(self.output_ceiling, room))
    )

  def compact_at(self) -> int:
    """Returns the prompt token threshold at which to trigger compaction.

    Returns:
      `COMPACT_AT_TOKENS`, or a lower threshold when the known context window
      requires more room for output.
    """
    if not self.context_window:
      return COMPACT_AT_TOKENS
    room = min(self.output_ceiling, self.context_window // 2)
    return max(
        self.context_window // 4,
        min(COMPACT_AT_TOKENS, self.context_window - room - CONTEXT_MARGIN),
    )

  def estimate_prompt_tokens(self) -> int:
    """Estimates prompt token count at four JSON characters per token.

    Skips `output_items`, which repeat a Responses API turn's text and calls
    plus encrypted reasoning whose length does not track its token count, and
    counts each image as `IMAGE_TOKENS`.

    Returns:
      Estimated number of tokens in `self.messages`.
    """
    characters = images = 0
    for m in self.messages:
      kept = {k: v for k, v in m.items() if k != "output_items"}
      found = image_parts(m)
      if found:
        images += len(found)
        kept["content"] = [
            p for n, p in enumerate(m["content"]) if n not in found
        ]
      characters += len(json.dumps(kept))
    return characters // 4 + images * IMAGE_TOKENS

  async def stream(
      self,
      messages: list[dict[str, Any]],
      tool_choice: str,
      reserve: float,
      head: str | None = None,
  ) -> Reply:
    """Streams a single chat completion call up to `reserve` seconds before end.

    If `head` is provided and the stream is cut off or cancelled, updates
    `self.session.final_message` with `visible(head + reply.text)`.

    Args:
      messages: Conversation message list to send.
      tool_choice: OpenAI `tool_choice` setting (`"auto"` or `"none"`).
      reserve: Seconds to hold back before the session deadline.
      head: Prefix text from an earlier truncated response, or `None`.

    Returns:
      The accumulated `Reply` instance.

    Raises:
      CutOff: If the stream times out at `left - reserve`.
      asyncio.CancelledError: If the task is cancelled during streaming.
    """
    left = self.session.time_left()
    self.max_output = self.output_limit()
    reply = Reply()

    async def read():
      if self.responses:
        await self.respond(reply, messages, tool_choice)
        return
      stream = await client.chat.completions.create(
          model=MODEL,
          messages=marked(messages),
          tools=self.tools,
          tool_choice=tool_choice,
          stream=True,
          stream_options={"include_usage": True},
          **self.effort,
          **{self.token_limit: self.max_output},
      )
      async for chunk in stream:
        reply.usage = chunk.usage or reply.usage
        if not chunk.choices:
          continue
        delta = chunk.choices[0].delta
        reply.finish = chunk.choices[0].finish_reason or reply.finish
        reply.text += delta.content or ""
        reply.reasoning += (
            getattr(delta, "reasoning_content", None)
            or getattr(delta, "reasoning", None)
            or ""
        )
        reply.extra = merged(reply.extra, extra_fields(delta, DELTA_FIELDS))
        for part in delta.tool_calls or []:
          reply.add_call(part)

    try:
      await asyncio.wait_for(read(), None if left is None else left - reserve)
    except (asyncio.TimeoutError, asyncio.CancelledError) as exc:
      if head is not None:
        self.session.final_message = (
            visible(head + reply.text) or self.session.final_message
        )
      if isinstance(exc, asyncio.CancelledError):
        raise
      raise CutOff() from None
    except openai.APIError as exc:
      # the SDK raises an error sent inside a chat stream as an APIError
      said = {
          "message": getattr(exc, "message", None) or str(exc),
          "type": getattr(exc, "type", None),
          "code": getattr(exc, "code", None),
      }
      if isinstance(exc, openai.APIStatusError) or isinstance(
          stream_error(said), StreamCut
      ):
        raise
      raise StreamBadRequest(said["message"]) from exc
    for n, call in reply.calls.items():
      call["id"] = call["id"] or f"call_{n}_{len(self.messages)}"
      # some open models leak chat-template tokens into it
      call["name"] = call["name"].split("<|")[0].strip()
    return reply

  async def respond(
      self, reply: Reply, messages: list[dict[str, Any]], tool_choice: str
  ) -> None:
    """Streams a single Responses API call into `reply`.

    Keeps the conversation in Chat Completions format and converts it on each
    call via `response_input`. Because `store=False`, each response's output
    items (including encrypted reasoning) are saved and echoed back on
    subsequent turns. If the stream ends before `response.completed` or
    `response.incomplete`, `reply.finish` remains `None` so the call is retried.

    Args:
      reply: The `Reply` to populate as events arrive.
      messages: Conversation message list to send.
      tool_choice: `"auto"` or `"none"`.

    Raises:
      StreamCut: If the stream reports a transient error.
      StreamBadRequest: If the stream reports a non-retryable bad request.
    """
    effort = self.effort.get("reasoning_effort")
    stream = await client.responses.create(
        model=MODEL,
        input=response_input(messages),
        tools=[
            {"type": "function", **t["function"], "strict": False}
            for t in self.tools
        ],
        tool_choice=tool_choice,
        stream=True,
        store=False,
        include=["reasoning.encrypted_content"],
        max_output_tokens=self.max_output,
        **({"reasoning": {"effort": effort}} if effort else {}),
    )
    async for event in stream:
      kind = getattr(event, "type", "")
      if kind == "response.output_text.delta":
        reply.text += event.delta or ""
      elif kind in ("error", "response.failed"):
        raise stream_error(
            getattr(getattr(event, "response", None), "error", None) or event
        )
      elif kind in ("response.completed", "response.incomplete"):
        done = event.response
        items = [i.model_dump(exclude_none=True) for i in done.output or []]
        reply.extra = {"output_items": items}
        reply.text = "".join(
            part.get("text", "")
            for item in items
            if item.get("type") == "message"
            for part in item.get("content") or []
            if part.get("type") == "output_text"
        )
        for item in items:
          if item.get("type") == "function_call":
            reply.calls[len(reply.calls)] = {
                "id": item.get("call_id") or "",
                "name": item.get("name") or "",
                "arguments": item.get("arguments") or "",
                "extra": {},
                "function_extra": {},
            }
        reply.usage = chat_usage(done.usage)
        reason = getattr(done.incomplete_details, "reason", None)
        if kind == "response.completed":
          reply.finish = "tool_calls" if reply.calls else "stop"
        else:
          reply.finish = reason if reason == "content_filter" else "length"

  async def record(self, reply: Reply) -> None:
    """Updates `prompt_tokens` from `reply` and reports token usage.

    Args:
      reply: Completed `Reply` from `stream()`.
    """
    if reply.usage is None:
      self.prompt_tokens = self.estimate_prompt_tokens()
      return
    self.prompt_tokens = reply.usage.prompt_tokens or 0
    await self.report(reply)

  async def report(self, reply: Reply) -> None:
    """Reports token usage from `reply` to the evaluator session if present.

    Args:
      reply: Completed `Reply` whose `usage` should be reported.
    """
    usage = reply.usage
    if usage is None:
      return
    cached = (
        getattr(
            getattr(usage, "prompt_tokens_details", None), "cached_tokens", 0
        )
        or 0
    )
    await self.session.usage(
        MODEL, usage.prompt_tokens or 0, usage.completion_tokens or 0, cached
    )

  async def run_tool(self, name: str, args: dict[str, Any]) -> str:
    """Dispatches a tool call by `name` and returns its clipped text output.

    Args:
      name: Tool function name (`bash`, `read_file`, `write_file`, `edit_file`,
        `mcp_find`, `mcp_call`, or a direct MCP tool name).
      args: Parsed tool arguments dictionary.

    Returns:
      The tool output or error string.
    """
    await self.session.log(f"{name} {json.dumps(args)[:400]}")
    try:
      if name == "mcp_call":
        name, args = str(args.get("tool", "")), args.get("arguments") or {}
        args = json.loads(args) if isinstance(args, str) else args
        if name not in self.mcp:
          return f"error: no tool named {name!r}; use mcp_find"
      if name in self.mcp:
        server, t = self.mcp[name]
        return await self.guard(await server.call(t["name"], args))
      if name == "mcp_find":
        return self.find_mcp(str(args.get("query", "")))
      if self.reserve is not None:
        if name not in REVIEW_TOOLS:
          return f"error: {name} is not available to the checker"
        target = posixpath.normpath(self.path(str(args.get("path", ""))))
        if name == "write_file" and not target.startswith("/tmp/"):
          return "error: the checker writes under /tmp only"
      handler = {
          "bash": self.bash,
          "read_file": self.read_file,
          "write_file": self.write_file,
          "edit_file": self.edit_file,
          "view_image": self.view_image,
          "record_requirements": self.record_requirements,
      }.get(name)
      return (
          await self.guard(await handler(**args))
          if handler
          else f"error: there is no tool named {name}"
      )
    except taskbridge.TaskError as exc:
      return f"error: {exc}"
    except (
        AttributeError,
        KeyError,
        TypeError,
        ValueError,
        RuntimeError,
    ) as exc:
      return f"error: {type(exc).__name__}: {exc}"

  def path(self, path: str) -> str:
    """Resolves `path` relative to `self.session.workdir` if not absolute.

    Args:
      path: Absolute or workdir-relative file path.

    Returns:
      The resolved container path string.
    """
    return (
        path
        if path.startswith("/")
        else posixpath.join(self.session.workdir, path)
    )

  async def bash(self, command: str, timeout_sec: int = 120) -> str:
    """Executes `command` with bash in the task container.

    Args:
      command: Shell command string to run.
      timeout_sec: Timeout in seconds, cut to end before the time kept for the
        final summary.

    Returns:
      Formatted exit code and command output string.
    """
    if EMPTY_BINARY_WRITE.search(command):
      return (
          "error: refusing to create a binary deliverable with touch/echo/printf;"
          " generate a valid file with an appropriate library or tool"
      )
    cap = int(self.session.limits.get("exec_timeout_sec") or 600)
    left = self.session.time_left()
    if left is not None:
      cap = min(cap, max(1, int(left - self.finish_margin)))
    result = await self.session.exec(
        command, taskbridge.positive_int(timeout_sec, 120, cap)
    )
    note = " (timed out)" if result.get("timed_out") else ""
    return (
        "exit code"
        f" {result['exit_code']}{note}\n{result['output'] or '(no output)'}"
    )

  async def read_file(self, path: str) -> str:
    """Reads a UTF-8 text file from `path` in the task container.

    Args:
      path: File path inside the task container.

    Returns:
      Decoded file contents, or a notice if the file is binary or empty.
    """
    data = await self.session.read_file(self.path(path))
    if VIEW_IMAGES and re.search(
        r"\.(png|jpe?g|tiff?|gif|bmp|webp)$", path, re.I
    ):
      return f"{path} is an image ({len(data)} bytes); look at it with view_image"
    if b"\0" in data[:8192]:
      return (
          f"{path} is a binary file ({len(data)} bytes); inspect it with bash"
          " (python3, unzip -l, ...)"
      )
    return data.decode("utf-8", "replace") or "(empty file)"

  async def read_bytes(self, path: str) -> bytes:
    """Reads a file of up to `MAX_VIEW_BYTES`, in parts past the 10 MB limit."""
    result = await self.session.read_result(path)
    if not result.get("ok"):
      raise taskbridge.TaskError(result.get("error"))
    if not result.get("truncated"):
      return base64.b64decode(result["content_b64"])
    size = int(result.get("size") or 0)
    if not 0 < size <= MAX_VIEW_BYTES:
      raise taskbridge.TaskError(f"{path} is too large to view ({size} bytes)")
    part, step, data = f"{OUTPUT_DIR}/part", 9_000_000, b""
    for start in range(0, size, step):
      await self.session.exec(
          f"mkdir -p {OUTPUT_DIR} && tail -c +{start + 1} {shlex.quote(path)}"
          f" | head -c {step} > {part}",
          60,
      )
      data += await self.session.read_file(part)
    return data

  async def view_image(
      self, path: str, page: int = 1, region: Any = None
  ) -> str:
    """Opens an image or a PDF page for the model to see.

    The picture follows this turn's tool results in a user message, since a
    tool result carries text only.

    Args:
      path: Image or PDF file in the task container.
      page: Page of a PDF or multi-page image, from 1.
      region: `[left, top, right, bottom]` fractions to zoom into.

    Returns:
      A line saying what will be shown, or an error message.
    """
    if VIEW_TOOL not in self.tools:
      return "error: images cannot be viewed here"
    if len(self.pending_images) >= MAX_IMAGES:
      return f"error: view at most {MAX_IMAGES} images at a time"
    full, page = self.path(path), int(page or 1)
    box = parse_region(region)
    label = f"{path}, page {page}" if page > 1 else path
    if full.lower().endswith(".pdf"):
      label = f"{path}, page {page}"
      out = f"{OUTPUT_DIR}/view.png"
      result = await self.session.exec(
          f"mkdir -p {OUTPUT_DIR} && rm -f {out} && cd /tmp && python3 -c"
          f" {shlex.quote(PDF_RENDER)} {shlex.quote(full)} {page} {out}"
          f" {IMAGE_MAX_SIDE} {' '.join(str(v) for v in box)}",
          120,
      )
      said = (result.get("output") or "").strip()
      if result.get("exit_code") != 0:
        return f"error: could not render the page: {said[-600:]}"
      data, page = await self.read_bytes(out), 1
      if "WHOLE" not in said:  # already cut to the region
        box = [0.0, 0.0, 1.0, 1.0]
    else:
      data = await self.read_bytes(full)
    try:
      url, note = await asyncio.to_thread(encode_image, data, page, box)
    except Exception as exc:  # pylint: disable=broad-exception-caught
      return f"error: cannot view {path}: {str(exc)[:300]}"
    if region:
      label += f", region {parse_region(region)}"
    self.pending_images.append((f"{label} ({note})", url))
    return f"{label}: the image follows these tool results ({note})"

  def attach_images(self) -> None:
    """Appends the images opened this turn, dropping old ones past the limit."""
    if not self.pending_images:
      return
    held = sum(len(image_parts(m)) for m in self.messages)
    if held + len(self.pending_images) > MAX_IMAGES:
      self.drop_old_images(KEEP_IMAGES)
    content = [{"type": "text", "text": "Images from view_image:"}]
    for label, url in self.pending_images:
      content.append({"type": "text", "text": label})
      content.append({"type": "image_url", "image_url": {"url": url}})
    self.messages.append({"role": "user", "content": content})
    self.pending_images = []

  def drop_old_images(self, keep: int, end: int | None = None) -> int:
    """Replaces all but the newest `keep` images (before `end`) with a note."""
    held = [(m, n) for m in self.messages[:end] for n in image_parts(m)]
    old = held[: max(0, len(held) - keep)]
    for m, n in old:
      m["content"][n] = {"type": "text", "text": IMAGE_GONE}
    return len(old)

  def drop_images(self, error: str) -> bool:
    """Gives up on images when the endpoint's error says it cannot take them.

    Args:
      error: The error message of a failed call.

    Returns:
      `True` if images were removed, so the call can be retried.
    """
    if (
        CONTEXT_FULL.search(error)
        or not IMAGE_ERROR.search(error)
        or not self.drop_old_images(0)
    ):
      return False
    self.tools = [t for t in self.tools if t is not VIEW_TOOL]
    self.messages.append({
        "role": "user",
        "content": (
            "The model endpoint does not accept images, so view_image is no"
            " longer available. Get what you need from text and data instead,"
            " and say in your summary what you could not check."
        ),
    })
    return True

  async def record_requirements(self, items: Any) -> str:
    """Adds or updates requirements, and looks them up in their sources.

    Args:
      items: List of entries with the fields in `LEDGER_FIELDS`, and `id` to
        update one.

    Returns:
      The ids recorded, and what could not be found in the sources.
    """
    if isinstance(items, str):
      items = json.loads(items)
    if not isinstance(items, list):
      raise ValueError("items must be a list")
    ids, changed, rejected = [], [], 0
    for item in items:
      if not isinstance(item, dict):
        rejected += 1
        continue
      key = str(item.get("id") or "")
      fields = {
          f: str(item[f]).strip() for f in LEDGER_FIELDS if item.get(f) is not None
      }
      if key not in self.ledger:
        if not fields.get("requirement"):
          rejected += 1
          continue
        # the same requirement recorded again updates its entry
        same = [
            k
            for k, v in self.ledger.items()
            if all(v.get(f) == fields.get(f) for f in ("source", "clause", "requirement"))
        ]
        key = same[0] if same else f"R{len(self.ledger) + 1:03d}"
      entry = self.ledger.setdefault(key, {"status": "open"})
      entry.update(fields)
      ids.append(key)
      if {"source", "clause", "value"} & fields.keys():
        changed.append(key)
    if not ids:
      return "error: nothing recorded; give each entry a requirement, or the id to update"
    await self.session.write_file(
        LEDGER_PATH,
        json.dumps([{"id": k, **v} for k, v in self.ledger.items()], indent=1),
    )
    said = f"recorded {', '.join(ids[:40])}; {len(self.ledger)} in the list"
    if rejected:
      said += f"; {rejected} entries without a requirement were skipped"
    return said + await self.check_sources(changed)

  async def check_sources(self, ids: list[str]) -> str:
    """Returns what of these entries their source files do not show."""
    items = [
        {"id": k, **self.ledger[k], "source": self.path(self.ledger[k]["source"])}
        for k in ids
        if self.ledger[k].get("source")
    ]
    if not items:
      return ""
    asked = "/tmp/ple_work/check.json"
    try:
      await self.session.write_file(asked, json.dumps(items))
      result = await self.session.exec(
          f"cd /tmp && python3 -c {shlex.quote(SOURCE_CHECK)} {asked}", 120
      )
      found = json.loads(result["output"].strip().splitlines()[-1])
    except (taskbridge.TaskError, ValueError, IndexError):
      return ""
    if not found:
      return ""
    return "\nCheck these against the source and correct them:\n" + "\n".join(
        f"{key}: {problem}" for key, problem in found[:30]
    )

  def ledger_note(self) -> str:
    """Returns the requirement list as lines, to follow the notes."""
    if not self.ledger:
      return ""
    lines = [
        " | ".join(
            [k]
            + [
                v.get(f, "")[:160]
                for f in ("status", "kind", "source", "clause", "requirement", "value")
            ]
        )
        for k, v in self.ledger.items()
    ]
    room = min(LEDGER_NOTE_CHARS, self.compact_at())
    return (
        f"\n\nRequirements recorded so far (all of them are in {LEDGER_PATH}):\n"
        + clip("\n".join(lines), room)
    )

  def open_requirements(self) -> list[str]:
    """Returns the ids of requirements not yet marked met or not applicable."""
    return [
        k
        for k, v in self.ledger.items()
        if v.get("status", "").lower() not in ("met", "n/a", "na")
    ]

  async def write_file(
      self, path: str, content: str, append: bool = False
  ) -> str:
    """Writes or appends `content` to `path` in the task container.

    Args:
      path: Destination file path inside the task container.
      content: Text content to write.
      append: Whether to append to the file instead of overwriting.

    Returns:
      Confirmation string with the resulting file size in bytes.
    """
    suffix = posixpath.splitext(path)[1].lower()
    if suffix in {".xlsx", ".pdf", ".docx", ".zip", ".pptx"}:
      return (
          f"error: {suffix} is a binary package; create and validate it with"
          " bash and an appropriate tool such as Python/openpyxl or zip"
      )
    if not content.strip():
      return "error: refusing to create an empty file; write substantive content"
    if UNRESOLVED_PLACEHOLDER.fullmatch(content):
      return (
          "error: this is an unresolved placeholder; use the actual value from"
          " the task files or tool results"
      )
    mcp_names = {tool.get("name", "").casefold() for _, tool in self.mcp.values()}
    if content.strip().casefold() in mcp_names:
      return (
          "error: this is the MCP tool name, not its returned value; use the"
          " exact value from the tool result"
      )
    size = await self.session.write_file(
        self.path(path), content, append=bool(append)
    )
    return f"{path} now holds {size} bytes"

  async def edit_file(
      self, path: str, old_text: str, new_text: str, replace_all: bool = False
  ) -> str:
    """Replaces `old_text` with `new_text` in `path` inside the task container.

    Args:
      path: Target file path inside the task container.
      old_text: Substring to search for.
      new_text: Replacement string.
      replace_all: Whether to replace all occurrences instead of requiring one.

    Returns:
      Confirmation string or an error message if `old_text` is missing or
      ambiguous.
    """
    text = (await self.session.read_file(self.path(path))).decode("utf-8")
    count = text.count(old_text) if old_text else 0
    if count == 0:
      return f"error: old_text was not found in {path}"
    if count > 1 and not replace_all:
      return (
          f"error: old_text occurs {count} times in {path}; add context to make"
          " it unique, or set replace_all"
      )
    await self.session.write_file(
        self.path(path),
        text.replace(old_text, new_text, -1 if replace_all else 1),
    )
    return f"replaced {count if replace_all else 1} occurrence(s) in {path}"

  def unread(self) -> list[dict[str, Any]]:
    """Returns tool result messages appended after the last assistant turn.

    Returns:
      List of unread `"tool"` role message dictionaries.
    """
    last = max(
        (n for n, m in enumerate(self.messages) if m["role"] == "assistant"),
        default=0,
    )
    return [m for m in self.messages[last:] if m["role"] == "tool"]

  async def compact(self, force: bool = False) -> bool:
    """Compacts conversation history without modifying unread tool results.

    Aims for `COMPACT_LOW_SHARE` of the threshold, so that the next turns leave
    the history alone. Truncates older read tool outputs (keeping
    `KEEP_RECENT_RESULTS` unless `force` is `True`) if that gets there, and
    otherwise summarizes older turns via a model call, from the outputs as they
    were unless the history no longer fits (`force`). Claude's thinking blocks
    stay on the kept turns: a block's signature does not depend on the turns
    before it, and Claude refuses a tool loop whose newest turn lost its block.

    Args:
      force: Whether compaction was triggered by a context-full error.

    Returns:
      `True` if any tool results were truncated or turns were summarized.
    """
    unread = {id(m) for m in self.unread()}
    # images after the newest reply have not been seen yet
    seen = max(
        (n for n, m in enumerate(self.messages) if m["role"] == "assistant"),
        default=0,
    )
    dropped = self.drop_old_images(KEEP_IMAGES, seen)
    results = [m for m in self.messages if m["role"] == "tool"]
    old = [
        m
        for m in (results if force else results[:-KEEP_RECENT_RESULTS])
        if len(m["content"]) > 600 and id(m) not in unread
    ]
    # the endpoint's own count wins when it is larger: the estimate can run low
    size = max(self.estimate_prompt_tokens(), self.prompt_tokens)

    async def cut_old(stop_at: int | None = None) -> int:
      left, count = size, 0
      for m in old:
        if stop_at and left <= stop_at:
          break
        left -= (len(m["content"]) - 400) // 4
        m["content"] = (
            m["content"][:400]
            + "\n[... removed to save context; run the tool again if needed"
            " ...]"
        )
        count += 1
      if count:
        old[:count] = []
        await self.session.log(f"context: cut {count} old tool results")
        self.prompt_tokens = self.estimate_prompt_tokens()
      return count

    low = int(self.compact_at() * COMPACT_LOW_SHARE)
    cut_any = bool(dropped)
    if force:
      cut_any = bool(await cut_old(low if self.context_window else None)) or cut_any
      if cut_any and (
          not self.context_window or self.prompt_tokens <= self.compact_at()
      ):
        return True
    elif size - sum((len(m["content"]) - 400) // 4 for m in old) <= low:
      return bool(await cut_old()) or cut_any

    async def give_up() -> bool:
      return bool(await cut_old()) or cut_any

    cut = len(self.messages) - 6
    # the kept turns must not start with tool results whose call was replaced by
    # the notes
    while cut > self.pinned + 1 and self.messages[cut]["role"] == "tool":
      cut -= 1
    if cut < self.pinned + 8:  # too few turns to be worth a notes call
      return await give_up()
    try:
      notes = await self.stream(
          self.messages[:cut] + [{"role": "user", "content": SUMMARY_PROMPT}],
          "none",
          self.finish_margin,
      )
    except (
        openai.APIError,
        StreamBadRequest,
        StreamCut,
        asyncio.TimeoutError,
    ) as exc:
      await self.session.log(
          f"context: notes failed ({str(exc)[:200] or 'out of time'})"
      )
      return await give_up()
    await self.report(notes)
    if notes.finish is None:
      await self.session.log(
          "context: the notes were cut short, so the turns are kept"
      )
      return await give_up()
    text = visible(notes.text)
    if not text:
      await self.session.log(
          "context: the notes came back empty, so the turns are kept"
      )
      return await give_up()
    if notes.finish == "length":
      text += "\n[the notes were cut off at the output limit]"
    await cut_old()
    self.messages = (
        self.messages[: self.pinned]
        + [{
            "role": "user",
            "content": (
                "Your notes on the work so far (earlier "
                "turns were removed to save context):\n"
                + text
                + self.ledger_note()
            ),
        }]
        + self.messages[cut:]
    )
    await self.session.log(
        f"context: replaced {cut - self.pinned} messages with notes"
    )
    self.prompt_tokens = self.estimate_prompt_tokens()
    return True

  def cut_unread(self) -> bool:
    """Truncates unread tool results as a last resort when context is full.

    Clips each unread tool output exceeding `2 * UNREAD_KEEP` to an equal share
    of the remaining context window (or halves it when the window size is
    unknown).

    Returns:
      `True` if at least one unread tool result was shortened, else `False`.
    """
    unread = [m for m in self.unread() if len(m["content"]) > 2 * UNREAD_KEEP]
    if not unread:
      return bool(self.drop_old_images(1))
    share = None
    if self.context_window:
      rest = (
          self.estimate_prompt_tokens()
          - sum(len(m["content"]) for m in unread) // 4
      )
      share = (self.compact_at() - rest) * 4 // len(unread)
    for m in unread:
      size = len(m["content"])
      # a share within 100 characters of the size would barely shrink it
      keep = size // 2 if share is None or share >= size - 100 else share
      m["content"] = clip(m["content"], max(UNREAD_KEEP, keep))
    self.prompt_tokens = self.estimate_prompt_tokens()
    return True


async def solve(session: taskbridge.Session) -> str:
  """Runs `Agent` on `session` and returns the final answer.

  Args:
    session: Active task session.

  Returns:
    The final summary string returned by the agent.
  """
  print(
      f"task: workdir {session.workdir}, model {MODEL},"
      f" {len(session.mcp_servers)} MCP server(s)",
      file=sys.stderr,
  )
  return await Agent(session).run()


if __name__ == "__main__":
  taskbridge.run(solve)
