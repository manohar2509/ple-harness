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

"""Calls the model: streaming, retries and fixes for endpoint refusals."""

from __future__ import annotations

import asyncio
import datetime
import itertools
import inspect
import email.utils
import json
import openai
import os
import random
import re
import time
import taskbridge
from typing import Any
from config import FINAL_ONLY_ANSWERS, CACHE_MARK, CALL_FIELDS, CONTEXT_FULL, CONTEXT_MARGIN, DELTA_FIELDS, FUNCTION_FIELDS, MAX_RETRIES, MIN_OUTPUT, MODEL, PROMPT_RE, REQUEST_TOO_LARGE, RESPONSES_ONLY, RETRY_SMOOTHING, TEXT_CALLS_STRICT, RETRY_WAITS, UNSUPPORTED, WINDOW_RE, client
from core.util import chat_usage, drop_thinking, extra_fields, marked, merged, response_input, signed, usage_counts, visible


class Reply:
  """Accumulates a streamed chat-completion response and its tool calls."""

  def __init__(self):
    self.text, self.reasoning, self.calls, self.usage, self.finish = (
        "",
        "",
        {},
        None,
        None,
    )
    self.extra = {}  # fields beyond DELTA_FIELDS, sent back with the message
    self.tool_call_seen = False  # includes unfinished Responses function-call events
    self._by_index, self._by_id, self._last = {}, {}, None

  def add_call(self, part: Any) -> None:
    """Adds one streamed tool-call delta to the accumulated calls.

    Groups deltas by `index`, or by `id` when an endpoint omits or reuses
    `index`. Deltas with neither continue the most recent call unless
    `_another_call` detects a new call boundary. Preserves provider-specific
    extra fields on both the call and its `function`.

    Args:
      part: Streamed tool-call delta object from a completion chunk.
    """
    self.tool_call_seen = True
    index, call_id = (
        getattr(part, "index", None),
        getattr(part, "id", None) or "",
    )
    function = getattr(part, "function", None)
    name = (getattr(function, "name", None) or "") if function else ""
    key = self._by_index.get(index) if index is not None else None
    if (
        key is not None
        and call_id
        and self.calls[key]["id"] not in ("", call_id)
    ):
      key = None
    if (
        key is not None
        and not call_id
        and name
        and self._another_call(self.calls[key], name)
    ):
      key = None
    if key is None and call_id:
      key = self._by_id.get(call_id)
    if (
        key is None
        and index is None
        and not call_id
        and self._last is not None
        and not (name and self._another_call(self.calls[self._last], name))
    ):
      key = self._last
    if key is None:
      key = len(self.calls)
      self.calls[key] = {
          "id": "",
          "name": "",
          "arguments": "",
          "extra": {},
          "function_extra": {},
      }
    if index is not None:
      self._by_index[index] = key
    if call_id:
      self._by_id[call_id] = key
    call = self.calls[key]
    call["id"] = call["id"] or call_id
    call["name"] = call["name"] or name
    call["arguments"] += (
        (getattr(function, "arguments", None) or "") if function else ""
    )
    call["extra"] = merged(call["extra"], extra_fields(part, CALL_FIELDS))
    if function:
      call["function_extra"] = merged(
          call["function_extra"], extra_fields(function, FUNCTION_FIELDS)
      )
    self._last = key

  @staticmethod
  def _another_call(call: dict[str, Any], name: str) -> bool:
    """Checks whether a nameless-ID delta for `name` starts a new tool call.

    Returns `True` when `call` already has a function name and either `name`
    differs or `call["arguments"]` is already a complete JSON object.

    Args:
      call: Currently accumulating tool-call dictionary.
      name: Function name on the incoming delta.

    Returns:
      `True` if the delta begins a separate tool call, else `False`.
    """
    if not call["name"]:
      return False
    if name != call["name"]:
      return True
    try:
      return isinstance(json.loads(call["arguments"]), dict)
    except ValueError:
      return False

  def message(self) -> dict[str, Any]:
    """Builds the assistant message dict for the conversation history.

    Preserves provider-specific fields while stripping unsigned thinking blocks
    that Claude would reject.

    Returns:
      The formatted assistant message dictionary.
    """
    message = {**self.extra, "role": "assistant", "content": self.text or None}
    if self.calls:
      message["tool_calls"] = [
          {
              **c["extra"],
              "id": c["id"],
              "type": "function",
              "function": {
                  **c["function_extra"],
                  "name": c["name"],
                  "arguments": c["arguments"],
              },
          }
          for c in self.calls.values()
      ]
    if self.reasoning:
      message["reasoning_content"] = self.reasoning
    return drop_thinking(message, unless=signed)


