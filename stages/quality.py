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
from config import READ_GUARD, READ_GUARD_ROUNDS, AUDIT, AUDIT_ROUNDS, AUDIT_STALL, AUDIT_UNREAD_ROUNDS, CONTENT_CHECKS, HARD_FAULT, LEDGER_PATH, SCRATCH_DIR, REVIEW_WRITES
from core.util import instruction_asks, named_outputs
import intake as intake_scan


class Quality:
  """Gates on the final answer: promised work, missing outputs, code checks."""

  def gate_timeout(self, seconds: int) -> int:
    """Returns `seconds`, cut so that a finish check cannot run past the deadline."""
    left = self.session.time_left()
    return seconds if left is None else max(5, min(seconds, int(left) - 5))

  async def missing_outputs(self) -> list[str]:
    """Returns the files the instruction asks for that exist nowhere."""
    self.output_check_unknown = ""
    self.misplaced = {}
    paths = self.required_outputs()
    if not paths:
      return []
    root = shlex.quote(self.root())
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
    missing = [p for p in paths if p in lines]
    if missing:
      await self.find_misplaced(missing)
    return missing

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
              self.root() if self.root() != self.session.workdir else "",
              CONTENT_CHECKS,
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
    # what is worth a look but is not a fault (rows that repeat one another, a short report)
    self.check_notes = [f[len("CHECK: "):] for f in faults if f.startswith("CHECK: ")]
    faults = [f for f in faults if not f.startswith("CHECK: ")]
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
    await self.session.log(f"code checks: {len(faults)} fault(s)"
                           + (f", {len(self.check_notes)} note(s)" if self.check_notes else ""))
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
            "python3 -c " + shlex.quote(script) + " " + shlex.quote(self.root())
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
    self.claim_problems = problems
    if not problems:
      return ""
    return "\n".join(problems) + "\nCheck the current deliverables. Create required missing files, or correct the final answer to state accurately what exists and what remains unverified. Do not turn an unknown check into a completion claim."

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

  def write_before_read(self, name: str, args: dict) -> str:
    """Returns a message that sends a write back when no project document has been read, else "".

    A model that writes the deliverables first has nothing to derive them from and
    fills the files with placeholders. The guard fires at most READ_GUARD_ROUNDS times,
    and only while the scan found project documents that are still unread.
    """
    if not READ_GUARD or self.reserve is not None or not self.intake:
      return ""
    if any(posixpath.basename(p).casefold() != "task.md" for p in self.intake.opened):
      return ""  # includes complete project sources actually shown in preflight
    if name in ("write_file", "edit_file"):
      writes = not self.path(str(args.get("path", ""))).startswith("/tmp/")
    elif name == "bash":
      command = str(args.get("command", ""))
      shell = self.without_tmp_writes(self.shell_part(command))
      # A read elsewhere in a compound command does not make its writes safe.
      # 'unzip -l' only lists; zip, save(), write_text(), redirects and copies
      # can create deliverables even when no output/ literal appears.
      writes = bool(REVIEW_WRITES.search(shell) or self.python_writes_outside_tmp(command)
                    or re.search(r"(?:^|[;&|\n])\s*zip\b|\.(?:save|saveas|writestr|write_bytes|write_text)\s*\(", shell))
      if re.search(r"\bpython[0-9.]*\b", command):
        writes = writes or bool(re.search(r"\.(?:save|saveas|writestr|write_bytes|write_text)\s*\(", command)
                               and not re.search(r"['\"]/tmp/", command))
    else:
      writes = False
    unread = self.audit_unread() if writes else ""
    if not unread:
      return ""
    if self.read_guard_hits >= READ_GUARD_ROUNDS:
      # Bounded retries preserve the task's early-artifact strategy. Keep the
      # missing source coverage visible to the completion audit instead of
      # recording an exhausted guard as a successful read.
      self.read_guard_bypassed = True
      return ""
    self.read_guard_hits += 1
    return (
        "Not yet: none of the project's documents has been read, so the deliverables would hold values you have not"
        " derived. Read the documents below first (their text copies are searchable with grep), work out the values,"
        " then write the files. Repeat this command afterwards.\n" + unread
    )

  async def audit_note(self, text: str) -> str:
    """The completion audit: what the code finds unfinished, in one message, or "" to accept the answer.

    Unread sources, open requirements and unknown checks remain deficits even
    when the bounded repair prompts end. A bounded stop is recorded explicitly;
    it must never be logged as a clean completion.
    """
    if self.tool_calls_run == self.audit_calls_at:
      self.audit_stalls += 1
    else:
      self.audit_stalls = 0
    round_ = self.audit_rounds + 1
    missing = await self.missing_outputs() if OUTPUT_CHECK else []
    faults = await self.code_faults()
    await self.final_claim_note(text)
    claims = [p for p in getattr(self, "claim_problems", []) if not p.startswith("UNKNOWN")]
    unknown = list(dict.fromkeys(
        getattr(self, "unchecked", [])
        + [p for p in getattr(self, "claim_problems", []) if p.startswith("UNKNOWN")]))
    # a note is sent once: it asks for a look, and the model may find the file right
    sent = getattr(self, "audit_noted", set())
    notes = [n for n in getattr(self, "check_notes", []) if n not in sent]
    unread = self.audit_unread()
    unread_count = len(self.intake.unread()) if unread and self.intake else 0
    open_ids = self.open_requirements() if self.ledger else []
    self.audit_open = (self.output_lines(missing) + faults + claims + unknown
                       + ([f"{len(open_ids)} requirements remain unverified: {', '.join(open_ids[:30])}"] if open_ids else [])
                       + ([f"{unread_count} key project documents remain unread"] if unread else []))
    if not (self.audit_open or notes):
      self.audit_stop_reason = ""
      await self.session.log(f"audit: nothing to fix after {self.audit_rounds} round(s); the answer stands")
      return ""
    if self.audit_stalls >= AUDIT_STALL or self.audit_rounds >= AUDIT_ROUNDS:
      self.audit_stop_reason = (
          f"{self.audit_stalls} answers in a row ran no tool" if self.audit_stalls >= AUDIT_STALL
          else f"the {AUDIT_ROUNDS}-round repair limit was reached")
      await self.session.log(f"audit: stopped incomplete ({self.audit_stop_reason}); {len(self.audit_open)} unresolved item(s)")
      return ""
    self.audit_rounds = round_
    self.audit_calls_at = self.tool_calls_run
    self.audit_noted = sent | set(notes[:10])
    parts = [
        f"Completion audit (round {round_} of at most {AUDIT_ROUNDS}): the automatic checks of your files found"
        " what is listed below. Fix each item in the files with your tools now; an answer without a tool call"
        " changes nothing. Then answer again with your final summary."
    ]
    if missing:
      parts.append("Deliverables not in place:\n" + "\n".join(f"- {line}" for line in self.output_lines(missing)))
    if faults:
      parts.append("Faults in the files:\n" + "\n".join(f"- {f}" for f in faults[:25]))
    if claims:
      parts.append("Your answer:\n" + "\n".join(f"- {c}" for c in claims))
    if unknown:
      parts.append("Checks that did not establish correctness (UNKNOWN is not a pass):\n"
                   + "\n".join(f"- {p}" for p in unknown[:12])
                   + "\nMake these contents inspectable and rerun the checks, or report the exact verification limitation.")
    if notes:
      parts.append("Worth checking (not faults; fix them only if they are wrong):\n" + "\n".join(f"- {n}" for n in notes[:10]))
    if unread:
      parts.append(unread + (await self.audit_unread_excerpt() if round_ <= AUDIT_UNREAD_ROUNDS else ""))
    if round_ == 1:
      left = self.session.time_left()
      asks = instruction_asks(self.session.instruction)
      if len(asks) >= INSTRUCTION_MIN_ASKS and (left is None or left >= INSTRUCTION_MIN_SEC):
        seeded = any(k.startswith("T") for k in self.ledger)
        parts.append(
            "The task's own asks" + (" (T01, T02, ... in the requirement list)" if seeded else "")
            + ": check each against the deliverable itself, not your memory of it, and fix what is missing or"
            + " wrong" + (", then mark it met with record_requirements" if seeded else "") + ":\n"
            + "\n".join(f"{('T%02d. ' % i) if seeded else f'{i}. '}{a}" for i, a in enumerate(asks, 1)))
    if open_ids:
      parts.append(f"Requirement list ({LEDGER_PATH}): {len(open_ids)} rows remain unverified"
                   f" ({', '.join(open_ids[:30])}). Open the current deliverables, check each requirement, and update"
                   " it with its source and concrete file/readback or calculation evidence. A met label alone"
                   " does not establish compliance; do not mark a required task ask n/a to end the audit.")
    if self.audit_stalls:
      if unread and self.intake:
        doc = self.intake.unread()
        if doc:
          parts.append("Your last answer ran no tool. Next action: call read_file with path="
                       + json.dumps(self.intake.text_path(doc[0])) + ", then apply the relevant source values to the deliverables.")
      elif missing:
        parts.append("Your last answer ran no tool. Next action: create the required file at "
                     + self.path(missing[0]) + " with write_file or bash, then open and check it.")
      elif open_ids:
        parts.append("Your last answer ran no tool. Next action: read " + LEDGER_PATH
                     + " and open the deliverable for " + open_ids[0] + "; record what the current bytes actually establish.")
    await self.session.log(
        f"audit: round {round_}, {len(missing)} missing output(s), {len(faults)} fault(s), {len(claims)} claim"
        f" problem(s), {len(notes)} note(s), unread {unread_count}, {len(open_ids)} unverified requirement(s), {len(unknown)} unknown check(s)")
    return "\n\n".join(parts)

  async def open_gaps(self, exclude: list[str] = ()) -> list[str]:
    """The serious deficits the checks find at the end, for an honest final status."""
    missing = [p for p in (await self.missing_outputs() if OUTPUT_CHECK else []) if p not in exclude]
    faults = await self.code_faults()
    gaps = self.output_lines(missing) + faults
    gaps += getattr(self, "unchecked", [])
    if getattr(self, "output_check_unknown", ""):
      gaps.append("UNKNOWN: " + self.output_check_unknown)
    if getattr(self, "code_check_unknown", ""):
      gaps.append("UNKNOWN: " + self.code_check_unknown)
    gaps = list(dict.fromkeys(gaps))
    return [g if len(g) <= 220 else g[:217] + "..." for g in gaps[:6]]

  async def settle_final_claims(self, text: str) -> str:
    """Leaves truthful file status even when bounded repair nudges are exhausted."""
    unchecked_before = list(getattr(self, "unchecked", []))
    await self.final_claim_note(text)
    missing = getattr(self, "final_claim_missing", [])
    if missing:
      # A line goes only if it names a missing file by that whole path (not a
      # longer path that contains it), and the summary is never emptied that way:
      # when most of it would go, it stays whole and the status follows it.
      lines = text.splitlines()
      claimed = [line for line in lines if any(
          re.search(r"(?<![\w/.-])" + re.escape(path) + r"(?![\w/-])", line) for path in missing)]
      body = [line for line in lines if line.strip()]
      if claimed and len(claimed) * 2 <= len(body):
        lines = [line for line in lines if line not in claimed]
      text = "\n".join(lines).strip()
      text += ("\n\n" if text else "") + "Incomplete deliverables. These output files do not exist: " + ", ".join(missing) + "."
    if AUDIT:
      gaps = await self.open_gaps(exclude=missing)
      if not getattr(self, "audit_rounds", 0):
        # A run that never reached its completion audit must retain already
        # observed scope gaps; a closing existence pass is not their review.
        self.unchecked = list(dict.fromkeys(self.unchecked + unchecked_before))
      if gaps:
        text += ("\n\n" if text else "") + "Open issues the automatic checks still find: " + "; ".join(gaps) + "."
      requirements = self.open_requirements()
      unread = self.intake.unread() if self.intake else []
      if requirements or unread:
        details = []
        if requirements:
          details.append(f"{len(requirements)} requirements lack verified evidence ({', '.join(requirements[:12])})")
        if unread:
          details.append(f"{len(unread)} key project sources remain unread ({', '.join(d['path'] for d in unread[:5])})")
        text += ("\n\n" if text else "") + "Completion remains unverified: " + "; ".join(details) + "."
      if getattr(self, "audit_stop_reason", ""):
        text += ("\n\n" if text else "") + "The completion audit stopped with unresolved work because " + self.audit_stop_reason + "."
    if getattr(self, "reviews", 0) and getattr(self, "verdict", {}).get("state") == "UNKNOWN":
      text += ("\n\n" if text else "") + "The independent review did not establish that the deliverables are correct."
    if getattr(self, "final_claim_unknown", False) or getattr(self, "output_check_unknown", ""):
      text += ("\n\n" if text else "") + "Output file existence could not be verified."
    if getattr(self, "code_check_unknown", ""):
      text += ("\n\n" if text else "") + "Automatic file checks did not complete; file correctness remains unverified."
    if getattr(self, "mcp_evidence_unknown", 0):
      text += ("\n\n" if text else "") + "Some application evidence could not be preserved; those results remain unverified."
    if getattr(self, "unchecked", []):
      text += ("\n\n" if text else "") + "Automatic checks did not inspect all candidate files or archive members; the omitted contents remain unverified."
    images = list(getattr(self, "vision_unknown_paths", []))
    if getattr(self, "vision_unavailable", False) and getattr(self, "intake", None):
      # only the pictures among the key sources: the others were never evidence for this task
      images += [d["path"] for d in self.intake.key
                 if intake_scan.IMAGE_EXT.search(d["path"]) and d["path"] not in images]
    if images:
      text += ("\n\n" if text else "") + (
          "Visual source evidence could not be fully inspected (source images not viewed: "
          + ", ".join(images[:8]) + (", ..." if len(images) > 8 else "")
          + "); conclusions depending on them remain unverified.")
    elif getattr(self, "vision_unavailable", False) and not getattr(self, "intake", None):
      text += ("\n\n" if text else "") + "Visual source evidence could not be fully inspected; conclusions depending on it remain unverified."
    if getattr(self, "final_requirement_unverified", []):
      text += ("\n\n" if text else "") + "Some recorded requirement evidence is missing, stale, or unverified; full compliance has not been confirmed."
    return text

  async def empty_exit_gate(self) -> str:
    """Runs the finish checks once before a run ends on empty turns.

    Returns the message to send the model, or "" when every check is clean.
    """
    if AUDIT:
      note = await self.audit_note(self.session.final_message)
      if note:
        return note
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
