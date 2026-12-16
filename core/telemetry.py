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

import json
import re
import time
from typing import Any
from config import EVENTS, EVENTS_PATH, TURN_LOG
from core.util import usage_counts


class Telemetry:
  """Logs what each model call and tool call cost, for measuring changes."""

  def event(self, kind: str, **fields: Any) -> None:
    """Queues one structured event (a model call, a failed attempt, a tool run)."""
    if not EVENTS:
      return
    self.events.append(json.dumps({"t": round(time.time(), 2), "kind": kind, "who": "checker" if self.reserve is not None else "worker", **fields}, default=str))

  async def flush_events(self, force: bool = False) -> None:
    """Appends the queued events to the event file in the task container."""
    if not EVENTS or not self.events or (not force and len(self.events) < 25):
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
      side: Whether this was a side call (the compaction notes).
    """
    self.calls_made += 1  # an id the action log uses: logging being off must not change it
    if not TURN_LOG:
      return
    usage = reply.usage
    prompt, cached, written, out = usage_counts(usage)
    who = "notes" if side else ("checker" if self.reserve is not None else "worker")
    effort = self.sending_effort.get("reasoning_effort", "-")
    self.event("model_call", n=self.calls_made, side=side, prompt=prompt if usage else None, cached=cached if usage else None,
               cache_written=written if usage else None, out=out if usage else None, effort=effort, finish=reply.finish,
               seconds=round(seconds, 2), usage_reported=usage is not None, tool_calls=len(reply.calls))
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
    seconds = round(time.monotonic() - start, 2)
    state_for_event = "ok"
    if str(result).startswith("error"):
      state_for_event = "error"
    else:
      match = re.match(r"exit code (\d+)", str(result))
      if match and match.group(1) != "0":
        state_for_event = f"exit {match.group(1)}"
      elif "(timed out" in str(result)[:80]:
        state_for_event = "timed out"
    self.event("tool", name=name, seconds=seconds, state=state_for_event, chars=len(str(result)))
    await self.flush_events()
    if TURN_LOG:
      state = "error" if result.startswith("error") else "ok"
      match = re.match(r"exit code (\d+)", result)
      if match and match.group(1) != "0":
        state = f"failed (exit {match.group(1)})"
      elif "(timed out" in result[:80]:
        state = "timed out"
      await self.session.log(
          f"tool {name}: {time.monotonic() - start:.1f}s, {state},"
          f" {len(result)} chars"
      )
    return result