_TEXT_CALL_IDS = itertools.count(1)  # one id per recovered call, never reused


def _strip_json(text: str, decoder: json.JSONDecoder) -> str:
  """Returns `text` without its JSON objects."""
  out, cursor = [], 0
  while cursor < len(text):
    start = text.find("{", cursor)
    if start < 0:
      break
    try:
      _, end = decoder.raw_decode(text, start)
    except json.JSONDecodeError:
      out.append(text[cursor:start + 1])
      cursor = start + 1
      continue
    out.append(text[cursor:start])
    cursor = end
  out.append(text[cursor:])
  return "".join(out)


def recover_text_tool_call(reply: Reply, allowed: set[str], vet: Any = None) -> bool:
  """Recovers JSON tool calls emitted as plain text by some local models.

  Accepts one or more JSON objects with known tool names and object arguments,
  including objects embedded in prose or Markdown code fences. This handles
  local models that describe a tool call before printing its JSON payload.
  """
  if reply.calls or not reply.text:
    return False
  text = reply.text.strip()
  decoder, cursor, recovered = json.JSONDecoder(), 0, []
  while cursor < len(text):
    start = text.find("{", cursor)
    if start < 0:
      break
    try:
      value, end = decoder.raw_decode(text, start)
    except json.JSONDecodeError:
      cursor = start + 1
      continue
    if (
        isinstance(value, dict)
        and isinstance(value.get("name"), str)
        and value.get("name") in allowed
        and isinstance(value.get("arguments"), dict)
        and (vet is None or vet(value))
    ):
      recovered.append(value)
      cursor = end
    else:
      cursor = start + 1
  if not recovered:
    return False
  if TEXT_CALLS_STRICT:
    # the reply must be the call and little else: a JSON example inside an
    # explanation is not a request to run it
    rest = re.sub(r"```\w*", "", _strip_json(text, decoder))
    if len(rest.strip()) > 120:
      return False
  for index, value in enumerate(recovered):
    reply.calls[index] = {
        "id": f"text-tool-call-{next(_TEXT_CALL_IDS)}",
        "name": value["name"],
        "arguments": json.dumps(value["arguments"], ensure_ascii=False),
        "extra": {},
        "function_extra": {},
    }
  reply.text = ""
  return True


def asked_for(failure: Any) -> Any:
  """The Retry-After the server sent with a failure, or None."""
  try:
    return retry_after(failure)
  except Exception:  # pylint: disable=broad-exception-caught
    return None


class OutOfTime(Exception):  # pylint: disable=g-bad-exception-name
  """Raised when retrying a failed model call would exceed the time budget."""


class CutOff(asyncio.TimeoutError):  # pylint: disable=g-bad-exception-name
  """Raised when a streamed reply is cut off by its per-call deadline."""


class StreamBadRequest(openai.OpenAIError):  # pylint: disable=g-bad-exception-name
  """Raised when an SSE stream reports a non-retryable bad request error.

  OpenAI streams report errors via `type` and `code` strings (such as
  `invalid_request_error` or `context_length_exceeded`) instead of an HTTP 400
  status. Treating them as 400-equivalent allows `remedy()` to adjust the
  request rather than retrying it unchanged.
  """


# `type` or `code` values of an in-stream error that mark a bad request
BAD_REQUEST = frozenset({
    "invalid_request_error",
    "context_length_exceeded",
    "invalid_value",
    "invalid_prompt",
})


