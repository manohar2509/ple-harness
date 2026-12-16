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
import json
import math
import posixpath
import re
import shlex
import taskbridge
from typing import Any
from config import BINARY_EXT, RANGED_READS, MCP_IMAGE_SAVE, MCP_TIME_CAP, CATALOG_MAX_NAMES, RANK_BM25, MCP_VALIDATE, CATALOG_BOUNDED, CLIP_MARK, INCOMPLETE, FIND_V2, MCP_EVIDENCE, REVIEW_BASH_GUARD, REVIEW_WRITES, DIRECT_MCP_CHARS, EMPTY_BINARY_WRITE, IMAGE_MAX_SIDE, MAX_IMAGES, MAX_TOOLS, MAX_VIEW_BYTES, MCP_CATALOG, MCP_DIRECT, OUTPUT_DIR, PDF_RENDER, READ_HINTS, READ_SLICES, REVIEW_TOOLS, TOOL_ERROR_CLASSES, TOOL_RESULT_CHARS, UNRESOLVED_PLACEHOLDER, VIEW_IMAGES
from core import errors
from intake import TEXT_DIR
from core.actions import is_read_only
from core.util import schema_problems, clip, encode_image, parse_region, unique_name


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
    ),
]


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
    """Returns `text` whole, so the output guard saves all of it, up to 5M characters."""
    if not CLIP_MARK:
      return text[:TOOL_RESULT_CHARS]
    if len(text) > 5_000_000:
      return text[:5_000_000] + f"\n[{what} cut at 5000000 of {len(text)} characters]"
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
    return f"error: {text}" if result.get("isError") else text


