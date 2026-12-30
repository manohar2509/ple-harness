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
import contextvars
import copy
import hashlib
import io
import json
import math
import posixpath
import re
import readers
import shlex
import taskbridge
from typing import Any
import uuid
import zipfile
from classify import READ_WORDS, WRITE_WORDS
from core.actions import _app_keys
from config import CATALOG_MAX_GROUPS, CATALOG_MAX_NAMES, DIRECT_MCP_CHARS, EMPTY_BINARY_WRITE, FILE_ARGUMENT, FILE_ARGUMENT_BYTES, IMAGE_MAX_SIDE, INCOMPLETE, MAX_IMAGES, MAX_TOOLS, MAX_VIEW_BYTES, MCP_CATALOG, MCP_CATALOG_CHARS, MCP_DIRECT, OUTPUT_DIR, PDF_RENDER, READ_CHARS, TOOL_RESULT_CHARS, UNRESOLVED_PLACEHOLDER, VIEW_IMAGES
from core import errors
from intake import TEXT_DIR
from readers import DRAWING
from core.actions import is_read_only
from core.schema import json_objects, model_schema
from core.util import schema_problems, clip, clip_lines, encode_image, named_outputs, parse_region, unique_name, parse_arguments, task_brief

MCP_START_WAITS = (3, 6, 12, 24, 48, 60, 60)  # seconds between the attempts to start a task server
_CALL_TIMEOUT: contextvars.ContextVar[int | None] = contextvars.ContextVar("mcp_call_timeout", default=None)
_READ_RANGE_BYTES = 75_000  # safely below the evaluator's 100 KB exec output cap
_BASH_SPILL_THRESHOLD = 90_000
_BINARY_WRITE_EXTS = frozenset({
    ".xlsx", ".xlsm", ".xls", ".pdf", ".docx", ".docm", ".doc",
    ".pptx", ".pptm", ".ppt", ".ods", ".odt", ".odp",
    ".zip", ".tar", ".gz", ".sqlite", ".gpkg",
})
_ALLOW_EMPTY_NAMES = frozenset({"__init__.py", ".gitkeep", ".keep", ".nojekyll"})
_TRANSIENT_MCP = re.compile(
    r"HTTP (?:429|502|503)|connection (?:reset|refused|closed|aborted)|broken pipe|temporar",
    re.I,
)
_PERMANENT_STARTUP = re.compile(r"HTTP (?:401|403|405)\b", re.I)  # a 404 may be an application still starting
MCP_RETRY_SEC, MCP_RETRIES, MCP_RETRY_BUDGET = 30, 5, 30  # a server that failed at startup is tried again
_BASE64_ALT = re.compile(
    r"\b(?:or|and/or|alternatively|instead)\b[^.\n]{0,40}\bbase-?64\b"
    r"|\bbase-?64\b[^.\n]{0,20}\b(?:or|instead)\b"
    r"|\buse\s+\w*(?:base_?64|b64)\b|\bfor binary(?:\s+files?)?\s+use\b",
    re.I,
)


def _split_lf(text: str) -> list[str]:
  """Splits `text` on LF only (normalizing CRLF to LF) so `\\x0c` never shifts line numbers."""
  lines = text.replace("\r\n", "\n").split("\n")
  if lines and lines[-1] == "":
    lines.pop()
  return lines


def _decode_text(data: bytes) -> tuple[str, str]:
  """Decodes bytes as UTF-8, falling back to cp1252 then latin-1."""
  try:
    return data.decode("utf-8"), "utf-8"
  except UnicodeDecodeError:
    try:
      return data.decode("cp1252"), "cp1252"
    except UnicodeDecodeError:
      return data.decode("latin-1"), "latin-1"


def _app_group(original: str) -> str:
  """The application or thing a tool is about: its first word that is not a verb (get_invoice -> invoice)."""
  if "__" in original:
    return original.split("__", 1)[0]  # named outright, even when the name is also a verb
  parts = [p for p in re.split(r"[_-]", original) if p]
  if len(parts) < 2:
    parts = re.findall(r"[A-Z]?[a-z0-9]+|[A-Z]+(?![a-z])", original)
  if len(parts) < 2:
    return original
  return next((p for p in parts if p.lower() not in READ_WORDS | WRITE_WORDS), parts[0])


def _has_view_tool(tools: list[dict[str, Any]]) -> bool:
  return any(t.get("function", {}).get("name") == "view_image" for t in tools)


def _is_base64_spec(name: str, part: Any) -> bool:
  if not isinstance(part, dict):
    return False
  if str(part.get("contentEncoding", "")).lower() == "base64" or str(part.get("format", "")).lower() in ("byte", "base64"):
    return True
  if re.search(r"base_?64|b64", name, re.I):
    return True
  desc = str(part.get("description", ""))
  if not re.search(r"\bbase-?64\b", desc, re.I):
    return False
  return not _BASE64_ALT.search(desc)


def page(lines: list[str], first: int, last: int, total: int) -> str:
  """Lines `first` to `last` of a text: as many whole ones as one read shows, then where to go on.

  A cut in the middle would hide lines without saying which. `lines` holds them from `first` on,
  all of them or only the first.
  """
  shown, size = [], 0
  for line in lines:
    size += len(line) + 1
    if shown and size > READ_CHARS:
      break
    shown.append(line)
  end = first + len(shown) - 1
  rest = (f"\n[lines {end + 1}-{last} are not shown yet, one read holds {READ_CHARS} characters: go on with start_line={end + 1}]"
          if end < last else "")
  return f"[lines {first}-{end} of {total}]\n" + "\n".join(shown) + rest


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
                "Stop the command after this many seconds (default 120, up to 600)."
                " For slow computations, time a small test first or pass a larger timeout."
            ),
        },
    ),
    tool(
        "read_file",
        "Read a text file from the task container; for a long file give"
        " start_line and end_line to read part of it.",
        ["path"],
        path={"type": "string"},
        start_line={"type": "integer", "description": "first line, from 1"},
        end_line={"type": "integer", "description": "last line, included"},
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
    " drawing sheet or a scanned page. A CAD drawing (.dxf) or a Word, Excel,"
    " PowerPoint or SVG file is drawn page by page too, and a picture inside a Word"
    " file or an archive has the path report.docx!word/media/image1.png. Give"
    " region to see part of it in more detail.",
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


# files whose bytes say little to a reader: read_file gives the text in them
PACKED = re.compile(r"\.(?:pdf|docx?|dotx|xls[xm]?|pptx?|od[tsp]|rtf|zip|ifc|ifczip|dxf|dwg|eml|msg|step|stp|stl|fcstd|sqlite|gpkg)$", re.I)
# and those that view_image draws as pages before it shows one
DRAWN = re.compile(r"\.(?:dxf|svg|docx?|dotx|xls[xm]?|pptx?|od[tspg]|rtf|emf|wmf)$", re.I)
# Prints the text of one file into another. argv: the file, the file to write.
READ_ONE = readers.source() + r'''
OUT, sys.stdout = sys.stdout, sys.stderr  # a library may print a notice when it loads
text = text_of(sys.argv[1])
if text and text.strip():
    with open(sys.argv[2], "w", encoding="utf-8", errors="replace") as f:
        f.write(text[:9_000_000])
else:
    print(kind_of(sys.argv[1]), file=OUT)
'''

TODO_MARKS = {"done": "[x]", "in_progress": "[~]", "pending": "[ ]"}
TODO_TOOL = tool(
    "todo",
    "Keep your working checklist: each deliverable, each requirement to meet and"
    " each step left, with its status. Send the whole list every time. It is"
    " shown again after older turns are summarized, and items still open are"
    " pointed out when you finish.",
    ["items"],
    items={
        "type": "array",
        "items": {
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "status": {"type": "string", "enum": ["pending", "in_progress", "done"]},
            },
            "required": ["text", "status"],
        },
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
        arguments={"type": "string",
                   "description": 'The tool\'s arguments as one JSON object, for example {"id": 7}.'},
        timeout_sec={"type": "integer", "description": "For a slow tool: up to 600 (default 300)."},
        retry_after_observation={
            "type": "boolean",
            "description": "Explicitly retry an identical mutation with an unknown outcome, only after a read-only MCP call established it did not happen.",
        },
    ),
]


class MCPResult(str):
  """Text plus evidence belonging to this invocation, never a later result."""

  def __new__(cls, text: str, *, images=(), raw=None, is_error=False, failure=""):
    value = super().__new__(cls, text)
    value.images, value.raw, value.is_error = list(images), raw, is_error
    value.failure = failure  # the application's own words for a failure it did not flag
    return value


def _resolve_ref(ref: str, root: Any) -> dict[str, Any] | None:
  if not isinstance(ref, str) or not ref.startswith("#/") or not isinstance(root, dict):
    return None
  node: Any = root
  for raw in ref[2:].split("/"):
    key = raw.replace("~1", "/").replace("~0", "~")
    if isinstance(node, dict) and key in node:
      node = node[key]
    else:
      return None
  return node if isinstance(node, dict) else None