def retry_after(error: Any) -> float | None:
  """Returns the seconds a `Retry-After` header asks for, if the error has one."""
  headers = getattr(getattr(error, "response", None), "headers", None)
  value = headers.get("retry-after") if headers is not None else None
  try:
    return max(0.0, float(value))
  except (TypeError, ValueError):
    pass
  try:
    when = email.utils.parsedate_to_datetime(value)
    return max(0.0, (when - datetime.datetime.now(when.tzinfo)).total_seconds())
  except (TypeError, ValueError):
    return None


def stream_error(error: Any) -> openai.OpenAIError:
  """Classifies an in-stream error object as a bad request or a truncated stream.

  Args:
    error: Error object or dict reported inside an SSE stream.

  Returns:
    `StreamBadRequest` if the error type, code, or message indicates an invalid
    request or context overflow; otherwise `StreamCut` so the call is retried.
  """
  def field(name: str) -> Any:
    if isinstance(error, dict):
      return error.get(name)
    return getattr(error, name, None)

  message = str(field("message") or "")
  named = {field("type"), field("code")} & BAD_REQUEST
  if named or CONTEXT_FULL.search(message):
    return StreamBadRequest(message)
  return StreamCut(f"the stream reported an error: {message}")


class StreamCut(openai.OpenAIError):  # pylint: disable=g-bad-exception-name
  """Raised when an SSE stream ends before reporting a finish reason.

  Indicates a dropped connection, proxy timeout, or transient in-stream error.
  The partial response is discarded and the call is retried.
  """


