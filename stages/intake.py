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

"""Reads the task files before the first model call and tells the model what is there."""

from __future__ import annotations

import clauses
import intake
import fnmatch
import json
import posixpath
import re
import shlex
import taskbridge
from typing import Any
from config import BASIS_FIRST, BASIS_NOTE, INVENTORY_CHARS, KEY_DOCS, NOTE_CHARS, RANK_NORM_CHARS, REFERENCE_CHARS, REFERENCE_FOLDERS
from core.util import named_outputs, task_brief
import checks

# how an instruction names the folder the task works in
TASK_FOLDER = (
    re.compile(r"\b(?:you\s+are|you're)\s+working\s+in\s+(?:the\s+(?:folder|directory)\s+)?[`'\"]?(/[^`'\"\s]+)", re.I),
    re.compile(r"\b(?:your|the)\s+(?:working|task|project)\s+(?:directory|folder)\s+is\s+[`'\"]?(/[^`'\"\s]+)", re.I),
)
READ_FIRST = re.compile(r"read\s+[`']?task\.md[`']?\s+there first", re.I)

# Lists every file under a folder, grouped by subfolder, leaving out output/ and
# the harness's own files; argv: the folder, the most characters to print.
INVENTORY_SCRIPT = r'''
import os, sys
root, limit = sys.argv[1], int(sys.argv[2])
groups, total = {}, 0
for folder, dirs, files in os.walk(root):
    rel = os.path.relpath(folder, root)
    dirs[:] = sorted(d for d in dirs if d not in {".git", "node_modules", "__pycache__", ".venv", "venv"}
                     and not (rel == "." and d in {"output", "outputs"}))
    for name in sorted(files):
        groups.setdefault("" if rel == "." else rel + "/", []).append(name)
        total += 1
lines = [f"{total} files under {root} (output/ left out):"]
for folder in sorted(groups):
    lines.append(f"{folder or './'} ({len(groups[folder])}): " + " | ".join(groups[folder]))
text = "\n".join(lines)
if len(text) > limit:
    short = [lines[0]] + [f"{folder or './'}: {len(groups[folder])} file{'s' * (len(groups[folder]) != 1)}" for folder in sorted(groups)]
    keep, size = [], 0
    for line in lines[1:]:
        if size + len(line) > limit // 2:
            break
        keep.append(line)
        size += len(line) + 1
    text = "\n".join(short)[: limit // 2] + "\n\nThe first folders in full:\n" + "\n".join(keep) + "\n[list them with find for the rest]"
print(text)
'''


NO_COPIES_NOTE = ("Harness note: the workspace could not be scanned ({why}), so the text copies of its documents in {folder} are"
                  " missing or incomplete. List the files and read the documents with your own tools.")


