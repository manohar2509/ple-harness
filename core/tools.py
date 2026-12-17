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

"""The tools the model calls, and the task's MCP servers."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import math
import posixpath
import re
import shlex
import taskbridge
from typing import Any
from config import MAX_DIRECT_MCP, MCP_CATALOG_CHARS
from config import BINARY_EXT, RANGED_READS, MCP_IMAGE_SAVE, MCP_TIME_CAP, CATALOG_MAX_NAMES, RANK_BM25, MCP_VALIDATE, CATALOG_BOUNDED, CLIP_MARK, INCOMPLETE, FIND_V2, MCP_EVIDENCE, REVIEW_BASH_GUARD, REVIEW_PY_WRITES, PY_WRITE_CALL, REVIEW_WRITES, DIRECT_MCP_CHARS, EMPTY_BINARY_WRITE, IMAGE_MAX_SIDE, MAX_IMAGES, MAX_TOOLS, MAX_VIEW_BYTES, MCP_CATALOG, MCP_DIRECT, OUTPUT_DIR, PDF_RENDER, READ_HINTS, READ_SLICES, REVIEW_TOOLS, TOOL_ERROR_CLASSES, TOOL_RESULT_CHARS, UNRESOLVED_PLACEHOLDER, VIEW_IMAGES
from core import errors
from intake import TEXT_DIR
from core.actions import is_read_only
from core.util import schema_problems, clip, encode_image, named_outputs, parse_region, unique_name, parse_arguments


def tool(
    name: str, description: str, required: list[str], **properties: Any
) -> dict[str, Any]:
  """Builds an OpenAI function-tool definition dictionary.

  Args:
    name: Tool function name.
    description: Human-readable tool description.
    required: List of required parameter names.
    **properties: Parameter JSON Schema definitions keyed by parameter name.

  Returns:
    An OpenAI function-tool specification dictionary.
  """
  return {
      "type": "function",
      "function": {
          "name": name,
          "description": description,
          "parameters": {
              "type": "object",
              "properties": properties,
              "required": required,
          },
      },
  }


TOOLS = [
    tool(
        "bash",
        "Run a bash command in the task container and return its exit code and"
        " output. Each call starts a new shell in the working directory: only"
        " files persist between calls.",
        ["command"],
        command={"type": "string"},
        timeout_sec={
            "type": "integer",
            "description": (
                "Stop the command after this many seconds (default 120)."
            ),
        },
    ),
    tool(
        "read_file",
        "Read a text file from the task container; for a long file give"
        " start_line and end_line to read part of it."
        if READ_SLICES
        else "Read a text file from the task container.",
        ["path"],
        path={"type": "string"},
        **(
            {
                "start_line": {"type": "integer", "description": "first line, from 1"},
                "end_line": {"type": "integer", "description": "last line, included"},
            }
            if READ_SLICES
            else {}
        ),
    ),
    tool(
        "write_file",
        "Create or overwrite a file in the task container; parent directories"
        " are created.",
        ["path", "content"],
        path={"type": "string"},
        content={"type": "string"},
        append={
            "type": "boolean",
            "description": (
                "Add to the end of the file instead (write a large file in"
                " parts)."
            ),
        },
    ),
    tool(
        "edit_file",
        "Replace exact text in a file. old_text must occur exactly once unless"
        " replace_all is true.",
        ["path", "old_text", "new_text"],
        path={"type": "string"},
        old_text={"type": "string"},
        new_text={"type": "string"},
        replace_all={"type": "boolean"},
    ),
]


VIEW_TOOL = tool(
    "view_image",
    "Look at an image file (PNG, JPG, TIFF, ...) or one page of a PDF, such as a"
    " drawing sheet or a scanned page. Give region to see part of it in more"
    " detail.",
    ["path"],
    path={"type": "string"},
    page={
        "type": "integer",
        "description": "Page of a PDF or multi-page TIFF, from 1 (default 1).",
    },
    region={
        "type": "array",
        "items": {"type": "number"},
        "description": (
            "[left, top, right, bottom] as fractions of the width and height,"
            " each from 0 to 1."
        ),
    },
)


MCP_TOOLS = [
    tool(
        "mcp_find",
        "Show the description and parameters of the task's own tools that match"
        " a query.",
        ["query"],
        query={
            "type": "string",
            "description": "A tool name, or words describing what you need. Empty or * lists the tools by server.",
        },
        cursor={
            "type": "integer",
            "description": "Skip this many matches; the previous answer gives the number.",
        },
        part={
            "type": "integer",
            "description": "For one tool by exact name whose schema was cut: the character to continue from.",
        },
    ),
    tool(
        "mcp_call",
        "Run one of the task's own tools.",
        ["tool", "arguments"],
        tool={"type": "string", "description": "The tool's name as listed."},
        arguments={"type": "object"},
        retry_after_observation={
            "type": "boolean",
            "description": "Explicitly retry an identical mutation with an unknown outcome, only after a read-only MCP call established it did not happen.",
        },
    ),
]


class MCPResult(str):
  """Text plus evidence belonging to this invocation, never a later result."""

  def __new__(cls, text: str, *, images=(), raw=None, is_error=False):
    value = super().__new__(cls, text)
    value.images, value.raw, value.is_error = list(images), raw, is_error
    return value


class MCPServer(taskbridge.MCPClient):
  """Client wrapper for a single task MCP server and its discovered tools."""

  def __init__(self, session: taskbridge.Session, spec: dict[str, Any]):
    super().__init__(session, spec["url"], client="custom-harness")
    self.name = spec["name"]
    self.tools: list[dict[str, Any]] = []
    self.images: list[tuple[str, str]] = []  # (mime, base64) of the last result

  async def start(self) -> None:
    """Initializes the MCP session and fetches the server's tool list."""
    await self.initialize()
    self.tools = await self.list_tools()

  @staticmethod
  def whole(text: str, what: str) -> str:
    """Returns accepted text whole, so the output guard can save exact evidence."""
    if not CLIP_MARK:
      return text[:TOOL_RESULT_CHARS]
    return text

  async def call(self, name: str, arguments: dict[str, Any]) -> str:
    """Calls tool `name` on the MCP server and formats the result as text.

    Args:
      name: Unprefixed MCP tool name on this server.
      arguments: Tool input arguments dictionary.

    Returns:
      Formatted text output (prefixed with `error: ` if `isError` is set).
    """
    result = await self.call_tool(name, arguments)
    self.images = []  # the images of this result, taken by the agent after the call
    parts = []
    content = (
        result.get("content") if isinstance(result.get("content"), list) else []
    )
    for item in content:
      kind = item.get("type") if isinstance(item, dict) else None
      if kind == "text":
        parts.append(str(item.get("text", "")))
      elif kind == "resource":
        parts.append(self.whole(json.dumps(item.get("resource")), "resource"))
      elif kind == "resource_link":  # its uri, name and mimeType
        parts.append(self.whole(json.dumps(item), "resource link"))
      elif MCP_EVIDENCE and kind == "image" and isinstance(item.get("data"), str):
        size = len(item["data"]) * 3 // 4
        if size <= MAX_VIEW_BYTES:
          self.images.append((str(item.get("mimeType") or ""), item["data"]))
          parts.append(f"[image {item.get('mimeType', '')}, {size} bytes: shown to you after the tool results]")
        else:
          parts.append(f"[image {item.get('mimeType', '')}, {size} bytes: too large to show]")
      elif MCP_EVIDENCE and kind == "audio":
        parts.append(f"[audio {item.get('mimeType', '')}, {len(str(item.get('data', ''))) * 3 // 4} bytes: cannot be played]")
      else:
        parts.append(f"[{kind or 'unknown'} content not shown]")
    structured = result.get("structuredContent")
    if structured is not None:
      shown = json.dumps(structured)
      if not parts:
        parts.append(shown)
      elif MCP_EVIDENCE and shown not in "\n".join(parts):
        # a text message beside a returned id or object: both are kept
        parts.append("[structured result] " + self.whole(shown, "structured result"))
    text = "\n".join(parts) or "(no content)"
    rich = any(isinstance(item, dict) and item.get("type") != "text" for item in content)
    return MCPResult(
        f"error: {text}" if result.get("isError") else text,
        images=self.images,
        raw=result if MCP_EVIDENCE and (rich or structured is not None or result.get("_meta")) else None,
        is_error=bool(result.get("isError")),
    )


