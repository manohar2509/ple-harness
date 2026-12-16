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

"""A record of the task's MCP calls, so a call is not run twice by accident."""

from __future__ import annotations

import hashlib
import json
import os
import re
from typing import Any
import taskbridge
from config import TEXT_CALLS, TEXT_CALLS_STRICT, ACTION_LOG, ACTION_LOG_PATH, ACTION_STRICT, READ_NAME_ANYWHERE
from core import errors
from core.util import clip

# a tool whose name starts with one of these only reads
READ_WORDS = frozenset({
    "get", "list", "search", "find", "read", "query", "describe", "show",
    "fetch", "check", "view", "lookup", "count", "status", "preview", "browse",
    "inspect", "calculate", "compute", "validate", "verify",
})
# a name that reads in a way that can still write a file or an object
EXPORTS = frozenset({"export"})


# a word that makes a tool change something, wherever it is in the name
WRITE_WORDS = frozenset({
    "send", "create", "add", "insert", "update", "edit", "write", "delete",
    "remove", "close", "submit", "post", "put", "patch", "reply", "forward",
    "upload", "move", "copy", "set", "mark", "assign", "approve", "reject",
    "save", "cancel", "archive", "rename", "merge", "run", "execute", "apply",
    "import", "append", "replace", "clear", "reset", "publish", "invite", "share",
    "lock", "unlock", "commit", "push", "stage", "sign", "book", "order", "pay",
    "charge", "transfer", "trigger", "start", "stop", "restart", "enable", "disable",
    "install", "deploy", "schedule", "assign", "claim", "release", "grant", "revoke",
    "tag", "label", "flag", "pin", "star", "restore", "convert", "generate", "render",
    "build", "compile", "train", "sync", "refresh", "retry", "resolve", "complete",
})


def is_read_only(tool: dict[str, Any]) -> bool:
  """Whether an MCP tool only reads, by its annotations or else its name."""
  annotations = tool.get("annotations")
  hint = annotations.get("readOnlyHint") if isinstance(annotations, dict) else None
  if isinstance(hint, bool):
    return hint
  words = re.findall(r"[A-Za-z][a-z]*|[A-Z]+(?![a-z])", tool.get("name", ""))
  low = [w.lower() for w in words]
  if ACTION_STRICT and EXPORTS & set(low):
    return False
  if READ_NAME_ANYWHERE:
    # `email_list` and `openproject_get_work_package` read: a read word anywhere,
    # and no word that writes
    return any(w in READ_WORDS for w in low) and not any(w in WRITE_WORDS for w in low)
  return bool(low) and low[0] in READ_WORDS


def text_calls_on() -> bool:
  """Whether a tool call written as plain text is run at all.

  `TEXT_CALLS` is `auto` (only for a model reached on this machine, the local
  Qwen), `1` or `0`. A hosted model has native tool calls, and JSON in its prose
  is a quotation, not a request.
  """
  if TEXT_CALLS != "auto":
    return TEXT_CALLS == "1"
  base = os.environ.get("MODEL_BASE_URL") or ""
  return bool(re.match(r"https?://(?:localhost|127\.|\[::1\]|0\.0\.0\.0)", base))