class Intake:
  """Reads the task files before the first model call and tells the model what is there."""

  async def find_task_root(self) -> None:
    """Sets the task folder from the instruction, when it names one that exists.

    A task folder inside the evaluator's working directory ("You are working in
    `/filesystem/<task>`", or the folder whose task.md the instruction says to
    read first) is where the task's documents and its output/ live. Nothing is
    set when the instruction names no folder, the folder does not exist, or it
    is the working directory itself.
    """
    instruction = self.session.instruction
    candidates = [m.group(1) for pattern in TASK_FOLDER for m in [pattern.search(instruction)] if m]
    hint = READ_FIRST.search(instruction)
    if hint:
      candidates += re.findall(r"`(/[^`]+)`", instruction[:hint.start()])[-1:]
    for candidate in candidates:
      folder = posixpath.normpath(candidate.rstrip(".,;:)/") or "/")
      if folder == posixpath.normpath(self.session.workdir):
        return
      try:
        result = await self.session.exec(f"test -d {shlex.quote(folder)} && echo PLE_DIR_OK", 30)
      except taskbridge.TaskError:
        continue
      if "PLE_DIR_OK" in str(result.get("output", "")):
        self.task_root = folder
        await self.session.log(f"task folder: {folder} (the working directory is {self.session.workdir})")
        return

  def credit_preflight(self) -> None:
    """Counts the files the preflight showed in full as read, so no check asks for them again."""
    shown = getattr(self, "preflight_shown", set())
    if not self.intake:
      return
    if shown:
      root = self.intake.root.rstrip("/")
      for doc in self.intake.docs:
        if posixpath.join(root, doc["path"]) in shown or doc["path"] in shown:
          self.intake.opened.add(doc["path"])
    self.preflight_opened = set(self.intake.opened)  # what the model has not itself read

  async def preflight_task_files(self) -> None:
    """Reads explicitly named task instructions and inventories the folder.

    Tasks that explicitly require reading `task.md` before work are handled
    through the evaluator protocol before the model is asked to act.
    """
    instruction = self.session.instruction
    hint = READ_FIRST.search(instruction)
    if not hint:
      return
    candidates = re.findall(r"`(/[^`]+)`", instruction[:hint.start()])
    task_dir = candidates[-1].rstrip("/") if candidates else self.root()
    if getattr(self, "task_root", ""):
      task_dir = self.task_root  # the folder find_task_root confirmed exists
    try:
      if posixpath.commonpath([self.session.workdir, task_dir]) != self.session.workdir:
        return
    except ValueError:
      return
    task_file = posixpath.join(task_dir, "task.md")
    try:
      task_text = await self.read_file(task_file)
      listing = await self.session.exec(
          f"python3 - {shlex.quote(task_dir)} {INVENTORY_CHARS} <<'PLE_INVENTORY'\n{INVENTORY_SCRIPT}\nPLE_INVENTORY", 30
      )
    except taskbridge.TaskError as exc:
      await self.session.log(f"preflight skipped: {exc}")
      return
    body = task_text
    if not task_text.startswith("error"):
      self.__dict__.setdefault("preflight_shown", set()).add(task_file)
      self.brief_text = getattr(self, "brief_text", "") + "\n" + body[:24_000]
    flat = lambda t: " ".join(t.split())
    if body.strip() and flat(body) in flat(instruction):  # the same text, whatever its spacing
      task_note = f"Read {task_file} before model work; its text is already included above."
    else:
      task_note = f"Read {task_file} before model work. Contents:\n{body[:24_000]}"
      if len(body) > 24_000:
        task_note += "\n[task.md truncated in preflight]"
        self.preflight_shown.discard(task_file)
    inventory = listing.get("output", "") if isinstance(listing, dict) else str(listing)
    if listing.get("exit_code", 0) != 0 or not inventory.strip():
      # no python3 in the container: the plain listing
      try:
        listing = await self.session.exec(f"find {shlex.quote(task_dir)} -type f -not -path '*/output/*' | sort | head -400", 30)
        inventory = listing.get("output", "")
      except taskbridge.TaskError:
        inventory = ""
    self.messages.append({
        "role": "user",
        "content": (
            "Harness preflight completed before any model edits.\n"
            f"{task_note}\n\nTask files (inspect governing sources before writing):\n"
            f"{inventory[:INVENTORY_CHARS]}"
        ),
    })
    if len(self.messages[-1]["content"]) // 4 <= self.compact_at() // 4 and self.can_pin(
        sum(len(str(m["content"])) for m in self.messages)
    ):
      self.pinned = len(self.messages)
    await self.session.log(f"preflight read {task_file}; inventoried task files")

  def _write_filters(self, instruction: str) -> tuple[set[str], set[str]]:
    """Returns (explicit_paths, bare_basenames) that the instruction asks to be written."""
    targets = list(named_outputs(instruction)) + [
        m.rstrip("/") for spec in checks.archive_specs(instruction) for m in spec["members"]
    ]
    write_paths = {posixpath.normpath(p).lstrip("./").lower() for p in targets if "/" in p}
    write_bases = {posixpath.basename(p).lower() for p in targets if "/" not in p}
    return write_paths, write_bases

  def _is_write_target(self, path: str, write_paths: set[str], write_bases: set[str]) -> bool:
    """Matches explicit write paths by path (not basename) and bare names without hiding input/ files."""
    norm = posixpath.normpath(path).lstrip("./").lower()
    root = posixpath.normpath(self.root()).lstrip("./").lower()
    rel = norm[len(root):].lstrip("/") if root and norm.startswith(root + "/") else norm
    if rel in write_paths or any(rel.endswith("/" + wp) for wp in write_paths):
      return True
    base = posixpath.basename(rel)
    return base in write_bases and not re.search(r"(^|/)(?:input|templates?)/", rel)

  async def preflight_named(self) -> None:
    """Reads the small text files the instruction names and shows them first.

    Any file named in backticks that exists in the workspace is read, up to
    three, except those the task asks to be written. The text also feeds the
    scan, so its terms count when documents are ranked.
    """
    instruction = self.session.instruction
    write_paths, write_bases = self._write_filters(instruction)
    found, seen, candidates = [], set(), []
    if READ_FIRST.search(instruction):
      seen.add(posixpath.join(self.root(), "task.md"))  # read already
    for name in re.findall(r"`([\w./-]+\.(?:md|txt|json|csv|yaml|yml|toml|rst))`", instruction):
      path = posixpath.normpath(
          name if name.startswith("/") else posixpath.join(self.root(), name)
      )
      if path in seen or self._is_write_target(path, write_paths, write_bases):
        continue
      seen.add(path)
      try:
        if posixpath.commonpath([self.session.workdir, path]) != self.session.workdir:
          continue
      except ValueError:
        continue
      candidates.append(path)
    if not candidates:
      return
    try:
      listed = await self.session.exec(
          "for p in " + " ".join(shlex.quote(p) for p in candidates[:20])
          + '; do [ -f "$p" ] && printf "%s\\n" "$p"; done; true', 30)
      present = set(str(listed.get("output", "")).splitlines())
    except taskbridge.TaskError:
      present = set(candidates)
    for path in candidates[:20]:
      if path not in present:
        continue  # not a file here (often a name the task means as an output)
      try:
        text = await self.read_file(path)
      except taskbridge.TaskError:
        continue
      if text.startswith("error"):
        continue
      body = re.sub(r"^\d+ bytes\n", "", text)
      found.append((path, body[:12_000]))
      if re.search(r"(?i)(?:^|/)(?:task|readme|instructions?)\b[^/]*$", path):
        self.brief_text = getattr(self, "brief_text", "") + "\n" + body[:12_000]
      if len(body) <= 12_000 and "[clipped" not in body and not body.startswith("[lines "):
        self.__dict__.setdefault("preflight_shown", set()).add(path)
      if len(found) == 3:
        break
    if not found:
      return
    self.named_text = "\n".join(t for _, t in found)
    self.messages.append({
        "role": "user",
        "content": "Files the task names, read before you start:\n"
        + "\n".join(f"\n### {p}\n{t}" for p, t in found),
    })
    if len(self.messages[-1]["content"]) // 4 <= self.compact_at() // 4 and self.can_pin(
        sum(len(str(m["content"])) for m in self.messages)
    ):
      self.pinned = len(self.messages)
    await self.session.log(f"preflight read {len(found)} named file(s)")

  def named_inputs(self) -> list[str]:
    """The file names the task mentions, in its instruction and its brief files, less those it asks to be written."""
    instruction = task_brief(self)
    write_paths, write_bases = self._write_filters(instruction)
    names = re.findall(
        r"(?<![\w/.-])((?:[\w.-]+/)*[\w.-]*[A-Za-z][\w.-]*\.(?:pdf|docx?|xlsx?|xlsm|csv|tsv|md|txt|json|ya?ml|"
        r"dxf|dwg|ifc|png|jpe?g|tiff?|pptx?|eml|msg|mbox|rtf|odt|ods|odp|step|stp|stl|obj|ply|fcstd|svg|xml|"
        r"html?|zip|tar|gz|sqlite|gpkg))\b",
        instruction, re.I)
    return [n for n in dict.fromkeys(names) if not self._is_write_target(n, write_paths, write_bases)][:60]

  async def scan_workspace(self) -> None:
    """Reads every document in code and tells the model what is there."""
    why, ran, used_plain = "", {}, False
    self.cutoff_date = intake.cutoff_date(task_brief(self))
    named = self.named_inputs()
    for plain in (False, True):  # a file that brings the reader down gets a second, plainer pass
      try:
        ran = await self.session.exec(
            intake.command(self.root(), "\n".join(dict.fromkeys((task_brief(self), self.named_text))), plain,
                           cutoff=self.cutoff_date, named=named), 300)
        data = await self.session.read_file(intake.INDEX_PATH)
        self.intake = intake.Intake(
            data.decode("utf-8", "replace"), KEY_DOCS, RANK_NORM_CHARS,
            (REFERENCE_CHARS, REFERENCE_FOLDERS), named, plain=plain, cutoff=self.cutoff_date)
        used_plain = plain
        break
      except (taskbridge.TaskError, ValueError, KeyError, IndexError) as exc:
        why = " ".join(str(ran.get("output", "")).split())[-200:] if isinstance(exc, taskbridge.TaskError) and ran else ""
        why = why or str(exc)[:200]
        await self.session.log(f"workspace scan {'skipped' if plain else 'failed, trying a plainer one'}: {why}")
    else:
      try:
        listed = [json.loads(l) for l in (await self.session.read_file(intake.INDEX_PART)).decode().splitlines()]
        listed = list(dict.fromkeys(x for x in listed if isinstance(x, str)))
      except (taskbridge.TaskError, ValueError, OSError):
        listed = []
      there = "\nFiles the scan reached before it stopped: " + ", ".join(listed[:200]) if listed else ""
      self.messages.append({"role": "user", "content": NO_COPIES_NOTE.format(why=why, folder=intake.TEXT_DIR) + there})
      return
    self.intake.plain = used_plain
    self.intake.add_images(task_brief(self))
    self.intake.root = self.root()
    self.credit_preflight()
    self.messages.append({"role": "user", "content": self.intake.note(NOTE_CHARS) + await self.list_clauses()})
    if len(self.messages[-1]["content"]) // 4 <= self.compact_at() // 4 and self.can_pin(
        sum(len(str(m["content"])) for m in self.messages)
    ):
      self.pinned = len(self.messages)
    await self.session.log(
        f"workspace scan{' (plain fallback)' if used_plain else ''}: {len(self.intake.docs)} documents,"
        f" {len(self.intake.key)} mention the task's terms"
    )

  async def list_clauses(self) -> str:
    """Lists the clauses that set a requirement, when the task wants a register of them; the note on it, or ""."""
    instruction = self.session.instruction or ""
    if not clauses.applies(instruction + "\n" + getattr(self, "brief_text", "")):
      return ""
    left_out = [d["path"] for d in self.intake.docs if not self.intake.project_allowed(d["path"])]
    try:
      result = await self.session.exec(clauses.command(intake.TEXT_DIR, left_out, task_brief(self)), 300)
      counts = json.loads(str(result.get("output", "")).strip().splitlines()[-1])
      note = clauses.note(counts, BASIS_NOTE if BASIS_FIRST else "")
    except (taskbridge.TaskError, ValueError, IndexError, AttributeError, TypeError) as exc:
      await self.session.log(f"requirements list skipped: {type(exc).__name__}: {str(exc)[:200]}")
      return ""
    await self.session.log("requirements list: " + ", ".join(f"{n} {k}" for k, n in counts.items()))
    self.clauses_listed = bool(note)
    return note

  def note_touched(self, args: Any) -> None:
    """Records the workspace documents that a tool call names, by path or by file name.

    A pattern (Standards/DPS-07*) names what it fits, when it holds a part of the name. A search
    over a whole folder names none of them, so it does not count as opening them. Pure metadata
    shell calls (`ls`, `stat`, `wc`) do not count as reading a document.
    """
    if not self.intake or not getattr(self.intake, "docs", None):
      return
    if isinstance(args, dict) and isinstance(args.get("command"), str) and not args.get("path"):
      cmd = args["command"].strip()
      segs = [s.strip() for s in re.split(r"(?:&&|\|\||;|\|)", cmd) if s.strip()]
      meta = {"ls", "stat", "wc", "du", "file", "cd", "test", "[", "true", "pwd"}
      if segs and all((re.sub(r"^(?:\w+=\S+\s+)*", "", s).split()[:1] or [""])[0] in meta for s in segs):
        return
    if isinstance(args, dict):  # what is written into a file opens nothing
      args = {k: v for k, v in args.items() if k not in ("content", "old_text", "new_text")}
    try:
      low = (args if isinstance(args, str) else json.dumps(args, ensure_ascii=False))[:20_000].lower()
    except (TypeError, ValueError):
      return
    # whole tokens first, then the ones with a wildcard: searching for the wildcard inside them is quadratic
    patterns = [p for p in re.findall(r"[\w.*?\[\]-]+", low)
                if ("*" in p or "?" in p) and len(re.sub(r"\.[a-z0-9]{1,5}(?=\.|$)|[^a-z0-9]", "", p)) > 3]
    for doc in self.intake.docs:
      if doc["path"] in self.touched:
        continue
      names = [posixpath.basename(p).lower() for p in [doc["path"]] + list(doc.get("copies", []))]
      if any(n and (
          re.search(r"(?<![\w.-])" + re.escape(n) + r"(?:\.txt)?(?![\w.-])", low)
          or any(fnmatch.fnmatchcase(n, p) or fnmatch.fnmatchcase(n + ".txt", p) for p in patterns)
      ) for n in names):
        self.touched.add(doc["path"])

  def note_shown(self, result: str) -> None:
    """Records the documents that a tool result has shown from their first line to the line that bears most on the task."""
    docs = [d for d in getattr(self.intake, "docs", None) or [] if d["path"] not in self.touched and d.get("snippet")]
    if docs and len(result) > 200:
      flat = " ".join(result.split())
      self.touched |= {d["path"] for d in docs if len(d["title"]) > 11 and d["title"] in flat and d["snippet"] in flat}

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