class Tools:
  """The tools the model calls, and the task's MCP servers."""

  def defer_mcp_tools(self, error: str) -> bool:
    """Recovers once from a demonstrated native MCP schema/menu refusal.

    The registry and broker remain intact. Ordinary requests keep the startup
    menu frozen; only an endpoint's schema/count rejection changes its epoch.
    """
    refusal = re.search(
        r"(?:invalid|unsupported|unrecognized)\s+(?:json\s+)?schema[^\n]{0,160}(?:function|tool)"
        r"|(?:tool|function)[^\n]{0,160}(?:input.?schema|json.?schema|schema)"
        r"|(?:tools|functions)\[\d+\][^\n]{0,160}(?:parameters|schema)"
        r"|too many\s+(?:tools|functions)"
        r"|(?:tools|functions)[^\n]{0,160}(?:array too long|maximum length|max.?items|maximum (?:number|count))",
        str(error), re.I,
    )
    native = [t for t in self.tools if t.get("function", {}).get("name") in self.mcp]
    if not refusal or not native:
      return False
    self.tools = [t for t in self.tools if t.get("function", {}).get("name") not in self.mcp]
    note = "The endpoint refused native MCP schemas/count. Every registered task tool remains available through mcp_find and mcp_call."
    self.mcp_note = getattr(self, "mcp_note", "") + "\n" + note
    if hasattr(self, "messages"):
      self.messages.append({"role": "user", "content": note})
    if hasattr(self, "event"):
      self.event("mcp_defer", native_removed=len(native), registry_size=len(self.mcp))
    return True

  async def run_tool(self, name: str, args: dict[str, Any]) -> str:
    """Runs a tool call and classifies a failure (`TOOL_ERROR_CLASSES`).

    Args:
      name: Tool function name.
      args: Parsed tool arguments dictionary.

    Returns:
      The tool output, with `error[class]: ...` for a failure.
    """
    result = await self.dispatch_tool(name, args)
    return errors.tag(result) if TOOL_ERROR_CLASSES else result

  async def dispatch_tool(self, name: str, args: dict[str, Any]) -> str:
    """Dispatches a tool call by `name` and returns its clipped text output.

    Args:
      name: Tool function name (`bash`, `read_file`, `write_file`, `edit_file`,
        `mcp_find`, `mcp_call`, or a direct MCP tool name).
      args: Parsed tool arguments dictionary.

    Returns:
      The tool output or error string.
    """
    keys = sorted(str(key) for key in args) if isinstance(args, dict) else []
    await self.session.log(f"tool={name} argument_keys={keys} argument_chars={len(json.dumps(args))}")
    try:
      retry_after_observation = False
      if name == "mcp_call":
        retry_after_observation = args.get("retry_after_observation") is True
        name, args = str(args.get("tool", "")), args.get("arguments", {})
        if isinstance(args, str):
          args = parse_arguments({"arguments": args})
          if isinstance(args, str):
            return args
        if name not in self.mcp:
          return f"error: no tool named {name!r}; use mcp_find"
      if name in self.mcp:
        server, t = self.mcp[name]
        if self.reserve is not None and not is_read_only(t):
          return f"error: {name} may change something, and the checker only reads"
        if MCP_VALIDATE:
          problems = schema_problems(t.get("inputSchema"), args)
          if problems:
            # nothing was sent: this is a refusal, not an unknown outcome
            return (
                f"error: {name} was not called, its arguments do not fit its schema: "
                + "; ".join(problems) + ". Ask mcp_find for the schema."
            )
        if MCP_TIME_CAP:
          # a call may not run into the time kept for the final summary
          left = self.session.time_left()
          server.timeout_sec = 300 if left is None else max(5, min(300, int(left - self.finish_margin)))
        result = await self.run_mcp(name, t, server, args, retry_after_observation=retry_after_observation)
        receipt = ""
        if getattr(result, "raw", None) is not None:
          record = await self.save_evidence(json.dumps(result.raw), suffix=".json")
          if record is not None:
            result.raw_archive_path = record["path"]
            action_key = getattr(result, "action_key", None)
            if action_key in self.actions:
              self.actions[action_key]["result_ref"] = record["path"]
            receipt = f"\n[exact MCP result saved to {record['path']}; sha256={record['sha256']}; read it for full structured content and media]"
          else:
            receipt = "\n[exact MCP result could not be saved; the displayed projection may omit media or metadata]"
            self.mcp_evidence_unknown = getattr(self, "mcp_evidence_unknown", 0) + 1
        out = await self.guard(result)
        if getattr(result, "outcome", None) == "unknown" and out.startswith("error: "):
          out = "error: unknown outcome: " + out[len("error: "):]
        out += receipt
        if is_read_only(t) and not result.startswith("error: ") and result.strip() != "(no content)":
          self.inspection_ok = getattr(self, "inspection_ok", 0) + 1
        if is_read_only(t) and not result.startswith("error: ") and set(self.mcp_terms(t.get("name", ""))) & {"search", "query", "find"}:
          self.searches_ok = getattr(self, "searches_ok", 0) + 1
        saved = await self.show_mcp_images(name, server, result)
        if saved:
          out += "\n[the image is saved at " + ", ".join(saved) + "; view_image can open it again]"
        return out
      if name == "mcp_find":
        if FIND_V2:
          return self.find_mcp2(str(args.get("query", "")), args.get("cursor"), args.get("part"))
        return self.find_mcp(str(args.get("query", "")))
      if self.reserve is not None:
        if name not in REVIEW_TOOLS:
          return f"error: {name} is not available to the checker"
        target = posixpath.normpath(self.path(str(args.get("path", ""))))
        workspace = posixpath.normpath(self.root()).rstrip("/")
        in_workspace = target == workspace or target.startswith(workspace + "/")
        if name == "write_file" and (not target.startswith("/tmp/") or in_workspace):
          return "error: the checker writes under /tmp only"
        if name == "bash" and REVIEW_BASH_GUARD:
          command = str(args.get("command", ""))
          shell = self.shell_part(command)
          stripped = self.without_tmp_writes(shell)
          if (REVIEW_WRITES.search(shell) and REVIEW_WRITES.search(stripped)) or self.python_writes_outside_tmp(command):
            return "error: the checker may not change files outside /tmp; copy what you need to /tmp first"
      handler = {
          "bash": self.bash,
          "read_file": self.read_file,
          "write_file": self.write_file,
          "edit_file": self.edit_file,
          "view_image": self.view_image,
          "record_requirements": self.record_requirements,
      }.get(name)
      if not handler:
        offered = [t["function"]["name"] for t in self.tools if t.get("function", {}).get("name")]
        return (
            f"error: there is no tool named {name}; the tools are: {', '.join(offered[:40])}"
            + (" (run shell commands such as ls through bash)" if "bash" in offered else "")
        )
      result = await handler(**args)
      inspected = name in ("read_file", "view_image") and not result.startswith("error: ")
      if name == "bash" and result.startswith("exit code 0\n") and not result.endswith("\n(no output)"):
        command = str(args.get("command", ""))
        inspected = bool(re.search(
            r"(?:^|[;&|\n])\s*(?:cat|head|tail|grep|rg|pdftotext|unzip|file|xxd|wc)\b"
            r"|(?:^|[;&|\n])\s*sed\b[^\n]*-n"
            r"|(?:^|[;&|\n])\s*python[23]?\b[\s\S]*(?:read|load|open|docx|pdf|xlsx|zipfile|Image|pptx)", command))
      if name == "bash" and re.match(r"exit code [01]\n", result):
        command = str(args.get("command", ""))
        if re.search(r"(?:^|[;&|\n])\s*(?:rg|grep)\b|(?:^|[;&|\n])\s*find\b[^\n]*-(?:name|iname|path|ipath)\b", command):
          self.searches_ok = getattr(self, "searches_ok", 0) + 1
      if inspected:
        self.inspection_ok = getattr(self, "inspection_ok", 0) + 1
      return await self.guard(result)
    except taskbridge.MCPError as exc:
      if TOOL_ERROR_CLASSES and exc.outcome in ("unknown", "not_sent", "rejected"):
        kind = "unknown outcome" if exc.outcome == "unknown" else "permanent"
        hint = errors.HINTS.get(kind)
        return f"error[{kind}]: {exc}" + (f" ({hint})" if hint else "")
      return f"error: {exc}"
    except taskbridge.TaskError as exc:
      return f"error: {exc}"
    except (
        AttributeError,
        KeyError,
        TypeError,
        ValueError,
        RuntimeError,
    ) as exc:
      return f"error: {type(exc).__name__}: {exc}"

  def root(self) -> str:
    """The task folder: where bash starts and relative paths resolve.

    It is the evaluator's working directory unless the instruction names a task
    folder inside it ("You are working in `/filesystem/<task>`"); see
    `find_task_root`.
    """
    return getattr(self, "task_root", "") or self.session.workdir

  def path(self, path: str) -> str:
    """Resolves `path` relative to the task folder (`root()`) if not absolute.

    Args:
      path: Absolute or task-folder-relative file path.

    Returns:
      The resolved container path string.
    """
    path = str(path).strip()
    return posixpath.normpath(
        path
        if path.startswith("/")
        else posixpath.join(self.root(), path)
    )

  def required_outputs(self) -> list[str]:
    """The files the instruction asks for, resolved against the task folder.

    In the evaluator's own folder the names are kept as the instruction writes
    them. In a named task folder a relative name is resolved to its absolute
    path, and a name that resolves to a path the instruction also gives in full
    is listed once. A bare file name stays bare: it is looked for anywhere.
    """
    names = named_outputs(self.session.instruction)
    if self.root() == self.session.workdir:
      return names
    out: list[str] = []
    for name in names:
      full = name if "/" not in name.strip("/") else self.path(name)
      if full not in out:
        out.append(full)
    return out

  @staticmethod
  def shell_part(command: str) -> str:
    """Returns `command` without its heredoc bodies and quoted strings: what the shell itself runs.

    A `>` or `->` inside python code or a quoted argument is not a redirect (run 12: 3 of the
    reviewer's checks refused for `if x > 5`). A command that runs a string as shell
    (`bash -c`, `sh -c`, `eval`, `xargs`) is judged whole.
    """
    # the heredoc's body goes; the rest of its first line (a redirect, a pipe) stays
    heredoc = re.compile(
        r"(<<-?\s*(['\"]?)([\w.-]+)\2[^\n]*)\n.*?\n[ \t]*\3[ \t]*(?=\n|$)", re.S,
    )
    pieces, end = [], 0
    for match in heredoc.finditer(command):
      pieces.append(command[end:match.start()])
      prefix = "".join(pieces)
      try:
        before = shlex.split(prefix, comments=True)
        after = shlex.split(prefix + " __PLE_HEREDOC_OPERATOR__", comments=True)
        operator = len(after) == len(before) + 1
      except ValueError:
        operator = False  # the apparent << is inside quoted data
      pieces.append(match.group(1) if operator else match.group(0))
      end = match.end()
    pieces.append(command[end:])
    shell = "".join(pieces)
    # A word inside Python, a comment or a quoted argument is not an executable.
    # shlex keeps quoted executable names usable while separating shell operators.
    # Substitutions and unparseable shell are judged whole, conservatively.
    if re.search(r"(?<!\\)(?:\$\(|`)", shell):
      return command
    try:
      lexer = shlex.shlex(shell, posix=True, punctuation_chars=";&|()<>{}\n")
      lexer.whitespace, lexer.whitespace_split = " \t\r", True
      tokens = list(lexer)
    except ValueError:
      return command

    nested = {"bash", "sh", "zsh", "dash", "ksh", "eval", "xargs", "source", "."}
    assignment = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")

    def executable(index):
      """Resolves common argv wrappers without treating their data as commands."""
      while index < len(tokens):
        word = tokens[index]
        if assignment.match(word):
          index += 1
          continue
        name = posixpath.basename(word)
        if name not in {"env", "timeout", "gtimeout", "command", "exec", "nohup"}:
          return name
        index += 1
        while index < len(tokens) and tokens[index].startswith("-"):
          option = tokens[index]
          if name == "env" and (option in ("-S", "--split-string") or option.startswith("--split-string=")):
            return "eval"  # env -S executes a string; keep its contents for review
          if name == "command" and option in ("-v", "-V"):
            return ""  # command lookup, not execution
          takes_value = (
              name == "env" and option in ("-u", "--unset", "-C", "--chdir", "-a", "--argv0")
              or name in ("timeout", "gtimeout") and option in ("-k", "--kill-after", "-s", "--signal")
              or name == "exec" and option == "-a"
          )
          index += 2 if takes_value else 1
          if option == "--":
            break
        if name in ("timeout", "gtimeout"):
          index += 1  # duration, followed by the actual command
      return ""

    at_command, skip_target, previous = True, False, ""
    for index, word in enumerate(tokens):
      if skip_target:
        skip_target = False
        continue
      if word and all(c in ";&|(){}\n" for c in word):
        at_command = True
        previous = ""
        continue
      if at_command:
        if word in {"if", "then", "elif", "else", "while", "until", "do", "!"} or assignment.match(word):
          continue
        if word and all(c in "<>" for c in word):
          skip_target = True
          continue
        if word.isdigit() and index + 1 < len(tokens) and set(tokens[index + 1]) <= set("<>"):
          continue  # descriptor before a leading redirect
        previous = executable(index)
        if previous in nested:
          return command
        at_command = False
      elif previous == "find" and word in {"-exec", "-execdir", "-ok", "-okdir"}:
        if executable(index + 1) in nested:
          return command
    return re.sub(r"\"(?:[^\"\\]|\\.)*\"|'[^']*'", '""', shell, flags=re.S)

  @staticmethod
  def python_writes_outside_tmp(command: str) -> bool:
    """Whether a python command opens a file for writing, or removes or moves one, outside /tmp.

    Reading with open() is not a change. A call is judged by the first string literal after it:
    one that does not start with /tmp/ is a change to the task's files; a path held in a
    variable is let through (the files are put back after the review).
    """
    if not REVIEW_PY_WRITES or not re.search(r"\bpython[0-9.]*\b", command):
      return False
    for match in PY_WRITE_CALL.finditer(command):
      if match.group(1):
        literals = re.findall(r"['\"]([^'\"\n]+)['\"]", match.group(1))
      else:
        # a method call or os/shutil call: the path literal before it, or inside its brackets
        before = command[max(0, match.start() - 160):match.start()]
        inside = command[match.end():match.end() + 160].split(")")[0]
        prior = re.findall(r"['\"]([^'\"\n]+)['\"]", before)[-1:]
        literals = (prior if match.group(0).startswith(".") else re.findall(r"['\"]([^'\"\n]+)['\"]", inside)) or prior
      # a copy, move or rename changes where it ends: its last path
      target = literals[-1] if literals and re.search(r"copy|move|rename|replace", match.group(0)) else (literals[0] if literals else "")
      if target and not target.startswith("/tmp/"):
        return True
    return False

  @staticmethod
  def without_tmp_writes(command: str) -> str:
    """Returns `command` with the parts that only change files under /tmp taken out.

    A copy, move or link counts as under /tmp only when it ends there (its last
    argument), so `cp /tmp/x output/a.csv` stays.
    """
    out = []
    for part in re.split(r"([;&|\n])", command):
      words = part.split()
      if words and words[0] in ("cp", "mv", "install", "ln"):
        if words[-1].startswith("/tmp/"):
          part = ""
      else:
        part = re.sub(r"(?:rm|tee|sed\s+-i\S*|dd|truncate|chmod|touch|mkdir)\b[^;&|\n]*?/tmp/\S*", "", part)
      out.append(part)
    return "".join(out)

  async def bash(self, command: str, timeout_sec: int = 120) -> str:
    """Executes `command` with bash in the task container.

    Args:
      command: Shell command string to run.
      timeout_sec: Timeout in seconds, cut to end before the time kept for the
        final summary.

    Returns:
      Formatted exit code and command output string.
    """
    if EMPTY_BINARY_WRITE.search(command):
      return (
          "error: refusing to create a binary deliverable with touch/echo/printf;"
          " generate a valid file with an appropriate library or tool"
      )
    cap = int(self.session.limits.get("exec_timeout_sec") or 600)
    left = self.session.time_left()
    if left is not None:
      cap = min(cap, max(1, int(left - self.finish_margin)))
    if self.root() != self.session.workdir:
      # the evaluator starts every command in its own folder; the task's
      # relative paths (output/...) belong to the task folder. Never continue
      # in the evaluator root if that folder was removed or became unreadable.
      command = f"cd -- {shlex.quote(self.root())} || exit 1\n{command}"
    result = await self.session.exec(
        command, taskbridge.positive_int(timeout_sec, 120, cap)
    )
    note = (
        (
            " (timed out; it may have partly run: look at its effect before"
            " repeating it)"
            if TOOL_ERROR_CLASSES
            else " (timed out)"
        )
        if result.get("timed_out")
        else ""
    )
    cut = (
        f"\n{INCOMPLETE}: the evaluator cut the output; the rest was never received. Narrow the command (grep, head, sed -n) to see it]"
        if CLIP_MARK and result.get("truncated") else ""
    )
    return (
        "exit code"
        f" {result['exit_code']}{note}\n{result['output'] or '(no output)'}{cut}"
    )

  async def text_copy(self, path: str) -> str:
    """Returns the scan's text copy of `path`, or "" if there is none.

    The scan's own list says which files have a copy, so this asks the container
    nothing.
    """
    if not self.intake:
      return ""
    full = self.path(path)
    rel = posixpath.relpath(full, self.intake.root or self.session.workdir)
    have = {name: d["path"] for d in self.intake.docs for name in [d["path"]] + d.get("copies", [])}
    for name in (rel, rel[:-4] if rel.endswith(".txt") else None):
      if name and not name.startswith("..") and name in have:
        return f"{TEXT_DIR}/{have[name]}.txt"
    return ""

  async def extracted_read(self, path: str, source: bytes, start_line=None, end_line=None) -> str:
    """A fresh, verified extraction for a binary source, or an empty result.

    A cache notice alone is not reading a document. Returning its actual text
    removes an unnecessary second call and prevents raw `strings`/grep workarounds.
    Both identities must match the scan; changed source or extraction falls back
    to format guidance rather than treating stale text as current evidence.
    """
    if not self.intake:
      return ""
    rel = posixpath.relpath(self.path(path), self.intake.root or self.session.workdir)
    doc = next((d for d in self.intake.docs if rel == d["path"] or rel in d.get("copies", [])), None)
    if not doc or doc.get("source_sha256") != hashlib.sha256(source).hexdigest() or not doc.get("text_sha256"):
      return ""
    copy = f"{TEXT_DIR}/{doc['path']}.txt"
    try:
      data = await self.session.read_file(copy)
    except taskbridge.TaskError:
      return ""
    if hashlib.sha256(data).hexdigest() != doc["text_sha256"]:
      return ""
    text = data.decode("utf-8", "replace")
    if not text.strip():
      return ""  # scans need view_image, not an empty extraction
    header = f"[text extracted from {path}; source and extraction match the workspace scan]"
    if doc.get("cut"):
      header += "\n[extraction is incomplete; inspect remaining source pages or data]"
    if start_line or end_line:
      lines = text.splitlines()
      first, last = max(1, int(start_line or 1)), min(len(lines), int(end_line or len(lines)))
      if first > len(lines):
        return f"error: the extracted text of {path} has only {len(lines)} lines"
      # Keep range receipts first so source coverage counts exactly the exposed
      # lines; the provenance header follows them instead of becoming data.
      return f"[lines {first}-{last} of {len(lines)}]\n" + "\n".join(lines[first - 1:last]) + "\n" + header
    return header + "\n" + text

  async def read_range(self, path: str, start_line: Any, end_line: Any) -> str | None:
    """Reads some lines of a text file in the container, moving only those lines.

    Returns:
      The lines with their header, or `None` when the whole-file read should
      decide (a binary file or an image, a missing file, a failed command).
    """
    if re.search(r"\.(png|jpe?g|tiff?|gif|bmp|webp|pdf)$", path, re.I):
      return None
    first = max(1, int(start_line or 1))
    last = int(end_line or 10**9)
    script = (
        "import sys, json\n"
        "p, a, b = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])\n"
        "f = open(p, 'rb')\n"
        "if b'\\0' in f.read(8192):\n"
        "    print(json.dumps({'binary': True})); sys.exit(0)\n"
        "f.seek(0); total = 0; out = []; size = 0\n"
        "for line in f:\n"
        "    total += 1\n"
        "    if a <= total <= b and size < 60_000:\n"
        "        s = line.decode('utf-8', 'replace').rstrip('\\r\\n'); out.append(s); size += len(s) + 1\n"
        "print(json.dumps({'total': total, 'lines': out, 'first': a}))\n"
    )
    try:
      result = await self.session.exec(
          f"python3 -c {shlex.quote(script)} {shlex.quote(self.path(path))} {first} {last}", 120
      )
      data = json.loads(result["output"].strip().splitlines()[-1])
    except (taskbridge.TaskError, ValueError, IndexError, KeyError):
      return None
    if data.get("binary") or "total" not in data:
      return None
    total, lines = int(data["total"]), data["lines"]
    if first > total:
      return f"error: {path} has only {total} lines"
    return f"[lines {first}-{min(total, last, first + len(lines) - 1)} of {total}]\n" + "\n".join(lines)

  async def read_file(
      self, path: str, start_line: int | None = None, end_line: int | None = None
  ) -> str:
    """Reads a UTF-8 text file from `path` in the task container.

    Args:
      path: File path inside the task container.
      start_line: First line to return, counted from 1 (with `end_line`).
      end_line: Last line to return.

    Returns:
      Decoded file contents, or a notice if the file is binary or empty.
    """
    if start_line and end_line and int(end_line) < int(start_line):
      return "error[permanent]: end_line must not be before start_line"
    if RANGED_READS and READ_SLICES and (start_line or end_line):
      ranged = await self.read_range(path, start_line, end_line)
      if ranged is not None:
        return ranged
    try:
      data = await self.session.read_file(self.path(path))
    except taskbridge.TaskError as exc:
      if READ_HINTS and "10 MB" in str(exc) and (start_line or end_line):
        # too big for one read: let the container cut the lines out
        first, last = int(start_line or 1), int(end_line or 100000000)
        out = await self.session.exec(
            f"sed -n '{first},{last}p' {shlex.quote(self.path(path))}", 60
        )
        cut = (
            f"\n{INCOMPLETE}: the evaluator cut these lines; ask for a smaller range]"
            if CLIP_MARK and out.get("truncated") else ""
        )
        return (out.get("output", "") or "(no such lines)") + cut
      copy = await self.text_copy(path) if READ_HINTS else ""
      if copy:
        raise taskbridge.TaskError(f"{exc}; the scan has its text at {copy}") from exc
      raise
    if VIEW_IMAGES and re.search(
        r"\.(png|jpe?g|tiff?|gif|bmp|webp)$", path, re.I
    ):
      return f"{path} is an image ({len(data)} bytes); look at it with view_image"
    if b"\0" in data[:8192] or (BINARY_EXT and re.search(r"\.(pdf|docx?|xlsx?|pptx?|zip|ifc?zip|dwg|png|jpe?g)$", path, re.I)):
      copy = await self.text_copy(path) if READ_HINTS else ""
      if copy:
        extracted = await self.extracted_read(path, data, start_line, end_line)
        if extracted:
          return extracted
      ext = posixpath.splitext(path)[1].lower()
      hint = ("look at its pages with view_image or use pdftotext -layout" if ext == ".pdf" else
              "inspect workbook values with Python/openpyxl (data_only=True)" if ext in {".xlsx", ".xlsm", ".xls"} else
              "extract paragraph text with Python or unzip word/document.xml" if ext in {".docx", ".doc"} else
              "inspect it with bash (python3, unzip -l, ...)")
      return (
          f"{path} is a binary file ({len(data)} bytes); "
          + (f"its text is at {copy}; read that (verify it against the current source if edited)" if copy else hint)
      )
    text = data.decode("utf-8", "replace")
    if READ_SLICES and (start_line or end_line):
      lines = text.splitlines()
      first = max(1, int(start_line or 1))
      last = min(len(lines), int(end_line or len(lines)))
      if first > len(lines):
        return f"error: {path} has only {len(lines)} lines"
      return f"[lines {first}-{last} of {len(lines)}]\n" + "\n".join(lines[first - 1:last])
    return text or "(empty file)"

  async def read_bytes(self, path: str) -> bytes:
    """Reads a file of up to `MAX_VIEW_BYTES`, in parts past the 10 MB limit."""
    result = await self.session.read_result(path)
    if not result.get("ok"):
      raise taskbridge.TaskError(result.get("error"))
    if not result.get("truncated"):
      return base64.b64decode(result["content_b64"])
    size = int(result.get("size") or 0)
    if not 0 < size <= MAX_VIEW_BYTES:
      raise taskbridge.TaskError(f"{path} is too large to view ({size} bytes)")
    part, step, data = f"{OUTPUT_DIR}/part", 9_000_000, b""
    for start in range(0, size, step):
      await self.session.exec(
          f"mkdir -p {OUTPUT_DIR} && tail -c +{start + 1} {shlex.quote(path)}"
          f" | head -c {step} > {part}",
          60,
      )
      data += await self.session.read_file(part)
    return data

  async def show_mcp_images(self, name: str, server: Any, result: Any = None) -> list[str]:
    """Saves the images an MCP result carried and queues them for the model to see.

    Returns:
      The paths of the saved copies.
    """
    images = getattr(result, "images", getattr(server, "images", []))
    server.images = []
    paths = []
    for mime, data in images:
      try:
        raw = base64.b64decode(data, validate=True)
      except (ValueError, TypeError):
        continue  # the raw receipt keeps malformed media for diagnosis
      if MCP_IMAGE_SAVE:
        # the only copy of what the app drew: kept when the picture leaves the context
        ext = {"image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "image/webp": "webp", "image/svg+xml": "svg"}.get(mime, "bin")
        record = await self.save_evidence(raw, suffix=f".{ext}")
        if record is not None:
          paths.append(record["path"])
        elif not getattr(result, "raw_archive_path", None):
          self.mcp_evidence_unknown = getattr(self, "mcp_evidence_unknown", 0) + 1
      if VIEW_TOOL not in self.tools or len(self.pending_images) >= MAX_IMAGES:
        continue
      try:
        url, note = await asyncio.to_thread(
            encode_image, raw, 1, [0.0, 0.0, 1.0, 1.0]
        )
      except Exception:  # pylint: disable=broad-exception-caught
        continue  # not an image the viewer can read
      self.pending_images.append((f"{name} result ({note})", url))
    return paths

  async def view_image(
      self, path: str, page: int = 1, region: Any = None
  ) -> str:
    """Opens an image or a PDF page for the model to see.

    The picture follows this turn's tool results in a user message, since a
    tool result carries text only.

    Args:
      path: Image or PDF file in the task container.
      page: Page of a PDF or multi-page image, from 1.
      region: `[left, top, right, bottom]` fractions to zoom into.

    Returns:
      A line saying what will be shown, or an error message.
    """
    if VIEW_TOOL not in self.tools:
      return "error: images cannot be viewed here"
    if len(self.pending_images) >= MAX_IMAGES:
      return f"error: view at most {MAX_IMAGES} images at a time"
    full, page = self.path(path), int(page or 1)
    box = parse_region(region)
    label = f"{path}, page {page}" if page > 1 else path
    if full.lower().endswith(".pdf"):
      label = f"{path}, page {page}"
      out = f"{OUTPUT_DIR}/view.png"
      result = await self.session.exec(
          f"mkdir -p {OUTPUT_DIR} && rm -f {out} && cd /tmp && python3 -c"
          f" {shlex.quote(PDF_RENDER)} {shlex.quote(full)} {page} {out}"
          f" {IMAGE_MAX_SIDE} {' '.join(str(v) for v in box)}",
          120,
      )
      said = (result.get("output") or "").strip()
      if result.get("exit_code") != 0:
        return f"error: could not render the page: {said[-600:]}"
      data, page = await self.read_bytes(out), 1
      if "WHOLE" not in said:  # already cut to the region
        box = [0.0, 0.0, 1.0, 1.0]
    else:
      data = await self.read_bytes(full)
    try:
      url, note = await asyncio.to_thread(encode_image, data, page, box)
    except Exception as exc:  # pylint: disable=broad-exception-caught
      return f"error: cannot view {path}: {str(exc)[:300]}"
    if region:
      label += f", region {parse_region(region)}"
    self.pending_images.append((f"{label} ({note})", url))
    return f"{label}: the image follows these tool results ({note})"

  async def write_file(
      self, path: str, content: str, append: bool = False
  ) -> str:
    """Writes or appends `content` to `path` in the task container.

    Args:
      path: Destination file path inside the task container.
      content: Text content to write.
      append: Whether to append to the file instead of overwriting.

    Returns:
      Confirmation string with the resulting file size in bytes.
    """
    suffix = posixpath.splitext(path)[1].lower()
    if suffix in {".xlsx", ".pdf", ".docx", ".zip", ".pptx"}:
      return (
          f"error: {suffix} is a binary package; create and validate it with"
          " bash and an appropriate tool such as Python/openpyxl or zip"
      )
    if not content.strip():
      return "error: refusing to create an empty file; write substantive content"
    if UNRESOLVED_PLACEHOLDER.fullmatch(content):
      return (
          "error: this is an unresolved placeholder; use the actual value from"
          " the task files or tool results"
      )
    mcp_names = {tool.get("name", "").casefold() for _, tool in self.mcp.values()}
    if content.strip().casefold() in mcp_names:
      return (
          "error: this is the MCP tool name, not its returned value; use the"
          " exact value from the tool result"
      )
    size = await self.session.write_file(
        self.path(path), content, append=bool(append)
    )
    return f"{path} now holds {size} bytes"

  async def edit_file(
      self, path: str, old_text: str, new_text: str, replace_all: bool = False
  ) -> str:
    """Replaces `old_text` with `new_text` in `path` inside the task container.

    Args:
      path: Target file path inside the task container.
      old_text: Substring to search for.
      new_text: Replacement string.
      replace_all: Whether to replace all occurrences instead of requiring one.

    Returns:
      Confirmation string or an error message if `old_text` is missing or
      ambiguous.
    """
    text = (await self.session.read_file(self.path(path))).decode("utf-8")
    count = text.count(old_text) if old_text else 0
    if count == 0:
      return f"error: old_text was not found in {path}"
    if count > 1 and not replace_all:
      return (
          f"error: old_text occurs {count} times in {path}; add context to make"
          " it unique, or set replace_all"
      )
    await self.session.write_file(
        self.path(path),
        text.replace(old_text, new_text, -1 if replace_all else 1),
    )
    return f"replaced {count if replace_all else 1} occurrence(s) in {path}"

  async def connect_mcp(self, read_only: bool = False) -> str:
    """Builds one bounded, frozen native menu plus a complete local MCP broker."""
    specs = sorted(self.session.mcp_servers, key=lambda s: (str(s.get("name", "")), str(s.get("url", ""))))
    semaphore = asyncio.Semaphore(4)

    async def connect(spec):
      async with semaphore:
        server = MCPServer(self.session, spec)
        left = self.session.time_left()
        startup_limit = 60 if left is None else max(1, min(60, int(left - 5)))
        server.timeout_sec = startup_limit
        try:
          await asyncio.wait_for(server.start(), startup_limit)
          return server, None
        except (taskbridge.TaskError, RuntimeError, ValueError, TimeoutError) as exc:
          if getattr(server, "catalog_tools", None):
            server.tools = server.catalog_tools
            server.catalog_complete = False
            server.catalog_warning = f"discovery deadline/failure after partial catalog: {type(exc).__name__}"
            return server, None
          return server, f"{type(exc).__name__}: {exc}"

    self.mcp_catalog_status = []
    for server, failure in await asyncio.gather(*(connect(spec) for spec in specs)):
      if failure:
        await self.session.log(f"MCP server {server.name} unavailable: {failure}")
        self.mcp_catalog_status.append(f"{server.name}: unavailable ({failure[:200]})")
        continue
      for t in sorted(server.tools, key=lambda t: t["name"]):
        name = re.sub(r"[^A-Za-z0-9_-]", "_", f"{server.name}__{t['name']}")
        self.mcp[unique_name(name, self.mcp)] = (server, t)
      complete = getattr(server, "catalog_complete", True)
      status = "complete" if complete else "INCOMPLETE: " + getattr(server, "catalog_warning", "pagination did not finish")
      self.mcp_catalog_status.append(f"{server.name}: {len(server.tools)} tools, {status}")
      await self.session.log(f"MCP server {server.name}: {len(server.tools)} tools, {status}")
    if read_only:
      self.mcp = {n: v for n, v in self.mcp.items() if is_read_only(v[1])}
    if not self.mcp:
      return "" if not specs else "Task MCP capabilities unavailable or empty. " + "; ".join(self.mcp_catalog_status)[:MCP_CATALOG_CHARS]

    functions = {}
    for name, (_, t) in self.mcp.items():
      functions[name] = {
          "type": "function", "function": {
              "name": name,
              "description": (t.get("description") or t["name"])[:1024],
              "parameters": {k: v for k, v in (t.get("inputSchema") or {}).items() if k != "$schema"}
                  or {"type": "object", "properties": {}},
          },
      }
    # Keep the broker reachable even when every task function fits natively.
    # A native menu never changes after startup, preserving request cache prefixes.
    existing = {t["function"]["name"] for t in self.tools}
    self.tools += [t for t in MCP_TOOLS if t["function"]["name"] not in existing]
    limit = max(0, min(MAX_DIRECT_MCP, MAX_TOOLS - len(self.tools)))
    budget = max(0, DIRECT_MCP_CHARS)
    if self.context_window:
      budget = min(budget, max(0, int(self.context_window * 4 * 0.06)))
    if len(functions) <= limit and len(json.dumps(list(functions.values()))) <= budget:
      selected = list(functions)
    else:
      ranked = self.rank_mcp(self.session.instruction)
      selected, used = [], 2
      # Include an observation capability from the same service for a selected
      # mutator, when available. All omitted tools stay reachable via the broker.
      ordered = []
      for (name, (server, t)), _ in ranked:
        if name not in ordered:
          ordered.append(name)
        if not is_read_only(t):
          readers = [n for (n, (s, x)), _ in ranked if s is server and is_read_only(x)]
          if readers and readers[0] not in ordered:
            ordered.append(readers[0])
      for name in ordered:
        size = len(json.dumps(functions[name])) + 2
        if len(selected) >= limit:
          break
        if used + size <= budget:
          selected.append(name)
          used += size
    self.tools += [functions[name] for name in selected]
    if len(selected) == len(functions) and all("INCOMPLETE" not in x and "unavailable" not in x for x in self.mcp_catalog_status):
      return MCP_DIRECT + "\nAll task functions are direct; mcp_find and mcp_call also inspect or invoke the complete registry."

    servers: dict[str, list[str]] = {}
    for name, (server, _) in self.mcp.items():
      servers.setdefault(server.name, []).append(name)
    lines = [f"{len(self.mcp)} registered tools; {len(selected)} direct functions; every registered tool is callable with mcp_call."]
    if CATALOG_BOUNDED and len(self.mcp) > CATALOG_MAX_NAMES:
      for server, names in servers.items():
        groups: dict[str, list[str]] = {}
        for name in names:
          original = self.mcp[name][1]["name"]
          groups.setdefault(re.split(r"[_-]", original)[0] or original, []).append(name)
        shown = "; ".join(
            f"{g[:64]}_* ({len(v)}: {', '.join(x[len(server) + 2:] for x in v[:3])}"
            + (", ..." if len(v) > 3 else "") + ")"
            for g, v in sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:12]
        )
        lines.append(f"{server}: {len(names)} tools in {len(groups)} groups: {shown}")
    else:
      lines += [f"{server}: {', '.join(names)}" for server, names in servers.items()]
    lines += self.mcp_catalog_status
    lines.append("Call mcp_find with * and cursor to enumerate all registered names, or with words/exact name to inspect schemas. INCOMPLETE catalogs cannot support claims that a capability is absent.")
    catalog = "\n".join(lines)
    if CATALOG_BOUNDED and len(catalog) > MCP_CATALOG_CHARS:
      suffix = "\n[Overview abbreviated. mcp_find query=* enumerates every registered tool and catalog completeness.]"
      catalog = catalog[:max(0, MCP_CATALOG_CHARS - len(suffix))] + suffix
    return MCP_CATALOG.format(catalog=catalog)

  @staticmethod
  def mcp_terms(text: str) -> list[str]:
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    out = []
    for word in re.split(r"[^A-Za-z0-9]+", text.lower()):
      if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        word = word[:-1]
      if word:
        out.append(word)
    return out

  def rank_mcp(self, query: str) -> list:
    """Indexes full original names and nested schemas once per local registry."""
    key = tuple((name, id(t)) for name, (_, t) in self.mcp.items())
    if getattr(self, "_mcp_index_key", None) != key:
      index, df = {}, {}
      for name, (server, t) in self.mcp.items():
        weighted: dict[str, float] = {}
        def add(value, weight):
          for word in self.mcp_terms(str(value)):
            weighted[word] = weighted.get(word, 0.0) + weight
        add(name, 3); add(t.get("name", ""), 3); add(t.get("title", ""), 3)
        add(getattr(server, "name", ""), 2); add(t.get("description", ""), 1)
        def schema_terms(schema, depth=0):
          if not isinstance(schema, dict) or depth > 64:
            return
          add(schema.get("description", ""), 0.5)
          required = schema.get("required") or []
          for field, value in schema.items():
            if field in ("properties", "$defs", "definitions") and isinstance(value, dict):
              for prop, spec in value.items():
                add(prop, 2 if prop in required else 1)
                schema_terms(spec, depth + 1)
            elif field in ("items", "additionalProperties") and isinstance(value, dict):
              schema_terms(value, depth + 1)
            elif field in ("anyOf", "oneOf", "allOf", "prefixItems") and isinstance(value, list):
              for spec in value:
                schema_terms(spec, depth + 1)
            elif field == "enum" and isinstance(value, list):
              for enum in value:
                add(enum, 1)
            elif field == "const":
              add(value, 1)
        schema_terms(t.get("inputSchema") or {})
        index[name] = weighted, sum(weighted.values())
        for word in weighted:
          df[word] = df.get(word, 0) + 1
      self._mcp_index_key, self._mcp_index, self._mcp_df = key, index, df
    index, df = self._mcp_index, self._mcp_df
    docs = len(index)
    average = (sum(length for _, length in index.values()) / max(1, docs)) or 1.0
    stop = {"the", "a", "an", "of", "to", "for", "in", "on", "and", "or", "with", "do", "it", "please", "tool", "task", "use", "using"}
    terms = set(self.mcp_terms(query)) - stop
    ranked = []
    for name, entry in self.mcp.items():
      t = entry[1]
      exact = query.casefold() in (name.casefold(), str(t.get("name", "")).casefold())
      weighted, length = index[name]
      score = 0.0
      for word in terms:
        tf = weighted.get(word, 0.0)
        if tf:
          score += (math.log(1 + (docs - df[word] + 0.5) / (df[word] + 0.5)) * tf * 2.2 /
                    (tf + 1.2 * (0.5 + 0.5 * length / average))) if RANK_BM25 else min(tf, 4)
      if exact or score:
        # Exact lookup must dominate any long fuzzy query or large catalog.
        ranked.append(((name, entry), score + (1e9 if exact else 0)))
    return sorted(ranked, key=lambda item: (-item[1], item[0][0]))

  def find_mcp2(self, query: str, cursor: Any = None, part: Any = None) -> str:
    """Returns a bounded page with an explicit cursor and exact schema fallback."""
    try:
      if isinstance(cursor, bool) or isinstance(part, bool):
        raise ValueError
      cursor = int(cursor or 0)
      part = int(part or 0)
      if cursor < 0 or part < 0:
        raise ValueError
    except (TypeError, ValueError, OverflowError):
      return "error: cursor and part must be nonnegative whole numbers"
    query = (query or "").strip()
    budget = max(1024, TOOL_RESULT_CHARS)
    status = getattr(self, "mcp_catalog_status", [])
    incomplete = [line for line in status if "INCOMPLETE" in line or "unavailable" in line]
    warning = "\n[Catalog incomplete: " + "; ".join(incomplete)[:min(1500, budget // 4)] + "]" if incomplete else ""
    if query in ("", "*", "all", "list"):
      entries = sorted(self.mcp.items())
      total = len(entries)
      if cursor >= total and total:
        return f"[no tools remain at cursor={cursor}; total={total}; restart with cursor=0]" + warning
      groups, used, returned = {}, 0, 0
      for name, (server, _) in entries[cursor:]:
        if returned >= 60 or (returned and used + len(name) + 160 > budget - len(warning) - 600):
          break
        group = str(getattr(server, "name", "?"))[:128]
        groups.setdefault(group, []).append(name)
        used += len(name) + 160
        returned += 1
      lines = [f"{total} tools in {len({getattr(s, 'name', '?') for s, _ in self.mcp.values()})} group(s); showing {cursor + 1 if returned else 0}-{cursor + returned}; ask by name or words for the schemas:"]
      for group, names in groups.items():
        count = sum(str(getattr(s, "name", "?"))[:128] == group for s, _ in self.mcp.values())
        lines.append(f"{group} ({count}): {', '.join(names)}")
      if cursor + returned < total:
        lines.append(f"[{total - cursor - returned} more tools: ask with the same query and cursor={cursor + returned}]")
      else:
        lines.append("[no more tools]")
      return "\n".join(lines) + warning

    ranked = self.rank_mcp(query)
    if not ranked:
      return f"no tool matches {query!r}; ask with * to enumerate the registered tools" + warning
    # An exact alias is an authoritative lookup, independent of lexical ranking.
    exact_alias = next((item for item in ranked if item[0][0].casefold() == query.casefold()), None)
    if exact_alias:
      ranked = [exact_alias]
    else:
      exact_originals = [item for item in ranked if str(item[0][1][1].get("name", "")).casefold() == query.casefold()]
      if exact_originals:
        ranked = exact_originals
    total = len(ranked)
    exact = ranked[0][1] >= 1e9 and total == 1
    if part and not exact:
      return "error: part requires one exact alias; first select a tool from the matches"
    if cursor >= total:
      return f"[no matches remain at cursor={cursor}; total={total}; restart with cursor=0]" + warning

    def block(name, server, t):
      return (f"{name}: {t.get('description') or t.get('name') or ''}\n"
              f"original name: {t.get('name')}; server: {getattr(server, 'name', '?')}\n"
              f"annotations: {json.dumps(t.get('annotations') or {})}\n"
              f"parameters: {json.dumps(t.get('inputSchema') or {})}")

    payload_budget = budget - len(warning) - 600
    if exact:
      name, (server, t) = ranked[0][0]
      whole = block(name, server, t)
      if part or len(whole) > payload_budget:
        if part >= len(whole):
          return f"{name}: no more characters at part={part}; total={len(whole)}" + warning
        piece = whole[part:part + payload_budget]
        end = part + len(piece)
        return (f"{name}: exact tool record excerpt (characters {part}-{end} of {len(whole)}):\n{piece}"
                + (f"\n[{len(whole) - end} more characters: ask with the same exact query and part={end}]" if end < len(whole) else "\n[end of exact tool record]")
                + warning)
    found, used = [], 0
    for (name, (server, t)), _ in ranked[cursor:cursor + 8]:
      shown = block(name, server, t)
      if found and used + len(shown) + 2 > payload_budget:
        break
      if len(shown) > payload_budget:
        shown = (shown[:max(0, payload_budget - 160)]
                 + f"\n[record excerpt: ask for {name!r} by exact alias and part=0 to retrieve the complete description/schema]")
      found.append(shown)
      used += len(shown) + 2
    left = total - cursor - len(found)
    header = f"[matches {cursor + 1}-{cursor + len(found)} of {total}"
    header += f"; {left} more: ask again with cursor={cursor + len(found)}]" if left > 0 else "; no more]"
    return header + "\n" + "\n\n".join(found) + warning

  def find_mcp(self, query: str) -> str:
    """Finds MCP tools matching `query` and formats their schemas.

    Returns as many matching tool schemas as fit within `TOOL_RESULT_CHARS`
    (always at least one, without truncating any individual schema).

    Args:
      query: Tool name or search keywords.

    Returns:
      Formatted descriptions and JSON parameter schemas of matching tools.
    """
    words = [w for w in re.split(r"[^a-z0-9]+", query.lower()) if w]

    def score(item):
      name, (_, t) = item
      text = f"{name} {t.get('description') or ''}".lower()
      return (
          (query == name) * 100
          + sum(w in name.lower() for w in words) * 3
          + sum(w in text for w in words)
      )

    best = [
        item
        for item in sorted(self.mcp.items(), key=score, reverse=True)[:8]
        if score(item) > 0
    ]
    if not best:
      return (
          f"no tool matches {query!r}; the names are listed in the system"
          " prompt"
      )
    found = [
        f"{name}: {(t.get('description') or '')[:400]}\nparameters:"
        f" {json.dumps(t.get('inputSchema') or {})}"
        for name, (_, t) in best
    ]
    while len(found) > 1 and len("\n\n".join(found)) > TOOL_RESULT_CHARS:
      found.pop()
    return "\n\n".join(found)
