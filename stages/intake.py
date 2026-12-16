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
from config import INTAKE_IMAGES, KEY_DOCS, INTAKE_RICH, INTAKE, PIN_SHARE, PREFLIGHT_NAMED
from core.util import named_outputs


class Intake:
  """Reads the task files before any model call, and tracks which documents were read."""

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
