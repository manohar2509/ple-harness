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
from typing import Any
from config import CHECK_MIN_SEC, CHECK_ROUNDS, REVIEW_SYSTEM, REVIEW_TOOLS, SNAPSHOT, START_MARK, TOOL_RESULT_CHARS, VERDICT, VIEW_IMAGES
from core.util import clip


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
    result = await self.session.exec(
        f"find {shlex.quote(self.session.workdir)} -type f -newer {START_MARK}"
        " 2>/dev/null | head -200",
        120,
    )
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
            "- The task's application tools are not available to you: do not"
            " report what only they could show.\n"
            if self.session.mcp_servers
            else ""
        ),
        minutes=minutes,
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": self.session.instruction + self.extra_task},
    ]

  async def review(self) -> str:
    """Has a fresh reviewer check the work, without letting it change any.

    Returns:
      The message that sends its findings back to the worker, or an empty string
      if it found nothing or could not run.
    """
    self.reviews += 1
    worker_said = self.session.final_message
    root = shlex.quote(self.session.workdir)
    listing = "/tmp/ple_work/files_before"
    try:
      changed = await self.changed_files()
      # keep the deliverables as they are now, to restore after the review
      await self.session.exec(
          f"find {root} -type f | sort > {listing}; find {root} -type f -newer"
          f" {START_MARK} -print0 | tar --null -T - -cPf {SNAPSHOT}",
          300,
      )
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
      )
      await self.session.log("checker: started")
      report = await reviewer.run()
      # undo anything it changed, and remove what it added
      await self.session.exec(
          f"tar -xPf {SNAPSHOT}; find {root} -type f | sort | comm -13"
          f" {listing} - | while IFS= read -r f; do rm -f -- \"$f\"; done",
          300,
      )
    except (openai.OpenAIError, taskbridge.TaskError) as exc:
      await self.session.log(f"checker: failed ({str(exc)[:300]})")
      return ""
    verdicts = VERDICT.findall(report)
    await self.session.log(
        f"checker: {verdicts[-1].upper() if verdicts else 'no verdict'}"
    )
    if not report or (verdicts and verdicts[-1].upper() == "PASS"):
      return ""
    return (
        "An independent checker reviewed the work and reported the following."
        " Confirm each point against the sources before changing anything, since"
        " the checker can be wrong, and fix those that hold without breaking"
        f" what already works (the files as they were are in {SNAPSHOT}, to"
        " unpack with tar -xPf if a change makes things worse). Then answer"
        " with your final summary of the deliverables, complete in itself.\n\n"
        + clip(report, TOOL_RESULT_CHARS)
    )
