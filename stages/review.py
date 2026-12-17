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

"""The independent reviewer that checks the worker's result."""

from __future__ import annotations

import openai
import json
import copy
import re
import shlex
import taskbridge
from stages import snapshot
from typing import Any
from config import LEDGER_PATH, EMPTY_FALLBACK, SEV2, SEV3, SEVERITY_LEVELS, INCUMBENT, INCUMBENT_TAR, REVIEW_MCP, FAULT_IDENTITY, HARD_FAULT, HASH_FILES, HASH_FULL, SOURCE_TYPED, ARTIFACT_HASH, EXIT_CHECK, REVIEW_SKIP_EMPTY, REVIEW_NO_TAR, CHECK_MIN_SEC, CHECK_ROUNDS, REPAIR_GUARD, REVIEW_TYPED, REVIEW_BACKUP_MB, REVIEW_SYSTEM, REVIEW_TOOLS, SNAPSHOT, START_MARK, TOOL_RESULT_CHARS, VERDICT, VIEW_IMAGES
from config import AUDIT, CONTENT_CHECKS, FAULTS_CONTENT_ONLY, FOLDER_NOTE, REVIEW_EFFORT, TASK_ROOT, REVIEW_MAX_CALLS, REVIEW_STALL_CALLS
from core.gateway import CutOff, OutOfTime, StreamBadRequest, StreamCut
from core.util import clip, named_outputs, visible
import checks


LEVELS = ("minimal", "low", "medium", "high")


def review_effort(worker: str) -> str:
  """The reviewer's reasoning effort: REVIEW_EFFORT by name, the worker's, or one level above it."""
  if REVIEW_EFFORT in ("same", ""):
    return ""
  if REVIEW_EFFORT != "auto":
    return REVIEW_EFFORT
  if worker in LEVELS[:-1]:
    return LEVELS[LEVELS.index(worker) + 1]
  return ""  # high, max or none: as the worker


def weight(fault: str) -> int:
  """The weight of a fault: 9 if it makes a file unusable or missing, 3 if its content is wrong, else 1."""
  return 9 if SEV3.search(fault) else 3 if SEV2.search(fault) else 1


