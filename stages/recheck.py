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

"""The independent check: a second agent works the deciding results out again, from the documents and the delivered choices.

The worker's own limits checker shares every reading of the worker: a rule that both misread
passes there. The second agent has a context of its own and the same tools. It gets the task,
the workspace note and the paths of the delivered files, not the worker's notes or programs.
"""

from __future__ import annotations

import re
from typing import Any

import clauses
import openai
import taskbridge
from config import (LIMITS_PATH, NOTE_CHARS, RECHECK, RECHECK_CLAUSES, RECHECK_HALF, RECHECK_MAX, RECHECK_MIN_SEC, RECHECK_NEAR,
                    RECHECK_NOTE, RECHECK_PROMPT, RECHECK_SEC, RECHECK_SHARE, RECHECK_SOON, RECHECK_STOP, RECHECK_TOOLS, RECHECK_TURNS,
                    SCRATCH_DIR, VIEW_IMAGES)
from core.gateway import CutOff, OutOfTime, StreamBadRequest, StreamCut
from core.util import parse_arguments, visible
from stages.improve import Improve

# what a second agent takes over from the first: what the endpoint taught it, the task folder, the scan, the call numbers
SHARED = ("context_window", "token_limit", "effort", "refused_efforts", "responses", "cache_off", "output_ceiling", "max_output",
          "finish_margin", "margin_floor", "task_root", "intake", "calls_made")

# a line of the report that opens a point, in the forms models give it: "WRONG: x", "2. **TIGHT** - x", "[WRONG] x"
OPENS = re.compile(r"[\s>#*_\u2022\d.)\[(-]*(?:(WRONG|TIGHT|AGREES?)\b|((?i:wrong|tight|agrees?))(?=[*_\])]*\s*[:\u2013\u2014]))"
                   r"[*_\])]*\s*[:\u2013\u2014-]?[*_]*\s*(.*)")


def report_points(text: str) -> list[str]:
  """The faults and doubts of a report, each with the lines that go with it, such as a WHY on a line of its own."""
  points: list[list[str]] = []
  for line in text.splitlines():
    m = OPENS.match(line)
    if m:
      points.append([(m[1] or m[2]).upper(), m[3]])
    elif points:
      points[-1][1] += " " + line
  return [f"{kind}: " + " ".join(words.split())[:900] for kind, words in points if kind in ("WRONG", "TIGHT") and len(words.strip()) > 15]


class Recheck(Improve):
  """Has a second agent check the passing version once, after the search for a better one."""

  rechecked = False  # it has run
  recheck_sent = False  # and its points went back
  clauses_listed = False  # the requirements list was made at the start (list_clauses)
  role = "worker"  # whose calls the log shows

  def recheck_due(self) -> bool:
    """Whether the version on disk goes to the second agent: its limits pass, a program tested them, and time is left."""
    if not RECHECK or self.rechecked or not self.version or self.limits_left or self.versions_at != self.tool_calls_run:
      return False
    left = self.session.time_left()
    return (self.limits_report or {}).get("state") == "ran" and (left is None or left >= RECHECK_MIN_SEC)

  async def recheck_note(self) -> str:
    """What the second agent found, as a note for the worker, or ""."""
    if not self.recheck_due():
      return ""
    self.rechecked = True
    report = self.limits_report or {}
    files = "\n".join(f"- {path}" for path in report.get("paths") or report.get("files", []))
    scan = self.intake.note(NOTE_CHARS) if self.intake else ""
    text = await self.second_agent(
        RECHECK_PROMPT.format(workdir=self.root(), scratch=SCRATCH_DIR, limits=LIMITS_PATH, limit=RECHECK_MAX, turns=RECHECK_TURNS,
                              clauses=RECHECK_CLAUSES.format(path=clauses.LIST_PATH) if self.clauses_listed else "",
                              image_tool=", view_image for drawings" if VIEW_IMAGES else ""),
        f"TASK:\n{self.session.instruction}\n\nDELIVERED FILES (without the written reports, which argue for the work):\n{files}"
        + (f"\n\nTHE WORKSPACE:\n{scan}" if scan else ""))
    points = report_points(text)
    await self.session.log(f"independent check: {len(points)} point(s)" if text.strip() else "independent check: no report")
    if not points:
      return ""
    self.recheck_sent = True
    self.limit_rounds, self.limits_count = 0, None  # a corrected method has its own rounds of the limits check
    return RECHECK_NOTE.format(items="\n".join(f"- {p}" for p in points[:RECHECK_MAX]))

  async def second_agent(self, system: str, user: str) -> str:
    """Runs a second agent with a context of its own on the same container; its last message, or "" when it failed."""
    peer = type(self)(self.session)
    for name in SHARED:
      setattr(peer, name, getattr(self, name))
    peer.role = "checker"
    peer.tools = [t for t in peer.tools if t["function"]["name"] in RECHECK_TOOLS]
    peer.messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    left = self.session.time_left()
    stop_at = None if left is None else left - min(RECHECK_SEC, RECHECK_SHARE * left)
    text = ""
    try:
      text = await peer.converse(RECHECK_TURNS, stop_at)
    except (OutOfTime, CutOff, openai.OpenAIError, StreamBadRequest, StreamCut, taskbridge.TaskError) as exc:
      await self.session.log(f"independent check ended early: {type(exc).__name__}: {str(exc)[:200]}")
    self.calls_made = peer.calls_made
    self.events += peer.events
    if await self.version_tool("same") == {"same": False} and await self.version_tool("swap"):
      await self.session.log("independent check: it changed the delivered files; the saved ones are put back")
      await self.keep_version()
    return text

  async def converse(self, turns: int, stop_at: float | None) -> str:
    """Runs this agent's tools until it answers. After `turns` calls, or at `stop_at` seconds left, it has to.

    A model does not count its own calls: it is told when half of them are used, and when few are left.
    """
    silent = 0
    for turn in range(turns + 1):
      left = self.session.time_left()
      last = turn == turns or silent > 1 or stop_at is not None and left is not None and left < stop_at
      if last:
        self.messages.append({"role": "user", "content": RECHECK_STOP})
      reply = await self.complete("none" if last else "auto")
      text = visible(reply.text or "")
      if last or text and not reply.calls:
        return text
      if not reply.calls:  # neither text nor a tool call
        silent += 1
        self.messages.append({"role": "user", "content": "Your last reply was empty. Go on with the check, or report."})
        continue
      silent = 0
      arguments: list[Any] = [parse_arguments(call) for call in reply.calls.values()]
      self.messages.append(reply.message())
      await self.run_calls(reply, arguments)
      if turn + 1 == turns // 2:
        self.messages.append({"role": "user", "content": RECHECK_HALF.format(used=turn + 1, turns=turns)})
      elif turn + 1 == turns - RECHECK_NEAR:
        self.messages.append({"role": "user", "content": RECHECK_SOON.format(left=RECHECK_NEAR)})
    return ""
