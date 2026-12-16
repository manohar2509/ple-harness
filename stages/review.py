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
import shlex
import taskbridge
from stages import snapshot
from typing import Any
from config import EMPTY_FALLBACK, SEV2, SEV3, SEVERITY_LEVELS, INCUMBENT, INCUMBENT_TAR, REVIEW_MCP, FAULT_IDENTITY, HARD_FAULT, HASH_FILES, HASH_FULL, SOURCE_TYPED, ARTIFACT_HASH, EXIT_CHECK, REVIEW_SKIP_EMPTY, REVIEW_NO_TAR, CHECK_MIN_SEC, CHECK_ROUNDS, REPAIR_GUARD, REVIEW_TYPED, REVIEW_BACKUP_MB, REVIEW_SYSTEM, REVIEW_TOOLS, SNAPSHOT, START_MARK, TOOL_RESULT_CHARS, VERDICT, VIEW_IMAGES
from core.util import clip, named_outputs, visible


def weight(fault: str) -> int:
  """The weight of a fault: 9 if it makes a file unusable or missing, 3 if its content is wrong, else 1."""
  return 9 if SEV3.search(fault) else 3 if SEV2.search(fault) else 1


class Review:
  """The independent reviewer that checks the worker's result."""

  def review_due(self) -> bool:
    """Whether a review should follow this final answer."""
    left = self.session.time_left()
    return (
        self.reviews < CHECK_ROUNDS
        and self.tool_calls_run > 0
        and (left is None or left >= CHECK_MIN_SEC)
    )

  async def changed_files(self) -> list[str]:
    """Returns the workspace files created or changed during the task."""
    root = shlex.quote(self.session.workdir)
    if HASH_FULL:
      # every file changed since the start, and every file in the declared
      # output folders and named outputs whatever its time stamp
      declared = " ".join(
          shlex.quote(p if p.startswith("/") else f"{self.session.workdir}/{p}")
          for p in named_outputs(self.session.instruction)
      )
      command = (
          f"( find {root} -type f -newer {START_MARK} 2>/dev/null;"
          f" find {root}/output {root}/submission -type f 2>/dev/null;"
          f" for f in {declared or '/dev/null/none'}; do [ -f \"$f\" ] && echo \"$f\"; done"
          f" ) | sort -u | head -{HASH_FILES}"
      )
    else:
      command = (
          f"find {root} -type f -newer {START_MARK} 2>/dev/null | head -200"
      )
    result = await self.session.exec(command, 120)
    return result.get("output", "").splitlines()

  async def review_messages(self, left: float | None) -> list[dict[str, Any]]:
    """Returns the opening messages of a reviewer."""
    minutes = (
        "unlimited"
        if left is None
        else int((left - self.finish_margin) / 60)
    )
    system = REVIEW_SYSTEM.format(
        workdir=self.session.workdir,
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
    """Returns the faults the checks find now, or None if they could not run."""
    try:
      return list(await self.code_faults()) + [
          f"missing output: {p}" for p in await self.missing_outputs()
      ]
    except (taskbridge.TaskError, ValueError):
      return None

  async def fault_count(self) -> int:
    """Returns how many faults the code checks and missing outputs find now."""
    try:
      return len(await self.code_faults()) + len(await self.missing_outputs())
    except (taskbridge.TaskError, ValueError):
      return 0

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
          + (f"; new serious: {'; '.join(new_hard[:3])[:300]}" if new_hard else "")
      )
      worse = bool(new_hard) or (heavier if SEVERITY_LEVELS else after > before)
      if not worse:
        return answer
    else:
      after = await self.fault_count()
      await self.session.log(f"checker: faults before the repair {before}, after {after}")
      if after <= before:
        return answer
    await self.session.log("checker: the repair made things worse; the files are put back")
    await self.put_back()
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
      await self.final_verification()
    except (taskbridge.TaskError, taskbridge.Cancelled):
      pass
    if EMPTY_FALLBACK and not reviewing and not visible(text):
      text = await self.fallback_answer()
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
    done = [p for p in named_outputs(self.session.instruction) if p not in missing]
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
    if faults is None or any(HARD_FAULT.search(f) for f in faults):
      return
    try:
      saved = snapshot.parse(await self.session.exec(
          snapshot.save_command(self.session.workdir, START_MARK, INCUMBENT_TAR, REVIEW_BACKUP_MB, INCUMBENT_TAR + ".list", INCUMBENT_TAR + ".json"), 300))
    except (taskbridge.TaskError, taskbridge.Cancelled):
      return
    if saved.get("rc") == 0:
      self.incumbent = {"answer": answer, "faults": faults}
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
    await self.session.log(f"incumbent: the final state has new serious fault(s): {'; '.join(new[:3])[:300]}; the earlier passing files are put back")
    try:
      back = snapshot.parse(await self.session.exec(
          snapshot.restore_command(self.session.workdir, INCUMBENT_TAR, INCUMBENT_TAR + ".list", INCUMBENT_TAR + ".json"), self.gate_timeout(300)))
    except (taskbridge.TaskError, taskbridge.Cancelled):
      return answer
    if back.get("rc") != 0:
      await self.session.log(f"incumbent: restoring failed ({back.get('error', '')[:200]})")
      return answer
    self.session.final_message = self.incumbent["answer"]
    return self.incumbent["answer"]

  async def put_back(self) -> None:
    """Restores the workspace to what `review` saved, and logs any damage."""
    try:
      back = snapshot.parse(await self.session.exec(
          snapshot.restore_command(self.session.workdir, SNAPSHOT),
          self.gate_timeout(300)))
    except taskbridge.Cancelled:
      return  # the task is over; there is nobody to put the files back for
    except taskbridge.TaskError as exc:
      await self.session.log(f"checker: could not restore the files ({str(exc)[:200]})")
      return
    if back.get("rc") != 0:
      await self.session.log(
          f"checker: restoring the files failed ({back.get('error', '')[:200]})"
      )
    if back.get("damaged"):
      await self.session.log(
          f"checker: {back['damaged_count']} file(s) differ from before the review:"
          f" {', '.join(back['damaged'][:5])}"
      )

  async def artifact_hash(self, files: list[str]) -> str:
    """Returns one sha256 over the paths and contents of `files`, or ""."""
    if not files:
      return ""
    try:
      result = await self.session.exec(
          "python3 -c " + shlex.quote(ARTIFACT_HASH) + " "
          + " ".join(shlex.quote(f) for f in sorted(files)),
          120,
      )
      return result.get("output", "").strip().splitlines()[-1][:16]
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
          await self.session.log("checker: skipped, no file was created or changed")
          return ""
      except taskbridge.TaskError:
        pass
    state, text = await self.review_once()
    if REVIEW_TYPED and state == "UNKNOWN":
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
    await self.session.log(
        f"verification: {self.verdict['state']}, "
        + ("the files are those it looked at" if same else
           "the files changed after it (not re-reviewed)")
    )

  async def review_once(self) -> tuple[str, str]:
    """Has a fresh reviewer check the work, without letting it change any.

    Returns:
      The state (PASS, FIX or UNKNOWN) and the message that sends its findings
      back to the worker, or an empty string if there are none.
    """
    self.reviews += 1
    worker_said = self.session.final_message
    workdir = self.session.workdir
    try:
      changed = await self.changed_files()
      # keep the files as they are now, to put back after the review
      saved = snapshot.parse(await self.session.exec(
          snapshot.save_command(workdir, START_MARK, SNAPSHOT, REVIEW_BACKUP_MB), 300))
    except taskbridge.TaskError as exc:
      await self.session.log(f"checker: failed ({str(exc)[:300]})")
      return "UNKNOWN", ""
    if saved.get("rc") != 0:
      # without a copy the reviewer's changes could not be undone
      await self.session.log(
          f"checker: skipped, the files could not be saved ({saved.get('error', '')[:200]})"
      )
      return "UNKNOWN", ""
    # the faults the work has now, to compare with after the worker's repair
    self.review_answer = worker_said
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
      reviewer.saved_outputs = 1000  # leave the worker's saved outputs alone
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
      )
      await self.session.log("checker: started")
      report = await reviewer.run()
      looked = reviewer.tools_ok if SOURCE_TYPED else reviewer.tools_used
    except (openai.OpenAIError, taskbridge.TaskError) as exc:
      await self.session.log(f"checker: failed ({str(exc)[:300]})")
      self.verdict = {"state": "UNKNOWN", "artifacts": artifacts}
      return "UNKNOWN", ""
    finally:
      # undo anything it changed, and remove what it added
      await self.put_back()
    verdicts = VERDICT.findall(report)
    await self.session.log(
        f"checker: {verdicts[-1].upper() if verdicts else 'no verdict'}"
    )
    passed = bool(verdicts) and verdicts[-1].upper() == "PASS"
    state = "PASS" if passed else "FIX" if report and verdicts else "UNKNOWN"
    if REVIEW_TYPED and (not report or (passed and looked == 0)):
      state = "UNKNOWN"  # nothing was inspected, so nothing was verified
    self.verdict = {"state": state, "artifacts": artifacts}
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
