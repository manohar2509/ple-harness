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

"""The finish check, the closing answer and the way out of the loop."""

from __future__ import annotations

import checks
import intake
import json
import posixpath
import re
import traceback
import readers
import shlex
import taskbridge
import openai
import asyncio
from typing import Any
import solids
from config import (SOLIDS_HINT, ASK_LIST, ASK_MAX, ASK_MIN_CHARS, ASKS_NOTE, ASKS_PROMPT, COVER_CHARS, COVERAGE_PROMPT, DELIVERED_PATH,
                    KEPT_CHARS, KEPT_CHECK, KEPT_NOTE, KEPT_PROMPT, LIMITS_CHECK, OBJECTIVE_HINT, SIDE_EFFORT)
from core.gateway import OutOfTime, StreamBadRequest, StreamCut
from core.telemetry import ACTOR
from config import (ANNOUNCE_CHARS, ANNOUNCE_TAIL, ANNOUNCES_WORK, DRAFT_SHARES, EARLY_SHARE, FAULT_ROUNDS, FINISH_CHECK_MIN_SEC,
                    FINISH_ROUNDS, FULL_ANSWER_NOTE, SCRATCH_DIR, SIDE_CALL_SEC, START_MARK, START_ROUNDS, TOKEN_BUDGET, WAITS_FOR_OTHERS)
from config import (REVIEW_BLIND, REVIEW_DOC_CHARS, REVIEW_DOCS_CHARS, REVIEW_DOCS_PATH, REVIEW_DRAWN, REVIEW_IMAGE_CHARS, REVIEW_IMAGES,
                    REVIEW_ENOUGH_SEC, REVIEW_GAPS, REVIEW_HEAD, REVIEW_MAX, REVIEW_MIN_SEC, REVIEW_MIN_SHARE, REVIEW_NOTE, REVIEW_OPEN_CHARS, REVIEW_PASS, REVIEW_PICTURES,
                    REVIEW_PROMPT, REVIEW_QUOTE, REVIEW_SEEN, REVIEW_SOURCES, REVIEW_UNOPENED)
from core.util import TOOL_MARKUP, named_outputs, visible, task_brief
from stages.recheck import Recheck

# How the harness's closing status opens in the run log. The status never goes into
# the graded final message: graders read that as the agent's summary of the work.
FINAL_STATUS_LOG = "final status (run log only, not in the final message):\n"
START_NOTE = (
    "No tool has run yet, so nothing has been read or written. Start with a tool call: list the task folder"
    " and read the task's files, then do the work. Reply without a tool call only when the deliverables exist."
)
# finds the files an answer says it delivered, under output/, outputs/ or submission/
CLAIMED_PATH = re.compile(
    r"(?<![\w/:])((?:/[^\s`<>\[\]()]*/)?(?:output|outputs|submission)/[^\s`<>\[\]()]+\.[A-Za-z0-9]{1,8})"
    r"(?=$|[\s`<>\[\]().,;:])")
# a line that says a file is missing is not a claim that it was delivered
DISCLAIMS = re.compile(
    r"\b(?:not (?:created|written|delivered|found|present)|missing|does not exist"
    r"|could not (?:create|write|deliver)|unable to (?:create|write|deliver))\b", re.I)
EXISTS_SCRIPT = r'''
import json,os,sys
root,paths=sys.argv[1],json.loads(sys.argv[2])
def regular(p):return os.path.isfile(p) and not os.path.islink(p)
files=[]
if any('/' not in p for p in paths):
    for d,dirs,names in os.walk(root):
        dirs[:]=[n for n in dirs if n not in {'.git','node_modules','__pycache__','.venv'}]
        files.extend(os.path.join(d,n) for n in names)
def exists(p):
    return regular(os.path.join(root,p)) if '/' in p else any(os.path.basename(f)==p and regular(f) for f in files)
print(json.dumps([p for p in paths if not exists(p)]))
'''

# The files the task wrote or changed, as text, for the coverage check and the second look. What does
# not fit is cut fairly (a small sheet or file in full, the long ones to an equal share) and the cut is
# stated; a copy of a file already shown and a file with no text are named, so that nothing looks missing.
# argv: the task folder, the start mark, the scratch folder, the characters to show, a file for a full copy
DELIVERED_TEXT = readers.source() + r"""
OUT, sys.stdout = sys.stdout, sys.stderr  # a PDF library may print a notice when it loads
SLOW_AFTER = time.time() + 40  # the whole view has two minutes
root, mark, scratch, cap = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
since = os.path.getmtime(mark) if os.path.exists(mark) else 0

def blocks(name, data):
    '''A file as (heading, text) blocks: a workbook has one for each sheet.'''
    if name.lower().endswith(('.xlsx', '.xlsm')):
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            return [(f'[sheet {title}]', text) for title, text in xlsx_sheets(z) if text.strip()]
    text = re.sub(r'[ \t]+', ' ', inside(name, data, 20) or '').strip()
    return [('', text)] if text else []

parts, seen = [], {}  # [label, blocks or None, note]
def add(label, name, data):
    try:
        held = blocks(name, data)
    except Exception:
        held = []
    if not held:
        return parts.append([label, None, f'({len(data):,} bytes; its content is not text and is not shown here)'])
    first = seen.setdefault(json.dumps(held), label)
    parts.append([label, held, ''] if first == label else [label, None, f'(the same content as {first})'])

for root_arg in [r for r in sys.argv[1].split(os.pathsep) if r]:
    for d, dirs, names in os.walk(root_arg):
        dirs[:] = sorted(x for x in dirs if x not in {'.git', 'node_modules', '__pycache__', '.venv'} and not os.path.join(d, x).startswith(scratch))
        # a file on its own comes before the zip that holds a copy of it
        for n in sorted(names, key=lambda n: (n.lower().endswith('.zip'), n)):
            p = os.path.join(d, n)
            if os.path.islink(p) or os.path.getmtime(p) <= since or os.path.getsize(p) > 50_000_000:
                continue
            label = os.path.relpath(p, root) if p.startswith(os.path.abspath(root) + os.sep) else p
            try:
                data = open(p, 'rb').read()
                if n.lower().endswith('.zip'):
                    z = zipfile.ZipFile(p)
                    for i in z.infolist()[:200]:
                        if not i.is_dir() and i.file_size < 20_000_000:
                            add(label + '!' + i.filename, i.filename, z.read(i))
                else:
                    add(label, n, data)
            except Exception:
                continue

shown = [b for _, held, _ in parts for b in held or []]
room = cap - sum(len(label) + len(note) + 12 for label, _, note in parts) - 80 * len(shown)
give, left = {}, max(room, 0)
for k, b in enumerate(sorted(shown, key=lambda b: len(b[1]))):  # the small ones in full first
    give[id(b)] = min(len(b[1]), left // (len(shown) - k))
    left -= give[id(b)]
out = []
for label, held, note in parts:
    lines = ['=== ' + label] + ([note] if note else [])
    for b in held or []:
        head, t = b
        size = give[id(b)]
        if len(t) > size:
            at = t.rfind('\n', 0, size)
            at = at if at > size * 0.6 else size
            t = t[:at] + f"\n[cut here to fit: {len(t) - at:,} more characters, about {t.count(chr(10), at) + 1} more lines, are in the file]"
        lines += ([head] if head else []) + [t]
    out.append('\n'.join(lines))
view = '\n\n'.join(out)[:cap]
if sys.argv[5:]:
    try:
        with open(sys.argv[5], 'w', encoding='utf-8', errors='replace') as f:
            f.write(view)
    except OSError:
        pass  # the printed copy is still there
print(view, file=OUT)
"""

