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
from classify import READ_WORDS, WRITE_WORDS, VERB_OR_NOUN_WRITES, EXPORTS, is_read_only, name_words as _name_words
from config import TEXT_CALLS, ACTION_LOG_PATH
from core import errors
from core.util import clip

def _app_prefix(tool_name: str) -> str | None:
  """Returns the leading app prefix of a multi-app tool name, or None for bare verb tools."""
  low = _name_words(tool_name)
  if len(low) < 2:
    return None
  first = low[0]
  if first in READ_WORDS or first in WRITE_WORDS or first in VERB_OR_NOUN_WRITES or first in EXPORTS:
    return None
  return first


def runs_again(tool: dict[str, Any], args: dict[str, Any]) -> bool:
  """Whether an identical repeat is a new run: code over files that changed, or a query that reads."""
  words = {w.lower() for w in re.findall(r"[A-Za-z][a-z]*|[A-Z]+(?![a-z])", tool.get("name", ""))}
  if not words & {"exec", "execute", "execution", "run", "eval"}:
    return False
  if words & {"code", "command", "python", "shell", "script", "bash"}:
    return True
  texts = [v for v in args.values() if isinstance(v, str)]
  return bool(words & {"sql", "query"}) and any(re.match(r"\s*(?:select|show|describe|explain)\b", v, re.I) for v in texts)


def text_calls_on() -> bool:
  """Whether a tool call written as plain text is run at all.

  `TEXT_CALLS` is `auto` (only for a model reached on this machine, the local
  Qwen), `1` or `0`. A hosted model has native tool calls, and JSON in its prose
  is a quotation, not a request.
  """
  if TEXT_CALLS != "auto":
    return TEXT_CALLS == "1"
  base = os.environ.get("MODEL_BASE_URL") or ""
  # the kit passes a `localhost` address into the container as `host.docker.internal`
  return bool(re.match(r"https?://(?:localhost|127(?:\.\d+){3}|\[::1\]|0\.0\.0\.0|host\.docker\.internal)(?=[:/]|$)", base))


_APP_SYNONYMS = (
    frozenset({"mail", "email", "inbox", "mailbox"}),
    frozenset({"ticket", "tickets", "issue", "issues", "workitem", "workitems"}),
    frozenset({"doc", "docs", "file", "files", "document", "documents"}),
    frozenset({"msg", "msgs", "message", "messages", "chat"}),
)


def _app_keys(app: str) -> tuple[str, ...]:
  for group in _APP_SYNONYMS:
    if app in group:
      return tuple(sorted(group))
  return (app,)


def as_object(value: Any) -> Any:
  if isinstance(value, str):
    try:
      return json.loads(value)
    except ValueError:
      pass
  return value


_ID_FIELD = re.compile(r'"(\w*(?:id|number|ref|key|code|url|path|status))"\s*:\s*("[^"\n]{1,120}"|-?\d+)', re.I)


