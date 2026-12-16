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
from core.util import named_outputs


class Intake:
  """Reads the task files before any model call, and tracks which documents were read."""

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
    found, seen = [], set()
    if re.search(r"read\s+[`']?task\.md[`']?\s+there first", instruction, re.I):
      seen.add(posixpath.join(self.session.workdir, "task.md"))  # read already
    for name in re.findall(r"`([\w./-]+\.(?:md|txt|json|csv|yaml|yml|toml|rst))`", instruction):
      path = posixpath.normpath(
          name if name.startswith("/") else posixpath.join(self.session.workdir, name)
      )
      if path in seen or posixpath.basename(path) in writes:
        continue
      seen.add(path)
      try:
        if posixpath.commonpath([self.session.workdir, path]) != self.session.workdir:
          continue
      except ValueError:
        continue
      try:
        text = await self.read_file(path)
      except taskbridge.TaskError:
        continue
      if text.startswith("error"):
        continue
      found.append((path, re.sub(r"^\d+ bytes\n", "", text)[:12_000]))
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

  async def scan_workspace(self) -> None:
    """Reads every document in code and tells the model what is there."""
    if not INTAKE:
      return
    try:
      await self.session.exec(
          intake.command(
              self.session.workdir,
              self.session.instruction + "\n" + self.named_text,
              INTAKE_RICH,
          ), 300
      )
      data = await self.session.read_file(intake.INDEX_PATH)
      self.intake = intake.Intake(data.decode("utf-8", "replace"), KEY_DOCS)
      if INTAKE_IMAGES:
        self.intake.add_images(self.session.instruction)
      self.intake.root = self.session.workdir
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
