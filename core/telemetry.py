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

import time
from typing import Any
from config import TURN_LOG


class Telemetry:
  """Logs what each model call and tool call cost, for measuring changes."""

  async def log_call(self, reply: Any, seconds: float, side: bool) -> None:
    """Logs the tokens, cache use, effort and time of one model call.

    Args:
      reply: The completed `Reply`.
      seconds: How long the successful attempt took.
      side: Whether this was a side call (the compaction notes).
    """
    if not TURN_LOG:
      return
    usage = reply.usage
    extra = (getattr(usage, "model_extra", None) or {}) if usage else {}
    details = getattr(usage, "prompt_tokens_details", None) if usage else None
    prompt = (getattr(usage, "prompt_tokens", 0) or 0) if usage else 0
    out = (getattr(usage, "completion_tokens", 0) or 0) if usage else 0
    cached = (
        getattr(details, "cached_tokens", 0)
        or extra.get("cache_read_input_tokens", 0)
        or 0
    )
    written = extra.get("cache_creation_input_tokens", 0) or 0
    self.calls_made += 1
    who = "notes" if side else ("checker" if self.reserve is not None else "worker")
    effort = self.sending_effort.get("reasoning_effort", "-")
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
    if TURN_LOG:
      state = "error" if result.startswith("error") else "ok"
      await self.session.log(
          f"tool {name}: {time.monotonic() - start:.1f}s, {state},"
          f" {len(result)} chars"
      )
    return result
