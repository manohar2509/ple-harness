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

"""Gates on the final answer: promised work, missing outputs, code checks."""

from __future__ import annotations

import checks
import posixpath
import re
import shlex
import taskbridge
from config import INSTRUCTION_MIN_ASKS, INSTRUCTION_MIN_SEC, UNCHECKED_UNKNOWN, OUTPUT_EXACT, REGISTER_AUDIT, OUTPUT_CHECK, OUTPUT_MUST_BE_NEW, START_MARK
from core.util import instruction_asks, named_outputs


class Quality:
  """Gates on the final answer: promised work, missing outputs, code checks."""

  def gate_timeout(self, seconds: int) -> int:
    """Returns `seconds`, cut so that a finish check cannot run past the deadline."""
    left = self.session.time_left()
    return seconds if left is None else max(5, min(seconds, int(left) - 5))

  async def missing_outputs(self) -> list[str]:
    """Returns the files the instruction asks for that exist nowhere."""
    paths = named_outputs(self.session.instruction)
    if not paths:
      return []
    root = shlex.quote(self.session.workdir)
    mark = shlex.quote(START_MARK)
    # a same-named file elsewhere counts only if it was written during the task,
    # so a template that shipped with the task does not hide a missing file
    newer = f'N=; [ -e {mark} ] && N="-newer {START_MARK}"; ' if OUTPUT_MUST_BE_NEW else ""
    checks = newer + "; ".join(
        (f"[ -f {shlex.quote(p)} ] || echo {shlex.quote(p)}"
         if OUTPUT_EXACT and "/" in p.strip("/") else
         f"[ -e {shlex.quote(p)} ] || [ -n \"$(find {root} -type f -name"
        f" {shlex.quote(posixpath.basename(p))}{' $N' if OUTPUT_MUST_BE_NEW else ''}"
        f" -print -quit 2>/dev/null)\" ]"
        f" || echo {shlex.quote(p)}")
        for p in paths
    )
    try:
      result = await self.session.exec(checks, self.gate_timeout(60))
    except taskbridge.TaskError:
      return []
    if result.get("timed_out"):
      return []
    lines = set(result.get("output", "").splitlines())
    return [p for p in paths if p in lines]

  def instruction_note(self) -> str:
    """Returns the instruction's own asks as a list to check the deliverable against, or "".

    Empty when the task asks for too little to be worth a pass, or when little time is left.
    """
    left = self.session.time_left()
    asks = instruction_asks(self.session.instruction)
    if len(asks) < INSTRUCTION_MIN_ASKS or (left is not None and left < INSTRUCTION_MIN_SEC):
      return ""
    return (
        "Before you finish, check your work against what the task itself asks for. Each numbered line is a"
        " sentence of the task that asks for something. For each one, open the deliverable (not your memory"
        " of it) and find where it is stated. A sentence can hold several asks: every number, comparison,"
        " ruling, name, disposition and wording requested must be in the deliverable in words a reader can"
        " find. Fix what is missing, vague or wrong in the files now. Answer with your summary only when each is"
        " covered, and do not list what you checked unless something was missing.\n"
        + "\n".join(f"{i}. {a}" for i, a in enumerate(asks, 1))
    )

  async def code_faults(self) -> list[str]:
    """Returns the faults the code checks find in the created files."""
    if self.tool_calls_run == 0:
      return []
    try:
      await self.session.exec(
          checks.command(
              self.session.workdir, START_MARK, self.session.instruction,
              REGISTER_AUDIT,
          ), self.gate_timeout(300)
      )
      faults = checks.parse(await self.session.read_file(checks.REPORT_PATH))
    except (taskbridge.TaskError, ValueError) as exc:
      await self.session.log(f"code checks skipped: {str(exc)[:300]}")
      return []
    # what the checks could not look at is said, not counted as a fault
    self.unchecked = [f for f in faults if f.startswith("UNKNOWN: ")]
    if UNCHECKED_UNKNOWN:
      faults = [f for f in faults if f not in self.unchecked]
      for line in self.unchecked:
        await self.session.log(f"code checks: {line}")
    # writing no file is a fault only where the task names a file or a folder
    # for them (a task done through its application tools may write none)
    instruction = self.session.instruction
    if not (
        named_outputs(instruction)
        or re.search(r"\b(?:outputs?|submission)/", instruction)
    ):
      faults = [f for f in faults if f != checks.NO_FILES]
    await self.session.log(f"code checks: {len(faults)} fault(s)")
    return faults

  async def empty_exit_gate(self) -> str:
    """Runs the finish checks once before a run ends on empty turns.

    Returns the message to send the model, or "" when every check is clean.
    """
    problems = []
    missing = await self.missing_outputs() if OUTPUT_CHECK else []
    if missing:
      problems.append(
          "These files named in the task do not exist: " + ", ".join(missing)
      )
    faults = await self.code_faults() if self.tool_calls_run else []
    if faults:
      problems.append(
          "Automatic checks of the files found these faults:\n"
          + "\n".join(f"- {f}" for f in faults)
      )
    if not problems and self.review_due():
      findings = await self.review()
      if findings:
        self.repairing = True
        return findings
    if not problems:
      return ""
    return (
        "\n\n".join(problems)
        + "\nFix what the task requires, then answer with a summary of the"
        " deliverables."
    )

  async def repair_gate(self) -> str:
    """Returns the faults a repair left, as a message to the worker, or "".

    This is one extra look after the worker answers a review's findings, so a
    fault the repair left is fixed, not answered by putting everything back.
    """
    problems = []
    missing = await self.missing_outputs() if OUTPUT_CHECK else []
    if missing:
      problems.append("These files named in the task do not exist: " + ", ".join(missing))
    faults = await self.code_faults() if self.tool_calls_run else []
    if faults:
      problems.append(
          "Automatic checks of the files found these faults:\n"
          + "\n".join(f"- {f}" for f in faults)
      )
    if not problems:
      return ""
    return (
        "After your repair:\n" + "\n\n".join(problems)
        + "\nFix what the task requires, then answer again with your final"
        " summary."
    )
