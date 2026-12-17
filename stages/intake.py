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

"""Reads the task files before any model call, and tracks which documents were read."""

from __future__ import annotations

import intake
import posixpath
import re
import shlex
import taskbridge
from typing import Any
from config import INTAKE_IMAGES, KEY_DOCS, INTAKE_RICH, INTAKE, PIN_SHARE, PREFLIGHT_NAMED, UNREAD_CHARS, UNREAD_CYCLE, UNREAD_PAGING
from config import CONTENT_CHECKS, INVENTORY_CHARS, INVENTORY_FULL, RANK_NORM, RANK_NORM_CHARS, REFERENCE_CHARS, REFERENCE_DOCS, REFERENCE_FOLDERS
from core.util import named_outputs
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
    dirs[:] = sorted(d for d in dirs if d not in {".git", "node_modules", "__pycache__", ".venv"}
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


class Intake:
  """Reads the task files before any model call, and tracks which documents were read."""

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

  def audit_unread(self) -> str:
    """The key project documents not yet read, for the completion audit, or "".

    Reference documents (standards, codes, long regulations) are not listed: they
    are searched, not read whole. A short document is shown whole and counts as
    read; a longer one is shown by its matching passages and its opening.
    """
    if not self.intake:
      return ""
    unread = self.intake.unread()
    if not unread:
      return ""
    lines, size = [], 0
    for i, doc in enumerate(unread):
      chars = int(doc.get("chars") or 0)
      if intake.IMAGE_EXT.search(doc["path"]):
        head = f"- {doc['path']} (a picture: look at it with view_image)"
      else:
        head = f"- {doc['path']} ({chars:,} characters of text; full text at {self.intake.text_path(doc)})"
      passage = str(doc.get("passage") or "").strip()
      line = head + (", matching lines:\n" + passage[:700] if passage else "")
      if i >= 8 or (lines and size + len(line) > 6000):
        lines.append(f"- and {len(unread) - i} more: " + ", ".join(d["path"] for d in unread[i:i + 12]))
        break
      lines.append(line)
      size += len(line)
    return (
        "Key project documents you have not read yet (the task's terms point to them; read each that bears on a"
        " deliverable, or search it for what you need, and correct anything it changes):\n"
        + "\n".join(lines)
    )

  async def audit_unread_excerpt(self) -> str:
    """The whole text of the first unread key project document when it is short, else ""."""
    if not self.intake:
      return ""
    unread = self.intake.unread()
    if not unread:
      return ""
    doc = unread[0]
    try:
      full = (await self.session.read_file(self.intake.text_path(doc))).decode("utf-8", "replace")
    except taskbridge.TaskError:
      return ""
    if len(full) > 6000 or doc.get("cut"):
      return ""  # a long one is shown by its matching lines above: its opening is mostly title and contents
    self.intake.inspected.add(doc["path"])
    self.intake.opened.add(doc["path"])
    return f"\n\nThe whole text of {doc['path']}:\n{full}"

  async def unread_note(self) -> str:
    """Injects concrete source evidence, escalating when requests stall.

    Code reading a file is not model coverage: only the text actually inserted
    below counts. Large excerpts remain explicitly partial and retrievable.
    """
    unread = self.intake.unread()
    count = len(unread)
    stalled = count >= getattr(self, "last_unread_count", count + 1)
    self.last_unread_count = count
    shown_images, unviewed_images = [], []
    if INTAKE_IMAGES:
      for doc in [d for d in unread if intake.IMAGE_EXT.search(d["path"])][:3]:
        try:
          result = await self.view_image(doc["path"])
          failed = str(result).startswith("error")
        except (taskbridge.TaskError, ValueError, TypeError):
          failed = True
        # a picture that cannot be shown is not asked for again and again: it is named once, as not viewed
        self.intake.opened.add(doc["path"])
        if failed:
          unviewed_images.append(doc["path"])
          self.vision_unknown_paths = list(dict.fromkeys(getattr(self, "vision_unknown_paths", []) + [doc["path"]]))
        else:
          shown_images.append(doc["path"])
      if shown_images:
        await self.session.log(f"unread documents: showed {len(shown_images)} image(s) itself")
        unread = self.intake.unread()
    cannot = (
        "These source images could not be viewed, so say in your summary that anything they show is unchecked, and do not state"
        " their details as verified: " + ", ".join(unviewed_images) + ". "
    ) if unviewed_images else ""
    if not unread and not shown_images:
      return cannot + "Every remaining source has been handled. Answer again with a summary that is complete in itself."
    if not unread:
      return cannot + (
          "These source images are shown next: " + ", ".join(shown_images)
          + ". Compare their dimensions, callouts and conditions with the deliverables,"
          " correct anything they change, then give a complete summary."
      )
    if UNREAD_CYCLE:
      unread = [d for d in unread if d["path"] not in self.shown_unread] + [
          d for d in unread if d["path"] in self.shown_unread]
    doc = unread[0]
    self.shown_unread.add(doc["path"])
    limit = min(20_000, UNREAD_CHARS * (4 if stalled else 1))
    excerpt = ""
    try:
      data = await self.session.read_file(self.intake.text_path(doc))
      full = data.decode("utf-8", "replace")
      offsets = self.__dict__.setdefault("unread_offsets", {})
      start = offsets.get(doc["path"], 0) if UNREAD_PAGING else 0
      excerpt = full[start:start + limit]
      offsets[doc["path"]] = start + limit
      self.intake.inspected.add(doc["path"])
      if start + limit >= len(full) and not doc.get("cut"):
        self.intake.opened.add(doc["path"])
      else:
        excerpt += (
            f"\n[Characters {start + 1} to {min(start + limit, len(full))} of {len(full)}; the next part comes with the next"
            " reminder, or read/search the rest at " + self.intake.text_path(doc) + "]"
        )
    except taskbridge.TaskError:
      # Character quotas are not byte quotas: a Unicode extraction can exceed
      # the protocol's whole-file read limit. Page it inside the task instead.
      try:
        ranged = await self.read_range(self.intake.text_path(doc), 1, 160)
      except (taskbridge.TaskError, ValueError, TypeError):
        ranged = None
      excerpt = ((ranged[:limit] + "\n[Partial line-range excerpt; inspect the remainder.]")
                 if ranged else "Text could not be retrieved; inspect the original or its rendered pages.")
    await self.session.log(f"unread documents: {count}, round {self.unread_rounds}, stalled={stalled}, excerpt_chars={len(excerpt)}")
    return cannot + (
        ("The last source-reading round made no coverage progress. Resolve this source before another completion claim.\n" if stalled else "Check these remaining potentially relevant sources.\n")
        + "\n".join(f"- {d['path']}" for d in unread)
        + f"\n\nSource evidence from {doc['path']}:\n{excerpt}\n\n"
        + f"Matching passages elsewhere in that source:\n{doc.get('passage', '')}\n\n"
        + "Determine whether this evidence changes a required conclusion or hard constraint."
        " Check it against the actual deliverables, fix any contradiction, and then answer again."
        " A partial excerpt or unread drawing cannot support a claim that evidence is absent."
    )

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
          f"python3 - {shlex.quote(task_dir)} {INVENTORY_CHARS} <<'PLE_INVENTORY'\n{INVENTORY_SCRIPT}\nPLE_INVENTORY"
          if INVENTORY_FULL else f"find {shlex.quote(task_dir)} -maxdepth 2 -type f | sort", 30
      )
    except taskbridge.TaskError as exc:
      await self.session.log(f"preflight skipped: {exc}")
      return
    byte_header = re.match(r"^\d+ bytes\n", task_text)
    body = task_text[byte_header.end():] if byte_header else task_text
    if not task_text.startswith("error"):
      self.__dict__.setdefault("preflight_shown", set()).add(task_file)
    flat = lambda t: " ".join(t.split())
    if body.strip() and flat(body) in flat(instruction):  # the same text, whatever its spacing
      task_note = f"Read {task_file} before model work; its text is already included above."
    else:
      task_note = f"Read {task_file} before model work. Contents:\n{body[:24_000]}"
      if len(body) > 24_000:
        task_note += "\n[task.md truncated in preflight]"
        self.preflight_shown.discard(task_file)
    inventory = listing.get("output", "") if isinstance(listing, dict) else str(listing)
    if INVENTORY_FULL and (listing.get("exit_code", 0) != 0 or not inventory.strip()):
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
            f"{inventory[:INVENTORY_CHARS if INVENTORY_FULL else 12_000]}"
        ),
    })
    if len(self.messages[-1]["content"]) // 4 <= self.compact_at() // 4 and self.can_pin(
        sum(len(str(m["content"])) for m in self.messages[: len(self.messages)]) if PIN_SHARE else 0
    ):
      self.pinned = len(self.messages)
    await self.session.log(f"preflight read {task_file}; inventoried task files")

  async def preflight_named(self) -> None:
    """Reads the small text files the instruction names and shows them first.

    Any file named in backticks that exists in the workspace is read, up to
    three, except those the task asks to be written. The text also feeds the
    scan, so its terms count when documents are ranked.
    """
    if not PREFLIGHT_NAMED:
      return
    instruction = self.session.instruction
    writes = {posixpath.basename(p) for p in named_outputs(instruction)}
    if CONTENT_CHECKS:
      # the files a zip is to hold are written, not read
      writes |= {posixpath.basename(m.rstrip("/")) for spec in checks.archive_specs(instruction) for m in spec["members"]}
    found, seen, candidates = [], set(), []
    if READ_FIRST.search(instruction):
      seen.add(posixpath.join(self.root(), "task.md"))  # read already
    for name in re.findall(r"`([\w./-]+\.(?:md|txt|json|csv|yaml|yml|toml|rst))`", instruction):
      path = posixpath.normpath(
          name if name.startswith("/") else posixpath.join(self.root(), name)
      )
      if path in seen or posixpath.basename(path) in writes:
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
        sum(len(str(m["content"])) for m in self.messages[: len(self.messages)]) if PIN_SHARE else 0
    ):
      self.pinned = len(self.messages)
    await self.session.log(f"preflight read {len(found)} named file(s)")

  def named_inputs(self) -> list[str]:
    """The file names the instruction mentions, less the files it asks to be written."""
    instruction = self.session.instruction
    writes = {posixpath.basename(p).lower() for p in named_outputs(instruction)}
    if CONTENT_CHECKS:
      writes |= {posixpath.basename(m.rstrip("/")).lower() for spec in checks.archive_specs(instruction) for m in spec["members"]}
    names = re.findall(r"(?<![\w/.-])((?:[\w.-]+/)*[\w.-]*[A-Za-z][\w.-]*\.(?:pdf|docx?|xlsx?|xlsm|csv|md|txt|json|ya?ml|dxf|dwg|ifc|png|jpe?g|tiff?|pptx?))\b",
                       instruction, re.I)
    return [n for n in dict.fromkeys(names) if posixpath.basename(n).lower() not in writes][:60]

  async def scan_workspace(self) -> None:
    """Reads every document in code and tells the model what is there."""
    if not INTAKE:
      return
    try:
      await self.session.exec(
          intake.command(
              self.root(),
              self.session.instruction + "\n" + self.named_text,
              INTAKE_RICH,
          ), 300
      )
      data = await self.session.read_file(intake.INDEX_PATH)
      self.intake = intake.Intake(
          data.decode("utf-8", "replace"), KEY_DOCS, RANK_NORM_CHARS if RANK_NORM else 0,
          (REFERENCE_CHARS, REFERENCE_FOLDERS) if REFERENCE_DOCS else None,
          self.named_inputs() if RANK_NORM else ())
      if INTAKE_IMAGES:
        self.intake.add_images(self.session.instruction)
      self.intake.root = self.root()
      self.credit_preflight()
    except (taskbridge.TaskError, ValueError, KeyError, IndexError) as exc:
      await self.session.log(f"workspace scan skipped: {str(exc)[:300]}")
      return
    self.messages.append({"role": "user", "content": self.intake.note()})
    if len(self.messages[-1]["content"]) // 4 <= self.compact_at() // 4 and self.can_pin(
        sum(len(str(m["content"])) for m in self.messages[: len(self.messages)]) if PIN_SHARE else 0
    ):
      self.pinned = len(self.messages)
    await self.session.log(
        f"workspace scan: {len(self.intake.docs)} documents,"
        f" {len(self.intake.key)} mention the task's terms"
    )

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