def byte_parameters(schema: Any, _seen: set[int] | None = None, _depth: int = 0) -> dict[str, list[dict[str, Any]]]:
  """The parameters at any depth of `schema` that take bytes as base64, with their definitions."""
  found: dict[str, list[dict[str, Any]]] = {}
  if _depth > 16:
    return found
  seen = set() if _seen is None else _seen
  if isinstance(schema, (dict, list)):
    oid = id(schema)
    if oid in seen:
      return found
    seen.add(oid)
  try:
    if isinstance(schema, dict):
      properties = schema.get("properties")
      for name, part in (properties.items() if isinstance(properties, dict) else ()):
        if _is_base64_spec(name, part):
          found.setdefault(name, []).append(part)
    for value in (schema.values() if isinstance(schema, dict) else schema if isinstance(schema, list) else ()):
      if isinstance(value, (dict, list)):
        for name, parts in byte_parameters(value, seen, _depth + 1).items():
          found.setdefault(name, []).extend(parts)
  finally:
    if isinstance(schema, (dict, list)):
      seen.discard(id(schema))
  return found


def byte_parameter_paths(schema: Any) -> set[tuple[str, ...]]:
  """Returns resolved JSON argument paths (using `*` for array items) that take base64 bytes."""
  paths: set[tuple[str, ...]] = set()
  if not isinstance(schema, dict):
    return paths

  def walk(node: Any, prefix: tuple[str, ...], depth: int, refs: frozenset[str]) -> None:
    if not isinstance(node, dict) or depth > 16:
      return
    if isinstance(node.get("$ref"), str):
      ref = node["$ref"]
      if ref in refs or len(refs) >= 8:
        return
      target = _resolve_ref(ref, schema)
      if target is not None:
        walk(target, prefix, depth + 1, refs | {ref})
    props = node.get("properties")
    if isinstance(props, dict):
      for key, part in props.items():
        if not isinstance(part, dict):
          continue
        sub = prefix + (key,)
        if _is_base64_spec(key, part):
          paths.add(sub)
        walk(part, sub, depth + 1, refs)
    if isinstance(node.get("items"), dict):
      walk(node["items"], prefix + ("*",), depth + 1, refs)
    for comb in ("anyOf", "oneOf", "allOf"):
      if isinstance(node.get(comb), list):
        for branch in node[comb]:
          walk(branch, prefix, depth + 1, refs)

  walk(schema, (), 0, frozenset())
  return paths


def _matches_byte_path(path: tuple[str, ...], byte_paths: set[tuple[str, ...]]) -> bool:
  if path in byte_paths:
    return True
  for target in byte_paths:
    if len(target) == len(path) and all(t == "*" or t == p for t, p in zip(target, path)):
      return True
  return False


def says_the_same(parts: list[str], structured: Any) -> bool:
  """Whether the text blocks already hold `structured`, written with other spacing.

  FastMCP servers send each value twice: as text and as structured content, in
  which a value that is not an object is wrapped in `{"result": ...}` and a list
  may be one text block per item.
  """
  value = structured["result"] if isinstance(structured, dict) and set(structured) == {"result"} else structured
  if isinstance(value, str) and value == "\n".join(parts):
    return True
  texts, mixed = [], False
  for part in parts:
    try:
      texts.append(json.loads(part))
    except ValueError:
      mixed = True
  if not texts:
    return False
  if mixed:
    return len(texts) == 1 and texts[0] in (value, structured)
  return value == texts or (len(texts) == 1 and texts[0] in (value, structured))


def _bounded_dumps(obj: Any, limit: int = 10_000_000) -> str:
  """Serializes `obj` to JSON unless its string payloads exceed `limit` bytes."""
  total = 0

  def check(node: Any, depth: int = 0) -> bool:
    nonlocal total
    if depth > 24:
      return True
    if isinstance(node, str):
      total += len(node)
      return total <= limit
    if isinstance(node, dict):
      return all(check(v, depth + 1) for v in node.values())
    if isinstance(node, list):
      return all(check(v, depth + 1) for v in node)
    return True

  if not check(obj):
    return f"[resource omitted: exceeds {limit} byte serialization cap]"
  return json.dumps(obj, ensure_ascii=False)


class MCPServer(taskbridge.MCPClient):
  """Client wrapper for a single task MCP server and its discovered tools."""

  def __init__(self, session: taskbridge.Session, spec: dict[str, Any]):
    self._timeout_sec = 300
    super().__init__(session, spec["url"], client="custom-harness")
    self.name = spec["name"]
    self.tools: list[dict[str, Any]] = []
    self.images: list[tuple[str, str]] = []  # (mime, base64) of the last result

  @property
  def timeout_sec(self) -> int:
    override = _CALL_TIMEOUT.get()
    return self._timeout_sec if override is None else override

  @timeout_sec.setter
  def timeout_sec(self, value: int) -> None:
    self._timeout_sec = value

  async def start(self) -> None:
    """Initializes the MCP session and fetches the server's tool list."""
    hello = await self.initialize()
    self.tools = await self.list_tools()
    if isinstance((hello or {}).get("capabilities"), dict) and "resources" in hello["capabilities"]:
      self.tools.append({"name": "read_resource", "description": "Read one of this server's resources by its uri.",
                         "annotations": {"readOnlyHint": True}, "harness_resource": True,
                         "inputSchema": {"type": "object", "properties": {"uri": {"type": "string"}}, "required": ["uri"]}})

  @staticmethod
  def whole(text: str, what: str) -> str:
    """Returns accepted text whole, so the output guard can save exact evidence."""
    return text

  async def keep_blob(self, held: dict[str, Any]) -> str:
    """Writes a returned file to disk and names it: its base64 text is of no use in the conversation."""
    uri = str(held.get("uri", ""))
    name = re.sub(r"[^\w.-]", "_", uri.rstrip("/").rsplit("/", 1)[-1])[-80:] or "resource"
    path = f"{OUTPUT_DIR}/{uuid.uuid4().hex[:8]}_{name}"
    data = re.sub(r"[^A-Za-z0-9+/=]", "", held["blob"])
    try:
      ran = await self.session.exec(f"mkdir -p {OUTPUT_DIR} && base64 -d > {shlex.quote(path)} <<'PLE_B64'\n{data}\nPLE_B64", 60)
    except taskbridge.TaskError:
      ran = {"exit_code": 1}
    if ran.get("exit_code"):
      return f"[a file from {uri} ({held.get('mimeType', '')}) that could not be saved]"
    return f"[a file from {uri} ({held.get('mimeType', '')}, {len(data) * 3 // 4} bytes) saved to {path}]"

  async def call(self, name: str, arguments: dict[str, Any]) -> str:
    """Calls tool `name` on the MCP server and formats the result as text.

    Retries a read-only call once on transient 429/502/503/network errors.

    Args:
      name: Unprefixed MCP tool name on this server.
      arguments: Tool input arguments dictionary.

    Returns:
      Formatted text output (prefixed with `error: ` if `isError` is set).
    """
    tool = next((t for t in getattr(self, "tools", []) if t.get("name") == name), {"name": name})
    hints = tool.get("annotations")
    # sent again after a passing failure: a read, or a change that the server says is the same when repeated
    # a name such as query_update or fetch_and_process only looks like a read: without the server's word, only
    # the plainest ones are sent a second time
    plain = re.split(r"[_-]", name.split("__")[-1].lower())[0] in ("get", "list", "read", "describe", "find")
    said = isinstance(hints, dict) and (hints.get("readOnlyHint") is True or hints.get("idempotentHint") is True)
    reads = said or plain and is_read_only(tool, arguments)
    for attempt in range(2 if reads else 1):
      try:
        if tool.get("harness_resource"):
          read = await self.rpc("resources/read", {"uri": arguments.get("uri", "")})
          result = {"content": [{"type": "resource", "resource": r} for r in read.get("contents") or []]}
        else:
          result = await self.call_tool(name, arguments)
      except (taskbridge.TaskError, OSError, RuntimeError) as exc:
        if reads and attempt == 0 and _TRANSIENT_MCP.search(str(exc)):
          left = self.session.time_left()
          if left is None or left > 10:
            await asyncio.sleep(1.0)
            continue
        raise
      if reads and attempt == 0 and result.get("isError"):
        err_text = " ".join(
            str(i.get("text", "")) for i in (result.get("content") or ()) if isinstance(i, dict)
        )
        if _TRANSIENT_MCP.search(err_text):
          left = self.session.time_left()
          if left is None or left > 10:
            await asyncio.sleep(1.0)
            continue
      break
    # held by this call alone: another call of the same server can run while a resource is being saved
    images: list[tuple[str, str]] = []
    parts = []
    if getattr(self, "renewed", False):
      self.renewed = False
      parts.append("[the application's session was renewed; open again anything you had opened in it]")
    content = (
        result.get("content") if isinstance(result.get("content"), list) else []
    )
    for item in content:
      kind = item.get("type") if isinstance(item, dict) else None
      if kind == "text":
        parts.append(str(item.get("text", "")))
      elif kind == "resource":
        held = item.get("resource") if isinstance(item.get("resource"), dict) else {}
        if isinstance(held.get("text"), str) and tool.get("harness_resource"):
          parts.append(held["text"])
        elif isinstance(held.get("blob"), str):
          parts.append(await self.keep_blob(held))
        else:
          parts.append(self.whole(_bounded_dumps(item.get("resource")), "resource"))
      elif kind == "resource_link":  # its uri, name and mimeType
        parts.append(self.whole(_bounded_dumps(item), "resource link"))
      elif kind == "image" and isinstance(item.get("data"), str):
        size = len(item["data"]) * 3 // 4
        if size <= MAX_VIEW_BYTES:
          images.append((str(item.get("mimeType") or ""), item["data"]))
          parts.append(f"[image {item.get('mimeType', '')}, {size} bytes]")
        else:
          parts.append(f"[image {item.get('mimeType', '')}, {size} bytes: too large to show]")
      elif kind == "audio":
        parts.append(f"[audio {item.get('mimeType', '')}, {len(str(item.get('data', ''))) * 3 // 4} bytes: cannot be played]")
      else:
        parts.append(f"[{kind or 'unknown'} content not shown]")
    structured = result.get("structuredContent")
    if structured is not None:
      shown = json.dumps(structured)
      if not parts:
        parts.append(shown)
      elif shown not in "\n".join(parts) and not says_the_same(parts, structured):
        # a text message beside a returned id or object: both are kept
        parts.append("[structured result] " + self.whole(shown, "structured result"))
    text = "\n".join(parts) or "(no content)"
    rich = any(isinstance(item, dict) and item.get("type") != "text" for item in content)
    failure = "" if result.get("isError") else errors.reported_failure(result, reads)
    self.images = images  # the last result's, for a caller that asks the server
    return MCPResult(
        f"error: {text}" if result.get("isError") or failure else text,
        images=images,
        # kept apart only when it holds something the text does not: media, unknown
        # blocks, or metadata other than FastMCP's own mark on a wrapped value
        raw=result if rich or any(k != "fastmcp" for k in result.get("_meta") or {}) else None,
        is_error=bool(result.get("isError")),
        failure=failure,
    )


