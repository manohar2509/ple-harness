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

"""One log line per model call and per tool call: tokens, cache, effort, time."""

from __future__ import annotations

import contextvars
import json
import hashlib
import re
import time
from typing import Any
from config import EVENTS_PATH, TURN_TEXT_CHARS
from core.util import usage_counts, visible


def tool_state(result: Any) -> tuple[bool, str, str]:
  """Classifies a tool result consistently for telemetry, logs, and ok counts.

  Returns:
    Tuple of `(ok, event_state, log_state)`.
  """
  text = str(result)
  if text.startswith("error"):
    return False, "error", "error"
  match = re.match(r"exit code (\d+)", text)
  if match and match.group(1) != "0":
    code = match.group(1)
    return False, f"exit {code}", f"failed (exit {code})"
  if "(timed out" in text[:80]:
    return False, "timed out", "timed out"
  return True, "ok", "ok"


# what a call is for, where that is not the worker's own turn or the compaction notes (a context variable, so that
# calls which run at the same time keep their own label)
ACTOR: contextvars.ContextVar[str] = contextvars.ContextVar("actor", default="")


class Telemetry:
  """Logs what each model call and tool call cost, for measuring changes."""

  def event(self, kind: str, **fields: Any) -> None:
    """Queues one structured event (a model call, a failed attempt, a tool run)."""
    self.events.append(json.dumps({"t": round(time.time(), 2), "kind": kind, **fields}, default=str))

  async def flush_events(self, force: bool = False) -> None:
    """Appends the queued events to the event file in the task container."""
    if not self.events or (not force and len(self.events) < 25):
      return
    lines, self.events = "\n".join(self.events) + "\n", []
    try:
      await self.session.write_file(EVENTS_PATH, lines, append=True)
    except Exception:  # pylint: disable=broad-exception-caught
      pass  # the log is not worth failing a task for

  async def log_call(self, reply: Any, seconds: float, side: bool) -> None:
    """Logs the tokens, cache use, effort and time of one model call.

    Args:
      reply: The completed `Reply`.
      seconds: How long the successful attempt took.
      side: Whether this was a call outside the conversation.
    """
    self.calls_made += 1  # an id the action log uses: logging being off must not change it
    if side:
      self.side_call_seconds = [*getattr(self, "side_call_seconds", []), seconds][-5:]
    else:
      self.call_seconds = [*getattr(self, "call_seconds", []), seconds][-5:]
    usage = reply.usage
    prompt, cached, written, out = usage_counts(usage)
    role = getattr(self, "role", "worker")
    who = ACTOR.get() or ("notes" if side and role == "worker" else role)
    effort = self.sending_effort.get("reasoning_effort", "-")
    self.event("model_call", n=self.calls_made, who=who, side=side, prompt=prompt if usage else None, cached=cached if usage else None,
               cache_written=written if usage else None, out=out if usage else None, effort=effort, finish=reply.finish,
               seconds=round(seconds, 2), usage_reported=usage is not None, tool_calls=len(reply.calls))
    # The evaluator's trajectory records task-container operations, not the worker's
    # intermediate answers. Preserve those answers so finish-check rounds and false
    # claims can be diagnosed without guessing from token counts. Do not log reasoning,
    # request headers, credentials or tool argument values.
    answer = visible(reply.text)
    if answer and TURN_TEXT_CHARS:
      preview = answer[:TURN_TEXT_CHARS]
      while True:
        payload = json.dumps({
            "text": preview, "characters": len(answer),
            "truncated": len(answer) > len(preview),
            "sha256": hashlib.sha256(answer.encode("utf-8", "surrogatepass")).hexdigest(),
        }, ensure_ascii=True)
        if len(payload) <= 18000:
          break
        preview = preview[:len(preview) // 2]
      # Session.log caps a message at 20,000 characters, including escaped JSON.
      await self.session.log(f"reply {self.calls_made} {who}: " + payload)
    share = f" ({100 * cached // prompt}%)" if prompt else ""
    await self.session.log(
        f"call {self.calls_made} {who}: prompt {prompt}, cached {cached}{share}"
        + (f", cache written {written}" if written else "")
        + f", out {out}, effort {effort}, finish {reply.finish}, {seconds:.1f}s"
    )

  async def timed_tool(self, name: str, args: Any) -> str:
    """Runs a tool and logs how long it took and whether it failed."""
    start = time.monotonic()
    result = await self.run_tool(name, args)
    elapsed = time.monotonic() - start
    _, state_for_event, state_for_log = tool_state(result)
    text_len = len(str(result))
    self.event("tool", name=name, seconds=round(elapsed, 2), state=state_for_event, chars=text_len)
    await self.flush_events()
    await self.session.log(
        f"tool {name}: {elapsed:.1f}s, {state_for_log}, {text_len} chars"
    )
    return result
