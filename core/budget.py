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

"""Time budget: the closing summary when time runs out."""

from __future__ import annotations

import openai
import taskbridge
from config import SIDE_EFFORT
from core.gateway import CutOff, OutOfTime, StreamBadRequest, StreamCut
from core.util import drop_tool_markup, visible


class Budget:
  """Time budget: the closing summary when time runs out."""

  def closing_margin(self) -> float:
    """Seconds kept for the closing summary, sized from side-call latency when available.

    Uses the median of the last five side calls (falling back to worker calls),
    capped tightly at min(360, time_total / 10) so slow high-effort worker calls
    do not abort work 10-12 minutes early.
    """
    side_recent = sorted(getattr(self, "side_call_seconds", ()) or ())
    recent = side_recent or sorted(self.call_seconds)
    if not recent or not self.time_total:
      return self.margin_floor
    cap = min(360.0, self.time_total / 10)
    return max(self.margin_floor, min(2 * recent[len(recent) // 2], cap))

  async def finish(self, why: str) -> str:
    """Asks the model for its final summary, without tools, when time is up.

    Args:
      why: Reason string prepended to the wrap-up prompt.

    Returns:
      The final summary text, falling back to `self.session.final_message`.
    """
    left = self.session.time_left()
    # Avoid invoking last_version() -> passes() -> limits.py once inside the
    # closing margin, where it can consume the remaining time needed to summarize.
    if left is None or left > max(240.0, getattr(self, "finish_margin", 0.0) + 60.0):
      try:
        if await self.last_version():  # the files are the last ones that passed, and their answer is complete
          return self.session.final_message
      except taskbridge.TaskError:
        pass
    # a closing summary cannot show that the interrupted work was finished
    self.termination_reason = "work stopped before normal completion was confirmed (" + why[:160].rstrip(".") + ")"
    self.messages.append({
        "role": "user",
        "content": (
            f"{why} Stop working now and answer with your final summary: the"
            " direct answers and key results, each deliverable and where it is,"
            " and anything left unfinished."
        ),
    })
    left = self.session.time_left()
    # the summary call gets taskbridge.time_share(left, 30) seconds, and at least 5,
    # clamped so reserve never goes negative past the hard deadline.
    reserve = (
        0 if left is None else max(0.0, left - max(5.0, taskbridge.time_share(left, 30)))
    )
    try:
      text = drop_tool_markup(visible(
          (
              await self.complete(
                  tool_choice="none",
                  reserve=reserve,
                  head="",
                  effort=SIDE_EFFORT or None,
              )
          ).text
      ))
    except (CutOff, openai.OpenAIError, OutOfTime, StreamBadRequest, StreamCut):
      text = ""
    if not text:
      self.termination_reason = "the closing summary could not be completed before stopping"
    return text or self.session.final_message