class Tools:
  """The tools the model calls, and the task's MCP servers."""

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
    await self.session.log(f"{name} {json.dumps(args)[:400]}")
    try:
      if name == "mcp_call":
        name, args = str(args.get("tool", "")), args.get("arguments") or {}
        args = json.loads(args) if isinstance(args, str) else args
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
        out = await self.guard(await self.run_mcp(name, t, server, args))
        saved = await self.show_mcp_images(name, server)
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
        if name == "write_file" and not target.startswith("/tmp/"):
          return "error: the checker writes under /tmp only"
        if name == "bash" and REVIEW_BASH_GUARD:
          command = str(args.get("command", ""))
          stripped = self.without_tmp_writes(command)
          if REVIEW_WRITES.search(command) and REVIEW_WRITES.search(stripped):
            return "error: the checker may not change files outside /tmp; copy what you need to /tmp first"
      handler = {
          "bash": self.bash,
          "read_file": self.read_file,
          "write_file": self.write_file,
          "edit_file": self.edit_file,
          "view_image": self.view_image,
          "record_requirements": self.record_requirements,
      }.get(name)
      return (
          await self.guard(await handler(**args))
          if handler
          else f"error: there is no tool named {name}"
      )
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

  def path(self, path: str) -> str:
    """Resolves `path` relative to `self.session.workdir` if not absolute.

    Args:
      path: Absolute or workdir-relative file path.

    Returns:
      The resolved container path string.
    """
    path = str(path).strip()
    return posixpath.normpath(
        path
        if path.startswith("/")
        else posixpath.join(self.session.workdir, path)
    )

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
    rel = posixpath.relpath(full, self.session.workdir)
    have = {d["path"] for d in self.intake.docs}
    for name in (rel, rel[:-4] if rel.endswith(".txt") else None):
      if name and not name.startswith("..") and name in have:
        return f"{TEXT_DIR}/{name}.txt"
    return ""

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
      return (
          f"{path} is a binary file ({len(data)} bytes); "
          + (f"its text is at {copy}; read that" if copy else
             "inspect it with bash (python3, unzip -l, ...)")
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

  async def show_mcp_images(self, name: str, server: Any) -> list[str]:
    """Saves the images an MCP result carried and queues them for the model to see.

    Returns:
      The paths of the saved copies.
    """
    images, server.images = getattr(server, "images", []), []
    paths = []
    for mime, data in images:
      raw = base64.b64decode(data)
      if MCP_IMAGE_SAVE:
        # the only copy of what the app drew: kept when the picture leaves the context
        ext = {"image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "image/webp": "webp", "image/svg+xml": "svg"}.get(mime, "bin")
        self.saved_outputs += 1
        path = f"{OUTPUT_DIR}/img_{self.saved_outputs:04d}.{ext}"
        try:
          await self.session.exec(f"mkdir -p {OUTPUT_DIR}", 30)
          await self.session.write_file(path, raw)
          paths.append(path)
        except taskbridge.TaskError:
          path = None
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
    """Connects to the task's MCP servers and registers their tools.

    Exposes a small set of MCP tools directly as OpenAI functions; for larger
    tool sets, lists their names in the system prompt and exposes `mcp_find`
    and `mcp_call`.

    Returns:
      The system-prompt section describing the available MCP tools.
    """
    for spec in self.session.mcp_servers:
      server = MCPServer(self.session, spec)
      try:
        await server.start()
      except (taskbridge.TaskError, RuntimeError, ValueError) as exc:
        await self.session.log(f"MCP server {server.name} unavailable: {exc}")
        continue
      for t in server.tools:
        name = re.sub(r"[^A-Za-z0-9_-]", "_", f"{server.name}__{t['name']}")
        self.mcp[unique_name(name, self.mcp)] = (server, t)
      await self.session.log(
          f"MCP server {server.name}: {len(server.tools)} tools"
      )
    if read_only:
      # a checker reads back what the worker did; it changes nothing
      self.mcp = {n: v for n, v in self.mcp.items() if is_read_only(v[1])}
    if not self.mcp:
      return ""
    functions = [
        {
            "type": "function",
            "function": {
                "name": name,
                "description": (t.get("description") or t["name"])[:1024],
                "parameters": (
                    {
                        k: v
                        for k, v in (t.get("inputSchema") or {}).items()
                        if k != "$schema"
                    }
                    or {"type": "object", "properties": {}}
                ),
            },
        }
        for name, (_, t) in self.mcp.items()
    ]
    if (
        len(json.dumps(functions)) <= DIRECT_MCP_CHARS
        and len(self.tools) + len(functions) <= MAX_TOOLS
    ):
      self.tools += functions
      return MCP_DIRECT
    self.tools += MCP_TOOLS
    servers: dict[str, list[str]] = {}
    for name, (server, _) in self.mcp.items():
      servers.setdefault(server.name, []).append(name)
    if CATALOG_BOUNDED and len(self.mcp) > CATALOG_MAX_NAMES:
      lines = []
      for s, names in servers.items():
        groups: dict[str, list[str]] = {}
        for n in names:
          rest = n[len(s) + 2:] if n.startswith(s + "__") else n
          groups.setdefault(re.split(r"[_-]", rest)[0] or rest, []).append(n)
        shown = "; ".join(
            f"{g}_* ({len(v)}: {', '.join(x[len(s) + 2:] for x in v[:3])}"
            + (", ..." if len(v) > 3 else "") + ")"
            for g, v in sorted(groups.items(), key=lambda kv: -len(kv[1]))[:30]
        )
        lines.append(f"{s}: {len(names)} tools in {len(groups)} groups: {shown}")
      lines.append("Call mcp_find with * to list the names, or with words to see a tool's parameters.")
      return MCP_CATALOG.format(catalog="\n".join(lines))
    return MCP_CATALOG.format(
        catalog="\n".join(
            f"{s}: {', '.join(names)}" for s, names in servers.items()
        )
    )

  def find_mcp2(self, query: str, cursor: Any = None, part: Any = None) -> str:
    """Finds task tools by name, title, parameters and enums, with counts and paging.

    Args:
      query: Tool name or words; empty or `*` lists the tools grouped by server.
      cursor: Number of matches already seen.
      part: For one exact tool name, the character offset in its schema, when
        the schema was too large for one answer.

    Returns:
      The matches that fit, how many there are in all, and how to see the rest.
    """
    try:
      cursor = max(int(cursor or 0), 0)
      part = max(int(part or 0), 0)
    except (TypeError, ValueError):
      return "error: cursor and part must be whole numbers"
    query = (query or "").strip()
    if query in ("", "*", "all", "list"):
      groups: dict[str, list[str]] = {}
      for name, (server, _) in self.mcp.items():
        groups.setdefault(getattr(server, "name", "?"), []).append(name)
      lines = [f"{len(self.mcp)} tools in {len(groups)} group(s); ask by name or words for the schemas:"]
      for group, names in groups.items():
        shown = ", ".join(names[cursor:cursor + 60])
        lines.append(f"{group} ({len(names)}): {shown}" + (f" ... and {len(names) - cursor - 60} more (cursor={cursor + 60})" if len(names) - cursor > 60 else ""))
      return clip("\n".join(lines), TOOL_RESULT_CHARS)

    def words_of(text: str) -> set[str]:
      return {w for w in re.split(r"[^a-z0-9]+", text.lower()) if w}

    def facts(name: str, t: dict) -> tuple[str, str]:
      schema = t.get("inputSchema") or {}
      props = schema.get("properties") or {}
      pieces = []
      for key, spec in props.items() if isinstance(props, dict) else []:
        pieces.append(str(key))
        if isinstance(spec, dict):
          pieces.append(str(spec.get("description") or ""))
          pieces += [str(v) for v in spec.get("enum") or []][:30]
      head = f"{name} {t.get('name') or ''} {t.get('title') or ''}"
      return head.lower(), f"{head} {t.get('description') or ''} {' '.join(pieces)}".lower()

    qwords = words_of(query)

    def terms(text: str) -> list[str]:
      # camelCase and snake_case split, a plural folded to its singular
      text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
      out = []
      for w in re.split(r"[^A-Za-z0-9]+", text.lower()):
        if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
          w = w[:-1]
        if w:
          out.append(w)
      return out

    index = {}
    for name, (_, t) in self.mcp.items():
      schema = t.get("inputSchema") or {}
      props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
      required = set(schema.get("required") or [])
      weighted: dict[str, float] = {}
      def add(text, weight):
        for w in terms(str(text)):
          weighted[w] = weighted.get(w, 0.0) + weight
      add(name, 3); add(t.get("name") or "", 3); add(t.get("title") or "", 3)
      add(t.get("description") or "", 1)
      for key, spec in props.items():
        add(key, 2 if key in required else 1)
        if isinstance(spec, dict):
          add(spec.get("description") or "", 0.5)
          add(" ".join(str(v) for v in (spec.get("enum") or [])[:30]), 1)
      index[name] = (weighted, sum(weighted.values()))
    if RANK_BM25:
      docs = len(index)
      average = (sum(n for _, n in index.values()) / docs) or 1.0
      df: dict[str, int] = {}
      for weighted, _ in index.values():
        for w in weighted:
          df[w] = df.get(w, 0) + 1
    qterms = terms(query)

    def score(item):
      name, (_, t) = item
      exact = (query == name or query == t.get("name")) * 100
      if not RANK_BM25:
        head, body = facts(name, t)
        hw, bw = words_of(head), words_of(body)
        return exact + sum(w in hw for w in qwords) * 3 + sum(w in bw for w in qwords)
      weighted, length = index[name]
      k1, b, total = 1.2, 0.5, 0.0
      for w in set(qterms):
        tf = weighted.get(w, 0.0)
        if not tf:
          continue
        idf = math.log(1 + (docs - df[w] + 0.5) / (df[w] + 0.5))
        total += idf * tf * (k1 + 1) / (tf + k1 * (1 - b + b * length / average))
      return exact + total

    ranked = [(item, score(item)) for item in self.mcp.items()]
    ranked = [pair for pair in sorted(ranked, key=lambda p: -p[1]) if pair[1] > 0]
    total = len(ranked)
    if not total:
      return f"no tool matches {query!r}; ask with * to list the tools by server"
    exact = ranked[0][1] >= 100
    if exact and (part or len(json.dumps(ranked[0][0][1][1].get("inputSchema") or {})) > TOOL_RESULT_CHARS):
      name, (_, t) = ranked[0][0]
      schema = json.dumps(t.get("inputSchema") or {})
      piece = schema[part:part + TOOL_RESULT_CHARS - 600]
      more = len(schema) - part - len(piece)
      return (
          f"{name}: {(t.get('description') or '')[:400]}\nparameters (characters {part}-{part + len(piece)} of {len(schema)}):"
          f" {piece}"
          + (f"\n[{more} more characters: ask again with the same query and part={part + len(piece)}]" if more > 0 else "")
      )
    chosen = ranked[cursor:cursor + 8]
    found, used = [], 0
    for (name, (_, t)), _ in chosen:
      block = (
          f"{name}: {(t.get('description') or '')[:400]}\nparameters:"
          f" {json.dumps(t.get('inputSchema') or {})}"
      )
      if found and used + len(block) > TOOL_RESULT_CHARS:
        break
      if len(block) > TOOL_RESULT_CHARS:
        block = block[:TOOL_RESULT_CHARS - 300] + f"\n[schema cut: ask for {name!r} by its exact name for the rest]"
      found.append(block)
      used += len(block) + 2
    left = total - cursor - len(found)
    header = f"[matches {cursor + 1}-{cursor + len(found)} of {total}"
    header += f"; {left} more: ask again with cursor={cursor + len(found)}]" if left > 0 else "; no more]"
    return header + "\n" + "\n\n".join(found)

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
