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
import json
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
    self.output_check_unknown = ""
    paths = named_outputs(self.session.instruction)
    if not paths:
      return []
    root = shlex.quote(self.session.workdir)
    mark = shlex.quote(START_MARK)
    # a same-named file elsewhere counts only if it was written during the task,
    # so a template that shipped with the task does not hide a missing file
    newer = f'N=; [ -e {mark} ] && N="-newer {START_MARK}"; ' if OUTPUT_MUST_BE_NEW else ""
    checks = newer + "; ".join(
        (f"( [ -f {shlex.quote(p)} ] && [ ! -L {shlex.quote(p)} ] ) || echo {shlex.quote(p)}"
         if OUTPUT_EXACT and "/" in p.strip("/") else
         f"( [ -f {shlex.quote(p)} ] && [ ! -L {shlex.quote(p)} ] ) || [ -n \"$(find {root} -type f -name"
        f" {shlex.quote(posixpath.basename(p))}{' $N' if OUTPUT_MUST_BE_NEW else ''}"
        f" -print -quit 2>/dev/null)\" ]"
        f" || echo {shlex.quote(p)}")
        for p in paths
    )
    try:
      result = await self.session.exec(checks, self.gate_timeout(60))
    except taskbridge.TaskError as exc:
      self.output_check_unknown = f"output existence check failed ({type(exc).__name__})"
      return []
    if result.get("timed_out") or result.get("exit_code", 0) != 0:
      self.output_check_unknown = "output existence check did not complete"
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
    self.code_check_unknown = ""
    self.unchecked = []
    if self.tool_calls_run == 0:
      return []
    try:
      # Remove a previous report before running: a failed process must never
      # silently reuse an earlier candidate's clean result.
      result = await self.session.exec(
          f"rm -f {shlex.quote(checks.REPORT_PATH)}; " +
          checks.command(
              self.session.workdir, START_MARK, self.session.instruction,
              REGISTER_AUDIT,
          ), self.gate_timeout(300)
      )
      if result.get("timed_out") or result.get("exit_code", 0) != 0:
        raise ValueError("check process did not complete successfully")
      faults = checks.parse(await self.session.read_file(checks.REPORT_PATH))
    except (taskbridge.TaskError, ValueError) as exc:
      self.code_check_unknown = f"code checks could not verify this candidate ({type(exc).__name__})"
      self.unchecked = ["UNKNOWN: " + self.code_check_unknown]
      await self.session.log(self.unchecked[0])
      return []
    self.absence_in_outputs = any(f.startswith("ABSENCE_REVIEW: ") for f in faults)
    faults = [f for f in faults if not f.startswith("ABSENCE_REVIEW: ")]
    # what the checks could not look at is said, not counted as a fault
    self.unchecked = [f for f in faults if f.startswith("UNKNOWN: ")]
    if UNCHECKED_UNKNOWN:
      faults = [f for f in faults if f not in self.unchecked]
      if self.unchecked:
        await self.session.log(f"code checks: {len(self.unchecked)} scope limitation(s), UNKNOWN")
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

  async def final_claim_note(self, text: str) -> str:
    """Checks explicit output-path completion claims against current files.

    This proves existence only. A source citation or an explicit admission that
    a file is missing is not a claim that it was delivered.
    """
    paths = []
    self.final_claim_missing = []
    self.final_claim_unknown = False
    for line in text.splitlines():
      if re.search(r"\b(?:not (?:created|written|delivered|found|present)|missing|does not exist|could not (?:create|write|deliver)|unable to (?:create|write|deliver))\b", line, re.I):
        continue
      for match in re.finditer(r"(?<![\w/:])((?:/[^\s`<>\[\]()]*/)?(?:output|outputs|submission)/[^\s`<>\[\]()]+\.[A-Za-z0-9]{1,8})(?=$|[\s`<>\[\]().,;:])", line):
        path = match.group(1).rstrip(".,;:")
        if path not in paths:
          paths.append(path)
      # Bare names that the task itself requested also carry a checkable
      # identity. Do not infer deliverables from arbitrary source citations.
      for path in named_outputs(self.session.instruction):
        if "/" not in path and re.search(r"(?<![\w/])" + re.escape(path) + r"(?![\w/])", line):
          if path not in paths:
            paths.append(path)
    problems = []
    if hasattr(self, "refresh_requirement_evidence"):
      invalid = await self.refresh_requirement_evidence()
      self.final_requirement_unverified = [k for k, v in self.ledger.items()
          if v.get("evidence_check") in {"unknown", "stale", "missing"}]
      if invalid:
        problems.append("Recorded requirement evidence no longer matches the current source/deliverable bytes, is missing, or could not be checked: " + ", ".join(invalid[:30]) + ". Reopen the affected files and update each requirement's evidence and status.")
    if paths:
      script = r'''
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
      try:
        result = await self.session.exec(
            "python3 -c " + shlex.quote(script) + " " + shlex.quote(self.session.workdir)
            + " " + shlex.quote(json.dumps(paths)), self.gate_timeout(60))
        if result.get("timed_out") or result.get("exit_code", 0) != 0:
          raise ValueError("existence check did not complete")
        missing = json.loads(result.get("output", "").strip())
        if not isinstance(missing, list):
          raise ValueError("invalid existence check result")
        if missing:
          self.final_claim_missing = missing
          problems.append("Your final answer claims these files were delivered, but no regular file exists at that path: " + ", ".join(missing))
      except (taskbridge.TaskError, ValueError) as exc:
        self.final_claim_unknown = True
        problems.append("UNKNOWN: the files claimed in your answer could not be verified (" + type(exc).__name__ + ")")
    for attr in ("output_check_unknown", "code_check_unknown"):
      if getattr(self, attr, ""):
        problems.append("UNKNOWN: " + getattr(self, attr))
    # A negative conclusion needs an actual search and a stated scope. A search
    # receipt establishes execution only; it cannot prove universal absence.
    absence = re.search(
        r"\bno\s+(?:(?:supporting|matching|available|traceable|test|run|simulation|calculation|source|execution|approval|validation|inspection|audit|documented)[ -]){0,3}(?:records?|identifiers?|evidence|documentation|documents?|files?|reports?|logs?)\b|\b(?:record|identifier|evidence|document|file|report)\b[^.!?\n]{0,45}\b(?:not found|could not be (?:found|located)|does not exist)\b", text, re.I)
    if (absence or getattr(self, "absence_in_outputs", False)) and not getattr(self, "absence_check_reminded", False):
      self.absence_check_reminded = True
      receipt = getattr(self, "searches_ok", 0)
      problems.append(
          "Your answer or deliverables contain a negative source-evidence claim. "
          + ("No completed source search has been observed. " if not receipt else "A completed search was observed, but it does not by itself prove absence. ")
          + "Before asserting that a record, identifier, file or evidence is absent, search the permitted source tree or application with relevant identifiers and synonyms. In the deliverable, state the scope searched, terms and result, and limit the conclusion to that scope. A failed tool, unreadable source, incomplete extraction or no match in one file is not proof of absence. If a complete search is impossible, say the evidence remains unestablished."
      )
    if not problems:
      return ""
    return "\n".join(problems) + "\nCheck the current deliverables. Create required missing files, or correct the final answer to state accurately what exists and what remains unverified. Do not turn an unknown check into a completion claim."

  async def settle_final_claims(self, text: str) -> str:
    """Leaves truthful file status even when bounded repair nudges are exhausted."""
    await self.final_claim_note(text)
    missing = getattr(self, "final_claim_missing", [])
    if missing:
      lines = [line for line in text.splitlines() if not any(path in line for path in missing)]
      text = "\n".join(lines).strip()
      text += ("\n\n" if text else "") + "Incomplete deliverables. These output files do not exist: " + ", ".join(missing) + "."
    if getattr(self, "final_claim_unknown", False) or getattr(self, "output_check_unknown", ""):
      text += ("\n\n" if text else "") + "Output file existence could not be verified."
    if getattr(self, "code_check_unknown", ""):
      text += ("\n\n" if text else "") + "Automatic file checks did not complete; file correctness remains unverified."
    if getattr(self, "mcp_evidence_unknown", 0):
      text += ("\n\n" if text else "") + "Some application evidence could not be preserved; those results remain unverified."
    if getattr(self, "unchecked", []):
      text += ("\n\n" if text else "") + "Automatic checks did not inspect all candidate files or archive members; the omitted contents remain unverified."
    if getattr(self, "vision_unavailable", False) or getattr(self, "vision_unknown_paths", []):
      text += ("\n\n" if text else "") + "Visual source evidence could not be fully inspected; conclusions depending on it remain unverified."
    if getattr(self, "final_requirement_unverified", []):
      text += ("\n\n" if text else "") + "Some recorded requirement evidence is missing, stale, or unverified; full compliance has not been confirmed."
    return text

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