# The text copies of the project's documents for the reviewer, up to a number of characters in all and for
# each. argv: the folder of text copies, the output file, both limits, the paths (JSON). It prints the paths shown.
REVIEW_TEXT = r"""
import json, os, sys
folder, out, cap, each, paths = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4]), json.loads(sys.argv[5])
parts, shown = [], []
for path in paths:
    if cap < 1000:
        break
    try:
        with open(os.path.join(folder, path + '.txt'), encoding='utf-8', errors='replace') as f:
            text = f.read(5_000_000)
    except OSError:
        continue
    size = min(each, cap)
    cut = f"\n[cut here to fit: {len(text) - size:,} more characters are in the document]" if len(text) > size else ''
    parts.append(f"=== {path}\n{text[:size]}{cut}")
    shown.append(path)
    cap -= len(parts[-1])
with open(out, 'w', encoding='utf-8', errors='replace') as f:
    f.write('\n\n'.join(parts))
print(json.dumps(shown))
"""

def note_parts(note: str) -> set[str]:
  """The separate points of a note, without row numbers and counts: a row that moved is the same point."""
  text = re.sub(r"\brows? \d+\b|\b\d+ (?:of \d+ )?(?:data )?rows\b|\((?:\w+ \d+(?:, )?)+\)|\(\d+(?: files)?\)", " ", note)
  return {" ".join(p.split()) for p in re.split(r"; |: ", text) if p.strip()}


def announces_work(text: str) -> bool:
  """Whether a reply says what the model is about to do, so that it is no answer yet.

  In a long reply, a full answer, only the end counts; and a step that waits for someone
  else ("once you approve, I will proceed") is part of an answer.
  """
  end = text if len(text) <= ANNOUNCE_CHARS else text[-ANNOUNCE_TAIL:]
  return any(not WAITS_FOR_OTHERS.search(re.split(r"[.!?\n]", end[:m.start()])[-1]) for m in ANNOUNCES_WORK.finditer(end))


OUTPUTS_LINE = re.compile(r"[\W\d]*OUTPUTS\b\W*:\s*(\[.*)")


def changed_files(before: str, now: str) -> tuple[str, str]:
  """The two delivered texts without the files that are the same in both."""
  cut = lambda text: [part for part in re.split(r"(?m)^(?==== )", text) if part]
  same = set(cut(before)) & set(cut(now))
  return tuple("".join(p for p in cut(text) if p not in same) for text in (before, now))


def outputs_named(said: str, brief: str) -> list[str]:
  """The required files of the OUTPUTS line, only those whose path stands in the brief: none is made up."""
  try:
    listed = json.loads(said[:said.rindex("]") + 1])
  except ValueError:
    return []
  return [e["path"] for e in listed if isinstance(e, dict) and isinstance(e.get("path"), str) and not e.get("optional")
          and re.search(r"\.\w{2,8}$", e["path"]) and e["path"] in brief][:12]


RULES_LINE = re.compile(r"[\W\d]*ROW_RULES\b\W*:\s*(\[.*)")
RULE_NAMES = ("whole", "documents", "clauses", "numbers", "rows", "precision")


def rules_said(said: str, brief: str) -> dict[str, int]:
  """The row rules of the ROW_RULES line, only those whose quoted words stand in the brief."""
  try:
    listed = json.loads(said[:said.rindex("]") + 1])
  except ValueError:
    return {}
  # a share such as 0.6 says that the rule applies; a number of rows is a cap only when the words say so
  number = lambda e: 1 if e["rule"] in ("whole", "precision") else int(e["value"])
  caps = re.compile(r"(?i)\b(?:only|first|at most|no more than|up to|max\w*|read|graded|scored|judged|limit\w*|cap\w*)\b")
  return {e["rule"]: number(e) for e in listed if isinstance(e, dict) and e.get("rule") in RULE_NAMES
          and isinstance(e.get("value"), (int, float)) and e["value"] > 0 and len(str(e.get("quote") or "")) > 8
          and stands_in(str(e["quote"]), brief) and number(e) > 0
          and (e["rule"] != "rows" or caps.search(str(e["quote"])))}


SCORED_LINE = re.compile(r"[\W\d]*SCORED\b\W*:\W*(.+)")  # the last line that ASKS_PROMPT asks for, numbered or not


def stands_in(words: str, text: str) -> bool:
  """Whether a quotation stands in a text, but for a word or two."""
  said, held = (re.findall(r"[a-z0-9]+", t.lower()) for t in (words, text))
  runs, held = [" ".join(said[i:i + 4]) for i in range(len(said) - 3)], " ".join(held)
  return sum(run in held for run in runs) >= max(1, 0.8 * len(runs))


FULL_ASKS = 3  # the complete answer is asked for again this often at most, once per change


