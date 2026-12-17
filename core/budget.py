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

"""Time budget: the early-draft reminder and the closing summary."""

from __future__ import annotations

import openai
import taskbridge
from config import DRAFT_AFTER_CALLS, DRAFT_NOTE, SIDE_EFFORT
from core.gateway import CutOff, OutOfTime, StreamBadRequest, StreamCut
from core.util import visible


class Budget:
  """Time budget: the early-draft reminder and the closing summary."""

  def draft_note(self, started_with: float | None) -> str:
    """Returns the first-draft reminder when it is due, else an empty string.

    It is due once after `DRAFT_AFTER_CALLS` turns with tool calls, and once when half of
    the task's time has gone.

    Args:
      started_with: Seconds left when the task started, or `None`.
    """
    self.tool_calls_run += 1
    left = self.session.time_left()
    if not DRAFT_AFTER_CALLS:
      return ""
    if self.tool_calls_run == DRAFT_AFTER_CALLS:
      return DRAFT_NOTE
    if started_with and left is not None and not self.half_time_noted:
      if left < started_with / 2:
        self.half_time_noted = True
        return DRAFT_NOTE
    return ""

  async def finish(self, why: str) -> str:
    """Prompts the model for a final summary without tools when time is up.

    Args:
      why: Reason string prepended to the wrap-up prompt.

    Returns:
      The final summary text, falling back to `self.session.final_message`.
    """
    if self.reserve is None:
      # A successful closing summary cannot retroactively establish that the
      # interrupted work finished. Preserve the reason even when prose is fluent.
      self.termination_reason = "work stopped before normal completion was confirmed (" + why[:160].rstrip(".") + ")"
    self.messages.append({
        "role": "user",
        "content": (
            f"{why} Stop working now and answer with your final "
            "summary: what you delivered, where, and the key results."
        ),
    })
    left = self.session.time_left()
    if self.reserve is not None:
      # the reviewer's verdict, within what it may use
      try:
        return visible(
            (await self.complete(
                tool_choice="none",
                reserve=max(self.reserve - 120, 0),
                head=None,
                effort=SIDE_EFFORT or None,
            )).text
        )
      except (CutOff, openai.OpenAIError, OutOfTime, StreamBadRequest, StreamCut):
        return ""
    # the summary call gets taskbridge.time_share(left, 30) seconds, and at
    # least 5
    reserve = (
        0 if left is None else left - max(5, taskbridge.time_share(left, 30))
    )
    try:
      text = visible(
          (
              await self.complete(
                  tool_choice="none",
                  reserve=reserve,
                  head="",
                  effort=SIDE_EFFORT or None,
              )
          ).text
      )
    except (CutOff, openai.OpenAIError, OutOfTime, StreamBadRequest, StreamCut):
      text = ""
    if not text:
      self.termination_reason = "the closing summary could not be completed before stopping"
    return text or self.session.final_message
