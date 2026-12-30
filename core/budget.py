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

"""Time and token budget: the closing summary when either runs out."""

from __future__ import annotations

from typing import Any

import openai
import taskbridge
from config import COMPACT_LOW_SHARE, LIMITS_RUN_SEC, SIDE_EFFORT, TOKEN_BUDGET, TOKEN_REWORK_CALLS, TOKEN_WARN_CALLS
from core.gateway import CutOff, OutOfTime, OutOfTokens, StreamBadRequest, StreamCut
from core.telemetry import ACTOR
from core.util import drop_tool_markup, usage_counts, visible


class Budget:
  """Time and token budget: the closing summary when either runs out."""

  tokens_used = 0  # input and output of every call so far, the checkers' included
  tokens_kept = 0  # what a checker leaves to its worker; 0: this agent is the worker
  closing = False  # the closing summary is being written: it may use what was kept for it

  def count_tokens(self, messages: list[dict[str, Any]] | None, usage: Any = None) -> None:
    """Adds one call to the tokens used, by estimate where the endpoint reported nothing.

    Args:
      messages: The side conversation that was sent, or None for the main one.
      usage: The usage the endpoint reported, if any.
    """
    if usage is None:
      self.tokens_used += self.next_tokens() if messages is None else self.message_tokens(messages)
    else:
      prompt, _, _, out = usage_counts(usage)
      self.tokens_used += prompt + out
      self.output_reported = self.output_reported or out > 0

  def tokens_left(self) -> int | None:
    """Tokens this run may still use, or None where no budget is set."""
    return TOKEN_BUDGET - self.tokens_used if TOKEN_BUDGET else None

  def check_tokens(self, messages: list[dict[str, Any]] | None) -> None:
    """Refuses a call that would take what the later calls need.

    That is the closing summary with a second try at it. For a checker it is the repairs that
    follow its report: a list of faults is worth nothing when no call is left to mend them.
    """
    left = self.tokens_left()
    if left is None or self.closing:
      return
    window = self.context_window or 1_048_576
    if left - self.tokens_kept > 4 * window:
      return  # no call is larger than the window: nothing to measure yet
    output = min(self.output_ceiling, window // 4)
    kept = self.tokens_kept or 2 * (self.next_tokens() + output)
    asked = (self.next_tokens() if messages is None else self.message_tokens(messages)) + output
    if left - asked < kept:
      raise OutOfTokens(f"{self.tokens_used} tokens used, and the {left} left are kept for the end of the run")

  def rework_tokens(self) -> int:
    """What a checker leaves to this agent: TOKEN_REWORK_CALLS calls of its present size."""
    return TOKEN_REWORK_CALLS * self.next_tokens()

  def tokens_word(self) -> str:
    """A word for the model once only a few more calls fit in the budget, or ""."""
    left = self.tokens_left()
    if left is None or left > TOKEN_WARN_CALLS * (self.context_window or 1_048_576):
      return ""
    # a history over the compaction point is cut back before the next call, so later calls send less than this one
    calls = max(0, left) // max(1, min(self.next_tokens(), int(self.compact_at() * COMPACT_LOW_SHARE)))
    if calls >= TOKEN_WARN_CALLS:
      return ""
    return f" [this task's token limit has room for about {calls} more calls: bring the deliverables to their final state first]"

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
    # Avoid invoking last_version() -> passes() -> limits.py when it could eat
    # the time remaining for the closing summary.
    if left is None or (
        left > max(240.0, getattr(self, "finish_margin", 0.0) + min(LIMITS_RUN_SEC, 420.0) + 60.0)
        and "not answering" not in why
    ):
      try:
        if await self.last_version():  # the files are the last ones that passed, and their answer is complete
          return self.session.final_message
      except taskbridge.TaskError:
        pass
    # a closing summary cannot show that the interrupted work was finished
    self.termination_reason = "work stopped before normal completion was confirmed (" + why[:160].rstrip(".") + ")"
    full = getattr(self, "full_answer", "")
    if full and self.session.final_message == full and self.tool_calls_run == getattr(self, "full_at", -1):
      return full  # nothing has changed since the complete answer: a summary could only be a poorer one
    absent = []
    if (left is None or left > 90) and hasattr(self, "missing_outputs"):
      try:
        absent = await self.missing_outputs()
      except Exception as exc:  # pylint: disable=broad-exception-caught  # the closing has to go on
        await self.session.log(f"closing: the output check did not run ({type(exc).__name__})")
    self.messages.append({
        "role": "user",
        "content": (
            (f"These files that the task asks for do NOT exist: {', '.join(absent[:8])}. Say so plainly, and never describe"
             " a file as written or delivered unless you saw it being written. " if absent else "")
            + f"{why} Stop working now and answer with your final summary: the"
            " direct answers and key results, each deliverable and where it is,"
            " and anything left unfinished. Do not call any tools."
        ),
    })
    self.closing = True
    left = self.session.time_left()
    # the summary call gets taskbridge.time_share(left, 30) seconds, and at least 5,
    # clamped so reserve never goes negative past the hard deadline.
    reserve = (
        0 if left is None else max(0.0, left - max(5.0, taskbridge.time_share(left, 30)))
    )
    label = ACTOR.set("closing")
    try:
      # Keep tool_choice="auto" to preserve the cached prompt prefix; fall back
      # to "none" only if the model emits tool calls or no visible summary text.
      reply = await self.complete(
          tool_choice="auto",
          reserve=reserve,
          head="",
          effort=SIDE_EFFORT or None,
      )
      first_text = drop_tool_markup(visible(reply.text))
      text = first_text
      left = self.session.time_left()
      if (getattr(reply, "calls", None) or not first_text) and (left is None or left > 60.0):
        reserve = (
            0 if left is None else max(0.0, left - max(5.0, taskbridge.time_share(left, 30)))
        )
        try:
          retry = await self.complete(
              tool_choice="none",
              fallbacks=False,
              reserve=reserve,
              head="",
              effort=SIDE_EFFORT or None,
          )
          retry_text = drop_tool_markup(visible(retry.text))
          if retry_text:
            text = retry_text
        except (CutOff, openai.OpenAIError, OutOfTime, StreamBadRequest, StreamCut):
          pass
    except (CutOff, openai.OpenAIError, OutOfTime, StreamBadRequest, StreamCut):
      text = ""
    finally:
      ACTOR.reset(label)
      self.closing = False
    if not text:
      self.termination_reason = "the closing summary could not be completed before stopping"
    if absent:  # said by the harness too: a model has claimed files that were never written
      text = (f"Not delivered: {', '.join(absent[:8])} did not exist when the work stopped.\n\n" + (text or self.session.final_message)).rstrip()
    if text and full and full not in text and (len(full) >= 600 or len(text) < len(full)):  # the summary adds to the complete answer, never replaces it
      return self.session.final_message.rstrip() + "\n\n" + text
    return text or self.session.final_message
