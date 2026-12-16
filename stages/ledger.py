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

"""The requirement ledger and its check against the source files."""

from __future__ import annotations

import json
import shlex
import taskbridge
from typing import Any
from config import SOURCE_TYPED, LEDGER_EVIDENCE, LEDGER_FIELDS, LEDGER_NOTE_CHARS, LEDGER_PATH, SOURCE_AUTHORITY, SOURCE_CHECK, SOURCE_PAGES
from intake import TEXT_DIR
from core.tools import tool
from core.util import clip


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


class Ledger:
  """The requirement ledger and its check against the source files."""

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
          f"cd /tmp && python3 -c {shlex.quote(SOURCE_CHECK)} {asked}"
          f" {shlex.quote(self.session.workdir)} {'1' if SOURCE_PAGES else '0'}"
          f" {shlex.quote(TEXT_DIR)} {'1' if SOURCE_AUTHORITY else '0'} {'1' if SOURCE_TYPED else '0'}",
          120,
      )
      data = json.loads(result["output"].strip().splitlines()[-1])
    except (taskbridge.TaskError, ValueError, IndexError, KeyError) as exc:
      await self.session.log(f"source check failed: {str(exc)[:200]}")
      return ""
    for error in data.get("errors", [])[:5]:
      await self.session.log(f"source check could not read {error}")
    found = data.get("problems", [])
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

  async def changed_since_ledger(self) -> list[str]:
    """Returns the workspace files written after the requirement list was last saved."""
    try:
      result = await self.session.exec(
          f"[ -f {LEDGER_PATH} ] && find {shlex.quote(self.session.workdir)} -type f -newer {LEDGER_PATH}"
          " -not -path '*/input/*' -not -path '*/.git/*' 2>/dev/null | head -20",
          self.gate_timeout(60),
      )
    except taskbridge.TaskError:
      return []
    root = self.session.workdir.rstrip("/") + "/"
    return [p[len(root):] if p.startswith(root) else p for p in result.get("output", "").splitlines() if p]

  def open_requirements(self) -> list[str]:
    """Returns the ids of requirements not yet marked met or not applicable."""
    return [
        k
        for k, v in self.ledger.items()
        if v.get("status", "").lower() not in ("met", "n/a", "na")
        or (
            LEDGER_EVIDENCE
            and v.get("status", "").lower() == "met"
            and not (v.get("source") or v.get("value"))
        )  # met with no source and no value shows nothing
    ]