class Review:
  """The independent reviewer that checks the worker's result."""

  def review_progress_note(self, result: str) -> str:
    """Bounds failed/repeated inspection loops without treating tool counts as evidence."""
    if not REVIEW_STALL_CALLS:
      return ""
    result = str(result).strip()
    seen = getattr(self, "review_results_seen", set())
    failed = bool(re.match(r"error(?:\[|:)|exit code [1-9]", result))
    no_progress = failed or not result or result in seen or result.endswith("\n(no output)")
    seen.add(result)
    self.review_results_seen = seen
    self.review_stall_calls = getattr(self, "review_stall_calls", 0) + 1 if no_progress else 0
    if self.review_stall_calls < REVIEW_STALL_CALLS:
      return ""
    self.review_stall_calls = 0
    self.review_stall_rounds = getattr(self, "review_stall_rounds", 0) + 1
    if self.review_stall_rounds >= 2:
      self.review_stop_requested = True
    return (
        "Your recent inspection calls failed or returned evidence already shown. Do not repeat the same"
        " extraction. Inspect the actual header/schema and opening lines, including comments before tabular"
        " headers; search extracted PDF/Office text rather than the binary file. Use a different valid approach"
        " or report the precise verification gap. End with VERDICT: FIX for supported defects; use VERDICT: PASS"
        " only if the required work was checked."
    )

  async def review_finish(self, why: str) -> str:
    """Collects the findings already supported when the review must stop."""
    self.review_scope_limited = True
    self.messages.append({"role": "user", "content": (
        why + " Stop inspecting now. Report only defects supported by the evidence already observed, with"
        " file/source locations and actionable corrections. State remaining verification gaps. End with"
        " VERDICT: FIX if supported defects remain, or VERDICT: PASS only if every required check was completed."
        " If correctness cannot be established, explicitly say UNKNOWN and do not claim PASS."
    )})
    try:
      return visible((await self.complete(tool_choice="none", head=None)).text)
    except (CutOff, OutOfTime, openai.OpenAIError, StreamBadRequest, StreamCut):
      return ""

  async def restore_ledger(self, ledger: dict) -> None:
    """Restores the RAM ledger and its task-local copy to the same candidate."""
    self.ledger = copy.deepcopy(ledger)
    try:
      await self.session.write_file(LEDGER_PATH, json.dumps([{"id": k, **v} for k, v in self.ledger.items()], indent=1))
    except (taskbridge.TaskError, taskbridge.Cancelled):
      await self.session.log("restored ledger remains in memory; its working copy could not be refreshed")

  def review_due(self) -> bool:
    """Whether a review should follow this final answer."""
    left = self.session.time_left()
    return (
        self.reviews < CHECK_ROUNDS
        and self.tool_calls_run > 0
        and (left is None or left >= CHECK_MIN_SEC)
    )

  def review_checklist(self) -> str:
    """What the checker should look at first: the zips' lists and what the code checks still find."""
    lines = []
    if CONTENT_CHECKS:
      for spec in checks.archive_specs(self.session.instruction):
        if spec["members"]:
          lines.append(f"- {spec['zip']} is to hold: {', '.join(spec['members'][:12])}"
                       + (" (exactly these)" if spec.get("exact") else "")
                       + (" at the archive root" if spec.get("root") else ""))
    if AUDIT and getattr(self, "audit_open", None):
      lines += [f"- still open at the last completion audit: {item}" for item in self.audit_open[:8]]
    if getattr(self, "check_notes", None):
      lines += [f"- worth checking: {n}" for n in self.check_notes[:6]]
    if self.ledger:
      unverified = self.open_requirements()
      if unverified:
        lines += [f"- requirement {key} has no verified completion evidence: "
                  + self.ledger[key].get("requirement", "")[:300] for key in unverified[:20]]
    if self.intake:
      unread = self.intake.unread()
      if unread:
        lines.append("- project sources not yet covered by the worker: " + ", ".join(d["path"] for d in unread[:12]))
    if self.unchecked:
      lines += ["- unresolved check scope: " + item for item in self.unchecked[:8]]
    return ("\n\nWhat the task's output specification and the automatic checks say (confirm each yourself):\n"
            + "\n".join(lines)) if lines else ""

  async def changed_files(self) -> list[str]:
    """Returns the workspace files created or changed during the task."""
    self.artifact_scope_unknown = ""
    root = shlex.quote(self.session.workdir)
    if HASH_FULL:
      # every file changed since the start, and every file in the declared
      # output folders and named outputs whatever its time stamp
      script = r'''
import hashlib,json,os,sys
root,mark,manifest,cap=sys.argv[1:5]
named=json.loads(sys.argv[5]); cap=int(cap)
since=os.path.getmtime(mark) if os.path.exists(mark) else 0
try:
    start=json.load(open(manifest))
except (OSError,ValueError):
    start={}
found=set()
for folder,dirs,names in os.walk(root):
    dirs[:]=[d for d in dirs if d not in {'.git','node_modules','__pycache__','.venv'}]
    for name in names:
        p=os.path.join(folder,name)
        if not os.path.isfile(p) or os.path.islink(p):
            continue
        rel=os.path.relpath(p,root); old=start.get('files',{}).get(rel)
        declared=rel.split('/')[0] in {'output','outputs','submission'}
        changed=os.path.getmtime(p)>since or (start.get('complete') and old is None)
        if not changed and old and os.path.getsize(p)<=20_000_000:
            h=hashlib.sha256()
            with open(p,'rb') as f:
                for b in iter(lambda:f.read(1024*1024),b''):h.update(b)
            changed=old[0]!=os.path.getsize(p) or old[1]!=h.hexdigest()
        if declared or changed:found.add(p)
for name in named:
    p=os.path.join(root,name)
    if os.path.isfile(p) and not os.path.islink(p):found.add(p)
ordered=sorted(found)
print(json.dumps({'files':ordered[:cap],'omitted':max(0,len(ordered)-cap)}))
'''
      command = "python3 -c " + shlex.quote(script) + " " + " ".join(shlex.quote(str(v)) for v in (
          self.session.workdir, START_MARK, "/tmp/ple_work/start_manifest.json", HASH_FILES,
          json.dumps(self.required_outputs())))
    else:
      command = (
          f"find {root} -type f -newer {START_MARK} 2>/dev/null | head -200"
      )
    result = await self.session.exec(command, 120)
    if result.get("timed_out") or result.get("exit_code", 0) != 0:
      self.artifact_scope_unknown = "file enumeration did not complete"
      return []
    if HASH_FULL:
      try:
        data = json.loads(result.get("output", "").strip())
        if data.get("omitted"):
          self.artifact_scope_unknown = f"{data['omitted']} file(s) were omitted from the review identity"
        return list(data["files"])
      except (ValueError, KeyError, TypeError):
        self.artifact_scope_unknown = "file enumeration returned an invalid result"
        return []
    return result.get("output", "").splitlines()

  async def review_messages(self, left: float | None) -> list[dict[str, Any]]:
    """Returns the opening messages of a reviewer."""
    minutes = (
        "unlimited"
        if left is None
        else int((left - self.finish_margin) / 60)
    )
    system = REVIEW_SYSTEM.format(
        workdir=self.root(),
        folder_note=FOLDER_NOTE if TASK_ROOT else "",
        vision=", view_image" if VIEW_IMAGES else "",
        verify=(
            (
                "- The task's own application tools are listed below, only those that read. Use them to read"
                " back what the worker did (recipients, fields, status, saved objects) and check it against the"
                " task; they cannot change anything.\n"
                if REVIEW_MCP and self.mcp
                else "- The task's application tools are not available to you: do not"
                " report what only they could show.\n"
            )
            if self.session.mcp_servers
            else ""
        ),
        minutes=minutes,
    )
    if REVIEW_MCP and self.mcp:
      system += self.mcp_note
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": self.session.instruction + self.extra_task},
    ]

  async def fault_list(self) -> list[str] | None:
    """Returns comparable faults, or None when checks did not cover the candidate."""
    try:
      faults = list(await self.code_faults()) + [
          f"missing output: {p}" for p in await self.missing_outputs()
      ]
      if (getattr(self, "code_check_unknown", "") or getattr(self, "output_check_unknown", "")
          or getattr(self, "unchecked", [])):
        return None
      if FAULTS_CONTENT_ONLY:
        # open rows of the requirement list are reported in the audit, not counted as faults
        return faults
      await self.refresh_requirement_evidence()
      open_ids = set(self.open_requirements())
      faults += [f"missing verification for hard requirement {key}"
                 for key, row in self.ledger.items()
                 if key in open_ids and row.get("kind", "").casefold() == "hard"]
      return faults
    except (taskbridge.TaskError, ValueError):
      return None

  async def fault_count(self) -> int | None:
    """Returns how many faults the code checks and missing outputs find now."""
    faults = await self.fault_list()
    return None if faults is None else len(faults)

  async def check_repair(self, answer: str) -> str:
    """Undoes a repair that left the files with more faults than before it.

    Args:
      answer: The worker's final answer after the repair.

    Returns:
      `answer`, or the answer from before the review if the files were put back.
    """
    self.repairing = False
    before = self.review_baseline
    if before is None:
      return answer
    if FAULT_IDENTITY and self.review_faults is not None:
      now = await self.fault_list()
      if now is None:
        return answer  # the checks could not run: nothing to compare
      new_hard = [f for f in now if f not in self.review_faults and HARD_FAULT.search(f)]
      after = len(now)
      heavier = SEVERITY_LEVELS and sum(weight(f) for f in now) > sum(weight(f) for f in self.review_faults)
      await self.session.log(
          f"checker: faults before the repair {before}, after {after}"
          + (f"; {len(new_hard)} new serious fault(s)" if new_hard else "")
      )
      removed = [f for f in self.review_faults if f not in now]
      # Fault counts cannot compare engineering improvements with regressions.
      # A mixed repair may replace invented rows with sourced rows while leaving
      # a packaging/DXF defect; rolling the entire workspace back erases that
      # improvement. Revert only a dominated candidate: new defects, no baseline
      # defect actually repaired. Mixed changes remain available for targeted repair.
      worse = not removed and (bool(new_hard) or (heavier if SEVERITY_LEVELS else after > before))
      if removed and (new_hard or heavier or after > before):
        await self.session.log("checker: mixed repair retained; resolved baseline faults must not be erased by whole-workspace rollback")
      if not worse:
        return answer
    else:
      after = await self.fault_count()
      if after is None:
        return answer
      await self.session.log(f"checker: faults before the repair {before}, after {after}")
      if after <= before:
        return answer
    await self.session.log("checker: the repair made things worse; the files are put back")
    restored = await self.put_back()
    if restored is False:
      await self.session.log("checker: restore was incomplete; the earlier answer is not substituted")
      return answer
    if hasattr(self, "review_ledger"):
      await self.restore_ledger(self.review_ledger)
    self.session.final_message = self.review_answer
    return self.review_answer

  async def leave(self, reviewing: bool, text: str, normal: bool = False) -> str:
    """The one way out of the loop: a repair is checked, and the files verified.

    Args:
      reviewing: True in a reviewer, which has neither.
      text: The answer the loop would return.
      normal: True for the usual exit with a final answer.

    Returns:
      `text`, or the answer from before the review if its repair was undone.
    """
    await self.flush_events(True)
    if reviewing:
      return text
    if self.repairing and (EXIT_CHECK or normal):
      try:
        text = await self.check_repair(text)
      except (taskbridge.TaskError, taskbridge.Cancelled):
        self.repairing = False  # out of time: leave the files as they are
    try:
      text = await self.settle_incumbent(text)
    except (taskbridge.TaskError, taskbridge.Cancelled):
      pass
    if EMPTY_FALLBACK and not reviewing and not visible(text):
      text = await self.fallback_answer()
    try:
      text = await self.settle_final_claims(text)
      if getattr(self, "termination_reason", ""):
        text += ("\n\n" if text else "") + "Completion and verification could not be confirmed: " + str(self.termination_reason)[:180] + "."
      self.session.final_message = text
      await self.final_verification()
    except (taskbridge.TaskError, taskbridge.Cancelled):
      pass
    await self.flush_events(True)
    return text

  async def fallback_answer(self) -> str:
    """Returns a closing message built from the files, for a run that ends with no words.

    The text names only files the task asked for and that exist now, so it states
    nothing the code did not check.
    """
    try:
      missing = set(await self.missing_outputs())
    except taskbridge.TaskError:
      return ""
    done = [p for p in self.required_outputs() if p not in missing]
    if getattr(self, "output_check_unknown", ""):
      return "Work ended. Output existence could not be verified."
    if not done:
      return ""
    await self.session.log("the run ended with no answer text; the closing message lists the files")
    return "Work ended. Files written: " + ", ".join(done) + (
        "." if not missing else f". Not found: {', '.join(sorted(missing))}.")

  async def consider_incumbent(self, answer: str) -> None:
    """Keeps this state as the incumbent if the checks find nothing serious in it.

    The incumbent is the latest state of the files that passed the code checks and
    the output check, with the answer that went with it. A later state that brings
    a new serious fault is not allowed to replace it (see `settle_incumbent`).
    """
    if not INCUMBENT or self.tool_calls_run == 0:
      return
    faults = await self.fault_list()
    if faults is None or self.unchecked or any(HARD_FAULT.search(f) for f in faults):
      return
    open_ids = set(self.open_requirements())
    if (AUDIT and open_ids) or any(k in open_ids and v.get("kind", "").casefold() == "hard" for k, v in self.ledger.items()):
      return
    try:
      candidate = INCUMBENT_TAR + ".candidate"
      saved = snapshot.parse(await self.session.exec(
          snapshot.save_command(self.session.workdir, START_MARK, candidate, REVIEW_BACKUP_MB, candidate + ".list", candidate + ".json"), 300))
    except (taskbridge.TaskError, taskbridge.Cancelled):
      return
    if saved.get("rc") == 0 and saved.get("whole", False):
      promote = "import os,sys; a,b=sys.argv[1:]; " + "; ".join(
          f"os.replace(a+{suffix!r},b+{suffix!r})" for suffix in ("", ".list", ".json"))
      promoted = await self.session.exec(
          "python3 -c " + shlex.quote(promote) + " " + shlex.quote(candidate) + " " + shlex.quote(INCUMBENT_TAR),
          self.gate_timeout(60))
      if promoted.get("timed_out") or promoted.get("exit_code", 0) != 0:
        await self.session.log("incumbent: candidate snapshot could not be promoted")
        return
      self.incumbent = {"answer": answer, "faults": faults, "ledger": copy.deepcopy(self.ledger)}
      await self.session.log(f"incumbent: saved {saved.get('saved')} files, {len(faults)} minor fault(s)")

  async def settle_incumbent(self, answer: str) -> str:
    """Puts the incumbent back if the final state is worse than it.

    Worse means a serious fault the incumbent did not have, including an output
    that was there and is not now.

    Returns:
      `answer`, or the incumbent's answer if its files were put back.
    """
    if not INCUMBENT or self.incumbent is None:
      return answer
    now = await self.fault_list()
    if now is None:
      return answer
    before = set(self.incumbent["faults"])
    new = [f for f in now if f not in before and HARD_FAULT.search(f)]
    if not new:
      return answer
    await self.session.log(f"incumbent: the final state has {len(new)} new serious fault(s); restoring the earlier structurally checked files")
    try:
      back = snapshot.parse(await self.session.exec(
          snapshot.restore_command(self.session.workdir, INCUMBENT_TAR, INCUMBENT_TAR + ".list", INCUMBENT_TAR + ".json"), self.gate_timeout(300)))
    except (taskbridge.TaskError, taskbridge.Cancelled):
      return answer
    if back.get("rc") != 0 or back.get("damaged_count", 0):
      await self.session.log("incumbent: restoring failed or left damaged files")
      return answer
    if "ledger" in self.incumbent:
      await self.restore_ledger(self.incumbent["ledger"])
    self.session.final_message = self.incumbent["answer"]
    return self.incumbent["answer"]

  async def put_back(self) -> bool:
    """Restores the workspace to what `review` saved, and logs any damage."""
    try:
      back = snapshot.parse(await self.session.exec(
          snapshot.restore_command(self.session.workdir, SNAPSHOT),
          self.gate_timeout(300)))
    except taskbridge.Cancelled:
      return False
    except taskbridge.TaskError as exc:
      await self.session.log(f"checker: could not restore the files ({type(exc).__name__})")
      return False
    if back.get("rc") != 0:
      await self.session.log(
          "checker: restoring the files failed"
      )
    if back.get("damaged"):
      await self.session.log(
          f"checker: {back['damaged_count']} file(s) differ from before the review"
      )
    return back.get("rc") == 0 and not back.get("damaged_count", 0)

  async def artifact_hash(self, files: list[str]) -> str:
    """Returns one sha256 over the paths and contents of `files`, or ""."""
    if not files:
      return ""
    try:
      paths_file = "/tmp/ple_work/review_hash_files.json"
      await self.session.write_file(paths_file, json.dumps(sorted(files)))
      script = ("import json,sys,os\npaths=json.load(open(sys.argv[1]))\n"
                + "if any(os.path.isfile(p) and os.path.getsize(p)>" + str(checks.ARTIFACT_MAX_FILE_BYTES) + " for p in paths):\n"
                + "    print('PLE_HASH_UNKNOWN_SIZE');sys.exit(0)\n"
                + "sys.argv = [sys.argv[0]] + paths\n" + ARTIFACT_HASH)
      result = await self.session.exec(
          "python3 -c " + shlex.quote(script) + " " + paths_file,
          120,
      )
      if result.get("timed_out") or result.get("exit_code", 0) != 0:
        return ""
      output = result.get("output", "").strip().splitlines()[-1]
      if output == "PLE_HASH_UNKNOWN_SIZE":
        self.artifact_scope_unknown = "an oversized file could not be admitted to the review identity"
        return ""
      return output[:16]
    except (taskbridge.TaskError, IndexError):
      return ""

  async def review(self) -> str:
    """Has a fresh reviewer check the work; a review that proves nothing is run again.

    A PASS counts only if the reviewer opened or ran something, and a crashed or
    empty review is UNKNOWN, not a pass. An UNKNOWN review is tried once more.

    Returns:
      The message that sends the findings back to the worker, or an empty string
      if there are none.
    """
    if REVIEW_SKIP_EMPTY and not self.session.mcp_servers:
      try:
        if not await self.changed_files():
          if getattr(self, "artifact_scope_unknown", ""):
            self.verdict = {"state": "UNKNOWN", "artifacts": ""}
            await self.session.log("checker: UNKNOWN, " + self.artifact_scope_unknown)
            return ""
          await self.session.log("checker: skipped, no file was created or changed")
          return ""
      except taskbridge.TaskError:
        pass
    state, text = await self.review_once()
    if REVIEW_TYPED and state == "UNKNOWN" and not getattr(self, "review_retry_blocked", False):
      left = self.session.time_left()
      if left is None or left >= CHECK_MIN_SEC:
        await self.session.log("checker: UNKNOWN, running it once more")
        state, text = await self.review_once()
    if REVIEW_TYPED:
      await self.session.log(
          f"checker: result {state} for artifacts {self.verdict.get('artifacts', '')}"
      )
    return text

  async def final_verification(self) -> None:
    """Logs whether the files are still the ones the last review looked at."""
    if not REVIEW_TYPED or not self.verdict.get("artifacts"):
      return
    try:
      now = await self.artifact_hash(await self.changed_files())
    except taskbridge.TaskError:
      return
    same = now == self.verdict["artifacts"]
    answer_same = self.verdict.get("answer", self.session.final_message) == self.session.final_message
    previous = self.verdict["state"]
    if not same or not answer_same or getattr(self, "artifact_scope_unknown", ""):
      self.verdict["state"] = "UNKNOWN"
    await self.session.log(
        f"verification: {self.verdict['state']} (review was {previous}), "
        + ("the files are those it looked at" if same else
           "the files changed after it (not re-reviewed)")
        + ("; final answer changed after review" if not answer_same else "")
    )

  async def review_once(self) -> tuple[str, str]:
    """Has a fresh reviewer check the work, without letting it change any.

    Returns:
      The state (PASS, FIX or UNKNOWN) and the message that sends its findings
      back to the worker, or an empty string if there are none.
    """
    self.reviews += 1
    self.review_retry_blocked = False
    worker_said = self.session.final_message
    workdir = self.session.workdir
    try:
      changed = await self.changed_files()
      scope_unknown = getattr(self, "artifact_scope_unknown", "")
      # keep the files as they are now, to put back after the review
      saved = snapshot.parse(await self.session.exec(
          snapshot.save_command(workdir, START_MARK, SNAPSHOT, REVIEW_BACKUP_MB), 300))
    except taskbridge.TaskError as exc:
      await self.session.log(f"checker: failed ({type(exc).__name__})")
      return "UNKNOWN", ""
    if saved.get("rc") != 0 or not saved.get("whole", False):
      # without a copy the reviewer's changes could not be undone
      await self.session.log(
          "checker: skipped, a complete reversible workspace snapshot could not be saved"
      )
      self.verdict = {"state": "UNKNOWN", "artifacts": ""}
      self.review_retry_blocked = True  # the same workspace cannot fit on an immediate retry
      return "UNKNOWN", ""
    # the faults the work has now, to compare with after the worker's repair
    self.review_answer = worker_said
    self.review_ledger = copy.deepcopy(self.ledger)
    artifacts = await self.artifact_hash(changed) if REVIEW_TYPED else ""
    self.review_faults = await self.fault_list() if REPAIR_GUARD and FAULT_IDENTITY else None
    self.review_baseline = (
        len(self.review_faults) if self.review_faults is not None
        else await self.fault_count() if REPAIR_GUARD else None
    )
    await self.session.log(
        f"checker: saved {saved['saved']} of {saved['files']} files"
        + ("" if saved["whole"] else " (the changed ones only: the workspace is large)")
    )
    try:
      reviewer = type(self)(self.session)
      reviewer.task_root = self.task_root
      # Reuse the immutable source/extraction identities without letting the
      # reviewer's coverage receipts mutate the worker's source history.
      reviewer.intake = copy.deepcopy(self.intake)
      reviewer.saved_outputs = 1000  # leave the worker's saved outputs alone
      effort = review_effort(self.effort.get("reasoning_effort", ""))
      if effort:
        reviewer.effort = {"reasoning_effort": effort}
      left = self.session.time_left()
      reviewer.reserve = 0 if left is None else left / 2
      reviewer.tools = [
          t for t in reviewer.tools if t["function"]["name"] in REVIEW_TOOLS
      ]
      reviewer.extra_task = (
          "\n\nFiles the worker created or changed:\n"
          + ("\n".join(changed) or "(none)")
          + "\n\nThe worker's final answer (graded with the files):\n"
          + clip(worker_said, 8000)
          + (f"\n\n{self.intake.note()}" if self.intake else "")
          + (
              "\n\nThe automatic checks could not inspect these, so look at them yourself:\n"
              + "\n".join(self.unchecked[:10])
              if self.unchecked else ""
          )
          + self.review_checklist()
      )
      await self.session.log("checker: started")
      report = await reviewer.run()
      looked = getattr(reviewer, "inspection_ok", 0) if SOURCE_TYPED else reviewer.tools_used
      if report and not VERDICT.search(report):
        # A formatting omission must not restart the whole expensive review.
        # Ask once, with tools disabled, using only the evidence already read.
        reviewer.messages.append({"role": "user", "content": (
            "Your report omitted the required verdict. Using only the evidence already observed, append"
            " VERDICT: FIX if you identified supported defects, or VERDICT: PASS only if all required checks"
            " were completed and passed. If verification remains incomplete say UNKNOWN. Do not inspect again."
        )})
        try:
          normalized = visible((await reviewer.complete(tool_choice="none", head=None)).text)
          if normalized:
            report += "\n\n" + normalized
        except (CutOff, OutOfTime, openai.OpenAIError, StreamBadRequest, StreamCut):
          pass
        self.review_retry_blocked = True
      if getattr(reviewer, "review_scope_limited", False):
        self.review_retry_blocked = True
    except (openai.OpenAIError, taskbridge.TaskError) as exc:
      await self.session.log(f"checker: failed ({type(exc).__name__})")
      self.verdict = {"state": "UNKNOWN", "artifacts": artifacts}
      return "UNKNOWN", ""
    finally:
      # undo anything it changed, and remove what it added
      restored = await self.put_back()
    verdicts = VERDICT.findall(report)
    await self.session.log(
        f"checker: {verdicts[-1].upper() if verdicts else 'no verdict'}"
    )
    passed = bool(verdicts) and verdicts[-1].upper() == "PASS"
    state = "PASS" if passed else "FIX" if report and verdicts else "UNKNOWN"
    if REVIEW_TYPED and (not report or (passed and looked == 0)):
      state = "UNKNOWN"  # nothing was inspected, so nothing was verified
    if REVIEW_TYPED and (scope_unknown or restored is False or self.unchecked or not artifacts):
      state = "UNKNOWN"
    if REVIEW_TYPED and getattr(reviewer, "review_scope_limited", False) and passed:
      state = "UNKNOWN"
    self.verdict = {"state": state, "artifacts": artifacts, "answer": worker_said}
    if REVIEW_TYPED and state == "UNKNOWN" and (not report or passed):
      return state, ""
    if not report or passed:
      return state, ""
    return state, (
        "An independent checker reviewed the work and reported the following."
        " Confirm each point against the sources before changing anything, since"
        " the checker can be wrong, and fix those that hold without breaking"
        " what already works"
        + (
            " (if a change makes things worse, it is undone for you)."
            if REVIEW_NO_TAR
            else f" (the files as they were are in {SNAPSHOT}, to unpack with"
            " tar -xPf if a change makes things worse)."
        )
        + " Then answer with your final summary of the deliverables, complete"
        " in itself.\n\n"
        + clip(report, TOOL_RESULT_CHARS)
    )