class Tools:
  """The tools the model calls, and the task's MCP servers."""

  async def register_mcp(self, server: MCPServer) -> None:
    """Puts a started server's tools into the registry."""
    for raw_tool in sorted(server.tools, key=lambda t: t["name"]):
      t = dict(raw_tool)
      if isinstance(raw_tool.get("inputSchema"), dict):
        t["inputSchema"] = copy.deepcopy(raw_tool["inputSchema"])
      for part in [p for parts in byte_parameters(t.get("inputSchema")).values() for p in parts]:
        if FILE_ARGUMENT not in str(part.get("description", "")):
          part["description"] = f"{part.get('description', '')} {FILE_ARGUMENT}".strip()
      if getattr(self, "mcp_read_only", False) and not is_read_only(t):
        continue
      name = re.sub(r"[^A-Za-z0-9_-]", "_", f"{server.name}__{t['name']}")
      if not re.match(r"[A-Za-z_]", name):
        name = "t_" + name  # a function name starts with a letter or an underscore
      self.mcp[unique_name(name, self.mcp)] = (server, t)
    complete = getattr(server, "catalog_complete", True)
    status = "complete" if complete else "INCOMPLETE: " + getattr(server, "catalog_warning", "pagination did not finish")
    self.mcp_catalog_status.append(f"{server.name}: {len(server.tools)} tools, {status}")
    await self.session.log(f"MCP server {server.name}: {len(server.tools)} tools, {status}")

  async def reconnect_mcp(self) -> None:
    """Tries the servers that failed at startup again: not often, not for long, and at most a few times.

    Their tools are reached through mcp_call, so that the tool list the model was given stays as it was.
    """
    pending = getattr(self, "mcp_pending", None)
    if not pending or self.mcp_retries >= MCP_RETRIES:
      return
    now = asyncio.get_running_loop().time()
    if now - self.mcp_tried_at < MCP_RETRY_SEC:
      return
    left = self.session.time_left()
    budget = MCP_RETRY_BUDGET if left is None else min(MCP_RETRY_BUDGET, int(left - getattr(self, "finish_margin", 5)))
    if budget < 1:
      return
    self.mcp_retries, self.mcp_tried_at = self.mcp_retries + 1, now
    for server in list(pending):
      server.timeout_sec = budget
      try:
        await asyncio.wait_for(server.start(), budget)
      except (taskbridge.TaskError, RuntimeError, ValueError, TimeoutError, OSError) as exc:
        await self.session.log(f"MCP server {server.name} still unavailable: {type(exc).__name__}: {str(exc)[:160]}")
        continue
      finally:
        server.timeout_sec = 300
      pending.remove(server)
      self.mcp_catalog_status = [x for x in self.mcp_catalog_status if not x.startswith(f"{server.name}: unavailable")]
      await self.register_mcp(server)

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
    """Runs a tool call and classifies a failure.

    Args:
      name: Tool function name.
      args: Parsed tool arguments dictionary.

    Returns:
      The tool output, with `error[class]: ...` for a failure.
    """
    result = await self.dispatch_tool(name, args)
    tagged = errors.tag(result)
    if hasattr(self, "rekey_view"):
      self.rekey_view(result, tagged)
    return tagged

  def named_spills(self) -> set[str]:
    """The saved command outputs that a message of the conversation names."""
    found: set[str] = set()
    for m in getattr(self, "messages", []):
      if isinstance(m.get("content"), str):
        found.update(re.findall(r"cmd_[\w-]+\.txt", m["content"]))
    return set(sorted(found)[-200:])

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
      if name in ("mcp_call", "mcp_find"):
        await self.reconnect_mcp()
      asked_sec = 0
      if name == "mcp_call":
        retry_after_observation = args.get("retry_after_observation") is True
        asked_sec = taskbridge.positive_int(args.get("timeout_sec"), 0, 600) if args.get("timeout_sec") else 0
        name, args = str(args.get("tool", "")), args.get("arguments", {})
        if isinstance(args, str):
          args = parse_arguments({"arguments": args})
          if isinstance(args, str) and args.lstrip().startswith(('"{', "{")):
            args = parse_arguments({"arguments": args})  # encoded twice
          if isinstance(args, str):
            return args
        if name not in self.mcp:
          same = [n for n, (_, t) in self.mcp.items() if t.get("name") == name]
          if len(same) != 1:
            waiting = ", ".join(s.name for s in getattr(self, "mcp_pending", []))
            return (f"error: no tool named {name!r}; use mcp_find"
                    + (f" (not reached yet, and tried again on each call: {waiting})" if waiting else ""))
          name = same[0]
      if name in self.mcp:
        server, t = self.mcp[name]
        args = json_objects(model_schema(t.get("inputSchema"), marked=True), args)
        # Validate schema before reading/base64-encoding potentially multi-MB @path files.
        # If the only complaints are regex pattern mismatches while an @path placeholder
        # is present in a byte parameter, encode first and re-validate against the result.
        schema = t.get("inputSchema")
        problems = schema_problems(schema, args)
        if problems and all("does not match pattern" in p for p in problems) and byte_parameter_paths(schema):
          args = await self.with_files(t, args)
          problems = schema_problems(schema, args)
        elif problems:
          return (
              f"error: {name} was not called, its arguments do not fit its schema: "
              + "; ".join(problems) + ". Ask mcp_find for the schema."
          )
        else:
          args = await self.with_files(t, args)
        if problems:
          return (
              f"error: {name} was not called, its arguments do not fit its schema: "
              + "; ".join(problems) + ". Ask mcp_find for the schema."
          )
        # a call may not run into the time kept for the final summary; use ContextVar so
        # concurrent parallel calls on the same server never stomp on each other's timeout.
        left = self.session.time_left()
        most = asked_sec or 300
        call_timeout = most if left is None else max(5, min(most, int(left - self.finish_margin)))
        token = _CALL_TIMEOUT.set(call_timeout)
        try:
          result = await self.run_mcp(name, t, server, args, retry_after_observation=retry_after_observation)
        finally:
          _CALL_TIMEOUT.reset(token)
        receipt = ""
        raw_record = None
        if getattr(result, "raw", None) is not None:
          raw_record = await self.save_evidence(json.dumps(result.raw), suffix=".json")
          if raw_record is not None:
            result.raw_archive_path = raw_record["path"]
            action_key = getattr(result, "action_key", None)
            if action_key in self.actions:
              self.actions[action_key]["result_ref"] = raw_record["path"]
            receipt = f"\n[exact MCP result saved to {raw_record['path']}; sha256={raw_record['sha256']}; read it for full structured content and media]"
          else:
            receipt = "\n[exact MCP result could not be saved; the displayed projection may omit media or metadata]"
        # Avoid double-archiving both result.raw and guard(result) against ARCHIVE_BYTES.
        if raw_record is not None and len(result) > READ_CHARS:
          view, hidden = clip_lines(result, READ_CHARS)
          out = self.evidence_view(
              f"{view}\n[clipped: {len(view)} of {len(result)} characters shown; full MCP result saved to {raw_record['path']}"
              + (f"; lines {hidden[0]}-{hidden[1]} omitted" if hidden else "")
              + "]",
              raw_record,
          )
        else:
          out = await self.guard(result)
        if getattr(result, "outcome", None) == "unknown" and out.startswith("error: "):
          before = out
          out = "error: unknown outcome: " + out[len("error: "):]
          if hasattr(self, "rekey_view"):
            self.rekey_view(before, out)
        elif getattr(result, "failure", ""):
          before = out
          out = errors.tag(out, result.failure)
          if hasattr(self, "rekey_view"):
            self.rekey_view(before, out)
        if receipt:
          before = out
          out += receipt
          if hasattr(self, "rekey_view"):
            self.rekey_view(before, out)
        saved, shown_imgs, img_warnings = await self._show_mcp_images(name, server, result)
        extra_notes = []
        if shown_imgs:
          extra_notes.append(f"[{shown_imgs} image(s) queued to be shown after the tool results]")
        if saved:
          extra_notes.append("[the image is saved at " + ", ".join(saved) + "; view_image can open it again]")
        for warn in img_warnings:
          extra_notes.append(f"[image not shown: {warn}]")
        if extra_notes:
          before = out
          out += "\n" + "\n".join(extra_notes)
          if hasattr(self, "rekey_view"):
            self.rekey_view(before, out)
        return out
      if name == "mcp_find":
        return self.find_mcp(str(args.get("query", "")), args.get("cursor"), args.get("part"))
      if name == "todo":
        return self.update_todo(args.get("items"))
      handler = {
          "bash": self.bash,
          "read_file": self.read_file,
          "write_file": self.write_file,
          "edit_file": self.edit_file,
          "view_image": self.view_image,
      }.get(name)
      if not handler:
        offered = [t["function"]["name"] for t in self.tools if t.get("function", {}).get("name")]
        return (
            f"error: there is no tool named {name}; the tools are: {', '.join(offered[:40])}"
            + (" (run shell commands such as ls through bash)" if "bash" in offered else "")
        )
      result = await handler(**args)
      # a read already stops at a whole line (page), so only one endless line is still cut in its middle
      return await self.guard(result, READ_CHARS + (1000 if name == "read_file" else 0))
    except taskbridge.MCPError as exc:
      if exc.outcome in ("unknown", "not_sent", "rejected"):
        kind = ("unknown outcome" if exc.outcome == "unknown"
                else errors.classify(str(exc)) if exc.outcome == "not_sent" else "permanent")
        hint = errors.HINTS.get(kind)
        return f"error[{kind}]: {exc}" + (f" ({hint})" if hint else "")
      hint = " (mcp_call takes timeout_sec up to 600)" if re.search(r"tim(?:ed )?out", str(exc), re.I) else ""
      return f"error: {exc}{hint}"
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
    except taskbridge.Cancelled:
      raise
    except Exception as exc:  # pylint: disable=broad-exception-caught  # a bug in a tool must not end the run
      await self.session.log(f"tool {name} failed: {type(exc).__name__}: {exc}")
      return f"error: {type(exc).__name__}: {exc}"

  async def with_files(self, tool: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    """The arguments of an MCP call with each `@path` in a base64 parameter replaced by that file.

    A model cannot copy a document's bytes into a call. Bytes it did write that
    are not base64, or that are part of an Office file, are refused unsent.

    Raises:
      ValueError: The file is too large or the bytes are not whole.
      taskbridge.TaskError: The file cannot be read.
    """
    byte_paths = byte_parameter_paths(tool.get("inputSchema"))

    async def fill(value: Any, path: tuple[str, ...] = ()) -> Any:
      if isinstance(value, dict):
        return {k: await fill(v, path + (k,)) for k, v in value.items()}
      if isinstance(value, list):
        return [await fill(v, path + ("*",)) for v in value]
      if not _matches_byte_path(path, byte_paths) or not isinstance(value, str) or not value.strip():
        return value
      key = path[-1] if path else "argument"
      if value.startswith("@"):
        data = await self.read_bytes(self.path(value[1:].strip()))
        if len(data) > FILE_ARGUMENT_BYTES:
          raise ValueError(f"not sent: the file has {len(data)} bytes, over the limit of {FILE_ARGUMENT_BYTES}")
        return base64.b64encode(data).decode()
      try:
        data = base64.b64decode("".join(value.split()), validate=True)
      except ValueError:
        raise ValueError(f"not sent: {key} is not base64. {FILE_ARGUMENT}") from None
      if data[:4] == b"PK\x03\x04" and not zipfile.is_zipfile(io.BytesIO(data)):
        raise ValueError(f"not sent: {key} holds only part of the file. {FILE_ARGUMENT}")
      return value

    return await fill(args) if byte_paths else args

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
    names = named_outputs(task_brief(self))
    names += [p for p in getattr(self, "asked_outputs", []) if p not in names]
    if self.root() == self.session.workdir:
      return names
    out: list[str] = []
    for name in names:
      full = name if "/" not in name.strip("/") else self.path(name)
      if full not in out:
        out.append(full)
    return out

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
    if isinstance(timeout_sec, bool):
      timeout_sec = 120
    cap = int(self.session.limits.get("exec_timeout_sec") or 600)
    left = self.session.time_left()
    if left is not None:
      room = int(left - self.finish_margin)
      if 0 <= room < 30:
        return f"error: not started: {room} s are left before the stop. Answer now."
      cap = min(cap, max(1, room))
    if self.root() != self.session.workdir:
      # the evaluator starts every command in its own folder; the task's
      # relative paths (output/...) belong to the task folder. Never continue
      # in the evaluator root if that folder was removed or became unreadable.
      command = f"cd -- {shlex.quote(self.root())} || exit 1\n{command}"
    timeout = taskbridge.positive_int(timeout_sec, 120, cap)
    hex_id = uuid.uuid4().hex[:12]
    spill_out = f"{OUTPUT_DIR}/cmd_{hex_id}.txt"
    spill_cmd = f"{OUTPUT_DIR}/cmd_{hex_id}.sh"
    wrapped = command
    if len(command) <= 200_000:
      tag = f"__PLE_EOF_{hex_id}"
      while tag in command:
        tag += "X"
      wrapped = (
          f"__ple_dir={shlex.quote(OUTPUT_DIR)}\n"
          f"__ple_out={shlex.quote(spill_out)}\n"
          f"__ple_cmd={shlex.quote(spill_cmd)}\n"
          f"if mkdir -p \"$__ple_dir\" 2>/dev/null && cat <<'{tag}' > \"$__ple_cmd\" 2>/dev/null\n"
          f"{command}\n"
          f"{tag}\n"
          "then\n"
          "  bash \"$__ple_cmd\" > \"$__ple_out\" 2>&1\n"
          "  __ple_rc=$?\n"
          "  rm -f \"$__ple_cmd\"\n"
          "  __ple_sz=$(wc -c < \"$__ple_out\" 2>/dev/null | tr -d '[:space:]')\n"
          f"  if [ -n \"$__ple_sz\" ] && [ \"$__ple_sz\" -le {_BASH_SPILL_THRESHOLD} ] 2>/dev/null; then\n"
          "    cat \"$__ple_out\"\n"
          "    rm -f \"$__ple_out\"\n"
          "  else\n"
          "    printf '__PLE_SPILL__:%s:%s\\n' \"$__ple_out\" \"${__ple_sz:-0}\"\n"
          "    if command -v python3 >/dev/null 2>&1; then\n"
          "      python3 - \"$__ple_out\" <<'__PLE_CLIP__'\n"
          "import glob, os, sys\n"
          "path = sys.argv[1]\n"
          "sz = os.path.getsize(path)\n"
          f"budget = {max(4000, min(READ_CHARS - 1000, 59000))}\n"
          "byte_cap = min(85000, budget * 3)\n"
          "if sz > 20_000_000:\n"
          "    half_b = max(2000, min(budget // 2, byte_cap // 2))\n"
          "    with open(path, 'rb') as f:\n"
          "        h = f.read(half_b).decode('utf-8', 'replace')\n"
          "        f.seek(max(0, sz - half_b))\n"
          "        t = f.read(half_b).decode('utf-8', 'replace')\n"
          "    sys.stdout.write(f'{h}\\n[... {sz} bytes total; full output saved to {path}; read_file it for the rest ...]\\n{t}')\n"
          "else:\n"
          "    data = open(path, 'rb').read()\n"
          "    text = data.decode('utf-8', 'replace').replace('\\r\\n', '\\n')\n"
          "    if len(text) <= budget and len(data) <= 85000:\n"
          "        sys.stdout.write(text)\n"
          "    else:\n"
          "        lines = text.split('\\n')\n"
          "        if len(lines) <= 2 or max((len(l) for l in lines), default=0) > budget // 2:\n"
          "            half_c = budget // 2\n"
          "            while half_c > 1000 and len(text[:half_c].encode('utf-8')) > byte_cap // 2: half_c = int(half_c * 0.8)\n"
          "            tail_c = budget - half_c\n"
          "            while tail_c > 1000 and len(text[-tail_c:].encode('utf-8')) > byte_cap - len(text[:half_c].encode('utf-8')): tail_c = int(tail_c * 0.8)\n"
          "            h, t = text[:half_c], text[-tail_c:]\n"
          "            cut = max(0, len(text) - len(h) - len(t))\n"
          "            sys.stdout.write(f'{h}\\n[... {cut} characters cut; full output saved to {path}; read_file it for the rest ...]\\n{t}')\n"
          "        else:\n"
          "            head, used_h, used_hb = [], 0, 0\n"
          "            for l in lines:\n"
          "                lb = len(l.encode('utf-8')) + 1\n"
          "                if head and (used_h + len(l) + 1 > budget // 2 or used_hb + lb > byte_cap // 2): break\n"
          "                head.append(l); used_h += len(l) + 1; used_hb += lb\n"
          "            tail, used_t, used_tb = [], 0, 0\n"
          "            for l in reversed(lines[len(head):]):\n"
          "                lb = len(l.encode('utf-8')) + 1\n"
          "                if tail and (used_t + len(l) + 1 > budget - used_h or used_tb + lb > byte_cap - used_hb): break\n"
          "                tail.append(l); used_t += len(l) + 1; used_tb += lb\n"
          "            tail.reverse()\n"
          "            first, last = len(head) + 1, len(lines) - len(tail)\n"
          "            sys.stdout.write('\\n'.join(head))\n"
          "            if first <= last:\n"
          "                sys.stdout.write(f'\\n[... lines {first}-{last} are not shown here ({len(data)} bytes total); read with read_file(path=\"{path}\", start_line={first}) ...]\\n')\n"
          "            elif tail:\n"
          "                sys.stdout.write('\\n')\n"
          "            if tail:\n"
          "                sys.stdout.write('\\n'.join(tail))\n"
          "# Prune oldest spilled cmd_*.txt files if cumulative size exceeds 100 MB, but none that the conversation names.\n"
          f"keep = {self.named_spills()!r}\n"
          "try:\n"
          "    cmds = sorted(((os.path.getmtime(p), os.path.getsize(p), p) for p in glob.glob(os.path.join(os.path.dirname(path), 'cmd_*.txt')) if p != path and os.path.basename(p) not in keep))\n"
          "    total = sz + sum(s for _, s, _ in cmds)\n"
          "    for _, s, p in cmds:\n"
          "        if total <= 100_000_000: break\n"
          "        os.remove(p); total -= s\n"
          "except OSError:\n"
          "    pass\n"
          "__PLE_CLIP__\n"
          "    else\n"
          f"      head -c {max(2000, min((READ_CHARS - 1000) // 2, 29000))} \"$__ple_out\"\n"
          "      printf '\\n[... %s bytes cut; full output saved to %s; read_file it for the rest ...]\\n' \"${__ple_sz:-?}\" \"$__ple_out\"\n"
          f"      tail -c {max(2000, min((READ_CHARS - 1000) // 2, 29000))} \"$__ple_out\"\n"
          "    fi\n"
          "  fi\n"
          "  exit $__ple_rc\n"
          "fi\n"
          "rm -f \"$__ple_cmd\" \"$__ple_out\" 2>/dev/null\n"
          f"{command}"
      )
    result = await self.session.exec(wrapped, timeout)
    note = (
        (
            " (timed out; it may have partly run: look at its effect before"
            " repeating it)"
        )
        if result.get("timed_out")
        else ""
    )
    raw_output = result.get("output") or ""
    spill_match = re.match(r"^__PLE_SPILL__:([^:\n]+):(\d+)\n", raw_output)
    if spill_match:
      body = raw_output[spill_match.end():]
      cut = (
          f"\n{INCOMPLETE}: the evaluator cut the output; the rest was never received. Narrow the command (grep, head, sed -n) to see it]"
          if result.get("truncated") else ""
      )
      shown = f"exit code {result['exit_code']}{note}\n{body}{cut}"
      if hasattr(self, "evidence_view"):  # so that a later cut to save context still names the whole output
        self.evidence_view(shown, {"path": spill_match.group(1), "characters": int(spill_match.group(2)),
                                   "sha256": "not-computed", "incomplete": bool(result.get("truncated"))})
      return shown
    if result.get("timed_out"):
      try:
        cmd_tail = f"if [ -s {shlex.quote(spill_out)} ]; then tail -c 40000 {shlex.quote(spill_out)}; fi; " if not raw_output else ""
        partial = await self.session.exec(
            f"{cmd_tail}rm -f {shlex.quote(spill_out)} {shlex.quote(spill_cmd)}",
            15,
        )
        if not raw_output:
          raw_output = partial.get("output") or ""
      except taskbridge.TaskError:
        pass
    cut = (
        f"\n{INCOMPLETE}: the evaluator cut the output; the rest was never received. Narrow the command (grep, head, sed -n) to see it]"
        if result.get("truncated") else ""
    )
    return (
        "exit code"
        f" {result['exit_code']}{note}\n{raw_output or '(no output)'}{cut}"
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
    header = f"[text extracted from {path}; source and extraction match the workspace scan]"
    if doc.get("cut"):
      header += "\n[extraction is incomplete; inspect remaining source pages or data]"
    return self.shown_text(path, data.decode("utf-8", "replace"), header, start_line, end_line)

  async def fresh_read(self, path: str, start_line=None, end_line=None) -> tuple[str, str]:
    """The text of a file that the scan did not read, or that has changed since; and what the file is, when it has none."""
    self._read_seq = getattr(self, "_read_seq", 0) + 1
    out = f"{OUTPUT_DIR}/read_{self._read_seq}.txt"
    try:
      result = await self.session.exec(
          f"mkdir -p {OUTPUT_DIR} && rm -f {out} && python3 - {shlex.quote(self.path(path))} {out} <<'PLE_READ'\n{READ_ONE}\nPLE_READ", 240)
      if result.get("exit_code") != 0 or str(result.get("output", "")).strip():
        return "", str(result.get("output", "")).strip()[-300:] if result.get("exit_code") == 0 else ""
      data = await self.session.read_file(out)
    except taskbridge.TaskError:
      return "", ""
    finally:
      try:
        await self.session.exec(f"rm -f {shlex.quote(out)}", 15)
      except taskbridge.TaskError:
        pass
    return self.shown_text(path, _decode_text(data)[0], f"[text read from {path} now]", start_line, end_line), ""

  @staticmethod
  def shown_text(path: str, text: str, header: str, start_line=None, end_line=None) -> str:
    """The text of a document, whole or some of its lines, with where it comes from; "" when it has none."""
    if not text.strip():
      return ""  # scans need view_image, not an empty extraction
    if start_line is not None or end_line is not None:
      lines = _split_lf(text)
      first, last = max(1, int(start_line or 1)), min(len(lines), int(end_line or len(lines)))
      if first > len(lines):
        return f"error: the extracted text of {path} has only {len(lines)} lines"
      # Keep range receipts first so source coverage counts exactly the exposed
      # lines; the provenance header follows them instead of becoming data.
      return page(lines[first - 1:last], first, last, len(lines)) + "\n" + header
    if len(text) > READ_CHARS:
      lines = _split_lf(text)
      return page(lines, 1, len(lines), len(lines)) + "\n" + header
    return header + "\n" + text

  async def read_range(self, path: str, start_line: Any, end_line: Any) -> str | None:
    """Reads some lines of a text file in the container, moving only those lines.

    Uses `ensure_ascii=False` and caps serialized JSON output to `_READ_RANGE_BYTES`
    so escaped Unicode or a single huge line cannot overflow the evaluator's 100 KB cap.

    Returns:
      The lines with their header, or `None` when the whole-file read should
      decide (a binary file or an image, a missing file, a failed command).
    """
    if re.search(r"\.(png|jpe?g|tiff?|gif|bmp|webp)$", path, re.I) or PACKED.search(path):
      return None
    first = max(1, int(start_line or 1))
    last = int(end_line or 10**9)
    if last < 1 or last < first:
      return "error[permanent]: end_line must be >= 1 and not before start_line"
    script = (
        "import sys, json\n"
        "p, a, b, limit, bcap = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4]), int(sys.argv[5])\n"
        "def dec(raw):\n"
        "    try: return raw.decode('utf-8')\n"
        "    except UnicodeDecodeError:\n"
        "        try: return raw.decode('cp1252')\n"
        "        except UnicodeDecodeError: return raw.decode('latin-1')\n"
        "def jlen(s): return len(json.dumps(s, ensure_ascii=False).encode('utf-8')) + 2\n"
        "with open(p, 'rb') as f:\n"
        "    if b'\\0' in f.read(65536):\n"
        "        print(json.dumps({'binary': True})); sys.exit(0)\n"
        "    f.seek(0); total = 0; out = []; size = 0; jb = 64; trunc_line = False; stopped = False\n"
        "    for raw_line in f:\n"
        "        total += 1\n"
        "        if a <= total <= b and not stopped:\n"
        "            s = dec(raw_line)\n"
        "            if s.endswith('\\n'): s = s[:-1]\n"
        "            if s.endswith('\\r'): s = s[:-1]\n"
        "            item_b = jlen(s)\n"
        "            if not out and item_b > bcap:\n"
        "                lo, hi = 0, len(s)\n"
        "                while lo < hi:\n"
        "                    mid = (lo + hi + 1) // 2\n"
        "                    if jlen(s[:mid]) <= bcap - 256: lo = mid\n"
        "                    else: hi = mid - 1\n"
        "                out.append(s[:lo]); size += lo + 1; jb += jlen(s[:lo]); trunc_line = True; stopped = True\n"
        "            elif (not out or (size + len(s) + 1 <= limit and jb + item_b <= bcap)):\n"
        "                out.append(s); size += len(s) + 1; jb += item_b\n"
        "            else:\n"
        "                stopped = True\n"
        "print(json.dumps({'total': total, 'lines': out, 'first': a, 'truncated_line': trunc_line}, ensure_ascii=False))\n"
    )
    try:
      result = await self.session.exec(
          f"python3 -c {shlex.quote(script)} {shlex.quote(self.path(path))} {first} {last} {READ_CHARS} {_READ_RANGE_BYTES}", 120
      )
      data = json.loads(result["output"].strip().splitlines()[-1])
    except (taskbridge.TaskError, ValueError, IndexError, KeyError):
      return None
    if data.get("binary") or "total" not in data:
      return None
    total, lines = int(data["total"]), data["lines"]
    if first > total:
      return f"error: {path} has only {total} lines"
    out = page(lines, first, min(total, last), total)
    if data.get("truncated_line"):
      out += f"\n[line {first} exceeds the read byte cap and was truncated; inspect it in bash/Python]"
    return out

  async def read_file(
      self, path: str, start_line: int | None = None, end_line: int | None = None
  ) -> str:
    """Reads a text file from `path` in the task container (UTF-8 with cp1252/latin-1 fallback).

    Args:
      path: File path inside the task container.
      start_line: First line to return, counted from 1 (with `end_line`).
      end_line: Last line to return.

    Returns:
      Decoded file contents, or a notice if the file is binary or empty.
    """
    if isinstance(start_line, bool) or isinstance(end_line, bool):
      return "error[permanent]: start_line and end_line must be integers"
    if end_line is not None and int(end_line) < 1:
      return "error[permanent]: end_line must be >= 1"
    if start_line is not None and end_line is not None and int(end_line) < int(start_line):
      return "error[permanent]: end_line must not be before start_line"
    if start_line is not None or end_line is not None:
      ranged = await self.read_range(path, start_line, end_line)
      if ranged is not None:
        return ranged
    try:
      data = await self.session.read_file(self.path(path))
    except taskbridge.TaskError as exc:
      if "10 MB" in str(exc) and (start_line is not None or end_line is not None):
        if VIEW_IMAGES and re.search(r"\.(png|jpe?g|tiff?|gif|bmp|webp)$", path, re.I):
          return f"{path} is an image (>10 MB); look at it with view_image"
        copy = await self.text_copy(path)
        ext = posixpath.splitext(path)[1].lower()
        hint = ("look at its pages with view_image or use pdftotext -layout" if ext == ".pdf" else
                "inspect workbook values with Python/openpyxl (data_only=True)" if ext in {".xlsx", ".xlsm", ".xls", ".ods"} else
                "extract paragraph text with Python or unzip word/document.xml" if ext in {".docx", ".docm", ".doc", ".odt"} else
                "inspect it with bash (python3, unzip -l, ...)")
        if PACKED.search(path):
          return (
              f"{path} is a large binary file (>10 MB); refusing to run sed on raw bytes. "
              + (f"Read its extracted text copy at {copy} (verify against current source if edited), or " if copy else "")
              + hint
          )
        # Guard unknown >10 MB extensions against raw binary dumps before sed -n.
        probe = await self.session.exec(
            f"python3 -c {shlex.quote('import sys; sys.exit(1 if b\"\\0\" in open(sys.argv[1], \"rb\").read(65536) else 0)')}"
            f" {shlex.quote(self.path(path))}",
            30,
        )
        if probe.get("exit_code", 0) != 0:
          return f"{path} is a large binary file (>10 MB); refusing to run sed on raw bytes. {hint}"
        # too big for one read: let the container cut the lines out
        first, last = max(1, int(start_line or 1)), int(end_line or 100000000)
        out = await self.session.exec(
            f"sed -n '{first},{last}p' {shlex.quote(self.path(path))}", 60
        )
        cut = (
            f"\n{INCOMPLETE}: the evaluator cut these lines; ask for a smaller range]"
            if out.get("truncated") else ""
        )
        return (out.get("output", "") or "(no such lines)") + cut
      copy = await self.text_copy(path)
      if copy:
        raise taskbridge.TaskError(f"{exc}; the scan has its text at {copy}") from exc
      raise
    if VIEW_IMAGES and re.search(
        r"\.(png|jpe?g|tiff?|gif|bmp|webp)$", path, re.I
    ):
      return f"{path} is an image ({len(data)} bytes); look at it with view_image"
    if b"\0" in data[:65536] or PACKED.search(path):
      copy = await self.text_copy(path)
      extracted, kind = await self.extracted_read(path, data, start_line, end_line) if copy else "", ""
      if not extracted:
        extracted, kind = await self.fresh_read(path, start_line, end_line)
      if extracted:
        return extracted
      ext = posixpath.splitext(path)[1].lower()
      hint = ("look at its pages with view_image or use pdftotext -layout" if ext == ".pdf" else
              "inspect workbook values with Python/openpyxl (data_only=True)" if ext in {".xlsx", ".xlsm", ".xls", ".ods"} else
              "extract paragraph text with Python or unzip word/document.xml" if ext in {".docx", ".docm", ".doc", ".odt"} else
              "inspect it with bash (python3, unzip -l, ...)")
      return (
          f"{path} is a binary file ({len(data)} bytes); "
          + (f"its text is at {copy}; read that (verify it against the current source if edited)" if copy else kind or hint)
      )
    text, _ = _decode_text(data)
    if start_line is not None or end_line is not None:
      lines = _split_lf(text)
      first = max(1, int(start_line or 1))
      last = min(len(lines), int(end_line or len(lines)))
      if first > len(lines):
        return f"error: {path} has only {len(lines)} lines"
      return page(lines[first - 1:last], first, last, len(lines))
    if len(text) > READ_CHARS:
      lines = _split_lf(text)
      return page(lines, 1, len(lines), len(lines))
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
    # a name of its own: another read can run at the same time
    part, step, data = f"{OUTPUT_DIR}/part_{uuid.uuid4().hex[:12]}", 9_000_000, b""
    try:
      for start in range(0, size, step):
        await self.session.exec(
            f"mkdir -p {OUTPUT_DIR} && tail -c +{start + 1} {shlex.quote(path)}"
            f" | head -c {step} > {part}",
            60,
        )
        data += await self.session.read_file(part)
    finally:
      await self.session.exec(f"rm -f {part}", 30)
    if len(data) != size:
      raise taskbridge.TaskError(f"{path} could not be read whole ({len(data)} of {size} bytes)")
    return data

  async def _show_mcp_images(self, name: str, server: Any, result: Any = None) -> tuple[list[str], int, list[str]]:
    """Saves MCP images, queues viewable ones, and returns `(paths, shown_count, warnings)`."""
    images = getattr(result, "images", getattr(server, "images", []))
    server.images = []
    paths: list[str] = []
    warnings: list[str] = []
    shown = 0
    for mime, data in images:
      try:
        raw = base64.b64decode(data, validate=True)
      except (ValueError, TypeError):
        warnings.append(f"{mime or 'image'}: invalid base64 payload")
        continue  # the raw receipt keeps malformed media for diagnosis
      # the only copy of what the app drew: kept when the picture leaves the context
      ext = {"image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "image/webp": "webp", "image/svg+xml": "svg"}.get(mime, "bin")
      record = await self.save_evidence(raw, suffix=f".{ext}")
      if record is not None:
        paths.append(record["path"])
      if not _has_view_tool(self.tools):
        warnings.append(f"{mime or 'image'}: view_image is not available")
        continue
      if len(self.pending_images) >= MAX_IMAGES:
        warnings.append(f"{mime or 'image'}: MAX_IMAGES ({MAX_IMAGES}) already queued this turn")
        continue
      if mime == "image/svg+xml":
        warnings.append("image/svg+xml: SVG cannot be decoded directly by Pillow; open the saved file via view_image or convert to PNG")
        continue
      try:
        url, note = await asyncio.to_thread(
            encode_image, raw, 1, [0.0, 0.0, 1.0, 1.0]
        )
      except Exception as exc:  # pylint: disable=broad-exception-caught
        warnings.append(f"{mime or 'image'}: unsupported or corrupt image ({str(exc)[:100]})")
        continue  # not an image the viewer can read
      if len(self.pending_images) < MAX_IMAGES:  # another call may have added some meanwhile
        self.pending_images.append((f"{name} result ({note})", url))
        shown += 1
      else:
        warnings.append(f"{mime or 'image'}: MAX_IMAGES ({MAX_IMAGES}) already queued this turn")
    return paths, shown, warnings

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
    if not _has_view_tool(self.tools):
      return "error: images cannot be viewed here"
    if len(self.pending_images) >= MAX_IMAGES:
      return f"error: view at most {MAX_IMAGES} images at a time"
    full, page = self.path(path), int(page or 1)
    box = parse_region(region)
    label = f"{path}, page {page}" if page > 1 else path
    total_pages, drawn = None, ""
    if DRAWN.search(full) or "!" in posixpath.basename(full) or re.search(r"\.(?:docx|pptx|xlsx|zip|ifczip)!", full, re.I):
      # drawn once, and again whenever size/mtime_ns changes (safe for same-second edits)
      made = f"{OUTPUT_DIR}/drawn_{hashlib.sha1(full.encode()).hexdigest()[:12]}"
      locks = getattr(self, "_draw_locks", None)
      if locks is None:
        self._draw_locks = locks = {}
      lock = locks.setdefault(made, asyncio.Lock())
      source_path = re.sub(r"(\.\w{3,6})!.*$", r"\1", full)
      check_script = (
          "import os, re, sys\n"
          "src, made = sys.argv[1], sys.argv[2]\n"
          "st = os.stat(src)\n"
          "key = f'{st.st_size}:{st.st_mtime_ns}:{st.st_ino}'\n"
          "kp, sp = made + '.key', made + '.said'\n"
          "if os.path.exists(kp) and os.path.exists(sp) and open(kp).read().strip() == key:\n"
          "    txt = open(sp, encoding='utf-8', errors='replace').read()\n"
          "    m = re.search(r'(?m)^MADE (\\S+)', txt)\n"
          "    if m and os.path.exists(m.group(1)):\n"
          "        print(txt, end=''); sys.exit(0)\n"
          "sys.exit(2)\n"
      )
      err_script = (
          "import sys\n"
          "try: print(open(sys.argv[1], encoding='utf-8', errors='replace').read()[-600:])\n"
          "except OSError: pass\n"
      )
      save_key_script = (
          "import os, sys\n"
          "st = os.stat(sys.argv[1])\n"
          "open(sys.argv[2] + '.key', 'w').write(f'{st.st_size}:{st.st_mtime_ns}:{st.st_ino}')\n"
      )
      prune_script = (
          "import os, sys\n"
          "d, keep, cap = sys.argv[1], os.path.basename(sys.argv[2]), 100_000_000\n"
          "groups = {}\n"
          "for n in os.listdir(d):\n"
          "    if not n.startswith('drawn_'): continue\n"
          "    stem, p = n.split('.', 1)[0], os.path.join(d, n)\n"
          "    if not os.path.isfile(p): continue\n"
          "    st = os.stat(p)\n"
          "    t, s, ps = groups.get(stem, (0, 0, []))\n"
          "    groups[stem] = (max(t, st.st_mtime), s + st.st_size, ps + [p])\n"
          "total = sum(v[1] for v in groups.values())\n"
          "for stem, (_, s, ps) in sorted(groups.items(), key=lambda kv: kv[1][0]):\n"
          "    if total <= cap: break\n"
          "    if stem == keep: continue\n"
          "    for p in ps:\n"
          "        try: os.remove(p)\n"
          "        except OSError: pass\n"
          "    total -= s\n"
      )
      async with lock:
        result = await self.session.exec(
            f"mkdir -p {OUTPUT_DIR} && cd /tmp && if python3 -c {shlex.quote(check_script)} {shlex.quote(source_path)} {shlex.quote(made)}; then :; "
            f"else rm -f {shlex.quote(made)}.*; "
            f"python3 -c {shlex.quote(DRAWING)} {shlex.quote(full)} {shlex.quote(made)} > {shlex.quote(made)}.said 2> {shlex.quote(made)}.err "
            f"&& python3 -c {shlex.quote(save_key_script)} {shlex.quote(source_path)} {shlex.quote(made)} "
            f"&& python3 -c {shlex.quote(prune_script)} {shlex.quote(OUTPUT_DIR)} {shlex.quote(made)} "
            f"|| {{ python3 -c {shlex.quote(err_script)} {shlex.quote(made)}.err; rm -f {shlex.quote(made)}.said {shlex.quote(made)}.key; exit 1; }}; "
            f"cat {shlex.quote(made)}.said; fi",
            240,
        )
      said = re.search(r"(?m)^MADE (\S+) ?(.*)$", result.get("output") or "")
      if not said:
        return f"error: could not draw {path}: {(result.get('output') or 'no reason given').strip()[-600:]}"
      full, drawn = said.group(1), said.group(2).strip()
    if full.lower().endswith(".pdf"):
      label = f"{path}, page {page}"
      seq = getattr(self, "_view_seq", 0) + 1
      self._view_seq = seq
      out = f"{OUTPUT_DIR}/view_{seq}.png"
      try:
        result = await self.session.exec(
            f"mkdir -p {OUTPUT_DIR} && rm -f {out} && cd /tmp && python3 -c"
            f" {shlex.quote(PDF_RENDER)} {shlex.quote(full)} {page} {out}"
            f" {IMAGE_MAX_SIDE} {' '.join(str(v) for v in box)}",
            120,
        )
        said = (result.get("output") or "").strip()
        if result.get("exit_code") != 0:
          return f"error: could not render the page: {said[-600:]}"
        pages_m = re.search(r"\bPAGES\s+(\d+)\b", said)
        if pages_m:
          total_pages = int(pages_m.group(1))
        data, page = await self.read_bytes(out), 1
        if "WHOLE" not in said:  # already cut to the region
          box = [0.0, 0.0, 1.0, 1.0]
      finally:
        try:
          await self.session.exec(f"rm -f {shlex.quote(out)}", 15)
        except taskbridge.TaskError:
          pass
    else:
      data = await self.read_bytes(full)
    try:
      url, note = await asyncio.to_thread(encode_image, data, page, box)
    except Exception as exc:  # pylint: disable=broad-exception-caught
      if "cannot identify image" in str(exc):
        return f"error: cannot view {path}: it is no picture, PDF, CAD drawing or Office file; read_file or bash can say what it holds"
      return f"error: cannot view {path}: {str(exc)[:300]}"
    if region:
      label += f", region {parse_region(region)}"
    self.pending_images.append((f"{label} ({note})", url))
    pages_note = f" (of {total_pages} pages)" if total_pages and total_pages > 1 else ""
    return f"{label}{pages_note}: the image follows these tool results ({note})" + (f"; {drawn}" if drawn else "")

  async def _write_atomic(self, full: str, content: str | bytes) -> int:
    """Writes `content` to a sibling temp file and atomically replaces `full`, preserving mode."""
    parent = posixpath.dirname(full) or "/"
    tmp = posixpath.join(parent, f".ple_tmp_{uuid.uuid4().hex[:12]}")
    try:
      size = await self.session.write_file(tmp, content, append=False)
    except Exception:
      try:
        await self.session.exec(f"rm -f {shlex.quote(tmp)}", 15)
      except taskbridge.TaskError:
        pass
      raise
    script = (
        "import os, sys\n"
        "tmp, dst = sys.argv[1], sys.argv[2]\n"
        "try:\n"
        "    if os.path.exists(dst) and not os.path.islink(dst):\n"
        "        os.chmod(tmp, os.stat(dst).st_mode & 0o7777)\n"
        "    os.replace(tmp, dst)\n"
        "except Exception as exc:\n"
        "    try: os.unlink(tmp)\n"
        "    except OSError: pass\n"
        "    sys.exit(f'{type(exc).__name__}: {exc}')\n"
    )
    res = await self.session.exec(
        f"python3 -c {shlex.quote(script)} {shlex.quote(tmp)} {shlex.quote(full)}",
        30,
    )
    if res.get("ok") is False or res.get("exit_code", 0) != 0 or res.get("timed_out"):
      try:
        await self.session.exec(f"rm -f {shlex.quote(tmp)}", 15)
      except taskbridge.TaskError:
        pass
      raise taskbridge.TaskError(
          f"atomic write to {full} failed: {(res.get('output') or 'exec failed').strip()[:300]}"
      )
    return size

  async def write_file(
      self, path: str, content: str, append: bool = False
  ) -> str:
    """Writes or appends `content` to `path` in the task container.

    Overwrites happen atomically via a temp file + `os.replace`, preserving mode.

    Args:
      path: Destination file path inside the task container.
      content: Text content to write.
      append: Whether to append to the file instead of overwriting.

    Returns:
      Confirmation string with the resulting file size in bytes.
    """
    suffix = posixpath.splitext(path)[1].lower()
    if suffix in _BINARY_WRITE_EXTS:
      return (
          f"error: {suffix} is a binary package; create and validate it with"
          " bash and an appropriate tool such as Python/openpyxl or zip"
      )
    if not content.strip() and posixpath.basename(path) not in _ALLOW_EMPTY_NAMES:
      return "error: refusing to create an empty file; write substantive content"
    if content and UNRESOLVED_PLACEHOLDER.fullmatch(content):
      return (
          "error: this is an unresolved placeholder; use the actual value from"
          " the task files or tool results"
      )
    mcp_names = {tool.get("name", "").casefold() for _, tool in self.mcp.values()}
    if content.strip() and content.strip().casefold() in mcp_names:
      return (
          "error: this is the MCP tool name, not its returned value; use the"
          " exact value from the tool result"
      )
    full = self.path(path)
    if append:
      size = await self.session.write_file(full, content, append=True)
    else:
      size = await self._write_atomic(full, content)
    written = getattr(self, "written_files", None)
    if written is None:
      self.written_files = written = set()
    written.add(full)
    return f"{path} now holds {size} bytes"

  async def edit_file(
      self, path: str, old_text: str, new_text: str, replace_all: bool = False
  ) -> str:
    """Replaces `old_text` with `new_text` in `path` inside the task container.

    Uses UTF-8 with cp1252/latin-1 decoding fallback and writes back atomically.

    Args:
      path: Target file path inside the task container.
      old_text: Substring to search for.
      new_text: Replacement string.
      replace_all: Whether to replace all occurrences instead of requiring one.

    Returns:
      Confirmation string or an error message if `old_text` is missing or
      ambiguous.
    """
    full = self.path(path)
    raw = await self.session.read_file(full)
    text, enc = _decode_text(raw)
    count = text.count(old_text) if old_text else 0
    if count == 0:
      return f"error: old_text was not found in {path}"
    if count > 1 and not replace_all:
      return (
          f"error: old_text occurs {count} times in {path}; add context to make"
          " it unique, or set replace_all"
      )
    updated = text.replace(old_text, new_text, -1 if replace_all else 1)
    try:
      payload = updated.encode(enc)
    except UnicodeEncodeError:
      payload = updated.encode("utf-8")
    await self._write_atomic(full, payload)
    written = getattr(self, "written_files", None)
    if written is None:
      self.written_files = written = set()
    written.add(full)
    return f"replaced {count if replace_all else 1} occurrence(s) in {path}"

  def update_todo(self, items: Any) -> str:
    """Keeps the model's checklist: each item's text and status."""
    if isinstance(items, str):
      try:
        items = json.loads(items)  # some models send the array as a JSON string
      except ValueError:
        pass
    if not isinstance(items, list):
      return "error: items must be a list of {text, status} objects"
    kept = []
    for item in items[:200]:
      if not isinstance(item, dict) or not str(item.get("text", "")).strip():
        return "error: each item needs a text and a status (pending, in_progress or done)"
      status = str(item.get("status") or "pending")
      if status not in TODO_MARKS:
        return f"error: status must be pending, in_progress or done, not {status[:40]!r}"
      kept.append({"text": " ".join(str(item["text"]).split())[:300], "status": status})
    self.todo = kept
    count = {s: sum(i["status"] == s for i in kept) for s in TODO_MARKS}
    return (f"Checklist saved: {count['done']} done, {count['in_progress']} in progress,"
            f" {count['pending']} pending.")

  def todo_note(self) -> str:
    """The checklist as text, for the notes that replace older turns, or ""."""
    todo = getattr(self, "todo", [])
    if not todo:
      return ""
    return "\n\nYour checklist (todo):\n" + "\n".join(f"{TODO_MARKS[i['status']]} {i['text']}" for i in todo)

  def open_todo(self) -> list[str]:
    """The checklist items not marked done."""
    return [i["text"] for i in getattr(self, "todo", []) if i["status"] != "done"]

  async def connect_mcp(self, read_only: bool = False) -> str:
    """Builds one bounded, frozen native menu plus a complete local MCP broker."""
    specs = sorted(self.session.mcp_servers, key=lambda s: (str(s.get("name", "")), str(s.get("url", ""))))
    for spec in [s for s in specs if not (s.get("name") and s.get("url"))]:
      await self.session.log(f"MCP server entry without a name or url skipped: {str(spec.get('name', ''))[:80]!r}")
    specs = [s for s in specs if s.get("name") and s.get("url")]
    semaphore = asyncio.Semaphore(4)

    async def connect(spec):
      async with semaphore:
        server = MCPServer(self.session, spec)
        left = self.session.time_left()
        total_budget = 240 if left is None else max(1, min(240, int(left - max(5, getattr(self, "finish_margin", 5)))))
        waits = iter(MCP_START_WAITS)
        started = asyncio.get_running_loop().time()
        last_err = ""
        while True:
          elapsed = asyncio.get_running_loop().time() - started
          remaining = total_budget - elapsed
          attempt_limit = max(1, min(60, int(remaining)))
          server.timeout_sec = attempt_limit
          try:
            await asyncio.wait_for(server.start(), attempt_limit)
            return server, None
          except (taskbridge.TaskError, RuntimeError, ValueError, TimeoutError, OSError) as exc:
            if getattr(server, "catalog_tools", None):
              server.tools = server.catalog_tools
              server.catalog_complete = False
              server.catalog_warning = f"discovery deadline/failure after partial catalog: {type(exc).__name__}"
              return server, None
            last_err = f"{type(exc).__name__}: {exc}"
            if _PERMANENT_STARTUP.search(last_err):
              return server, last_err
            wait = next(waits, None)
            elapsed = asyncio.get_running_loop().time() - started
            remaining = total_budget - elapsed
            if wait is None or remaining - wait < 2:
              return server, last_err
            await self.session.log(f"MCP server {server.name} startup failed ({last_err[:160]}); retrying in {wait}s")
            await asyncio.sleep(wait)

    self.mcp_catalog_status = []
    self.mcp_pending, self.mcp_retries, self.mcp_read_only = [], 0, read_only
    for server, failure in await asyncio.gather(*(connect(spec) for spec in specs)):
      if failure:
        await self.session.log(f"MCP server {server.name} unavailable: {failure}")
        self.mcp_catalog_status.append(f"{server.name}: unavailable ({failure[:200]}); mcp_find and mcp_call"
                                       f" try it again, at most every {MCP_RETRY_SEC} s")
        self.mcp_pending.append(server)
        self.mcp_tried_at = asyncio.get_running_loop().time()
        continue
      await self.register_mcp(server)
    if read_only:
      self.mcp = {n: v for n, v in self.mcp.items() if is_read_only(v[1])}
    if not self.mcp:
      if not specs:
        return ""
      existing = {t["function"]["name"] for t in self.tools}
      self.tools += [t for t in MCP_TOOLS if t["function"]["name"] not in existing]  # they try a late server again
      return "Task MCP capabilities unavailable or empty. " + "; ".join(self.mcp_catalog_status)[:MCP_CATALOG_CHARS]

    functions = {}
    for name, (_, t) in self.mcp.items():
      desc = str(t.get("description") or t["name"])
      if len(desc) > 1024:
        marker = "... [truncated]"
        desc = desc[:1024 - len(marker)] + marker
      parameters = model_schema(t.get("inputSchema"))
      if parameters is None:
        continue  # reached through mcp_call only
      functions[name] = {
          "type": "function", "function": {
              "name": name,
              "description": desc,
              "parameters": parameters,
          },
      }
    # Keep the broker reachable even when every task function fits natively.
    # A native menu never changes after startup, preserving request cache prefixes.
    existing = {t["function"]["name"] for t in self.tools}
    self.tools += [t for t in MCP_TOOLS if t["function"]["name"] not in existing]
    limit = max(0, MAX_TOOLS - len(self.tools))
    budget = max(0, DIRECT_MCP_CHARS)
    if self.context_window:
      budget = min(budget, max(0, int(self.context_window * 4 * 0.06)))
    if len(functions) <= limit and len(json.dumps(list(functions.values()))) <= budget:
      selected = list(functions)
    else:
      ranked = self.rank_mcp(self.session.instruction)
      selected, used = [], 2
      # Include an observation capability from the same app prefix (falling back
      # to the same server) for each selected mutator.
      ordered = []
      for (name, (server, t)), _ in ranked:
        if name not in ordered:
          ordered.append(name)
        if not is_read_only(t):
          group = _app_group(t["name"])
          readers = [
              n for (n, (s, x)), _ in ranked
              if s is server and is_read_only(x) and _app_group(x["name"]) == group
          ] or [n for (n, (s, x)), _ in ranked if s is server and is_read_only(x)]
          if readers and readers[0] not in ordered:
            ordered.append(readers[0])
      for name in (n for n in ordered if n in functions):
        size = len(json.dumps(functions[name])) + 2
        if len(selected) >= limit:
          break
        if used + size <= budget:
          selected.append(name)
          used += size
    self.tools += [functions[name] for name in selected]
    if len(selected) == len(self.mcp) and all("INCOMPLETE" not in x and "unavailable" not in x for x in self.mcp_catalog_status):
      return MCP_DIRECT + "\nAll task functions are direct; mcp_find and mcp_call also inspect or invoke the complete registry."

    servers: dict[str, list[str]] = {}
    for name, (server, _) in self.mcp.items():
      servers.setdefault(server.name, []).append(name)
    lines = [f"{len(self.mcp)} registered tools; {len(selected)} direct functions; every registered tool is callable with mcp_call."]
    if len(self.mcp) > CATALOG_MAX_NAMES:
      for server, names in servers.items():
        groups: dict[str, list[str]] = {}
        norm_prefix = re.sub(r"[^A-Za-z0-9_-]", "_", f"{server}__")
        for name in names:
          original = self.mcp[name][1]["name"]
          groups.setdefault(_app_group(original), []).append(name)
        # as many groups as this server's share of the overview holds, at about 80 characters each
        named = max(CATALOG_MAX_GROUPS, MCP_CATALOG_CHARS * 7 // 10 // max(1, len(servers)) // 80)
        shown = "; ".join(
            f"{g[:64]}_* ({len(v)}: {', '.join(x[len(norm_prefix):] if x.startswith(norm_prefix) else self.mcp[x][1]['name'] for x in v[:3])}"
            + (", ..." if len(v) > 3 else "") + ")"
            for g, v in sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:named]
        )
        more = len(groups) - named
        lines.append(f"{server}: {len(names)} tools in {len(groups)} groups: {shown}"
                     + (f"; and {more} smaller groups not named here" if more > 0 else ""))
    else:
      lines += [f"{server}: {', '.join(names)}" for server, names in servers.items()]
    lines += self.mcp_catalog_status
    lines.append("Call mcp_find with * and cursor to enumerate all registered names, or with words/exact name to inspect schemas. INCOMPLETE catalogs cannot support claims that a capability is absent.")
    catalog = "\n".join(lines)
    if len(catalog) > MCP_CATALOG_CHARS:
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
    terms |= {other for word in terms for other in _app_keys(word)}  # "email" finds mail_send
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
                    (tf + 1.2 * (0.5 + 0.5 * length / average)))
      if exact or score:
        # Exact lookup must dominate any long fuzzy query or large catalog.
        ranked.append(((name, entry), score + (1e9 if exact else 0)))
    return sorted(ranked, key=lambda item: (-item[1], item[0][0]))

  def find_mcp(self, query: str, cursor: Any = None, part: Any = None) -> str:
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
      counts: dict[str, int] = {}
      for _, t in self.mcp.values():
        counts[_app_group(str(t.get("name", "")))] = counts.get(_app_group(str(t.get("name", ""))), 0) + 1
      about = ", ".join(f"{g} ({n})" for g, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:60])
      return (f"no tool matches {query!r}; ask with * to enumerate the registered tools. They are about: {about}"
              [:budget - len(warning)]) + warning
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