class Actions:
  """Keeps the log of MCP calls and answers an accidental repeat."""

  def text_call_policy(self):
    """Returns the tool names a text-recovered call may use, and a check on each call.

    Only the harness's own tools, `mcp_find` and read-only task tools are named.
    A task tool that may change something is left out, and `mcp_call` is let
    through only when the tool it names is read-only.
    """
    own = {t["function"]["name"] for t in self.tools} - set(self.mcp) - {"mcp_call"}
    names = own | {n for n, (_, t) in self.mcp.items() if is_read_only(t)}
    if not TEXT_CALLS_STRICT:
      names = {t["function"]["name"] for t in self.tools} | set(self.mcp)

    def vet(value: dict) -> bool:
      if value["name"] != "mcp_call" or not TEXT_CALLS_STRICT:
        return True
      args = value["arguments"]
      target = args.get("tool") if isinstance(args, dict) else None
      entry = self.mcp.get(target) if isinstance(target, str) else None
      return bool(entry) and is_read_only(entry[1])

    if TEXT_CALLS_STRICT and any(t["function"]["name"] == "mcp_call" for t in self.tools):
      names.add("mcp_call")
    return names, vet

  async def run_mcp(self, name: str, tool: dict[str, Any], server: Any, args: dict[str, Any], *, retry_after_observation: bool = False) -> str:
    """Calls an MCP tool; an identical repeat of a call that went through waits.

    A call that changes something is recorded with its outcome. When the model
    sends the same call again after it succeeded, or after it timed out and may
    have run, the first repeat is not run: the model gets the earlier result
    (or a warning) and may repeat the call on purpose. Reads always run.

    Args:
      name: The tool's name as the model knows it.
      tool: The MCP tool description.
      server: The `MCPServer` that has it.
      args: The call's arguments.

    Returns:
      The tool's text, or the answer for a repeated call.
    """
    if not ACTION_LOG or is_read_only(tool):
      result = await server.call(tool["name"], args)
      if is_read_only(tool) and not result.startswith("error: "):
        if not hasattr(self, "_mcp_observations"):
          self._mcp_observations = {}
        self._mcp_observations[id(server)] = self._mcp_observations.get(id(server), 0) + 1
      return result
    key = hashlib.sha1(
        json.dumps([name, args], sort_keys=True, default=str).encode()
    ).hexdigest()[:16]
    last = self.actions.get(key)
    if last and last["status"] in ("unknown", "pending"):
      observed = getattr(self, "_mcp_observations", {}).get(id(server), 0) > last.get("observation_serial", 0)
      if last["status"] == "pending" or not (retry_after_observation and observed):
        return (
            f"not run: the identical call to {name} at turn {last['turn']} has"
            " an unknown outcome and may already have changed the application."
            " Use a read-only MCP tool on the same server to inspect the intended effect. Only if"
            " that evidence shows it did not happen, invoke mcp_call with"
            " retry_after_observation=true to explicitly retry. Repeating the"
            " original call alone does not authorize a replay."
        )
    if last and last["status"] == "ok" and not last["warned"]:
      last["warned"] = True
      if last["status"] == "ok":
        return (
            f"already done at turn {last['turn']}: the identical call to"
            f" {name} went through and was not run again. Its result was:\n"
            f"{last['result']}"
            + (f"\nExact returned evidence: {last['result_ref']}" if last.get("result_ref") else "")
            + "\nIf you need it repeated on purpose, call it"
            " again with the same arguments."
        )
    if ACTION_STRICT:
      # recorded before it is sent, so a call that never reports back counts
      self.actions[key] = {
          "turn": self.calls_made, "tool": name, "key": key,
          "status": "pending", "result": "", "warned": False,
          "observation_serial": getattr(self, "_mcp_observations", {}).get(id(server), 0),
      }
    try:
      result = await server.call(tool["name"], args)
    except (taskbridge.TaskError, RuntimeError) as exc:
      kind = errors.classify(str(exc))
      # once the request was sent, a dropped connection says nothing about the
      # server: it may have committed
      outcome = getattr(exc, "outcome", None)
      maybe = outcome == "unknown" if outcome else kind == "unknown outcome" or (ACTION_STRICT and kind == "transient")
      await self.note_action(key, name, args, "unknown" if maybe else "error", str(exc), server=server)
      if maybe and kind != "unknown outcome":
        raise taskbridge.MCPError(f"unknown outcome: {exc}", outcome="unknown") from exc
      raise
    if result.startswith("error: "):
      kind = errors.classify(result)
      # isError is an application execution error, not proof that nothing was
      # committed. A tool may have completed part of a compound operation.
      maybe = kind == "unknown outcome" or (ACTION_STRICT and (kind == "transient" or getattr(result, "is_error", False)))
      status = "unknown" if maybe else "error"
      if maybe and hasattr(result, "is_error"):
        result.outcome = "unknown"
    else:
      status = "ok"
    await self.note_action(key, name, args, status, result, server=server)
    if hasattr(result, "raw"):
      result.action_key = key
    return result

  async def note_action(self, key: str, name: str, args: dict[str, Any], status: str, result: str, *, server: Any = None) -> None:
    """Records a call in memory and in the log file in the task container."""
    entry = {
        "turn": self.calls_made,
        "tool": name,
        "key": key,
        "status": status,
        "result": clip(result, 600),
        "warned": False,
        "observation_serial": getattr(self, "_mcp_observations", {}).get(id(server), 0),
    }
    self.actions[key] = entry
    line = json.dumps({**{k: v for k, v in entry.items() if k != "warned"},
                       "args": clip(json.dumps(args, default=str), 300)})
    try:
      await self.session.write_file(ACTION_LOG_PATH, line + "\n", append=True)
    except taskbridge.TaskError:
      pass
