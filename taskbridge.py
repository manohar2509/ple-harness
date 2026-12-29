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

"""Serve-protocol plumbing for a PLEBench harness (`docs/protocol.md`).

Provides the WebSocket server, one `Session` per task, a local HTTP `Relay`
giving subprocess agents access to the task container, and an `MCPClient` for
the task's MCP servers:

    import taskbridge

    async def solve(session):
        result = await session.exec("ls -la")
        ...
        return "Wrote /app/output/report.md: ..."     # the final message

    taskbridge.run(solve)                             # listens on $PORT

Uses only the Python standard library plus `websockets`. Copy this file into
your submission.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import dataclasses
import itertools
import json
import math
import os
import re
import secrets
import shlex
import signal
import sys
import threading
import time
from typing import Any
import urllib.parse

from websockets.asyncio.server import serve as _ws_serve
from websockets.exceptions import ConnectionClosed

# Limits the evaluator enforces (docs/protocol.md). It counts a message past one
# of them as malformed, or closes the connection.
MAX_FRAME = 16 << 20  # one message, in either direction
MAX_INFLIGHT = 8  # concurrent requests allowed by docs/protocol.md
MAX_HTTP_BYTES = 10_000_000  # an http request's body
MAX_WRITE_BYTES = 10_000_000  # one write_file's data
# limits.exec_timeout_sec: a longer exec or http timeout is cut to this
MAX_TIMEOUT_SEC = 600
HTTP_METHODS = ("GET", "POST", "DELETE", "PUT", "PATCH", "HEAD", "OPTIONS")

# This file's own limits.
# a longer final message is cut, so that done fits in one message
MAX_FINAL_CHARS = 1_000_000
# write_file sends a larger file in parts of this size, under MAX_WRITE_BYTES
WRITE_CHUNK = 4 << 20
MAX_LINE = 32 << 20  # run_process skips a longer line of subprocess output
MAX_HEAD = 64 << 10  # the Relay's limit on a request line and headers
# and on a body (a write_file body holds a whole file as base64 JSON)
MAX_BODY = 64 << 20


class Cancelled(Exception):  # pylint: disable=g-bad-exception-name
  """Raised when the evaluator cancels the task or closes the connection."""


class TaskError(Exception):
  """Raised when the evaluator returns `ok: false` or a request is invalid."""


class Session:
  """One task session; requests may run concurrently and await their results."""

  def __init__(self, ws: Any, task: dict[str, Any]):
    self.ws = ws
    self.task = task
    self.instruction: str = task["instruction"]
    self.workdir: str = task.get("workdir") or "/"
    limits, servers = task.get("limits"), task.get("mcp_servers")
    self.limits: dict[str, Any] = limits if isinstance(limits, dict) else {}
    self.mcp_servers: list[dict[str, Any]] = (
        [s for s in servers if isinstance(s, dict)]
        if isinstance(servers, list)
        else []
    )
    budget = self.limits.get("agent_timeout_sec")
    self.deadline = (
        time.monotonic() + budget
        if isinstance(budget, (int, float)) and budget > 0
        else None
    )
    self.final_message = ""
    # a reply the deadline cut off after an earlier answer: logged, never graded
    self.cut_fragment = ""
    self.cancelled = asyncio.Event()
    self._ids = itertools.count(1)
    self._waiting: dict[str, asyncio.Future[dict[str, Any]]] = {}
    self._inflight = asyncio.Semaphore(MAX_INFLIGHT)
    self._lock = asyncio.Lock()

  def time_left(self) -> float | None:
    """Returns remaining seconds before the task deadline, or `None`."""
    return None if self.deadline is None else self.deadline - time.monotonic()

  async def send(self, message: dict[str, Any]) -> None:
    """Serializes `message` and sends it over the WebSocket.

    Args:
      message: Protocol message dictionary to send.
    """
    await self._send(_frame(message))

  async def _send(self, frame: str) -> None:
    """Sends a pre-serialized JSON frame over the WebSocket under a lock.

    Args:
      frame: Serialized JSON message string.
    """
    async with self._lock:
      await self.ws.send(frame)

  async def _read(self) -> None:
    """Reads evaluator frames and dispatches results to waiting futures.

    Skips frames that are not JSON objects. When reading stops due to a
    `cancel` frame, socket closure, or error, marks the session as cancelled
    and fails all pending request futures with `Cancelled`.
    """
    try:
      async for frame in self.ws:
        try:
          msg = json.loads(frame)
        except ValueError:
          msg = None
        if not isinstance(msg, dict):
          print(
              "taskbridge: skipped a frame that is not a JSON object:"
              f" {str(frame)[:200]!r}",
              file=sys.stderr,
              flush=True,
          )
          continue
        rid = msg.get("id")
        if (
            msg.get("type") == "result"
            and isinstance(rid, str)
            and rid in self._waiting
        ):
          future = self._waiting.pop(rid)
          if not future.done():
            future.set_result(msg)
        elif msg.get("type") == "cancel":
          break
    except ConnectionClosed:
      pass
    # Logged here; waiting requests are released in the finally block below.
    except Exception as exc:  # pylint: disable=broad-exception-caught
      print(
          "taskbridge: stopped reading the evaluator's messages:"
          f" {type(exc).__name__}: {exc}",
          file=sys.stderr,
          flush=True,
      )
    finally:
      self.cancelled.set()
      for future in self._waiting.values():
        if not future.done():
          future.set_exception(Cancelled())
      self._waiting.clear()

  async def request(self, kind: str, **fields: Any) -> dict[str, Any]:
    """Sends one protocol request and awaits its matching result frame.

    Omits fields whose value is `None`.

    Args:
      kind: Request `type` (e.g., `exec`, `read_file`, `write_file`, `http`).
      **fields: Additional request fields to include when not `None`.

    Returns:
      The evaluator's `result` message dictionary.

    Raises:
      Cancelled: If the task is cancelled or the WebSocket closes.
      TaskError: If the serialized message exceeds `MAX_FRAME`.
    """
    if self.cancelled.is_set():
      raise Cancelled()
    async with self._inflight:
      if self.cancelled.is_set():
        raise Cancelled()
      rid = str(next(self._ids))
      message = {
          "type": kind,
          "id": rid,
          **{k: v for k, v in fields.items() if v is not None},
      }
      frame = _frame(message)  # a message over MAX_FRAME raises here
      future = asyncio.get_running_loop().create_future()
      self._waiting[rid] = future
      try:
        try:
          await self._send(frame)
        except ConnectionClosed:
          self.cancelled.set()
          if future.done() and not future.cancelled():
            # the reader may have failed it already: read its exception, or
            # asyncio logs it as never retrieved
            future.exception()
          raise Cancelled() from None
        return await future
      finally:
        self._waiting.pop(rid, None)

  async def exec(self, command: str, timeout_sec: int = 120) -> dict[str, Any]:
    """Runs `bash -c command` inside the task container in `workdir`.

    Args:
      command: Shell command string to execute.
      timeout_sec: Timeout in seconds (clamped to `1..MAX_TIMEOUT_SEC`).

    Returns:
      Result dictionary with `exit_code`, `output`, `truncated`, and
      `timed_out`.

    Raises:
      TaskError: If the command is invalid or the evaluator reports an error.
      Cancelled: If the session is cancelled while waiting.
    """
    result = await self.request(
        "exec",
        command=_text("exec: the command", command),
        timeout_sec=_seconds(timeout_sec),
    )
    if not result.get("ok", True):
      raise TaskError(result.get("error"))
    return result

  async def read_file(self, path: str) -> bytes:
    """Reads the entire contents of `path` from the task container.

    Args:
      path: File path inside the task container.

    Returns:
      Raw bytes of the file.

    Raises:
      TaskError: If the read fails or the file exceeds the 10 MB single-read
        limit.
      Cancelled: If the session is cancelled while waiting.
    """
    result = await self.read_result(path)
    if not result.get("ok"):
      raise TaskError(result.get("error"))
    if result.get("truncated"):
      raise TaskError(
          f"{path} is {result.get('size')} bytes, over the 10 MB a read"
          " returns; read it in parts"
      )
    return base64.b64decode(result["content_b64"])

  async def read_result(self, path: str) -> dict[str, Any]:
    """Sends a `read_file` request and returns the raw evaluator result.

    Args:
      path: File path inside the task container.

    Returns:
      Evaluator result dictionary with `ok`, `content_b64`, `size`, and
      `truncated` (or `error`).
    """
    return await self.request(
        "read_file", path=_text("read_file: the path", path)
    )

  async def write_file(
      self, path: str, data: bytes | str, append: bool = False
  ) -> int:
    """Writes `data` to `path` in the task container in `WRITE_CHUNK` parts.

    Args:
      path: Destination path inside the task container.
      data: Bytes or UTF-8 string content to write.
      append: Whether to append to an existing file instead of overwriting.

    Returns:
      The resulting file size in bytes as reported by the evaluator.

    Raises:
      TaskError: If `path` or `data` is invalid or the write fails.
      Cancelled: If the session is cancelled while waiting.
    """
    path = _text("write_file: the path", path)
    if not isinstance(data, (bytes, bytearray, str)):
      raise TaskError("write_file: the data is bytes or text")
    data = data.encode() if isinstance(data, str) else bytes(data)
    if not append and len(data) > WRITE_CHUNK:
      tmp = f"{path}.ple_tmp_{secrets.token_hex(6)}"
      size = 0
      try:
        for start in range(0, len(data), WRITE_CHUNK):
          chunk = data[start : start + WRITE_CHUNK]
          result = await self.request(
              "write_file",
              path=tmp,
              append=start > 0,
              content_b64=base64.b64encode(chunk).decode(),
          )
          if not result.get("ok"):
            raise TaskError(result.get("error"))
          size = result.get("size", size)
        moved = await self.exec(
            f"mv -f {shlex.quote(tmp)} {shlex.quote(path)}", 30
        )
        if moved.get("exit_code", 0) != 0:
          raise TaskError(
              f"write_file: failed to move temporary file into {path}: "
              f"{str(moved.get('output', ''))[:300]}"
          )
      except BaseException:
        with contextlib.suppress(Exception):
          await self.exec(f"rm -f {shlex.quote(tmp)}", 15)
        raise
      return size
    size = 0
    for start in range(0, max(len(data), 1), WRITE_CHUNK):
      chunk = data[start : start + WRITE_CHUNK]
      result = await self.request(
          "write_file",
          path=path,
          append=bool(append) or start > 0,
          content_b64=base64.b64encode(chunk).decode(),
      )
      if not result.get("ok"):
        raise TaskError(result.get("error"))
      size = result.get("size", size)
    return size

  async def http(
      self,
      url: str,
      method: str = "POST",
      headers: dict[str, str] | None = None,
      body: bytes = b"",
      timeout_sec: int = 120,
  ) -> dict[str, Any]:
    """Performs an HTTP request inside the task container to an MCP server.

    Args:
      url: Target URL under one of the task's `mcp_servers`.
      method: HTTP method (`GET`, `POST`, `DELETE`, `PUT`, `PATCH`, `HEAD`,
        `OPTIONS`).
      headers: Optional mapping of HTTP request header names to values.
      body: Request body bytes (at most `MAX_HTTP_BYTES`).
      timeout_sec: Request timeout in seconds.

    Returns:
      A dictionary with `status`, `headers`, `body` (bytes), and `truncated`.

    Raises:
      TaskError: If the request parameters are disallowed or the evaluator
        returns `ok: false`.
      Cancelled: If the session is cancelled while waiting.
    """
    url = _text("http: the url", url)
    if not mcp_allows(url, self.mcp_servers):
      raise TaskError(
          f"http: {url} is not one of the task's MCP servers, nor a path"
          " under one"
      )
    method = str(method or "GET").upper()
    if method not in HTTP_METHODS:
      raise TaskError(f"http: the method is one of {', '.join(HTTP_METHODS)}")
    headers = headers or {}
    if not isinstance(headers, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in headers.items()
    ):
      raise TaskError("http: the headers are names and values, as text")
    for k, v in headers.items():
      _text("http: a header", f"{k}:{v}")
    if not isinstance(body, (bytes, bytearray)):
      raise TaskError("http: the body is bytes")
    if len(body) > MAX_HTTP_BYTES:
      raise TaskError(
          f"http: the body is {len(body)} bytes, over the {MAX_HTTP_BYTES} an"
          " http request carries"
      )
    result = await self.request(
        "http",
        url=url,
        method=method,
        headers=headers,
        timeout_sec=_seconds(timeout_sec),
        body_b64=base64.b64encode(body).decode(),
    )
    if not result.get("ok", True):
      raise TaskError(result.get("error"))
    return {
        "status": result["status"],
        "headers": result.get("headers") or {},
        "body": base64.b64decode(result.get("body_b64") or ""),
        "truncated": bool(result.get("truncated")),
    }

  async def log(self, text: str) -> None:
    """Sends a progress log message (up to 20,000 characters) to the evaluator.

    Args:
      text: Log message string.
    """
    with contextlib.suppress(ConnectionClosed):
      await self.send({"type": "log", "text": text[:20000]})

  async def usage(
      self,
      model: str,
      input_tokens: int = 0,
      output_tokens: int = 0,
      cache_read_tokens: int = 0,
  ) -> None:
    """Reports token usage for a model call to the evaluator.

    Args:
      model: Model identifier string.
      input_tokens: Total input/prompt tokens (including cache reads/writes).
      output_tokens: Output/completion tokens.
      cache_read_tokens: Cached input tokens read.
    """
    with contextlib.suppress(ConnectionClosed):
      await self.send({
          "type": "usage",
          "model": model,
          "input_tokens": positive_int(input_tokens, 0, (1 << 53) - 1),
          "output_tokens": positive_int(output_tokens, 0, (1 << 53) - 1),
          "cache_read_tokens": positive_int(cache_read_tokens, 0, (1 << 53) - 1),
      })


def _frame(message: dict[str, Any]) -> str:
  """Serializes `message` as JSON and checks that it fits within `MAX_FRAME`.

  Args:
    message: Protocol message dictionary.

  Returns:
    The ASCII-escaped JSON string representation of `message`.

  Raises:
    TaskError: If the serialized frame exceeds `MAX_FRAME` bytes.
  """
  # ASCII (non-ASCII is escaped), so its length is its size in bytes
  try:
    frame = json.dumps(message, allow_nan=False)
  except (TypeError, ValueError) as exc:
    raise TaskError(f"{message.get('type')}: message is not valid JSON ({exc})") from exc
  if len(frame) > MAX_FRAME:
    hint = (
        "write a long script with write_file and run that"
        if message.get("type") == "exec"
        else "send less"
    )
    raise TaskError(
        f"{message.get('type')}: the message is {len(frame)} bytes, over the"
        f" protocol's {MAX_FRAME >> 20} MiB; {hint}"
    )
  return frame


# Logged when a run is interrupted. The notice goes to the run log only: graders
# read the final message as the agent's summary of its work, not the harness's.
INTERRUPTED_NOTICE = (
    "[Interrupted run: completion and verification are unconfirmed. "
    "Preserved text may be incomplete or outdated.]"
)


def interrupted_final(text: str) -> str:
  """Returns the answer an interrupted run preserved, without a harness label.

  The interruption is recorded with `log_interruption`, not in this text.
  """
  return str(text or "").strip()


async def log_interruption(session: "Session", interrupted: bool = True) -> None:
  """Records an interruption, and any reply the deadline cut off, in the run log."""
  if interrupted:
    await session.log(INTERRUPTED_NOTICE)
  fragment = getattr(session, "cut_fragment", "")
  if fragment:
    await session.log(
        "A reply cut off at the deadline was left out of the final message: "
        + fragment
    )
    session.cut_fragment = ""


def _final(text: str) -> str:
  """Truncates `text` to `MAX_FINAL_CHARS` so `done` fits in one frame.

  Args:
    text: Final message string.

  Returns:
    The original or truncated final message string.
  """
  if len(text) <= MAX_FINAL_CHARS:
    return text
  return text[:MAX_FINAL_CHARS] + "\n[... the rest of this message was cut]"


def _text(what: str, value: Any) -> str:
  """Validates that `value` is a non-empty UTF-8 string without NUL bytes.

  Args:
    what: Description of the field being validated (used in error messages).
    value: Value to validate.

  Returns:
    The validated string `value`.

  Raises:
    TaskError: If `value` is empty, not a `str`, contains NUL, or has unpaired
      UTF-16 surrogates.
  """
  if not isinstance(value, str) or not value:
    raise TaskError(f"{what} is empty or not text")
  if "\x00" in value:
    raise TaskError(f"{what} holds a NUL byte")
  try:
    value.encode("utf-8")
  except UnicodeEncodeError:
    raise TaskError(
        f"{what} is not valid UTF-8 (an unpaired surrogate)"
    ) from None
  return value


def _seconds(value: Any) -> int:
  """Clamps a timeout value to `1..MAX_TIMEOUT_SEC` (or `120` when `None`).

  Compares integers directly so huge ints are clamped without overflowing
  `float()`.

  Args:
    value: Timeout in seconds (`int`, `float`, or `None`).

  Returns:
    Clamped integer timeout in seconds.

  Raises:
    TaskError: If `value` is not `None` and not a finite `int` or `float`.
  """
  if value is None:
    return 120
  if (
      isinstance(value, bool)
      or not isinstance(value, (int, float))
      or (isinstance(value, float) and not math.isfinite(value))
  ):
    raise TaskError("timeout_sec is a number of seconds")
  return min(max(1, int(value)), MAX_TIMEOUT_SEC)


def mcp_allows(url: str, servers: list[dict[str, Any]]) -> bool:
  """Checks whether `url` is permitted by the evaluator's MCP server rules.

  Allows exact MCP server URLs (optionally followed by a query string) or
  subpaths beneath them. Rejects `.` or `..` segments, encoded slashes or
  backslashes, literal backslashes, and `;` path parameters.

  Args:
    url: Candidate HTTP target URL.
    servers: List of MCP server descriptor dictionaries from the task message.

  Returns:
    `True` if the evaluator permits an `http` request to `url`, else `False`.
  """
  try:
    path = urllib.parse.urlsplit(url).path
  except ValueError:
    return False
  decoded = urllib.parse.unquote(path)
  if (
      "%2f" in path.lower()
      or "%5c" in path.lower()
      or "\\" in path
      or ";" in decoded
      or {".", ".."} & set(decoded.split("/"))
  ):
    return False
  for server in servers:
    base = str(server.get("url") or "")
    if base and (
        url == base
        or ("?" not in base and url.startswith(base + "?"))
        or url.startswith(base.rstrip("/") + "/")
    ):
      return True
  return False


async def _session(ws: Any, handler: Any) -> None:
  """Handles a single evaluator WebSocket connection from `task` to `done`.

  Args:
    ws: Connected WebSocket server protocol instance.
    handler: Async callable `handler(session)` returning the final message.
  """
  try:
    task = json.loads(await asyncio.wait_for(ws.recv(), timeout=60))
  except (ConnectionClosed, asyncio.TimeoutError):
    return
  except ValueError:
    task = None
  if (
      not isinstance(task, dict)
      or task.get("type") != "task"
      or not isinstance(task.get("instruction"), str)
  ):
    with contextlib.suppress(ConnectionClosed):
      await ws.send(
          json.dumps(
              {"type": "error", "message": "expected a task message first"}
          )
      )
    return
  session = Session(ws, task)
  reader = asyncio.create_task(
      session._read()  # pylint: disable=protected-access
  )
  work = asyncio.create_task(handler(session))
  stop = asyncio.create_task(session.cancelled.wait())
  try:
    done, _ = await asyncio.wait(
        {work, stop}, return_when=asyncio.FIRST_COMPLETED
    )
    exc = (
        work.exception()
        if work in done and not work.cancelled()
        else Cancelled()
    )
    if exc is None:
      answer = work.result()
      final = answer if isinstance(answer, str) and answer else session.final_message
      if session.cancelled.is_set():
        final = interrupted_final(final)
      await log_interruption(session, session.cancelled.is_set())
      await session.send({
          "type": "done",
          "final_message": _final(final),
      })
    elif not isinstance(exc, Cancelled):
      print(
          f"harness error: {type(exc).__name__}: {exc}",
          file=sys.stderr,
          flush=True,
      )
      if session.final_message:
        # a summary written before the failure still reaches the graders, who
        # read the final message
        await session.log(
            f"harness error after its summary: {type(exc).__name__}: {exc}"[
                :2000
            ]
        )
        await log_interruption(session)
        await session.send(
            {"type": "done", "final_message": _final(interrupted_final(session.final_message))}
        )
      else:
        await session.send(
            {"type": "error", "message": f"{type(exc).__name__}: {exc}"[:2000]}
        )
    else:
      # The evaluator closes the socket 10 s after cancel: give the handler 2 s
      # to return its answer, then cancel it and wait up to 6 s more.
      await asyncio.wait({work}, timeout=2)
      if not work.done():
        work.cancel()
        await asyncio.wait({work}, timeout=6)
      answer = (
          work.result()
          if work.done() and not work.cancelled() and work.exception() is None
          else None
      )
      final = (
          answer
          if isinstance(answer, str) and answer
          else session.final_message
      )
      await log_interruption(session)
      await session.send({
          "type": "done",
          "final_message": _final(interrupted_final(final)),
      })
  except ConnectionClosed:
    pass
  finally:
    flush_hook = getattr(session, "on_close", None)
    if callable(flush_hook):
      with contextlib.suppress(Exception):
        maybe = flush_hook()
        if asyncio.iscoroutine(maybe):
          await asyncio.wait_for(maybe, timeout=2)
    for t in (work, stop, reader):
      t.cancel()
    with contextlib.suppress(asyncio.TimeoutError):
      await asyncio.wait_for(
          asyncio.gather(work, stop, reader, return_exceptions=True),
          timeout=2,
      )


async def serve_forever(handler: Any, port: int | None = None) -> None:
  """Listens for evaluator WebSocket connections on `port` indefinitely.

  Args:
    handler: Async callable `handler(session)` invoked per task connection.
    port: TCP port to listen on (defaults to `$PORT` or `8765`).
  """
  port = int(port or os.environ.get("PORT", 8765))
  shutdown = asyncio.Event()
  active: set[asyncio.Task[Any]] = set()
  if threading.current_thread() is threading.main_thread():
    loop = asyncio.get_running_loop()
    with contextlib.suppress(NotImplementedError, ValueError, RuntimeError):
      loop.add_signal_handler(signal.SIGTERM, shutdown.set)

  async def on_connect(ws):
    task = asyncio.create_task(_session(ws, handler))
    active.add(task)
    try:
      await task
    finally:
      active.discard(task)

  async with _ws_serve(
      on_connect, "0.0.0.0", port, max_size=MAX_FRAME, ping_interval=None
  ):
    print(f"listening on {port}", flush=True)
    await shutdown.wait()
    if active:
      for t in list(active):
        t.cancel()
      with contextlib.suppress(asyncio.TimeoutError):
        await asyncio.wait_for(
            asyncio.gather(*active, return_exceptions=True), timeout=5
        )


def run(handler: Any, port: int | None = None) -> None:
  """Serves `handler(session)` on `$PORT` until interrupted.

  Args:
    handler: Async callable `handler(session)` returning the final message.
    port: Optional TCP port override (defaults to `$PORT` or `8765`).
  """
  with contextlib.suppress(KeyboardInterrupt):
    asyncio.run(serve_forever(handler, port))


class Relay:
  """Local HTTP relay giving subprocess agents access to the task container.

  Exposes endpoints under `url` (which embeds a random per-session token):
  - `POST {url}/exec`: `{"command", "timeout_sec"}` -> exec result.
  - `POST {url}/read_file`: `{"path"}` -> `{"ok", "content_b64", "size", ...}`.
  - `POST {url}/write_file`: `{"path", "content_b64", "append"}` ->
    `{"ok", "size"}`.
  - `ANY {url}/mcp/<name>/...`: proxies to the task's MCP server `<name>`.

  Pass `env()` to the subprocess to set `TASK_RELAY_URL` and bypass any HTTP
  egress proxy for local traffic. Answers one request per connection and rejects
  ambiguous HTTP framing (`_read_request`). Enforces evaluator limits
  (`MAX_HTTP_BYTES` for MCP bodies, `MAX_FRAME` for `exec`, and `MAX_BODY` for
  `write_file`, which is forwarded in `WRITE_CHUNK`-sized parts).
  """

  def __init__(self, session: Session):
    self.session = session
    self.token = secrets.token_hex(16)
    self.url = ""
    self._server = None

  async def __aenter__(self) -> Relay:
    self._server = await asyncio.start_server(
        self._handle, "127.0.0.1", 0, limit=MAX_HEAD
    )
    port = self._server.sockets[0].getsockname()[1]
    self.url = f"http://127.0.0.1:{port}/{self.token}"
    return self

  async def __aexit__(self, *exc) -> None:
    self._server.close()
    with contextlib.suppress(Exception):
      await asyncio.wait_for(self._server.wait_closed(), 2)

  def mcp_url(self, name: str) -> str:
    """Returns the local relay proxy URL for the task MCP server `name`.

    Args:
      name: Name of the MCP server from `session.mcp_servers`.

    Returns:
      Local HTTP URL that proxies requests to the named MCP server.
    """
    return f"{self.url}/mcp/{urllib.parse.quote(name, safe='')}/"

  def env(self, base: dict[str, str] | None = None) -> dict[str, str]:
    """Returns an environment dictionary with `TASK_RELAY_URL` and `NO_PROXY`.

    Args:
      base: Base environment mapping (defaults to `os.environ`).

    Returns:
      Copied environment dictionary configured for the local relay.
    """
    env = dict(os.environ if base is None else base)
    env["TASK_RELAY_URL"] = self.url
    local = "127.0.0.1,localhost"
    env["NO_PROXY"] = env["no_proxy"] = (
        f"{local},{env['NO_PROXY']}" if env.get("NO_PROXY") else local
    )
    return env

  async def _handle(
      self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
  ) -> None:
    """Handles a single local HTTP connection from a subprocess client.

    Args:
      reader: Stream reader for the client socket.
      writer: Stream writer for the client socket.
    """
    try:
      method, path, query, headers, body = await _read_request(reader, writer)
      status, out_headers, payload = await self._route(
          method, path, query, headers, body
      )
    except BadRequest as exc:
      status, out_headers = exc.status, {"Content-Type": "application/json"}
      payload = json.dumps({"error": str(exc)}).encode()
    except asyncio.IncompleteReadError:
      status, out_headers = 400, {"Content-Type": "application/json"}
      payload = b'{"error": "the request ended before its body did"}'
    except Cancelled:
      status, out_headers, payload = (
          503,
          {"Content-Type": "application/json"},
          b'{"error": "cancelled"}',
      )
    # One bad request never stops the relay.
    except Exception as exc:  # pylint: disable=broad-exception-caught
      status, out_headers = 500, {"Content-Type": "application/json"}
      payload = json.dumps({"error": f"{type(exc).__name__}: {exc}"}).encode()
    head = f"HTTP/1.1 {status} {_REASONS.get(status, 'OK')}\r\n"
    out_headers = {
        **out_headers,
        "Content-Length": str(len(payload)),
        "Connection": "close",
    }
    head += "".join(f"{k}: {v}\r\n" for k, v in out_headers.items()) + "\r\n"
    with contextlib.suppress(Exception):
      writer.write(head.encode("latin-1") + payload)
      await writer.drain()
    writer.close()
    with contextlib.suppress(Exception):
      await asyncio.wait_for(writer.wait_closed(), 2)

  async def _route(
      self,
      method: str,
      path: str,
      query: str,
      headers: dict[str, str],
      body: bytes,
  ) -> tuple[int, dict[str, str], bytes]:
    """Routes a parsed HTTP request to a container tool or MCP server.

    Args:
      method: Uppercase HTTP method string.
      path: Request URL path.
      query: Request URL query string.
      headers: Request HTTP headers.
      body: Raw request body bytes.

    Returns:
      A tuple of `(status_code, response_headers, response_body_bytes)`.
    """
    prefix = f"/{self.token}/"
    if not path.startswith(prefix):
      return 404, {}, b""
    route = path[len(prefix) :]
    if route.startswith("mcp/"):
      return await self._mcp(method, route[4:], query, headers, body)
    if method != "POST" or route not in ("exec", "read_file", "write_file"):
      return 404, {}, b""
    try:
      fields = json.loads(body or b"{}")
    except ValueError:
      fields = None
    if not isinstance(fields, dict):
      return (
          400,
          {"Content-Type": "application/json"},
          b'{"error": "the body is a JSON object"}',
      )
    # Only the known fields go on, through the Session's own methods. A request
    # they refuse gets a result with ok false here and never reaches the
    # evaluator as a malformed frame.
    try:
      if route == "exec":
        result = await self.session.exec(
            fields.get("command"), fields.get("timeout_sec", 120)
        )
      elif route == "read_file":
        result = await self.session.read_result(fields.get("path"))
      else:
        # the evaluator requires it too; "" writes an empty file
        encoded = fields.get("content_b64")
        if not isinstance(encoded, str):
          raise TaskError(
              'write_file: content_b64 is required, as base64 text ("" writes'
              " an empty file)"
          )
        try:
          data = base64.b64decode(encoded, validate=True)
        except ValueError:
          raise TaskError(
              "write_file: content_b64 is not base64 text"
          ) from None
        result = {
            "ok": True,
            "size": await self.session.write_file(
                fields.get("path"), data, bool(fields.get("append"))
            ),
        }
    except TaskError as exc:
      result = {"ok": False, "error": str(exc)}
    result = {k: v for k, v in result.items() if k not in ("type", "id")}
    return (
        200,
        {"Content-Type": "application/json"},
        json.dumps(result).encode(),
    )

  async def _mcp(
      self,
      method: str,
      rest: str,
      query: str,
      headers: dict[str, str],
      body: bytes,
  ) -> tuple[int, dict[str, str], bytes]:
    """Proxies an HTTP request to one of the task container's MCP servers.

    Args:
      method: Uppercase HTTP method string.
      rest: Path suffix after `/mcp/`, starting with `<server_name>`.
      query: URL query string.
      headers: Request HTTP headers.
      body: Raw request body bytes.

    Returns:
      A tuple of `(status_code, response_headers, response_body_bytes)`.
    """
    name, _, tail = rest.partition("/")
    server = next(
        (
            s
            for s in self.session.mcp_servers
            if s.get("name") == urllib.parse.unquote(name)
        ),
        None,
    )
    if server is None:
      return 404, {}, b"no such MCP server"
    if method == "GET" or method not in HTTP_METHODS:
      # a GET opens a stream of server-sent events, which one http request and
      # its single response cannot carry
      return (
          405,
          {"Allow": ", ".join(m for m in HTTP_METHODS if m != "GET")},
          b"",
      )
    if len(body) > MAX_HTTP_BYTES:
      return (
          413,
          {"Content-Type": "application/json"},
          json.dumps({
              "error": (
                  f"the body is over the {MAX_HTTP_BYTES} bytes an http request"
                  " carries"
              )
          }).encode(),
      )
    keep = (
        "content-type",
        "accept",
        "mcp-session-id",
        "mcp-protocol-version",
        "authorization",
        "last-event-id",
    )
    forward = {k: v for k, v in headers.items() if k.lower() in keep}
    try:
      reply = await self.session.http(
          mcp_target(str(server.get("url") or ""), tail, query),
          method=method,
          headers=forward,
          body=body,
          timeout_sec=MAX_TIMEOUT_SEC,
      )
    # refused here (a path outside the server, a bad header) or by the
    # evaluator
    except TaskError as exc:
      return (
          400,
          {"Content-Type": "application/json"},
          json.dumps({"error": str(exc)}).encode(),
      )
    if reply["truncated"]:
      return (
          502,
          {},
          b"the MCP server's response is larger than the protocol carries",
      )
    back = {
        k: v
        for k, v in reply["headers"].items()
        if k.lower()
        in ("content-type", "mcp-session-id", "mcp-protocol-version")
    }
    return reply["status"], back, reply["body"]


def mcp_target(server_url: str, tail: str, query: str) -> str:
  """Builds the destination MCP server URL from `server_url`, `tail`, and query.

  Appends `tail` to `server_url`'s path and attaches `query`. If `server_url`
  already has its own query string, the evaluator only accepts `server_url`
  unchanged without an added subpath or query.

  Args:
    server_url: Base URL of the MCP server in the task container.
    tail: Subpath below the MCP server URL (without leading slash).
    query: URL query string to attach.

  Returns:
    The combined destination URL string.

  Raises:
    TaskError: If `server_url` already has a query string and `tail` or `query`
      is non-empty.
  """
  if not tail and not query:
    return server_url
  parts = urllib.parse.urlsplit(server_url)
  if parts.query:
    raise TaskError(
        f"{server_url} has a query of its own, so the evaluator accepts it only"
        " without a path or query added"
    )
  path = f"{parts.path.rstrip('/')}/{tail}" if tail else parts.path
  return urllib.parse.urlunsplit(parts._replace(path=path, query=query))


class MCPError(RuntimeError):
  """Raised when an MCP server returns an HTTP/JSON-RPC error or bad reply."""

  def __init__(self, message: str, *, outcome: str | None = None):
    super().__init__(message)
    # A transport failure after dispatch cannot prove that a mutator failed.
    # Kept separate from wording, which varies between servers and proxies.
    self.outcome = outcome


class MCPClient:
  """Streamable-HTTP MCP client calling a task's MCP server via `Session.http`.

  Sends JSON-RPC POST requests and parses JSON or Server-Sent Events (SSE)
  responses. Raises `MCPError` on MCP-level failures and `TaskError` when
  `Session.http` rejects a request.
  """

  VERSION = "2025-06-18"  # the MCP protocol version asked for

  def __init__(
      self,
      session: Session,
      url: str,
      *,
      client: str = "harness",
      timeout_sec: int = 300,
  ):
    self.session, self.url, self.client, self.timeout_sec = (
        session,
        url,
        client,
        timeout_sec,
    )
    self.headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    self._ids = itertools.count(1)
    self.catalog_complete = False
    self.catalog_warning = "tools/list has not completed"
    self.catalog_cursor: str | None = None
    self.catalog_tools: list[dict[str, Any]] = []
    self._needs_reinit = False

  @staticmethod
  def _is_read_only_tool(tool: dict[str, Any]) -> bool:
    """Stdlib-only read-only check so taskbridge.py has no dependency on core/."""
    ann = tool.get("annotations")
    hint = ann.get("readOnlyHint") if isinstance(ann, dict) else None
    if isinstance(hint, bool):
      return hint
    name = str(tool.get("name") or "")
    if re.search(
        r"(?:^|[_-])(?:check[_-]?in|check[_-]?out|sign[_-]?in|sign[_-]?out"
        r"|log[_-]?in|log[_-]?out|opt[_-]?in|opt[_-]?out|clock[_-]?in|clock[_-]?out)(?:$|[_-])",
        name, re.I,
    ):
      return False
    low = [w.lower() for w in re.findall(r"[A-Za-z][a-z]*|[A-Z]+(?![a-z])", name)]
    if not low:
      return False
    read_words = frozenset({
        "get", "list", "search", "find", "read", "query", "describe", "show",
        "fetch", "check", "view", "lookup", "count", "status", "preview", "browse",
        "inspect", "calculate", "compute", "validate", "verify", "download",
    })
    write_words = frozenset({
        "send", "create", "add", "insert", "update", "edit", "write", "delete",
        "remove", "close", "submit", "post", "put", "patch", "reply", "forward",
        "upload", "move", "copy", "set", "mark", "assign", "approve", "reject",
        "save", "cancel", "archive", "rename", "merge", "run", "execute", "apply",
        "import", "append", "replace", "clear", "reset", "publish", "invite", "share",
        "lock", "unlock", "commit", "push", "stage", "sign", "book", "order", "pay",
        "charge", "transfer", "trigger", "start", "stop", "restart", "enable", "disable",
        "install", "deploy", "schedule", "claim", "release", "grant", "revoke",
        "tag", "label", "flag", "pin", "star", "restore", "convert", "generate", "render",
        "build", "compile", "train", "sync", "refresh", "retry", "resolve", "complete",
        "manage", "modify", "change", "format", "store", "drop", "purge", "wipe", "erase",
        "destroy", "notify", "persist", "attach", "detach", "clone", "fork", "duplicate",
        "confirm", "allocate", "finalize", "escalate", "dismiss", "upsert", "acknowledge",
        "mkdir", "export", "repair", "fix", "clean", "adjust", "toggle",
        "vote", "rate", "subscribe", "unsubscribe", "pause", "resume", "abort", "kill",
        "terminate", "refund", "redeem", "reserve", "renew", "activate", "deactivate",
        "reopen", "revert", "rollback", "extract", "unzip", "backup", "migrate", "seed",
    })
    ambig_verbs = frozenset({"record", "log", "file", "comment", "issue", "open", "link"})
    if any(w in write_words for w in low):
      return False
    if low[0] in ambig_verbs:
      return False
    if len(low) >= 2 and low[0] not in read_words and low[1] in ambig_verbs:
      if len(low) < 3 or low[2] not in (read_words - {"status", "check", "preview"}):
        return False
    for i in range(1, len(low)):
      if low[i] in ambig_verbs and low[i - 1] in ("and", "then"):
        return False
    return any(w in read_words for w in low)

  async def rpc(
      self,
      method: str,
      params: dict[str, Any] | None = None,
      notify: bool = False,
      *,
      read_only: bool = False,
      _retried: bool = False,
  ) -> dict[str, Any] | None:
    """Sends a JSON-RPC request or notification to the MCP server.

    Args:
      method: JSON-RPC method name (e.g., `initialize`, `tools/list`).
      params: Optional JSON-RPC `params` object.
      notify: If `True`, sends a notification without an `id` and returns
        `None`.
      read_only: Hint that the call only reads, so oversized replies do not
        warn of an unknown write outcome.

    Returns:
      The JSON-RPC `result` dictionary, or `None` when `notify` is `True`.

    Raises:
      MCPError: If the response is truncated, has an HTTP status >= 400, returns
        a JSON-RPC error object, or contains no matching response message.
    """
    if self._needs_reinit and method != "initialize" and not notify and not _retried:
      await self._reopen(method)
    is_read = read_only or method in (
        "initialize", "tools/list", "resources/list", "prompts/list"
    )
    if not is_read and method == "tools/call" and isinstance(params, dict):
      tname = params.get("name")
      tool = next((t for t in self.catalog_tools if t.get("name") == tname), None)
      if tool is not None:
        is_read = self._is_read_only_tool(tool)
    message = {
        "jsonrpc": "2.0",
        "method": method,
        **({"params": params} if params is not None else {}),
    }
    if not notify:
      message["id"] = next(self._ids)
    try:
      payload = json.dumps(message, allow_nan=False).encode()
    except (TypeError, ValueError, UnicodeError) as exc:
      raise MCPError(f"{method}: invalid JSON request; not sent: {exc}", outcome="not_sent") from exc
    if len(payload) > MAX_HTTP_BYTES:
      raise MCPError(f"{method}: request body exceeds {MAX_HTTP_BYTES} bytes; not sent", outcome="not_sent")
    had_session = "Mcp-Session-Id" in self.headers
    try:
      reply = await self.session.http(
          self.url, "POST", dict(self.headers), payload,
          timeout_sec=self.timeout_sec,
      )
    except (TaskError, OSError, TimeoutError) as exc:
      # Session.http can fail while waiting on an evaluator/server response.
      # Without positive pre-dispatch evidence, do not permit a blind replay.
      raise MCPError(f"{method}: unknown outcome after dispatch: {exc}", outcome="unknown") from exc
    if reply.get("truncated"):
      if is_read:
        raise MCPError(
            f"{method}: the answer is larger than the 10 MB protocol limit; paginate or filter the query",
            outcome="rejected",
        )
      raise MCPError(
          f"{method}: the answer is larger than the protocol carries", outcome="unknown"
      )
    if 200 <= reply["status"] < 300:
      for key, value in reply["headers"].items():
        if key.lower() == "mcp-session-id" and value:
          self.headers["Mcp-Session-Id"] = value
    body = reply["body"].decode("utf-8", "replace")
    if reply["status"] >= 400:
      is_domain_404 = (
          reply["status"] == 404
          and bool(re.search(
              r"\b(?:item|resource|record|ticket|issue|user|file|page|document|task|project|order|email|message)\s+not\s+found\b",
              body, re.I,
          ))
          and not re.search(r"session", body, re.I)
      )
      session_expired = (
          had_session
          and method != "initialize"
          and not _retried
          and (
              (reply["status"] == 404 and not is_domain_404)
              or (
                  reply["status"] == 400
                  and bool(re.search(
                      r"session.{0,30}(?:not found|expired|invalid|unknown|missing)|invalid.{0,20}session",
                      body, re.I,
                  ))
              )
          )
      )
      if session_expired:
        self.headers.pop("Mcp-Session-Id", None)
        if is_read:
          await self._reopen(method)
          return await self.rpc(
              method, params, notify=notify, read_only=read_only, _retried=True
          )
        # a change is not sent twice by itself; the next call opens a new session first
        self._needs_reinit = True
        raise MCPError(f"{method}: HTTP {reply['status']}: the session was refused, so it did not run; send it again",
                       outcome="rejected")
      outcome = "rejected" if reply["status"] in (400, 401, 403, 404, 405, 413, 415, 422) else "unknown"
      raise MCPError(f"{method}: HTTP {reply['status']}: {body[:300]!r}", outcome=outcome)
    if notify:
      return None
    for answer in self.messages(body):
      if "error" in answer and answer.get("id") is None and isinstance(answer["error"], dict) and answer["error"].get("code") == -32700:
        raise MCPError(f"{method}: {answer['error']}", outcome="rejected")
      if type(answer.get("id")) is type(message["id"]) and answer.get("id") == message["id"]:
        if "error" in answer:
          err = answer["error"]
          code = err.get("code") if isinstance(err, dict) else None
          rejected = code in (-32700, -32600, -32601, -32602)
          raise MCPError(f"{method}: {err}", outcome="rejected" if rejected else "unknown")
        if not isinstance(answer.get("result"), dict):
          raise MCPError(f"{method}: malformed response result; expected an object", outcome="unknown")
        return answer["result"]
    raise MCPError(f"{method}: no answer in {body[:300]!r}", outcome="unknown")

  @staticmethod
  def messages(body: str) -> list[dict[str, Any]]:
    """Extracts JSON-RPC message objects from a JSON or SSE response body.

    Args:
      body: Decoded HTTP response body string (raw JSON or SSE stream).

    Returns:
      List of parsed JSON-RPC message dictionaries found in `body`.
    """
    text = body.strip()
    if text.startswith(("{", "[")):
      chunks = [text]
    else:
      chunks = [
          "\n".join(
              line[5:].lstrip()
              for line in block.splitlines()
              if line.startswith("data:")
          )
          for block in re.split(r"\r?\n\r?\n", text)
      ]
    found = []
    for chunk in filter(None, chunks):
      try:
        data = json.loads(chunk)
      except ValueError:
        continue
      found += [
          m
          for m in (data if isinstance(data, list) else [data])
          if isinstance(m, dict)
      ]
    return found

  async def _reopen(self, method: str) -> None:
    """Opens a new session before `method` is sent; when that fails, the call was not sent."""
    self._needs_reinit = True  # until it succeeds
    try:
      await self.initialize()
    except MCPError as exc:
      raise MCPError(f"{method}: no session could be opened, so it was not sent: {exc}", outcome="not_sent") from exc

  async def initialize(self) -> dict[str, Any]:
    """Performs the MCP `initialize` handshake and records the protocol version.

    Returns:
      The server's `initialize` result dictionary.
    """
    # a new session is asked for without the old one's headers
    self.headers.pop("Mcp-Session-Id", None)
    self.headers.pop("MCP-Protocol-Version", None)
    result = await self.rpc(
        "initialize",
        {
            "protocolVersion": self.VERSION,
            "capabilities": {},
            "clientInfo": {"name": self.client, "version": "1.0"},
        },
    )
    version = result.get("protocolVersion")
    self.headers["MCP-Protocol-Version"] = (
        version if isinstance(version, str) and version else self.VERSION
    )
    self._needs_reinit = False
    try:
      await self.rpc("notifications/initialized", notify=True)
    except MCPError as exc:
      print(
          f"taskbridge: notifications/initialized failed for {self.url}: {exc}",
          file=sys.stderr,
          flush=True,
      )
    return result

  async def list_tools(self, max_pages: int = 100) -> list[dict[str, Any]]:
    """Lists all named tools exposed by the MCP server across paginated results.

    Args:
      max_pages: Maximum number of `tools/list` pages to fetch.

    Returns:
      List of tool definition dictionaries with normalized `description` and
      `inputSchema` fields.
    """
    tools: dict[str, dict[str, Any]] = {}
    self.catalog_tools = []
    cursor, seen, malformed = None, set(), False
    self.catalog_complete = False
    self.catalog_warning = "tools/list page limit reached"
    for _ in range(max(0, max_pages)):
      try:
        page = await self.rpc("tools/list", {"cursor": cursor} if cursor else {})
      except (MCPError, TaskError) as exc:
        if not tools:
          raise
        self.catalog_warning = f"tools/list stopped before completion: {exc}"
        break
      if not isinstance(page.get("tools"), list):
        self.catalog_warning = "tools/list response has no tools array"
        break
      found = page["tools"]
      normalized = [
          {
              **t,
              "description": str(t.get("description") or ""),
              "inputSchema": (
                  t["inputSchema"]
                  if isinstance(t.get("inputSchema"), dict)
                  else {}
              ),
          }
          for t in found
          if isinstance(t, dict)
          and isinstance(t.get("name"), str)
          and t["name"]
      ]
      malformed = malformed or len(normalized) != len(found)
      for item in normalized:
        # Duplicate names across pages are one capability, not new aliases.
        if item["name"] in tools and tools[item["name"]] != item:
          malformed = True
        tools.setdefault(item["name"], item)
      self.catalog_tools = list(tools.values())
      cursor = page.get("nextCursor")
      if cursor is None or cursor == "":
        self.catalog_complete = not malformed
        self.catalog_warning = "invalid or conflicting tool definitions were omitted" if malformed else ""
        break
      if not isinstance(cursor, str) or cursor in seen:
        self.catalog_warning = "tools/list returned an invalid or repeated cursor"
        break
      seen.add(cursor)
    self.catalog_cursor = cursor if isinstance(cursor, str) else None
    return list(tools.values())

  async def call_tool(
      self, name: str, arguments: dict[str, Any]
  ) -> dict[str, Any]:
    """Invokes tool `name` on the MCP server with `arguments`.

    Args:
      name: Tool name to call.
      arguments: Tool input arguments dictionary.

    Returns:
      The `tools/call` result dictionary from the MCP server.
    """
    return await self.rpc("tools/call", {"name": name, "arguments": arguments})


_REASONS = {
    200: "OK",
    202: "Accepted",
    400: "Bad Request",
    404: "Not Found",
    405: "Method Not Allowed",
    413: "Content Too Large",
    417: "Expectation Failed",
    500: "Internal Server Error",
    502: "Bad Gateway",
    503: "Service Unavailable",
}
_TOKEN = re.compile(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+")
# control characters; a tab is allowed in a value
_CTL = re.compile(r"[\x00-\x08\x0a-\x1f\x7f]")
_TARGET = re.compile(r"/[!-~]*")  # a path (and query), printable ASCII
_CHUNK_LINE = re.compile(rb"([0-9A-Fa-f]{1,16})(;[\t\x20-\x7e]*)?\r\n")


class BadRequest(Exception):  # pylint: disable=g-bad-exception-name
  """Raised when the relay rejects an HTTP request and closes the connection."""

  def __init__(self, status: int, message: str):
    super().__init__(message)
    self.status = status


def _fields(header_lines: list[str]) -> list[tuple[str, str]]:
  """Parses HTTP header or trailer lines into `(name, value)` pairs.

  Args:
    header_lines: Raw HTTP header lines without trailing CRLF.

  Returns:
    List of `(header_name, trimmed_value)` tuples.

  Raises:
    BadRequest: If any line is folded, lacks a valid token name, or contains
      disallowed control characters.
  """
  out = []
  for line in header_lines:
    name, sep, value = line.partition(":")
    if not sep or not _TOKEN.fullmatch(name) or _CTL.search(value):
      raise BadRequest(400, "a malformed or folded header line")
    out.append((name, value.strip(" \t")))
  return out


async def _read_request(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> tuple[str, str, str, dict[str, str], bytes]:
  """Reads and validates a single HTTP/1.x request from `reader`.

  Supports `Content-Length` or `Transfer-Encoding: chunked` (rejecting requests
  that specify both) and answers HTTP/1.1 `Expect: 100-continue` before reading
  the body.

  Args:
    reader: Stream reader for the client connection.
    writer: Stream writer for the client connection (used for `100 Continue`).

  Returns:
    A tuple of `(method, path, query, headers, body)`.

  Raises:
    BadRequest: If the request line, headers, framing, or body size is invalid.
  """
  try:
    head = await reader.readuntil(b"\r\n\r\n")
  except asyncio.LimitOverrunError:
    raise BadRequest(
        400, f"the request head is larger than {MAX_HEAD >> 10} KiB"
    ) from None
  line, *raw_headers = head[:-4].decode("latin-1").split("\r\n")
  parts = line.split(" ")
  if (
      len(parts) != 3
      or not _TOKEN.fullmatch(parts[0])
      or parts[2] not in ("HTTP/1.0", "HTTP/1.1")
      or not _TARGET.fullmatch(parts[1])
  ):
    raise BadRequest(400, "not an HTTP/1.x request line")
  method, target, version = parts
  fields = _fields(raw_headers)
  lengths, codings, expect = (
      [v for k, v in fields if k.lower() == key]
      for key in ("content-length", "transfer-encoding", "expect")
  )
  if lengths and codings:
    raise BadRequest(400, "both Content-Length and Transfer-Encoding")
  if codings and (len(codings) > 1 or codings[0].lower() != "chunked"):
    raise BadRequest(400, "Transfer-Encoding other than chunked")
  if lengths and (
      len(set(lengths)) > 1
      or not (lengths[0].isascii() and lengths[0].isdigit())
  ):
    raise BadRequest(400, "a malformed Content-Length")
  length = int(lengths[0]) if lengths else 0
  too_large = f"the body is larger than {MAX_BODY >> 20} MiB"
  if expect and version == "HTTP/1.1":
    if (
        len(expect) > 1
        or expect[0].lower() != "100-continue"
        or length > MAX_BODY
    ):
      raise BadRequest(
          417, too_large if length > MAX_BODY else "only Expect: 100-continue"
      )
    writer.write(b"HTTP/1.1 100 Continue\r\n\r\n")
    await writer.drain()
  if length > MAX_BODY:
    raise BadRequest(413, too_large)
  body = await _chunked(reader) if codings else await reader.readexactly(length)
  target = urllib.parse.urlsplit(target)
  return method.upper(), target.path, target.query, dict(fields), body


async def _chunked(reader: asyncio.StreamReader) -> bytes:
  """Reads an HTTP chunked-transfer body and validates any trailing headers.

  Args:
    reader: Stream reader positioned at the start of the chunked body.

  Returns:
    The reassembled request body bytes.

  Raises:
    BadRequest: If chunk framing or trailer headers are malformed, or if the
      decoded body exceeds `MAX_BODY`.
  """
  body = bytearray()
  while True:
    try:
      m = _CHUNK_LINE.fullmatch(await reader.readuntil(b"\r\n"))
    except asyncio.LimitOverrunError:
      m = None
    if m is None:
      raise BadRequest(400, "a malformed chunk-size line")
    size = int(m.group(1), 16)
    if size == 0:
      break
    if len(body) + size > MAX_BODY:
      raise BadRequest(413, f"the body is larger than {MAX_BODY >> 20} MiB")
    body += await reader.readexactly(size)
    if await reader.readexactly(2) != b"\r\n":
      raise BadRequest(400, "chunk data that does not end where its size says")
  trailers = []
  while True:
    try:
      line = await reader.readuntil(b"\r\n")
    except asyncio.LimitOverrunError:
      raise BadRequest(400, "a trailer line that is too long") from None
    if line == b"\r\n":
      break
    trailers.append(line[:-2].decode("latin-1"))
    if len(trailers) > 100:
      raise BadRequest(400, "too many trailer lines")
  _fields(trailers)
  return bytes(body)


@dataclasses.dataclass
class Finished:
  """Exit status and captured stderr tail of a finished agent subprocess."""

  code: int  # the exit code; -1 when it was stopped before it exited
  stderr: str  # the last lines of stderr, 2,000 characters of each at most
  stopped: bool = False  # stopped before the deadline (stop_before_sec)


async def lines(stream: asyncio.StreamReader, max_line: int = MAX_LINE):
  """Yields lines from `stream` without line breaks, skipping oversized lines.

  Splits each read chunk by offset and trims the buffer once per chunk so many
  short lines run in time linear in the chunk size.

  Args:
    stream: Async byte stream to read lines from.
    max_line: Maximum line length in bytes before a line is skipped.

  Yields:
    Raw line `bytes` (without the trailing newline) for each line up to
    `max_line`.
  """
  buf, skipping = bytearray(), False
  while chunk := await stream.read(1 << 20):
    buf += chunk
    start = 0
    while (end := buf.find(b"\n", start)) >= 0:
      if not skipping and end - start <= max_line:
        yield bytes(buf[start:end])
      skipping, start = False, end + 1
    del buf[:start]
    if len(buf) > max_line:
      buf.clear()
      skipping = True
  if buf and not skipping:
    yield bytes(buf)


def positive_int(value: Any, default: int, cap: int | None = None) -> int:
  """Parses a positive integer from a tool argument, falling back to `default`.

  Rounds fractional numbers up and clamps the result to `cap` when given. Zero,
  negative values, booleans, `None`, or unparseable values return `default` (so
  `0` passed by a model to mean "no limit" becomes `default` rather than `1`).

  Args:
    value: Raw argument value (number, numeric string, or other).
    default: Fallback integer when `value` is not a positive finite number.
    cap: Optional upper bound on the returned integer.

  Returns:
    A positive integer (or `default`), clamped to `cap` if specified.
  """
  number = 0.0
  if isinstance(value, int) and not isinstance(value, bool):
    number = value  # an int stays an int: float() overflows past about 1e308
  elif not isinstance(value, bool):
    with contextlib.suppress(TypeError, ValueError, OverflowError):
      number = float(value)
  limit = math.ceil(number) if 0 < number < math.inf else default
  return limit if cap is None else min(limit, cap)


def time_share(
    left: float | None, reserve: float, fraction: float = 0.25
) -> float | None:
  """Computes how much of `left` seconds to spend while reserving `reserve`.

  When little time remains, shrinks the reserve to `left * fraction` so short
  tasks still get most of their time budget.

  Args:
    left: Remaining task time in seconds, or `None` if unlimited.
    reserve: Desired reserve time in seconds to keep at the end.
    fraction: Maximum fraction of `left` to hold back as reserve.

  Returns:
    Seconds available to spend now, or `None` if `left` is `None`.
  """
  if left is None:
    return None
  left = max(left, 0.0)
  return left - min(reserve, left * fraction)


async def run_process(
    argv: list[str],
    session: Session,
    *,
    env: dict[str, str] | None = None,
    cwd: str | None = None,
    stdin: bytes | None = None,
    on_line: Any = None,
    stop_before_sec: float = 60,
    log_prefix: str = "",
) -> Finished:
  """Runs an agent subprocess until exit, cancellation, or `stop_before_sec`.

  Terminates the subprocess's entire process group via `_stop` when finished or
  timed out. Streams stderr lines to the task log and passes stdout lines to
  `on_line` if provided.

  Args:
    argv: Command and arguments list for `create_subprocess_exec`.
    session: Active task session.
    env: Optional subprocess environment variables.
    cwd: Optional working directory for the subprocess.
    stdin: Optional bytes to write to the subprocess's standard input.
    on_line: Optional async callback `on_line(line_bytes)` for stdout lines.
    stop_before_sec: Seconds to reserve before the session deadline.
    log_prefix: Prefix prepended to stderr lines sent to the task log.

  Returns:
    A `Finished` instance with the exit code, recent stderr lines, and whether
    the process was stopped by the time budget.
  """
  pipe, devnull = asyncio.subprocess.PIPE, asyncio.subprocess.DEVNULL
  proc = await asyncio.create_subprocess_exec(
      *argv,
      env=env,
      cwd=cwd,
      start_new_session=True,
      stdin=devnull if stdin is None else pipe,
      stdout=devnull if on_line is None else pipe,
      stderr=pipe,
  )
  err: list[str] = []

  async def feed():
    with contextlib.suppress(ConnectionError):
      proc.stdin.write(stdin)
      await proc.stdin.drain()
      proc.stdin.close()

  async def pump_out():
    async for line in lines(proc.stdout):
      with contextlib.suppress(Exception):
        await on_line(line)

  async def pump_err():
    async for line in lines(proc.stderr):
      text = line.decode("utf-8", "replace").rstrip()
      err.append(text[:2000])  # a line can be MAX_LINE long
      del err[:-50]
      print(f"{log_prefix}{text}", file=sys.stderr, flush=True)
      if text:
        await session.log(f"{log_prefix}{text}"[:2000])

  pumps = asyncio.gather(
      pump_err(),
      *([pump_out()] if on_line else []),
      *([feed()] if stdin is not None else []),
  )
  left = session.time_left()
  run_for = time_share(left, stop_before_sec)
  stopped = False
  try:
    await asyncio.wait_for(asyncio.shield(proc.wait()), run_for)
  except asyncio.TimeoutError:
    stopped = True
    await session.log(
        f"{log_prefix}stopped {max(left, 0) - run_for:.0f} s before the time"
        " limit"
    )
  finally:
    await asyncio.shield(_stop(proc))
    with contextlib.suppress(Exception):
      await asyncio.wait_for(pumps, 10)
  code = proc.returncode if proc.returncode is not None and not stopped else -1
  return Finished(code, "\n".join(err), stopped)


async def _stop(proc: Any) -> None:
  """Stops `proc`'s process group with `SIGTERM`, escalating to `SIGKILL`.

  Waits up to 5 seconds for the group leader to exit after `SIGTERM`, then sends
  `SIGKILL` to the process group so any surviving child processes are reaped.

  Args:
    proc: Subprocess object started with `start_new_session=True`.
  """
  with contextlib.suppress(ProcessLookupError):
    os.killpg(proc.pid, signal.SIGTERM)
  with contextlib.suppress(asyncio.TimeoutError):
    await asyncio.wait_for(proc.wait(), 5)
  with contextlib.suppress(ProcessLookupError):
    os.killpg(proc.pid, signal.SIGKILL)
  await proc.wait()