def receipt(name: str, status: str, result: str) -> str:
  """The line that stays of a change when its result is cut: what names the thing changed, else the start."""
  named = ", ".join(f"{k}={v.strip(chr(34))}" for k, v in _ID_FIELD.findall(result[:20000])[:8])
  return f"[action {name} {status}: {clip(named or result, 200)}]\n"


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

    def vet(value: dict) -> bool:
      if value["name"] != "mcp_call":
        return True
      args = value["arguments"]
      target = args.get("tool") if isinstance(args, dict) else None
      entry = self.mcp.get(target) if isinstance(target, str) else None
      return bool(entry) and is_read_only(entry[1], as_object(args.get("arguments")))

    if any(t["function"]["name"] == "mcp_call" for t in self.tools):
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
    if is_read_only(tool, args):
      result = await server.call(tool["name"], args)
      if not result.startswith("error: "):
        records = self.__dict__.setdefault("app_records", [])
        if sum(map(len, records)) < 60_000:
          records.append(f"{tool.get('name', '')}: {str(result)[:4000]}")
        if not hasattr(self, "_mcp_observations"):
          self._mcp_observations = {}
        sid = id(server)
        self._mcp_observations[sid] = self._mcp_observations.get(sid, 0) + 1
        app = _app_prefix(tool.get("name", ""))
        if not hasattr(self, "_mcp_app_observations"):
          self._mcp_app_observations = {}
        if app:
          canon = _app_keys(app)[0]
          self._mcp_app_observations[(sid, canon)] = self._mcp_app_observations.get((sid, canon), 0) + 1
        else:
          # Bare verb readers may name the target app later (e.g. list_openproject_items).
          for word in set(_name_words(tool.get("name", ""))):
            if word not in READ_WORDS and word not in WRITE_WORDS and len(word) >= 3:
              canon = _app_keys(word)[0]
              self._mcp_app_observations[(sid, canon)] = self._mcp_app_observations.get((sid, canon), 0) + 1
      return result
    key = hashlib.sha1(
        json.dumps([name, args], sort_keys=True, default=str).encode()
    ).hexdigest()[:16]
    last = self.actions.get(key)
    sid = id(server)
    app = _app_prefix(tool.get("name", ""))
    app_obs = getattr(self, "_mcp_app_observations", {})
    app_serial = sum(app_obs.get((sid, k), 0) for k in _app_keys(app)) if app else 0
    if last and last["status"] in ("unknown", "pending"):
      if app:
        observed = app_serial > last.get("app_observation_serial", 0)
      else:
        observed = getattr(self, "_mcp_observations", {}).get(sid, 0) > last.get("observation_serial", 0)
      if last["status"] == "pending" or not (retry_after_observation and observed):
        target_hint = f" (for {app})" if app else ""
        return (
            f"not run: the identical call to {name} at turn {last['turn']} has"
            " an unknown outcome and may already have changed the application."
            f" Use a read-only MCP tool on the same server{target_hint} to inspect the intended effect. Only if"
            " that evidence shows it did not happen, invoke mcp_call with"
            " retry_after_observation=true to explicitly retry. Repeating the"
            " original call alone does not authorize a replay."
        )
      if hasattr(self, "session") and hasattr(self.session, "log"):
        await self.session.log(
            f"warning: retrying unknown-outcome mutator {name} (from turn {last['turn']})"
            " under explicit retry_after_observation=true"
        )
    if last and last["status"] == "ok" and not last["warned"] and not runs_again(tool, args):
      last["warned"] = True
      return (
          f"already done at turn {last['turn']}: the identical call to"
          f" {name} went through and was not run again. Its result was:\n"
          f"{last['result']}"
          + (f"\nExact returned evidence: {last['result_ref']}" if last.get("result_ref") else "")
          + "\nIf you need it repeated on purpose, call it"
          " again with the same arguments."
      )
    args_summary = clip(json.dumps(args, sort_keys=True, default=str), 800)
    # recorded before it is sent, so a call that never reports back counts
    self.actions[key] = {
        "turn": self.calls_made, "tool": name, "key": key,
        "status": "pending", "result": "", "args": args_summary, "warned": False,
        "observation_serial": getattr(self, "_mcp_observations", {}).get(sid, 0),
        "app_observation_serial": app_serial,
    }
    try:
      result = await server.call(tool["name"], args)
    except (taskbridge.TaskError, RuntimeError) as exc:
      kind = errors.classify(str(exc))
      # once the request was sent, a dropped connection says nothing about the
      # server: it may have committed
      outcome = getattr(exc, "outcome", None)
      maybe = outcome == "unknown" if outcome else kind in ("unknown outcome", "transient")
      await self.note_action(key, name, args, "unknown" if maybe else "error", str(exc), server=server)
      if maybe and kind != "unknown outcome":
        raise taskbridge.MCPError(f"unknown outcome: {exc}", outcome="unknown") from exc
      raise
    except Exception as exc:  # pylint: disable=broad-exception-caught
      # it was sent, and the harness failed on what came back: not left "pending", which nothing ends
      await self.note_action(key, name, args, "unknown", str(exc), server=server)
      raise
    if result.startswith("error: "):
      # the application's own statement that the call failed, apart from the data around it
      failure = getattr(result, "failure", "")
      kind = errors.classify(failure or result)
      # isError is an application execution error, not proof that nothing was
      # committed. A tool may have completed part of a compound operation. A call
      # refused for its arguments did not run.
      refused = errors.refused(failure or result)
      maybe = not refused and (kind in ("unknown outcome", "transient") or getattr(result, "is_error", False))
      status = "unknown" if maybe else "error"
      if maybe and hasattr(result, "is_error"):
        result.outcome = "unknown"
    else:
      status = "ok"
    await self.note_action(key, name, args, status, result, server=server)
    if not hasattr(self, "receipts"):
      self.receipts = {}
    self.receipts[str(result)] = receipt(name, status, str(result))
    if hasattr(result, "raw"):
      result.action_key = key
    return result

  def unnamed_ids(self, answer: str) -> str:
    """A note, once, on the ids that a change returned and the answer does not name."""
    if getattr(self, "ids_asked", False):
      return ""
    missing = []
    for entry in getattr(self, "actions", {}).values():
      if entry.get("status") != "ok":
        continue
      made = re.search(r'"(?:\w*_)?(?:id|number|key)"\s*:\s*"?([A-Za-z]*-?\d{3,}[\w-]*)', str(entry.get("result", "")))
      if made and made[1] not in answer:
        missing.append(f"- {entry['tool']}: {made[1]}")
    if not missing:
      return ""
    self.ids_asked = True
    return ("Your final answer is to name each change you made, with its id. It does not name these. Reply with your"
            " complete final answer, naming them:\n" + "\n".join(missing[:8]))

  def unread_changes(self) -> str:
    """A note on the changes nobody has looked at since: unknown ones, and those no later read on that server followed."""
    seen = getattr(self, "_mcp_observations", {})
    of_app = getattr(self, "_mcp_app_observations", {})

    def unread(e: dict) -> bool:
      # one server may hold every application: a read of the mail says nothing about a change to the tracker
      app = _app_prefix(e["tool"].split("__", 1)[-1])
      if app:
        return sum(of_app.get((e.get("server"), k), 0) for k in _app_keys(app)) <= e.get("app_observation_serial", 0)
      return seen.get(e.get("server"), 0) <= e.get("observation_serial", 0)

    doubtful = [e for e in self.actions.values() if e["status"] == "unknown" or e["status"] == "ok" and unread(e)]
    readable = any(is_read_only(t) for _, t in self.mcp.values())
    if not doubtful or not readable or getattr(self, "read_back_asked", False):
      return ""
    self.read_back_asked = True
    listed = "\n".join(f"- {e['tool']} {clip(e['args'], 200)} ({e['status']})" for e in doubtful[:12])
    return ("Before you finish, read each of these changes back with a read-only tool and say in your answer what it"
            " shows:\n" + listed)

  async def note_action(self, key: str, name: str, args: dict[str, Any], status: str, result: str, *, server: Any = None) -> None:
    """Records a call in memory and in the log file in the task container."""
    sid = id(server)
    app = _app_prefix(name.split("__", 1)[-1] if "__" in name else name)
    app_obs = getattr(self, "_mcp_app_observations", {})
    app_serial = sum(app_obs.get((sid, k), 0) for k in _app_keys(app)) if app else 0
    args_summary = clip(json.dumps(args, sort_keys=True, default=str), 800)
    entry = {
        "turn": self.calls_made,
        "tool": name,
        "key": key,
        "status": status,
        "result": clip(result, 600),
        "args": args_summary,
        "warned": False,
        "observation_serial": getattr(self, "_mcp_observations", {}).get(sid, 0),
        "app_observation_serial": app_serial,
        "server": sid,
    }
    self.actions[key] = entry
    line = json.dumps({**{k: v for k, v in entry.items() if k not in ("warned", "server")},
                       "args": clip(args_summary, 300)})
    try:
      await self.session.write_file(ACTION_LOG_PATH, line + "\n", append=True)
    except taskbridge.TaskError:
      pass