class Gateway:
  """Calls the model: streaming, retries and fixes for endpoint refusals."""

  async def close_stream(self, stream: Any) -> None:
    """Release a provider stream on success, interruption and retry.

    Dropping the iterator alone does not close the SDK's HTTP response. A cleanup
    failure must not replace a completed answer or the original request error.
    """
    closer = getattr(stream, "close", None) or getattr(stream, "aclose", None)
    if closer is None:
      return
    try:
      result = closer()
      if inspect.isawaitable(result):
        await asyncio.wait_for(result, timeout=2)
    except Exception as exc:  # cleanup cannot invalidate an otherwise useful result
      if hasattr(self, "event"):
        self.event("stream_cleanup_error", error_type=type(exc).__name__)

  async def complete(
      self,
      tool_choice: str = "auto",
      reserve: float | None = None,
      head: str | None = None,
      messages: list[dict[str, Any]] | None = None,
      effort: str | None = None,
  ) -> Reply:
    """Streams one model completion with retries and context-limit recovery.

    Stops streaming `reserve` seconds before the task deadline. Automatically
    adapts token limit parameters, shrinks output ceilings, or compacts the
    conversation when the endpoint reports a context-length error.

    Args:
      tool_choice: OpenAI `tool_choice` value (`"auto"` or `"none"`).
      reserve: Seconds before the task deadline at which to cut off the call.
      head: Prefix text from a prior length-truncated reply, if continuing.
      messages: A side conversation to send instead of `self.messages` (the
        compaction notes). Its usage is reported but does not set the size of
        the main prompt, and a full context is not remedied by compacting.
      effort: Reasoning effort for this call instead of the worker's, used only
        where the worker sends an effort at all.

    Returns:
      The completed `Reply` object.

    Raises:
      OutOfTime: If a transient error occurs and there is not enough time left
        to wait and retry.
      CutOff: If the response is still streaming when `reserve` is reached.
      openai.APIError: If a non-retryable API error occurs, or retries are
        exhausted and the task has no deadline.
      StreamCut: If every stream ends without a finish reason and the task has
        no deadline.
    """
    reserve = self.finish_margin if reserve is None else reserve
    waits = iter(RETRY_WAITS)
    tries = 0
    if messages is None and self.next_tokens() > self.compact_at():
      # This also covers startup/preflight injections, which did not follow a
      # tool turn and therefore never reached the loop's post-tool trigger.
      await self.compact()
    while True:
      started = time.monotonic()
      try:
        reply = await self.stream(
            self.messages if messages is None else messages,
            tool_choice,
            reserve,
            head,
            effort,
        )
        if reply.finish is None:
          raise StreamCut("the stream ended without a finish reason")
        if messages is None:
          await self.record(reply)
        else:
          await self.report(reply)
        await self.log_call(reply, time.monotonic() - started, messages is not None)
        return reply
      except openai.APIStatusError as exc:
        if exc.status_code in (400, 415, 422, 500, 501) and self.drop_images(
            str(exc)
        ):
          continue
        if (
            exc.status_code == 413
            and REQUEST_TOO_LARGE
            and messages is None
            and await self.shrink_request()
        ):
          continue
        if exc.status_code in (400, 422) and await self.remedy(
            str(exc), messages is not None
        ):
          continue
        if not (exc.status_code in (408, 409, 429) or exc.status_code >= 500):
          raise
        failure = exc
      except StreamBadRequest as exc:
        if (messages is None and str(exc).startswith("request body exceeds")
            and REQUEST_TOO_LARGE and await self.shrink_request()):
          continue
        if self.drop_images(str(exc)) or await self.remedy(
            str(exc), messages is not None
        ):
          continue
        raise
      # a connection error, a timeout, or a stream that errored or ended early
      except (openai.APIError, StreamCut) as exc:
        failure = exc
      wait = next(waits, None)
      left = self.session.time_left()
      if wait is None:
        # with a deadline, keep trying at the longest wait while time remains
        if left is None:
          raise failure
        wait = RETRY_WAITS[-1]
      if RETRY_SMOOTHING:
        # the server's own request first, then spread the retries out
        asked = retry_after(failure)
        if asked is not None:
          asked = min(asked, 300)
        # spread the wait, but never to less than the server asked
        wait = round(max(wait * random.uniform(0.8, 1.2), asked or 0), 2)
        if left is not None and left - wait < reserve and left - reserve > 10:
          wait = round(left - reserve - 5, 2)  # one last try before the cut-off
      tries += 1
      if tries > MAX_RETRIES and left is not None:
        # the same failure for this long is not an outage that will end
        await self.session.log(f"model call failed {tries} times; giving up")
        raise failure
      if left is not None and left - wait < reserve:
        await self.session.log(
            f"model call failed ({str(failure)[:300]}); no time left to wait"
            f" {wait}s"
        )
        raise OutOfTime(str(failure)[:300]) from failure
      await self.session.log(
          f"model call failed ({str(failure)[:300]}); again in {wait}s"
      )
      self.event("model_error", error=str(failure)[:200], error_type=type(failure).__name__, retry_after=asked_for(failure), wait=wait, attempt=tries)
      await asyncio.sleep(wait)

  async def shrink_request(self) -> bool:
    """Makes the conversation smaller after a 413 (the request body was too big).

    Returns:
      True if something was dropped, so the call can be retried.
    """
    await self.session.log("the endpoint refused the request as too large (413); shrinking it")
    return bool(
        self.drop_old_images(2) or await self.compact(force=True) or await self.cut_unread()
    )

  async def remedy(self, error: str, side: bool = False) -> bool:
    """Adjusts request parameters for the next call after a bad request.

    Args:
      error: The error message returned by a 400 response or stream failure.
      side: Whether the call sends a side conversation; a full context is then
        left to the caller, which compacts nothing for it.

    Returns:
      True if the request parameters were adjusted and the call can be retried.
    """
    if self.defer_mcp_tools(error):
      return True
    if CONTEXT_FULL.search(error):
      if side:
        return False
      # The conversation does not fit. Try in this order:
      # 1. fewer output tokens, when the error shows that alone makes room
      #    (restored as the prompt shrinks);
      # 2. compact() what the model has already read;
      # 3. fewer output tokens anyway, when the error did not give the
      #    prompt's size;
      # 4. cut_unread(), the tool results the model has not read yet.
      sent, measured = self.max_output, self.learn_context(error)
      if (
          measured
          and self.room() >= MIN_OUTPUT
          and self.output_limit() < sent
      ):
        return True
      return bool(
          await self.compact(force=True)
          or (not measured and self.output_limit() < sent)
          or await self.cut_unread()
      )
    return (
        self.use_responses(error)
        or self.stop_cache_marks(error)
        or self.use_max_tokens(error)
        or self.drop_effort(error)
        or self.shrink_output(error)
    )

  def use_responses(self, error: str) -> bool:
    """Switches to the Responses API if a Chat Completions 400 points there.

    Args:
      error: Error message string from a 400 `APIStatusError`.

    Returns:
      `True` if calls now go to the Responses API.
    """
    if self.responses or not RESPONSES_ONLY.search(error):
      return False
    self.responses = True
    return True

  def stop_cache_marks(self, error: str) -> bool:
    """Stops sending `cache_control` once an endpoint refuses it.

    Args:
      error: Error message string from a 400 or 422 response.

    Returns:
      `True` if marks were being sent and are now off.
    """
    if self.cache_off or not CACHE_MARK:
      return False
    if not re.search(r"cache[_ ]control|ephemeral", error, re.I):
      return False
    self.cache_off = True
    return True

  def use_max_tokens(self, error: str) -> bool:
    """Switches to `max_tokens` if `error` rejects `max_completion_tokens`.

    Args:
      error: Error message string from a 400 `APIStatusError`.

    Returns:
      `True` if the token limit parameter was switched to `max_tokens`.
    """
    if (
        self.token_limit != "max_completion_tokens"
        or "max_completion_tokens" not in error
        or not UNSUPPORTED.search(error)
    ):
      return False
    self.token_limit = "max_tokens"
    return True

  def drop_effort(self, error: str) -> bool:
    """Stops sending `reasoning_effort` once an endpoint refuses it.

    A model without reasoning, or a server that does not know the parameter,
    answers `400` naming it (`reasoning.effort` on the Responses API).

    Args:
      error: Error message string from a 400 `APIStatusError`.

    Returns:
      `True` if `reasoning_effort` was being sent and is now dropped.
    """
    if not self.effort or not re.search(r"reasoning[._]effort", error):
      return False
    self.effort = {}
    return True

  def shrink_output(self, error: str) -> bool:
    """Lowers `output_ceiling` when `error` indicates a smaller output limit.

    Args:
      error: Error message string from a 400 `APIStatusError`.

    Returns:
      `True` if `output_ceiling` was reduced, else `False`.
    """
    if UNSUPPORTED.search(error):
      return False
    limit = re.search(r"(\d+)\s*\(exclusive\)", error)
    stated = re.search(
        r"at most (\d+)|(\d+), which is the maximum|maximum (?:allowed"
        r" )?(?:number of )?(?:output|"
        r"completion) tokens (?:is |of )?(\d+)",
        error,
        re.I,
    )
    if limit:
      new = int(limit.group(1)) - 1
    elif stated:
      new = int(next(g for g in stated.groups() if g))
    elif re.search(
        r"max_?(completion_)?tokens|maxOutputTokens|output tokens", error, re.I
    ):
      new = self.max_output // 2
    else:
      return False
    if new >= self.max_output or new < MIN_OUTPUT:
      return False
    self.output_ceiling = new
    return True

  def learn_context(self, error: str) -> bool:
    """Extracts context window and prompt token counts from `error`.

    Args:
      error: Error message string from a context-length `APIStatusError`.

    Returns:
      `True` if both `context_window` and `prompt_tokens` are now known.
    """
    window, prompt = WINDOW_RE.search(error), PROMPT_RE.search(error)
    if window:
      self.context_window = int(next(g for g in window.groups() if g))
    if prompt:
      self.prompt_tokens = int(next(g for g in prompt.groups() if g))
      self.measured_at = len(self.messages)  # this error measured the current request
    return bool(prompt and self.context_window)

  @staticmethod
  def check_request_bytes(body: dict) -> None:
    """Separately admits serialized bytes, including images/opaque replay.

    This is a local resource ceiling, not a claim about every model endpoint's
    limit. Routes can lower it; HTTP 413 recovery still handles tighter limits.
    """
    limit = int(os.environ.get("MODEL_REQUEST_BYTES", str(16 * 1024 * 1024)))
    size = len(json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    if limit > 0 and size > limit:
      raise StreamBadRequest(f"request body exceeds local byte budget ({size} > {limit})")

  async def stream(
      self,
      messages: list[dict[str, Any]],
      tool_choice: str,
      reserve: float,
      head: str | None = None,
      effort: str | None = None,
  ) -> Reply:
    """Streams a single chat completion call up to `reserve` seconds before end.

    If `head` is provided and the stream is interrupted, preserves a labeled
    partial answer. With final-only answers, known tool-turn prose cannot
    replace the last accepted candidate.

    Args:
      messages: Conversation message list to send.
      tool_choice: OpenAI `tool_choice` setting (`"auto"` or `"none"`).
      reserve: Seconds to hold back before the session deadline.
      head: Prefix text from an earlier truncated response, or `None`.
      effort: Reasoning effort for this call in place of the worker's, or `None`.

    Returns:
      The accumulated `Reply` instance.

    Raises:
      CutOff: If the stream times out at `left - reserve`.
      asyncio.CancelledError: If the task is cancelled during streaming.
    """
    left = self.session.time_left()
    if messages is self.messages:
      self.max_output = self.output_limit()
      if self.context_window and self.room() < MIN_OUTPUT:
        raise StreamBadRequest("request exceeds the available context window")
    elif self.context_window:
      # A summary/reviewer request has its own history. Worker usage must not
      # shrink a small side request or admit an oversized one.
      room = self.context_window - self.message_tokens(messages) - CONTEXT_MARGIN
      if room < MIN_OUTPUT:
        raise StreamBadRequest("side request exceeds the available context window")
      self.max_output = min(self.output_ceiling, room)
    else:
      self.max_output = self.output_ceiling
    # an override only changes an effort the worker sends; none is added
    self.sending_effort = (
        {"reasoning_effort": effort} if effort and self.effort else self.effort
    )
    reply = Reply()

    async def read():
      if self.responses:
        await self.respond(reply, messages, tool_choice)
        return
      body = dict(
          model=MODEL,
          messages=marked(messages, False if self.cache_off else None),
          tools=self.tools,
          tool_choice=tool_choice,
          stream=True,
          stream_options={"include_usage": True},
          **self.sending_effort,
          **{self.token_limit: self.max_output},
      )
      self.check_request_bytes(body)
      stream = await client.chat.completions.create(**body)
      try:
        async for chunk in stream:
          reply.usage = chunk.usage or reply.usage
          if not chunk.choices:
            continue
          delta = chunk.choices[0].delta
          reply.finish = chunk.choices[0].finish_reason or reply.finish
          reply.text += delta.content or ""
          reply.reasoning += (
              getattr(delta, "reasoning_content", None)
              or getattr(delta, "reasoning", None)
              or ""
          )
          reply.extra = merged(reply.extra, extra_fields(delta, DELTA_FIELDS))
          for part in delta.tool_calls or []:
            reply.add_call(part)
      finally:
        await self.close_stream(stream)

    try:
      await asyncio.wait_for(read(), None if left is None else left - reserve)
    except (asyncio.TimeoutError, asyncio.CancelledError) as exc:
      if head is not None:
        partial = visible(head + reply.text)
        tool_turn = bool(reply.calls) or reply.tool_call_seen
        candidate = self.session.final_message
        if partial and (not FINAL_ONLY_ANSWERS or not tool_turn):
          # Before a tool delta arrives, prose alone cannot establish final
          # intent. Preserve the earlier candidate as well as a labeled fragment.
          candidate = (
              candidate + "\n\n[Interrupted response fragment; not a completed answer]\n" + partial
              if candidate and partial != candidate else partial
          )
        self.session.final_message = taskbridge.interrupted_final(candidate)
      if isinstance(exc, asyncio.CancelledError):
        raise
      raise CutOff() from None
    except openai.APIError as exc:
      # the SDK raises an error sent inside a chat stream as an APIError
      said = {
          "message": getattr(exc, "message", None) or str(exc),
          "type": getattr(exc, "type", None),
          "code": getattr(exc, "code", None),
      }
      if isinstance(exc, openai.APIStatusError) or isinstance(
          stream_error(said), StreamCut
      ):
        raise
      raise StreamBadRequest(said["message"]) from exc
    for n, call in reply.calls.items():
      call["id"] = call["id"] or f"call_{n}_{len(self.messages)}"
      # some open models leak chat-template tokens into it
      call["name"] = call["name"].split("<|")[0].strip()
    return reply

  async def respond(
      self, reply: Reply, messages: list[dict[str, Any]], tool_choice: str
  ) -> None:
    """Streams a single Responses API call into `reply`.

    Keeps the conversation in Chat Completions format and converts it on each
    call via `response_input`. Because `store=False`, each response's output
    items (including encrypted reasoning) are saved and echoed back on
    subsequent turns. If the stream ends before `response.completed` or
    `response.incomplete`, `reply.finish` remains `None` so the call is retried.

    Args:
      reply: The `Reply` to populate as events arrive.
      messages: Conversation message list to send.
      tool_choice: `"auto"` or `"none"`.

    Raises:
      StreamCut: If the stream reports a transient error.
      StreamBadRequest: If the stream reports a non-retryable bad request.
    """
    effort = self.sending_effort.get("reasoning_effort")
    body = dict(
        model=MODEL,
        input=response_input(messages),
        tools=[
            {"type": "function", **t["function"], "strict": False}
            for t in self.tools
        ],
        tool_choice=tool_choice,
        stream=True,
        store=False,
        include=["reasoning.encrypted_content"],
        max_output_tokens=self.max_output,
        **({"reasoning": {"effort": effort}} if effort else {}),
    )
    self.check_request_bytes(body)
    stream = await client.responses.create(**body)
    try:
      async for event in stream:
        kind = getattr(event, "type", "")
        if kind == "response.output_text.delta":
          reply.text += event.delta or ""
        elif kind in ("response.output_item.added", "response.output_item.done"):
          if getattr(getattr(event, "item", None), "type", None) == "function_call":
            reply.tool_call_seen = True
        elif kind.startswith("response.function_call_arguments."):
          reply.tool_call_seen = True
        elif kind in ("error", "response.failed"):
          raise stream_error(
              getattr(getattr(event, "response", None), "error", None) or event
          )
        elif kind in ("response.completed", "response.incomplete"):
          done = event.response
          items = [i.model_dump(exclude_none=True) for i in done.output or []]
          reply.extra = {"output_items": items}
          reply.text = "".join(
              part.get("text", "")
              for item in items
              if item.get("type") == "message"
              for part in item.get("content") or []
              if part.get("type") == "output_text"
          )
          for item in items:
            if item.get("type") == "function_call":
              reply.tool_call_seen = True
              reply.calls[len(reply.calls)] = {
                  "id": item.get("call_id") or "",
                  "name": item.get("name") or "",
                  "arguments": item.get("arguments") or "",
                  "extra": {},
                  "function_extra": {},
              }
          reply.usage = chat_usage(done.usage)
          reason = getattr(done.incomplete_details, "reason", None)
          if kind == "response.completed":
            reply.finish = "tool_calls" if reply.calls else "stop"
          else:
            reply.finish = reason if reason == "content_filter" else "length"
    finally:
      await self.close_stream(stream)

  async def record(self, reply: Reply) -> None:
    """Updates `prompt_tokens` from `reply` and reports token usage.

    Args:
      reply: Completed `Reply` from `stream()`.
    """
    if reply.usage is None:
      self.prompt_tokens = self.estimate_prompt_tokens()
      self.measured_at = None
      return
    self.prompt_tokens = usage_counts(reply.usage)[0]
    self.measured_at = len(self.messages)  # what is added after this is not in the count
    await self.report(reply)

  async def report(self, reply: Reply) -> None:
    """Reports token usage from `reply` to the evaluator session if present.

    Args:
      reply: Completed `Reply` whose `usage` should be reported.
    """
    usage = reply.usage
    if usage is None:
      return
    prompt, cached, _, out = usage_counts(usage)
    await self.session.usage(MODEL, prompt, out, cached)