class Quality(Recheck):
  """The finish check, the closing answer and the way out of the loop."""

  full_answer = ""  # the latest complete answer
  full_at = 0  # tool_calls_run when it came
  full_asks, full_asked_at = 0, -1  # how often the complete answer has been asked for again, and after which tool turn
  addenda_to, addenda = "", ()  # the full answer that the short replies since have added to, and those replies
  takebacks = 0  # finish checks that found the register short of what it held before
  faults_told: dict[str, int] = {}  # how often running a fault in the files has gone back

  def gate_timeout(self, seconds: int) -> int:
    """Returns `seconds`, cut so that a check cannot run past the deadline."""
    left = self.session.time_left()
    return seconds if left is None else max(5, min(seconds, int(left) - 5))

  async def missing_outputs(self) -> list[str]:
    """Returns the files the instruction asks for that do not exist.

    A file named with a folder must be a regular file at that path. A bare name
    counts if a file of that name anywhere in the task folder was written during
    the task, so a template that shipped with the task does not hide a missing file.
    """
    self.output_check_unknown = ""
    self.misplaced = {}
    paths = self.required_outputs()
    if not paths:
      return []
    root = shlex.quote(self.root())
    mark = shlex.quote(START_MARK)
    script = f'N=; [ -e {mark} ] && N="-newer {START_MARK}"; ' + "; ".join(
        (f"( [ -f {shlex.quote(p)} ] && [ ! -L {shlex.quote(p)} ] ) || echo {shlex.quote(p)}"
         if "/" in p.strip("/") else
         f"( [ -f {shlex.quote(p)} ] && [ ! -L {shlex.quote(p)} ] ) || [ -n \"$(find {root} -type f -name"
         f" {shlex.quote(posixpath.basename(p))} $N -print -quit 2>/dev/null)\" ]"
         f" || echo {shlex.quote(p)}")
        for p in paths
    )
    try:
      result = await self.session.exec(script, self.gate_timeout(60))
    except taskbridge.TaskError as exc:
      self.output_check_unknown = f"output existence check failed ({type(exc).__name__})"
      return []
    if result.get("timed_out") or result.get("exit_code", 0) != 0:
      self.output_check_unknown = "output existence check did not complete"
      return []
    lines = set(result.get("output", "").splitlines())
    missing = [p for p in paths if p in lines]
    if missing:
      await self.find_misplaced(missing)
    return missing

  async def draft_reminder(self) -> str:
    """A line for a run that still misses a file it must write as its time passes, or "".

    A model that goes on reading can use the whole budget and leave nothing to
    grade, so it is told at each of DRAFT_SHARES of the time.
    """
    left = self.session.time_left()
    used = 0.0 if left is None or not self.time_total else 1 - left / self.time_total
    of = "time"
    if TOKEN_BUDGET and self.tokens_used / TOKEN_BUDGET > used:  # tokens can run out long before the clock
      used, of = self.tokens_used / TOKEN_BUDGET, "token limit"
    passed = sum(used >= share for share in DRAFT_SHARES)
    if passed <= self.draft_marks:
      return ""
    self.draft_marks = passed
    missing = await self.missing_outputs()
    if not missing:
      return ""
    await self.session.log(f"{of}: {round(100 * used)}% used with no {', '.join(missing[:8])}; the model is told to write a first version")
    return (f"\n[{round(100 * used)}% of the {of} is used and the task still has no " + ", ".join(missing[:8])
            + ". Write a complete first version now from what you know, then improve it in the time left.]")

  async def find_misplaced(self, missing: list[str]) -> None:
    """Records, for each missing output, a file of its name written elsewhere during the task."""
    places = " ".join(shlex.quote(p) for p in dict.fromkeys([self.session.workdir, self.root(), SCRATCH_DIR]))
    script = "; ".join(
        f"f=$(find {places} -type f -name {shlex.quote(posixpath.basename(p))} -newer {shlex.quote(START_MARK)}"
        f" -not -path {shlex.quote(self.path(p))} -print -quit 2>/dev/null); [ -n \"$f\" ] && echo {shlex.quote(p)}\"\t$f\""
        for p in missing[:12])
    try:
      result = await self.session.exec(script + "; true", self.gate_timeout(60))
    except taskbridge.TaskError:
      return
    for line in result.get("output", "").splitlines():
      wanted, _, found = line.partition("\t")
      if wanted in missing and found:
        self.misplaced[wanted] = found

  def output_lines(self, missing: list[str]) -> list[str]:
    """One line per missing output, saying where a file of its name was written instead."""
    lines = []
    for p in missing:
      where = self.path(p) if "/" in p.strip("/") else p
      line = f"{p} does not exist" + (f" at {where}" if where != p else "")
      found = getattr(self, "misplaced", {}).get(p)
      if found:
        line += (f". A file of that name was written at {found}, where it is not collected: write or move it to"
                 f" {where}, and build any zip from there")
      lines.append(line)
    return lines

  async def code_faults(self, kept: bool = False) -> list[str]:
    """Returns the faults the code checks find in the files the task created or changed.

    `kept`: also what a rewrite took out of the register since the last call that asked for it.
    """
    self.code_check_unknown = ""
    self.unchecked = []
    self.check_notes = []
    if self.tool_calls_run == 0:
      return []
    try:
      # remove an earlier report first: a failed run must never reuse an old clean result
      result = await self.session.exec(
          f"rm -f {shlex.quote(checks.REPORT_PATH)}; " +
          checks.command(
              self.session.workdir, START_MARK, task_brief(self), True,
              self.root() if self.root() != self.session.workdir else "", True, kept,
              asked_rules=getattr(self, "asked_rules", None),
          ), self.gate_timeout(300)
      )
      if result.get("timed_out") or result.get("exit_code", 0) != 0:
        raise ValueError("check process did not complete successfully")
      faults = checks.parse(await self.session.read_file(checks.REPORT_PATH))
    except (taskbridge.TaskError, ValueError) as exc:
      self.code_check_unknown = f"code checks could not run ({type(exc).__name__})"
      await self.session.log(self.code_check_unknown)
      self.check_notes = ["The code checks could not run, so nothing is known about your files:"
                          " open each deliverable once yourself."]
      return []
    # worth a look, but not a fault (rows that repeat one another, a short report)
    self.check_notes = [f[len("CHECK: "):] for f in faults if f.startswith("CHECK: ")]
    # what the checks could not look at is logged, not counted as a fault
    self.unchecked = [f for f in faults if f.startswith("UNKNOWN: ")]
    faults = [f for f in faults if not f.startswith(("CHECK: ", "UNKNOWN: "))]
    # writing no file is a fault only where the task names a file or a folder for
    # them (a task done through its application tools may write none)
    instruction = task_brief(self)
    if not (named_outputs(instruction) or re.search(r"\b(?:outputs?|submission)/", instruction)):
      faults = [f for f in faults if f != checks.NO_FILES]
    await self.session.log(
        f"code checks: {len(faults)} fault(s)"
        + (f", {len(self.check_notes)} note(s)" if self.check_notes else "")
        + (f", {len(self.unchecked)} not inspected" if self.unchecked else ""))
    return faults

  async def claimed_missing(self, text: str, known: list[str] = ()) -> list[str]:
    """Returns the output files the answer names as delivered that do not exist.

    Only paths under output/, outputs/ or submission/, and bare names the task
    itself asks for, are claims; a line that says a file is missing is not.
    """
    paths = []
    asked = [p for p in named_outputs(task_brief(self)) if "/" not in p]
    for line in text.splitlines():
      if DISCLAIMS.search(line):
        continue
      for match in CLAIMED_PATH.finditer(line):
        path = match.group(1).rstrip(".,;:")
        if path not in paths:
          paths.append(path)
      for name in asked:
        if re.search(r"(?<![\w/])" + re.escape(name) + r"(?![\w/])", line) and name not in paths:
          paths.append(name)
    paths = [p for p in paths if p not in known]
    if not paths:
      return []
    try:
      result = await self.session.exec(
          "python3 -c " + shlex.quote(EXISTS_SCRIPT) + " " + shlex.quote(self.root())
          + " " + shlex.quote(json.dumps(paths)), self.gate_timeout(60))
      missing = json.loads(result.get("output", "").strip())
    except (taskbridge.TaskError, ValueError):
      return []
    return [p for p in missing if isinstance(p, str)] if isinstance(missing, list) else []

  async def side_text(self, system: str, user: str | list[dict[str, Any]], effort: str = SIDE_EFFORT, who: str = "") -> str:
    """One model call outside the conversation, with no tools; "" when it fails.

    `user` is a text, or message parts (text and pictures). `effort` "" is the worker's own level.
    """
    self._last_side_timeout = False
    label = ACTOR.set(who)
    left = self.session.time_left()
    until = {}  # no side call runs for longer than SIDE_CALL_SEC
    if left is not None and left - SIDE_CALL_SEC > getattr(self, "finish_margin", 0.0):
      until = {"reserve": left - SIDE_CALL_SEC}
    try:
      reply = await self.complete(
          "none", messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
          effort=effort or None, **until)
    except (OutOfTime, openai.APIError, StreamBadRequest, StreamCut, asyncio.TimeoutError) as exc:
      if isinstance(exc, (OutOfTime, asyncio.TimeoutError)):
        self._last_side_timeout = True
      await self.session.log(f"side call failed: {str(exc)[:200] or 'out of time'}")
      return ""
    finally:
      ACTOR.reset(label)
    text = visible(reply.text or "")
    if TOOL_MARKUP.search(text):
      await self.session.log("side call answered with a tool call written as text; ignored")
      return ""
    return text

  async def list_asks(self, records: bool = False) -> None:
    """Splits a long instruction into its separate requests and pins them under it."""
    self.asks = []
    instruction = task_brief(self)
    if records:  # what the requests stand in may be a message or a ticket, read during the run
      instruction += "\n\nRECORDS READ IN THE TASK'S APPLICATIONS:\n" + "\n\n".join(getattr(self, "app_records", []))[:40000]
    if not ASK_LIST or len(instruction) < ASK_MIN_CHARS:
      return
    text = await self.side_text(ASKS_PROMPT.format(limit=ASK_MAX), instruction[:60000], who="asks")
    asks, said, clash = [], "", False
    for line in text.splitlines():
      m = OUTPUTS_LINE.match(line)
      if m:
        self.asked_outputs = outputs_named(m[1], instruction)
        continue
      m = RULES_LINE.match(line)
      if m:
        self.asked_rules = rules_said(m[1], instruction)
        continue
      m = re.match(r"[\W\d]*CLASH\b\W*:\W*(.{12,})", line)
      if m:
        clash = stands_in(m[1], instruction)
        continue
      m = SCORED_LINE.match(line)
      if m:
        said = " ".join(m[1].split()).strip("*\"'\u201c\u201d ")
        continue
      m = re.match(r"\s*(?:\d{1,3}[.)]|[-*])\s+(.+)", line)
      if m and len(m.group(1).strip()) > 3:
        asks.append(" ".join(m.group(1).split())[:600])
    self.asks = asks[:ASK_MAX] if len(asks) > 1 else []
    if records:
      return  # found at the finish: the checks use the list, and the start of the conversation stays as it was
    note = ASKS_NOTE + "\n".join(f"{i}. {a}" for i, a in enumerate(self.asks, 1)) if self.asks else ""
    if stands_in(said, instruction):  # the call's sentence comes before what the patterns found
      before = getattr(self, "scored_in_system", None) or self.scored_words()
      self.scored = [said[:320]]
      if before and self.messages[0].get("content"):
        self.messages[0]["content"] = self.messages[0]["content"].replace(
            OBJECTIVE_HINT.format(quote=" / ".join(before)), OBJECTIVE_HINT.format(quote=self.scored[0]))
      await self.session.log(f"a scored quantity, as the call at the start reads the task: {self.scored[0][:200]}")
      if LIMITS_CHECK and not before:
        note += "\n\n" + OBJECTIVE_HINT.format(quote=self.scored[0]).strip()
    if clash and not solids.applies(instruction):
      self.clash_said = True
      if LIMITS_CHECK and await self.place_contact_test():
        note += "\n\n" + SOLIDS_HINT.strip()
    if not note:
      return
    head = self.messages[1]
    if isinstance(head.get("content"), str):
      head["content"] += note
    await self.session.log(f"ask list: {len(self.asks)} request(s) pinned under the instruction")

  async def delivered_text(self, cap: int) -> str:
    """The text of the files the task wrote or changed, cut to `cap` characters; "" when it cannot be read."""
    roots = [self.root()]
    if "/app/output" not in roots and self.root() != "/app/output":
      roots.append("/app/output")
    try:
      result = await self.session.exec(
          f"rm -f {DELIVERED_PATH}; python3 -c " + shlex.quote(DELIVERED_TEXT) + " " + " ".join(shlex.quote(a) for a in (
              ":".join(roots), START_MARK, SCRATCH_DIR, str(cap), DELIVERED_PATH))
          + " 2>/dev/null", self.gate_timeout(120))  # a library's warnings would come back inside the text
      if result.get("timed_out"):
        return ""
      if result.get("truncated"):  # the printed copy lost its middle
        return (await self.session.read_file(DELIVERED_PATH)).decode("utf-8", "replace")
    except taskbridge.TaskError:
      return ""
    return result.get("output", "")

  def unopened_documents(self, limit: int = REVIEW_UNOPENED) -> list[str]:
    """The workspace documents that mention the task's terms and that no tool call has named, best first."""
    scan = getattr(self, "intake", None)
    if not scan or not getattr(scan, "docs", None):
      return []
    gone = set(getattr(self, "touched", ())) | set(scan.opened)
    docs = [d for d in scan.docs
            if d["path"] not in gone and d.get("score", 0) > 0 and not d["path"].startswith(("output/", "submission/"))]
    docs.sort(key=lambda d: (not d.get("named"), -d.get("rank", 0)))
    return [f"{d['path']}" + (f": {d['title']}" if d.get("title") else "") for d in docs[:limit]]

  def review_due(self) -> bool:
    """Whether the second look may run now: once, with work done and time for the rework."""
    if not REVIEW_PASS or self.reviewed or self.tool_calls_run == 0:
      return False
    left = self.session.time_left()
    if left is None:
      return True
    return bool(self.time_total) and left >= max(REVIEW_MIN_SEC, min(REVIEW_MIN_SHARE * self.time_total, REVIEW_ENOUGH_SEC))

  def review_documents(self) -> tuple[list[str], list[str]]:
    """The project's documents for the reviewer, best first: those to show, and those only named (long standards, old issues)."""
    scan = getattr(self, "intake", None)
    docs = [d for d in getattr(scan, "docs", None) or [] if not d["path"].startswith(("output/", "outputs/", "submission/"))]
    docs.sort(key=lambda d: (not d.get("named"), -d.get("rank", 0)))
    allowed = getattr(scan, "project_allowed", lambda path: True)
    fit = lambda d: not d.get("reference") and allowed(d["path"]) and not intake.OLD_PATH.search(d["path"])
    return [d["path"] for d in docs if fit(d)][:150], [d["path"] for d in docs if not fit(d) and allowed(d["path"])]

  async def documents_text(self, paths: list[str]) -> tuple[str, list[str]]:
    """The text copies of `paths` up to REVIEW_DOCS_CHARS, and the ones that found no room."""
    if not paths or not REVIEW_DOCS_CHARS:
      return "", paths
    try:
      result = await self.session.exec("python3 -c " + shlex.quote(REVIEW_TEXT) + " " + " ".join(shlex.quote(a) for a in (
          intake.TEXT_DIR, REVIEW_DOCS_PATH, str(REVIEW_DOCS_CHARS), str(REVIEW_DOC_CHARS), json.dumps(paths))), self.gate_timeout(60))
      shown = json.loads(str(result.get("output", "")).strip().splitlines()[-1])
      text = (await self.session.read_file(REVIEW_DOCS_PATH)).decode("utf-8", "replace")
    except (taskbridge.TaskError, ValueError, IndexError, TypeError) as exc:
      await self.session.log(f"second look: the documents could not be read ({type(exc).__name__})")
      return "", paths
    return text, [p for p in paths if p not in shown]

  def review_pictures(self) -> list[dict[str, Any]]:
    """The drawings the worker looked at, as message parts: each sheet whole first, then the latest details."""
    if not REVIEW_IMAGES:
      return []
    held = {}  # the label without its size: the two parts; a later look replaces an earlier one
    for m in getattr(self, "messages", ()):
      parts = m.get("content")
      for n, part in enumerate(parts if isinstance(parts, list) else ()):
        if part.get("type") == "image_url" and n and parts[n - 1].get("type") == "text":
          label = parts[n - 1]["text"].rsplit(" (", 1)[0]
          held.pop(label, None)
          held[label] = [parts[n - 1], part]
    order = [k for k in held if ", region " not in k] + [k for k in reversed(list(held)) if ", region " in k]
    out, size = [], 0
    for label in order:
      size += len(held[label][1]["image_url"]["url"])
      if len(out) >= 2 * REVIEW_IMAGES or size > REVIEW_IMAGE_CHARS:
        break
      out += held[label]
    return out

  async def open_requirements(self) -> str:
    """The requirements of the cited documents that the register has no row for, as the file checks left them; "" when none."""
    try:
      return (await self.session.read_file(checks.OPEN_LIST)).decode("utf-8", "replace")[:REVIEW_OPEN_CHARS].strip()
    except (taskbridge.TaskError, OSError):
      return ""

  async def second_look(self, answer: str) -> str:
    """One reviewer call with no other context that tries to break the work; its doubts as a note, or "".

    It runs once, when the other checks send nothing back and enough time is left. It sees the task,
    the delivered files, the limits checker, the actions taken and the answer. With a wide window it
    also sees the text of the project's own documents, the drawings the worker looked at and the
    requirements its register leaves open. What it raises are questions for the worker to settle
    against the record, not findings.
    """
    if not self.review_due():
      return ""
    budget = min(200000, 3 * max(4000, self.compact_at() - 3000))
    instruction = task_brief(self)[:budget // 4]
    asks = "\n".join(f"{i}. {a}" for i, a in enumerate(getattr(self, "asks", []), 1))[:3000]
    done = [a for a in getattr(self, "actions", {}).values() if a.get("status") in ("ok", "unknown")]
    def _fmt_act(a: dict[str, Any], arg_cap: int = 160, res_cap: int = 200) -> str:
      st = "unknown - may NOT have committed" if a.get("status") == "unknown" else a.get("status")
      arg_s = f" args={str(a.get('args', ''))[:arg_cap]}" if a.get("args") else ""
      return f"- {a.get('tool')} ({st}){arg_s}: {str(a.get('result', ''))[:res_cap]}"
    acts = "\n".join(_fmt_act(a, 140, 180) for a in done[-30:])[:4000]
    unopened = self.unopened_documents()
    listing = "\n".join(f"- {u}" for u in unopened)[:2500]
    reply = answer[:budget // 8]
    tested = self.limits_text(budget // 8)
    spent = len(instruction) + len(asks) + len(acts) + len(listing) + len(reply) + len(tested) + 400
    records = "\n\n".join(getattr(self, "app_records", []))[:min(20000, budget // 8)]
    spent += len(records)
    files = (await self.delivered_text(max(2000, budget - spent)))[:max(2000, budget - spent)]
    if not files.strip() and not acts and not tested:
      self.reviewed = True
      await self.session.log("second look: no delivered file or action to review")
      return ""
    shown, named = self.review_documents()
    sources, no_room = await self.documents_text(shown)
    left_open = await self.open_requirements() if REVIEW_DOCS_CHARS else ""
    pictures = self.review_pictures()
    text = ""
    # should the request fail, a smaller one: no pictures, and half of the documents
    for attempt, (look, sources) in enumerate(((pictures, sources), ([], sources[:len(sources) // 2])) if pictures or sources else (([], ""),)):
      if attempt:
        left = self.session.time_left()
        if getattr(self, "_last_side_timeout", False) or (left is not None and left < 120):
          break
      system = REVIEW_PROMPT.format(
          limit=REVIEW_MAX, quote=REVIEW_QUOTE if sources or look else "", sources=REVIEW_SOURCES if sources or look else "",
          seen=(REVIEW_SEEN if sources else REVIEW_DRAWN if look else REVIEW_BLIND).format(pictures=REVIEW_PICTURES if look else ""))
      request = [
          f"TASK:\n{instruction}\n\nREQUESTS:\n{asks or '(not listed)'}\n\n"
          + (f"THE PROJECT'S DOCUMENTS (text):\n{sources}\n\nDOCUMENTS ONLY NAMED (long standards, old issues, or no room):\n"
             + ("\n".join(f"- {p}" for p in (no_room + named)[:60]) or "(none)") + "\n\n" if sources else "")
          + ("THE DRAWINGS THE WORKER LOOKED AT:" if look else "")] + look + [
          f"DELIVERED FILES:\n{files or '(none readable)'}\n\n"
          f"THE WORKER'S LIMITS CHECKER, AND WHAT IT PRINTED:\n{tested or '(none)'}\n\n"
          + (f"REQUIREMENTS OF THE CITED DOCUMENTS THAT THE WORK'S REGISTER HAS NO ROW FOR (listed by a program; many may not bind"
             f" this work):\n{left_open}\n\n" if left_open else "")
          + (f"RECORDS READ IN THE TASK'S APPLICATIONS:\n{records}\n\n" if records else "")
          + f"ACTIONS TAKEN IN THE TASK'S APPLICATIONS:\n{acts or '(none)'}\n\n"
          f"UNOPENED DOCUMENTS (no tool call has named them):\n{listing or '(none)'}\n\nFINAL ANSWER:\n{reply}"]
      parts = [{"type": "text", "text": part} if isinstance(part, str) else part for part in request]
      # the one call that judges the whole work thinks as hard as the worker
      text = await self.side_text(system, parts if look else "".join(request), effort="", who="reviewer")
      if text.strip():
        break
    self.reviewed = True  # one look, whatever it finds
    doubts, gaps = [], []
    cur_kind, cur_parts, in_item, has_basis = "", [], False, False

    def _flush_review_item() -> None:
      nonlocal cur_kind, cur_parts, in_item, has_basis
      if cur_parts:
        joined = " ".join(" ".join(cur_parts).split())
        if re.search(r"\b(?:CHECK|BASIS):", joined, re.I) and len(joined) >= 12:
          (gaps if cur_kind.startswith("MISS") else doubts).append(joined[:600])
      cur_kind, cur_parts, in_item, has_basis = "", [], False, False

    item_start = re.compile(r"^\s*(?:\d{1,2}[.)]\s*|[-*]\s*)?[*_]*([A-Za-z]{3,10})[*_]*:[*_]*\s*(.*)$")
    for line in text.splitlines():
      stripped = line.strip()
      if stripped.startswith("#"):
        _flush_review_item()
        continue
      m = item_start.match(line)
      if m:
        raw_label = m[1]
        label_up = raw_label.upper()
        body = m[2].strip()
        if label_up in ("CHECK", "BASIS", "WHY") and raw_label.isupper() and in_item:
          cur_parts.append(f"{label_up}: {body}" if body else f"{label_up}:")
          if label_up in ("CHECK", "BASIS"):
            has_basis = True
          continue
        if raw_label.isupper() and (label_up.startswith(("CONCE", "MISS")) or (label_up.startswith("CONC") and len(label_up) <= 8)):
          _flush_review_item()
          cur_kind, in_item = label_up, True
          if body:
            cur_parts.append(body)
            has_basis = bool(re.search(r"\b(?:CHECK|BASIS):", body, re.I))
          continue
        if re.search(r"\b(?:CHECK|BASIS):", body):
          _flush_review_item()
          cur_kind, cur_parts, in_item, has_basis = label_up, [body], True, True
          continue
      if in_item:
        if not stripped:
          if has_basis:
            _flush_review_item()
        elif re.match(r"^(?:NONE|DONE)\W*$", stripped, re.I):
          _flush_review_item()
        elif has_basis and not re.match(r"^\s{2,}\S", line):
          _flush_review_item()
        else:
          cur_parts.append(stripped)
      elif re.search(r"^(?:\d{1,2}[.)]\s*|[-*]\s*)?[*_]*(?:CHECK|BASIS):|(?:CONC|MISS)[A-Z]*[*_]*:.*\b(?:CHECK|BASIS):", stripped) and len(stripped) >= 12:
        cur_kind, cur_parts, in_item, has_basis = "", [re.sub(r"^\s*(?:\d{1,2}[.)]\s*|[-*]\s*)", "", stripped)], True, True
        _flush_review_item()
    _flush_review_item()
    doubts, gaps = doubts[:REVIEW_MAX], gaps[:REVIEW_MAX]
    await self.session.log(
        (f"second look: {len(doubts)} doubt(s) and {len(gaps)} gap(s) raised, {len(unopened)} unopened document(s)" if text.strip()
         else "second look: the reviewer gave no answer")
        + (f"; it saw {len(shown) - len(no_room)} document(s) in {len(sources):,} characters" if sources else "")
        + (f", {len(pictures) // 2} drawing(s)" if pictures else ""))
    if not doubts and not gaps:
      return ""
    self.review_sent = True
    self.before_review = (await self.delivered_text(KEPT_CHARS), answer) if KEPT_CHECK else ()
    read = ("the task, the project's shorter documents, your files and your answer" if sources else
            "the task, the drawings you looked at, your files and your answer" if look else
            "the task, your files and your answer, but none of the project documents,")
    note = REVIEW_HEAD.format(read=read) + "\n\n".join(
        head + "\n".join(f"- {p}" for p in points) for head, points in ((REVIEW_NOTE, doubts), (REVIEW_GAPS, gaps)) if points)
    if unopened:
      note += ("\n\nDocuments that mention the task's terms and that you have not opened (a doubt may be settled"
               " in one of them):\n" + "\n".join(f"- {u}" for u in unopened))
    return note + "\n\nThen reply with your complete final answer: it replaces the earlier one."

  async def answers_kept(self, answer: str) -> str:
    """After the rework of a review: the direct answers that it took back, as a note, or "". It asks once."""
    before, self.before_review = self.before_review, ()
    left = self.session.time_left()
    if not before or left is not None and left < REVIEW_MIN_SEC:
      return ""
    asks = "\n".join(f"{i}. {a}" for i, a in enumerate(getattr(self, "asks", []), 1)) or (self.session.instruction or "")[:20000]
    now = (await self.delivered_text(KEPT_CHARS), answer)
    if now[1] == before[1] and now[0][:KEPT_CHARS] == before[0][:KEPT_CHARS]:
      return ""  # the review changed nothing
    before, now = tuple((files, said) for files, said in zip(changed_files(before[0], now[0]), (before[1], now[1])))
    version = lambda v: f"FILES:\n{v[0][:KEPT_CHARS] or '(none readable)'}\n\nFINAL ANSWER:\n{v[1][:20000]}"
    text = await self.side_text(KEPT_PROMPT, f"REQUESTS:\n{asks}\n\n===== BEFORE =====\n{version(before)}\n\n===== AFTER =====\n{version(now)}", who="kept")
    asked = dict(enumerate(getattr(self, "asks", []), 1))
    gone = []
    for l in text.splitlines():
      m = re.match(r"\s*(?:[-*]\s*)?(\d{1,3})\s*[:.)]\s*(\S.*)", l)
      if not m:
        continue
      idx = int(m[1])
      if asked and idx not in asked:
        continue
      gone.append((f'on "{asked[idx][:160]}": ' if idx in asked else "") + " ".join(m[2].split())[:400])
    gone = gone[:8]
    await self.session.log(f"answers kept: {len(gone)} direct answer(s) lost in the rework of the review" if text.strip()
                           else "answers kept: the comparison gave no answer")
    if gone:
      self.kept_sent = True
      return KEPT_NOTE.format(items="\n".join(f"- {g}" for g in gone))
    return ""

  async def unanswered_asks(self, answer: str) -> list[str]:
    """The requests the delivered files and the answer leave unanswered, by a check with no other context."""
    asks = getattr(self, "asks", [])
    if not asks or getattr(self, "asks_checked", False):
      return []
    if getattr(self, "missing_left", ()):
      return []  # wait until required deliverables exist before spending the one-shot check
    self.asks_checked = True
    files = await self.delivered_text(COVER_CHARS)
    numbered = "\n".join(f"{i}. {a}" for i, a in enumerate(asks, 1))
    done = [a for a in getattr(self, "actions", {}).values() if a.get("status") in ("ok", "unknown")]
    acts = "\n".join(
        f"- {a.get('tool')} ({'unknown - may NOT have committed' if a.get('status') == 'unknown' else a.get('status')})"
        + (f" args={str(a.get('args', ''))[:160]}" if a.get("args") else "")
        + f": {str(a.get('result', ''))[:240]}"
        for a in done[-40:]
    )
    text = await self.side_text(COVERAGE_PROMPT, (
        f"REQUESTS:\n{numbered}\n\nSUBMITTED FILES:\n{files or '(none readable)'}\n\n"
        f"ACTIONS TAKEN IN THE TASK'S APPLICATIONS:\n{acts or '(none)'}\n\nFINAL ANSWER:\n{answer[:20000]}"), who="coverage")
    missing = []
    for line in text.splitlines():
      m = re.match(r"\s*(\d{1,3})\s*[:.)-]\s*(.+)", line)
      if m and 1 <= int(m.group(1)) <= len(asks):
        missing.append(f"request {m.group(1)} ({asks[int(m.group(1)) - 1][:120]}): {m.group(2).strip()[:200]}")
    await self.session.log(f"ask coverage: {len(missing)} of {len(asks)} request(s) not answered explicitly")
    return missing[:15]

  async def soft(self, stage: str, work: Any, default: Any = "") -> Any:
    """An optional step's result, or `default` when it crashes: a bug in it must not end the run."""
    try:
      return await work
    except taskbridge.Cancelled:
      raise
    except Exception as exc:  # pylint: disable=broad-exception-caught
      trace = "".join(traceback.format_exc().splitlines(True)[-5:])
      await self.session.log(f"stage {stage} failed: {type(exc).__name__}: {exc}\n{trace[:1500]}")
      self.event("stage_failed", stage=stage)
      return default

  async def finish_note(self, text: str) -> str:
    """The finish check: what the code finds unfinished when the model answers, or "" to accept.

    First the files and the answer (file_note), then the limits the delivered files
    must meet (limits_note). A version that passes both is saved, and where the task
    scores a quantity the work goes back for a better design (improve_note). A second
    agent then works its results out again (recheck_note). Last comes
    one reviewer call (second_look), on the version that stands, and after its rework a
    look at the answers this may have taken back (answers_kept). Each has its own rounds,
    and what one of them found does not go back again once the model answers it without
    running a tool.
    """
    left = self.session.time_left()
    if left is not None and left < FINISH_CHECK_MIN_SEC:
      return ""
    if self.tool_calls_run == 0:
      if self.start_rounds >= START_ROUNDS:
        return ""
      self.start_rounds += 1
      self.full_answer = self.session.final_message = ""  # a plan before any work is not an answer
      await self.session.log(f"finish check: an answer before any tool ran, sent back ({self.start_rounds} of {START_ROUNDS})")
      return START_NOTE
    if not getattr(self, "asks", []) and getattr(self, "app_records", []) and not getattr(self, "records_listed", False):
      self.records_listed = True
      await self.soft("list_asks", self.list_asks(records=True), None)
    # a file fault that stays (the task may allow it, or the check may be wrong) holds up none of the others
    note = (await self.soft("file_note", self.file_note(text))
            or await self.soft("limits_note", self.limits_note())
            or getattr(self, "unread_changes", str)()
            or getattr(self, "unnamed_ids", lambda _: "")(text))
    if not note:
      await self.soft("settle_version", self.settle_version(), None)  # the better of this version and the saved one goes on
      said = getattr(self.session, "final_message", "") or text
      note = (await self.soft("improve_note", self.improve_note())
              or await self.soft("recheck_note", self.recheck_note())
              or await self.soft("second_look", self.second_look(said))
              or await self.soft("answers_kept", self.answers_kept(said)))
      if note and self.put_back:
        note, self.put_back = self.put_back + "\n\n" + note, ""
      if note and self.looks_left:  # on lines that the worker has added to its checker since the last look
        note, self.looks_left = note + "\n\nWorth a look in your limits checker as well:\n- " + "\n- ".join(self.looks_left), ()
    if (not note and text and self.full_asks < FULL_ASKS and self.tool_calls_run > self.full_asked_at
        and self.answer_outdated()):
      self.full_asks, self.full_asked_at = self.full_asks + 1, self.tool_calls_run
      await self.session.log("finish check: the last reply only adds to an older answer; the complete answer is asked for")
      return FULL_ANSWER_NOTE
    if not note:
      left = len(self.last_check) + len(self.limits_left)
      await self.session.log(f"finish check: {f'{left} point(s) left open' if left else 'nothing found'} after"
                             f" {self.finish_rounds} round(s); the answer stands")
    return note

  async def file_note(self, text: str) -> str:
    """What the code finds unfinished in the files and the answer, as a note, or "" when nothing is or no round is left.

    It looks for deliverables the task names that do not exist, faults in the files the
    task created (placeholders, template blanks, unreadable files, zip members), files the
    answer names that do not exist, and checklist items still open. It has FINISH_ROUNDS
    rounds, and one more each time a note on limits, the independent check, the improvement round or the second look
    has sent the work back, so that a zip or a table the rework left out of step is still caught. A rewrite
    that took rows or figures out of the register earns one too, twice at most.
    """
    if self.finish_rounds and self.tool_calls_run == self.checked_at:
      return ""  # nothing has changed since the last note
    left = self.session.time_left()
    first = not self.finish_rounds
    items = []
    self.missing_left = missing = await self.missing_outputs()
    # a long final memo may end on what happens next: with every required file there, that is part of the answer
    if announces_work(text) and (len(text) <= 1500 or missing):
      items.append("Your reply announces work that is still to be done: do it now with your tools.")
    found = (await self.code_faults(kept=True))[:25]
    # one that has gone back twice running is the worker's choice, or a mistake of the check: it holds up nothing more
    self.faults_told = {f: self.faults_told.get(f, 0) for f in found}
    kept = [f for f in found if self.faults_told[f] >= FAULT_ROUNDS]
    self.file_faults = self.output_lines(missing) + found
    self.takebacks = min(2, self.takebacks + any(checks.LOST in f for f in self.file_faults))
    rounds = (FINISH_ROUNDS + bool(self.limits_sent) + self.recheck_sent + bool(self.review_sent)
              + bool(getattr(self, "kept_sent", False)) + self.improve_rounds + self.takebacks)
    items += [f for f in self.file_faults if f not in kept]
    claimed = await self.claimed_missing(text, missing)
    if claimed:
      items.append("Your answer names files that do not exist: " + ", ".join(claimed[:12]))
    unanswered = await self.soft("unanswered_asks", self.unanswered_asks(text), [])
    if unanswered:
      items.append("These requests of the task are not answered explicitly in your files or answer (add each,"
                   " with its number, unit and source, where it belongs; an action already taken in an application"
                   " is not to be repeated, only reported):\n  - " + "\n  - ".join(unanswered))
    still_open = self.open_todo()
    if still_open:
      items.append(f"Your checklist has {len(still_open)} item(s) not marked done: " + "; ".join(still_open[:12]))
    # a note goes back once: again only when it says something it has not said before
    notes = [n for n in self.check_notes if note_parts(n) - self.notes_sent][:5]
    if not items and self.finish_rounds >= FINISH_ROUNDS:
      notes = []  # the extra round is for faults
    used = None if left is None or not self.time_total else self.time_total - left
    early = first and not items and used is not None and used < EARLY_SHARE * self.time_total
    early = early and not (self.reviewed or self.review_due())
    self.last_check = items
    if self.finish_rounds >= rounds:
      # the rounds are used up: what is left goes to the run log, and only a clean result to the reviewer
      if items:
        await self.session.log(f"finish check: {len(items)} item(s) left after {self.finish_rounds} round(s)")
      return ""
    if not (items or notes or early):
      return ""
    self.finish_rounds += 1
    self.checked_at = self.tool_calls_run
    for n in notes:
      self.notes_sent |= note_parts(n)
    self.faults_told.update({f: self.faults_told[f] + 1 for f in found if f in items})
    await self.session.log(f"finish check {self.finish_rounds} of {rounds}: {len(items)} item(s), {len(notes)} note(s)"
                           + (f"; {len(kept)} that went back {FAULT_ROUNDS} times left out" if kept else ""))
    reread = early and (
        f"You are finishing after {int(used // 60)} minutes of about {int(self.time_total // 60)}. Before you"
        " answer again, reread the task and check each thing it asks for (each case, value, section and file)"
        " against your files, with every value taken from the documents.")
    if early and not notes:
      return reread + " Fix what is missing, then reply with your complete final answer."
    parts = ["Before you finish, the automatic checks of your work found:"]
    parts += [f"- {item}" for item in items]
    if notes:
      parts.append("Worth a look (not necessarily wrong):")
      parts += [f"- {note}" for note in notes]
    if early:
      parts.append(reread)
    parts.append(
        "Fix each one in the files now; if one is not required, say why in your answer. Then reply with your"
        " complete final answer: it replaces the earlier one.")
    return "\n".join(parts)

  def record_answer(self, text: str) -> None:
    """Keeps the model's latest answer as the final message.

    A brief follow-up to a full answer (the reply to a finish check, say) is added
    to that answer rather than replacing it.
    """
    full = self.full_answer
    if full and len(text) < 600 and len(text) * 3 < len(full):
      if self.addenda_to != full:
        self.addenda_to, self.addenda = full, []
      if text not in self.addenda:
        self.addenda.append(text)
      self.session.final_message = "\n\n".join([full.rstrip()] + self.addenda)
    else:
      if len(full) >= 600 and len(text) >= 600 and text != full and self.tool_calls_run > self.full_at and not getattr(self, "before_review", ()) and not getattr(self, "rewrite_compared", False):
        self.rewrite_compared = True
        self.before_review = ("", full)  # a rewrite after more work: compared once for answers it took back
      self.addenda_to, self.addenda = "", []
      self.full_answer = self.session.final_message = text
      self.full_at = self.tool_calls_run

  def answer_outdated(self) -> bool:
    """Whether the final message is an older full answer with a short addition, and the work went on in between."""
    return bool(self.full_answer) and self.session.final_message != self.full_answer and self.tool_calls_run > self.full_at

  async def fallback_answer(self) -> str:
    """Returns a closing message made by code, for a run that ends with no words.

    It names the files the task asked for as the code finds them. Where one is
    missing, the model's last notes follow, marked as not checked: they may hold
    an answer that reached no file.
    """
    try:
      missing = set(await self.missing_outputs())
    except taskbridge.TaskError:
      return ""
    unknown = bool(getattr(self, "output_check_unknown", ""))
    done = [] if unknown else [p for p in self.required_outputs() if p not in missing]
    notes = self.own_notes if missing or not done else ""
    if not done and not notes:
      written = await self.list_written()
      return "Work ended without an answer. Files written: " + written + "." if written else ""
    await self.session.log("the run ended with no answer text; the closing message lists the files"
                           + (" and gives the last notes" if notes else ""))
    return (("Work ended. Files written: " + ", ".join(done) + "." if done else "The work stopped before it was finished.")
            + (f" Not found: {', '.join(sorted(missing))}." if missing else "")
            + ("\n\nNotes made during the work, not checked:\n" + notes if notes else ""))

  async def list_written(self) -> str:
    """The files this run wrote in the task folder, with their sizes; "" when none or it cannot be read."""
    command = (f"cd {shlex.quote(self.root())} && find . -type f -newer {shlex.quote(START_MARK)} -not -path '*/.*'"
               " | head -20 | while read -r f; do echo \"${f#./} ($(wc -c < \"$f\" | tr -d ' ') bytes)\"; done")
    try:
      ran = await self.session.exec(command, 30)
    except taskbridge.TaskError:
      return ""
    return ", ".join(l for l in str(ran.get("output", "")).splitlines() if l.endswith(" bytes)")) if not ran.get("exit_code") else ""

  async def leave(self, text: str) -> str:
    """The one way out of the loop: the answer is settled and the status logged.

    The final message is the model's own answer. What the checks still found, and
    why the run stopped early, go to the run log, not into the graded message.
    """
    await self.flush_events(True)
    try:
      if await self.last_version(text):
        text = self.session.final_message
      if not visible(text):
        text = await self.fallback_answer()
    except (taskbridge.TaskError, taskbridge.Cancelled):
      pass
    status = list(getattr(self, "last_check", [])) + list(self.limits_left)
    if getattr(self, "vision_unavailable", False):
      status.append("The model endpoint took no images"
                    + (": unviewed " + ", ".join(self.vision_unknown_paths[:12]) if getattr(self, "vision_unknown_paths", []) else ""))
    if getattr(self, "termination_reason", ""):
      status.append("Completion could not be confirmed: " + str(self.termination_reason)[:180])
    self.final_status = status
    try:
      if status:
        await self.session.log(FINAL_STATUS_LOG + "\n".join(status))
    except (taskbridge.TaskError, taskbridge.Cancelled):
      pass
    self.session.final_message = text
    await self.flush_events(True)
    return text
