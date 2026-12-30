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
from typing import Any, Callable
from config import BODY_FULL, CACHE_MARK, CALL_FIELDS, CLOSING_TOKENS, CONTEXT_FULL, CONTEXT_MARGIN, DELTA_FIELDS, EFFORT_ORDER, FUNCTION_FIELDS, MAX_OUTPUT_TOKENS, MAX_RETRIES, MIN_OUTPUT, MODEL, OUTPUT_FULL, PROMPT_RE, RESPONSES_ONLY, SIDE_EFFORT, RETRY_WAITS, UNSUPPORTED, WINDOW_RE, client
# the largest request body sent, a local resource ceiling (HTTP 413 recovery handles tighter ones)
REQUEST_BYTES = 16 * 1024 * 1024
from core.util import RECORD_CALL, RECORD_RESULT, RECORD_TEXT, TOOL_MARKUP, chat_usage, drop_thinking, extra_fields, marked, merged, response_input, signed, usage_counts, visible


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
      if (key is not None and index is not None and index not in self._by_index
          and name and self._another_call(self.calls[key], name)):
        key = None  # an endpoint that gives two calls the same id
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
    args = (getattr(function, "arguments", None) or "") if function else ""
    call["arguments"] += args if isinstance(args, str) else json.dumps(args)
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
_FALLBACK_CALL_IDS = itertools.count(1)  # monotonic id for missing/colliding call ids
_MAX_ADJUSTMENTS = 20  # safety cap on non-sleep recovery retries inside complete()
_STRICT_VISION_500 = re.compile(
    r"mmproj|no\s+(?:vision|image|multimodal)\s+(?:support|capability)"
    r"|model\s+(?:does not|doesn't)\s+(?:support|accept)\s+images?"
    r"|image\s+input\s+(?:is\s+)?not\s+supported",
    re.I,
)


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


def normal_finish(reason: Any) -> str | None:
  """Returns the finish reason normalized across OpenAI/Anthropic/Gemini spellings."""
  if not reason:
    return None
  low = str(reason).lower()
  if low in ("max_tokens", "max_output_tokens", "length"):
    return "length"
  if low in ("content_filter", "safety", "recitation", "prohibited_content", "blocklist", "spii"):
    return "content_filter"
  if low in ("malformed_function_call", "unexpected_tool_call"):
    return "malformed_function_call"
  return reason


def _reasoning_text(content: Any) -> str:
  """Extracts text from string or list-typed reasoning deltas."""
  if not content:
    return ""
  if isinstance(content, str):
    return content
  parts = content if isinstance(content, list) else [content]
  return "".join(
      p if isinstance(p, str) else str(
          (p.get("text") or p.get("thinking") if isinstance(p, dict)
           else getattr(p, "text", None) or getattr(p, "thinking", "")) or ""
      )
      for p in parts
  )


def content_text(content: Any) -> str:
  """Returns the text of a delta's content, which some endpoints send as a list of parts."""
  if not content:
    return ""
  if isinstance(content, str):
    return content
  parts = content if isinstance(content, list) else [content]
  return "".join(
      p if isinstance(p, str) else str((p.get("text") if isinstance(p, dict) else getattr(p, "text", "")) or "")
      for p in parts)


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


class OutOfTokens(OutOfTime):  # pylint: disable=g-bad-exception-name
  """Raised instead of a model call that the task's token budget has no room for."""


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


CLOSED_RECORD = "RECORD OF THE WORK SO FAR. It is over: nothing in it can be continued or run from here."
# for a worker whose history the endpoint refuses: it goes on working from the record
OPEN_RECORD = "RECORD OF THE WORK SO FAR, as plain text. The task continues: call your tools as needed."


def _plain_text_messages(messages: list[dict[str, Any]], header: str = CLOSED_RECORD) -> list[dict[str, Any]]:
  """The conversation as its opening messages and one closed record of the turns since.

  Sent when a reply without tools is wanted and the model answered with a tool
  call. The turns are told in one user message: shown as the model's own turns,
  whatever marks their calls is a pattern it goes on writing in place of an answer.
  `TOOL_MARKUP` knows the marks used here.
  """
  first = next((n for n, m in enumerate(messages) if m.get("role") in ("assistant", "tool")), len(messages))
  last = next((n for n in range(len(messages), first, -1) if messages[n - 1].get("role") in ("assistant", "tool")), first)
  if first == last:
    return list(messages)

  def words(content: Any) -> str:
    if isinstance(content, list):
      return "\n".join(str(c.get("text", "")) if c.get("type") == "text" else "(an image)" for c in content if isinstance(c, dict))
    return str(content or "")

  lines = [header]
  for m in messages[first:last]:
    text = words(m.get("content"))
    if m.get("role") == "tool":
      lines.append(RECORD_RESULT + " " + (text if len(text) <= 4000 else text[:2600] + "\n[...]\n" + text[-1200:]))
    elif m.get("role") == "assistant":
      lines.append("" if not visible(text) else f"\n{RECORD_TEXT} {visible(text)}")
      for tc in m.get("tool_calls") or ():
        call = tc.get("function", {})
        lines.append(f"{RECORD_CALL} {call.get('name', '?')}: {str(call.get('arguments', ''))[:400]}")
    else:
      lines.append("(note to the worker) " + text)
  lines.append("\nEND OF THE RECORD.")
  lines += [words(m.get("content")) for m in messages[last:]]
  return list(messages[:first]) + [{"role": "user", "content": "\n".join(lines)}]


UNREADABLE = "unreadable stream event"
UNREADABLE_MOST = 3  # an event that fails this often in a row will go on failing
LADDER_PAUSE = 3.0  # before an unknown refusal is put down to the request itself


async def readable(stream: Any, done: Callable[[], bool] = lambda: False):
  """The stream's events; one that cannot be read ends it as a cut stream, which is retried.

  After `done()`, the reply is whole, and what follows it is left unread.
  """
  events = stream.__aiter__()
  while True:
    try:
      event = await events.__anext__()
    except StopAsyncIteration:
      return
    except ValueError as exc:  # json.JSONDecodeError and pydantic's ValidationError
      if done():
        return
      raise StreamCut(f"{UNREADABLE}: {exc}") from exc
    except Exception as exc:  # pylint: disable=broad-exception-caught
      if not type(exc).__module__.startswith(("httpx", "httpcore")):
        raise
      raise StreamCut(f"the stream broke: {type(exc).__name__}: {exc}") from exc
    yield event


HISTORY_MOVES = 3  # how often a refusal that comes back moves the plain record on


class Gateway:
  """Calls the model: streaming, retries and fixes for endpoint refusals."""

  history_moves = 0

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
      fallbacks: bool = True,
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
      OutOfTokens: If the call would take what the token budget keeps for the
        closing summary, or in a checker for its worker's repairs.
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
      if tool_choice != "none" and not getattr(self, "closing", False):
        await self.compact()
      elif (room := self.room()) is not None and room < CLOSING_TOKENS:
        await self.compact(mechanical_only=True)
    active_messages = self.messages if messages is None else messages
    # A side request with no turns of the worker in it shares no cached prompt with the
    # main conversation: tools beside it would only cost tokens and invite a call.
    apart = messages is not None and not any(m.get("role") in ("assistant", "tool") for m in messages)
    no_tools = plain_fallback = tool_choice == "none" and messages is not None and apart
    plain_nudge = False
    refused = 0  # tool calls that came back for the record, which allows none
    adjustments = 0  # safety cap across all non-sleep continue paths
    unreadable = 0  # stream events in a row that could not be read
    while True:
      # Recovery can replace self.messages with a compacted conversation.
      # Rebind each retry instead of resending the superseded list. Explicit
      # side requests keep their own source, and a plain-text fallback must be
      # regenerated from that current source without restoring tool fields.
      source_messages = self.messages if messages is None else messages
      if plain_fallback:
        active_messages = _plain_text_messages(source_messages)
      elif getattr(self, "flat_history", False):
        # the turns up to the refusal as a record; what came after it goes whole
        mark = getattr(self, "flat_mark", None)
        end = next((n + 1 for n, m in enumerate(source_messages) if m is mark), len(source_messages))
        active_messages = _plain_text_messages(source_messages[:end], OPEN_RECORD) + source_messages[end:]
      else:
        active_messages = source_messages
      if plain_nudge:
        active_messages = active_messages + [{
            "role": "user",
            "content": (
                "Your previous reply produced no visible text. Reply directly in"
                " plain text now with the complete answer; do not call tools"
                " or spend output tokens on reasoning alone."
            ),
        }]
      call_effort = (SIDE_EFFORT or effort) if plain_nudge else effort
      started = time.monotonic()
      self.check_tokens(messages)
      try:
        reply = await self.stream(
            active_messages,
            tool_choice,
            reserve,
            head,
            call_effort,
            no_tools=no_tools,
        )
        if reply.finish is None:
          raise StreamCut("the stream ended without a finish reason")
        self.count_tokens(messages, reply.usage)
        # Bedrock / OpenAI-compat backends sometimes ignore tool_choice="none"
        # and emit tool_calls with empty text when `tools` remain attached; some
        # models (GLM) write the call as text instead, which is no answer either.
        text_call = tool_choice == "none" and not reply.calls and bool(TOOL_MARKUP.search(visible(reply.text)))
        if fallbacks and tool_choice == "none" and (reply.calls or text_call or (reply.finish == "tool_calls" and not visible(reply.text))):
          refused += plain_fallback
          if refused < 2:  # the conversation once, then the record twice
            await self.report(reply)
            await self.log_call(reply, time.monotonic() - started, messages is not None)
            if text_call:
              await self.session.log("the reply was a tool call written as text; asking again for plain text")
            # Retry this call only as a plain-text record without poisoning future side calls.
            adjustments += 1
            if adjustments > _MAX_ADJUSTMENTS:
              return reply
            no_tools = plain_fallback = True
            continue
        if (
            fallbacks and tool_choice == "none"
            and not visible(reply.text)
            and (reply.calls or reply.finish in ("stop", "length", "tool_calls", "malformed_function_call"))
            and not plain_nudge
        ):
          left_sec = self.session.time_left()
          if (left_sec is None or left_sec - reserve > 15) and adjustments < _MAX_ADJUSTMENTS:
            await self.report(reply)
            await self.log_call(reply, time.monotonic() - started, messages is not None)
            adjustments += 1
            no_tools = True
            plain_fallback = True
            plain_nudge = True
            continue
        if messages is None:
          self.worker_answered = True  # this shape of request has worked
          await self.record(reply)
        else:
          await self.report(reply)
        await self.log_call(reply, time.monotonic() - started, messages is not None)
        return reply
      except openai.APIStatusError as exc:
        # a refusal of such a request's own pictures says nothing about the worker's: its caller
        # asks again without them. On HTTP 500 only match unmistakable no-vision wording.
        may_drop_img = (
            exc.status_code in (400, 415, 422, 501)
            or (exc.status_code == 500 and bool(_STRICT_VISION_500.search(str(exc))))
        )
        if adjustments < _MAX_ADJUSTMENTS:
          if may_drop_img and not apart and self.drop_images(str(exc)):
            adjustments += 1
            continue
          if (
              (exc.status_code == 413 or exc.status_code in (400, 422) and BODY_FULL.search(str(exc)))
              and messages is None
              and await self.shrink_request()
          ):
            adjustments += 1
            continue
          if exc.status_code in (400, 422) and await self.remedy(
              str(exc), messages is not None
          ):
            adjustments += 1
            continue
          if exc.status_code in (400, 422) and tool_choice == "none" and not plain_fallback and fallbacks:
            # the endpoint refuses tools beside "none", tool turns without tools, or the size
            adjustments += 1
            no_tools = plain_fallback = True
            continue
          if exc.status_code in (400, 422) and messages is None and await self.ladder(str(exc)):
            adjustments += 1
            continue
        if not (exc.status_code in (408, 409, 429) or exc.status_code >= 500):
          if exc.status_code == 402:
            await self.session.log(f"model call stopped by HTTP 402 (spend/credit cap): {str(exc)[:200]}")
          raise
        failure = exc
      except StreamBadRequest as exc:
        if adjustments < _MAX_ADJUSTMENTS:
          if messages is None and BODY_FULL.search(str(exc)):
            self._last_body_local = "local byte budget" in str(exc)
            if await self.shrink_request():
              adjustments += 1
              continue
          if not apart and self.drop_images(str(exc)) or await self.remedy(
              str(exc), messages is not None
          ):
            adjustments += 1
            continue
          if tool_choice == "none" and not plain_fallback:
            adjustments += 1
            no_tools = plain_fallback = True
            continue
          if messages is None and await self.ladder(str(exc)):
            adjustments += 1
            continue
        raise
      # a connection error, a timeout, or a stream that errored or ended early
      except (openai.APIError, StreamCut) as exc:
        failure = exc
        unreadable = unreadable + 1 if str(exc).startswith(UNREADABLE) else 0
        if unreadable >= UNREADABLE_MOST:
          raise StreamBadRequest(str(exc)) from exc
        if isinstance(exc, (StreamCut, openai.APITimeoutError)):
          self.count_tokens(messages)  # the endpoint had read the prompt, and reports nothing
      wait = next(waits, None)
      left = self.session.time_left()
      if wait is None:
        # with a deadline, keep trying at the longest wait while time remains
        # a side call is not worth waiting out an outage for: the worker's own calls do that
        if left is None or messages is not None:
          raise failure
        wait = RETRY_WAITS[-1]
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
    """Makes the conversation smaller after a 413 or local byte-budget rejection.

    Returns:
      True if something was dropped, so the call can be retried.
    """
    local = getattr(self, "_last_body_local", False)
    self._last_body_local = False
    await self.session.log("the request body was too large; shrinking it" if local else "the endpoint refused the request as too large (413); shrinking it")
    pictures = sum(len(p["image_url"]["url"]) for m in self.messages if isinstance(m.get("content"), list)
                   for p in m["content"] if p.get("type") == "image_url")
    if pictures and not local:
      self.image_room = max(1 << 20, pictures // 2)  # this endpoint takes less: hold fewer from here on
    seen = max(
        (n for n, m in enumerate(self.messages) if m.get("role") == "assistant"),
        default=0,
    )
    dropped = self.drop_old_images(2, end=seen)
    if dropped:
      await self.session.log(f"shrink_request: dropped {dropped} previously seen image(s)")
      return True
    if await self.compact(force=True) or await self.cut_unread():
      return True
    # Only if nothing seen or text could shrink do we drop older unread images.
    dropped_unseen = self.drop_old_images(1)
    if dropped_unseen:
      await self.session.log(f"shrink_request: dropped {dropped_unseen} unread image(s) as last resort")
      return True
    return False

  async def ladder(self, error: str) -> bool:
    """The last resort for a refusal whose wording no rule knows: the history rung can move on, the rest are taken once.

    Args:
      error: The refusal's message.

    Returns:
      True if the request changed and the call can be sent again.
    """
    if CONTEXT_FULL.search(error) or BODY_FULL.search(error):
      return False  # the size is the trouble: another shape would not help
    taken = self.__dict__.setdefault("rungs", set())
    native = [t for t in self.tools if t.get("function", {}).get("name") in getattr(self, "mcp", {})]
    turns = any(m.get("role") == "assistant" for m in self.messages)
    moved = turns and self.messages[-1] is not getattr(self, "flat_mark", None) and self.history_moves < HISTORY_MOVES
    # once a request has worked, its fields and functions are not the cause: the history goes first
    order = ("history", "native", "fields") if getattr(self, "worker_answered", False) else ("native", "fields", "history")
    step = ""
    for name in ("again", *order, "last"):
      if name == "again" and name not in taken:
        await asyncio.sleep(LADDER_PAUSE)
        step = "the same request is sent once more"
      elif name == "native" and name not in taken and native:
        self.tools = [t for t in self.tools if t not in native]
        note = "The endpoint refused the request. Every task tool remains available through mcp_find and mcp_call."
        self.mcp_note = getattr(self, "mcp_note", "") + "\n" + note
        self.messages.append({"role": "user", "content": note})
        step = "native task functions dropped; mcp_find and mcp_call reach them"
      elif name == "fields" and name not in taken and not getattr(self, "worker_answered", False):
        self.token_limit = "max_tokens"
        self.stream_options_off |= "stream_options" in error
        step = "optional request fields changed"
      elif name == "history" and moved:
        self.flat_history, self.flat_mark = True, self.messages[-1]
        self.history_moves += 1
        step = "earlier turns sent as a plain record"
      elif name == "last" and name not in taken and (self.effort or not self.stream_options_off):
        self.effort, self.stream_options_off = {}, True
        step = "reasoning effort and stream options dropped"
      if step:
        taken.add(name)
        break
    if not step:
      return False
    self.ladder_rung = getattr(self, "ladder_rung", 0) + 1
    await self.session.log(f"request refused ({error[:300]}); {step}")
    self.event("ladder", rung=self.ladder_rung, message=error[:300])
    return True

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
      if OUTPUT_FULL.search(error) and self.shrink_output(error):
        return True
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
          await self.compact(force=True, mechanical_only=getattr(self, "closing", False))
          or (not measured and self.output_limit() < sent)
          or await self.cut_unread()
      )
    return (
        self.use_responses(error)
        or self.stop_cache_marks(error)
        or self.stop_stream_options(error)
        or self.use_max_tokens(error)
        or self.drop_effort(error)
        or self.shrink_output(error, side=side)
    )

  def stop_stream_options(self, error: str) -> bool:
    """Stops sending `stream_options` once a proxy refuses `include_usage`."""
    if getattr(self, "stream_options_off", False):
      return False
    if not re.search(r"stream_options|include_usage", error, re.I) or not UNSUPPORTED.search(error):
      return False
    self.stream_options_off = True
    return True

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
    if not self.effort or not re.search(r"(?:reasoning|thinking)[ ._-]?(?:effort|level|budget|config)", error, re.I):
      return False
    # a thinking budget that does not fit the output limit asks for a larger limit, not for no thinking
    if re.search(r"(?:thinking|reasoning)[ ._-]?budget", error, re.I) and re.search(r"max[ _]?(?:completion|output)?[ _]?tokens", error, re.I):
      larger = min(MAX_OUTPUT_TOKENS, 2 * (getattr(self, "max_output", 0) or 0))
      if larger > self.output_ceiling and not getattr(self, "budget_raised", False):
        self.output_ceiling, self.budget_raised = larger, True
        return True
      level = self.effort.get("reasoning_effort")
      if level in EFFORT_ORDER and EFFORT_ORDER.index(level) > EFFORT_ORDER.index("low"):
        self.effort = {"reasoning_effort": EFFORT_ORDER[EFFORT_ORDER.index(level) - 1]}
        return True
      return False
    sent = getattr(self, "sending_effort", {}).get("reasoning_effort")
    if sent and sent != self.effort.get("reasoning_effort"):
      # only the level of a side call was refused: such calls go at the worker's own level from here on
      self.refused_efforts.add(sent)
      return True
    # An endpoint that knows reasoning but not this level (a proxy that serves GLM
    # below max, say) still gets the next level down that it names before none at all.
    level = self.effort.get("reasoning_effort")
    below = EFFORT_ORDER[EFFORT_ORDER.index("low"):EFFORT_ORDER.index(level)] if level in EFFORT_ORDER else ()
    clause = re.search(
        r"\b(?:supported|allowed|valid|accepted|available)(?:\s+values?)?(?:\s+(?:are|include))?[:\s]+([^.;\n]+)"
        r"|\b(?:one\s+of|try|use)[:\s]+([^.;\n]+)",
        error,
        re.I,
    )
    search_in = next((g for g in clause.groups() if g), "") if clause else ""
    named = [e for e in below if re.search(rf"\b{e}\b", search_in, re.I)]
    self.effort = {"reasoning_effort": named[-1]} if named else {}
    return True

  def shrink_output(self, error: str, side: bool = False) -> bool:
    """Lowers `output_ceiling` when `error` indicates a smaller output limit.

    Args:
      error: Error message string from a 400 `APIStatusError`.
      side: Whether the failing call was a side request (compares against its
        sent limit without lowering from an unrelated main limit).

    Returns:
      `True` if `output_ceiling` was reduced, else `False`.
    """
    if UNSUPPORTED.search(error):
      return False
    current_max = getattr(self, "_side_max_output", self.max_output) if side else self.max_output
    limit = re.search(r"(\d+)\s*\(exclusive\)", error)
    stated = re.search(
        r"at most (\d+)|(\d+), which is the maximum|maximum (?:allowed"
        r" )?(?:number of )?(?:output|"
        r"completion) tokens (?:is |of )?(\d+)"
        r"|maximum tokens you requested exceeds the model limit of (\d+)",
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
      new = current_max // 2
    else:
      return False
    if new >= current_max or new < MIN_OUTPUT:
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
    limit = REQUEST_BYTES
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
      no_tools: bool = False,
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
      no_tools: Omit `tools` and `tool_choice` when forcing a text-only reply.

    Returns:
      The accumulated `Reply` instance.

    Raises:
      CutOff: If the stream times out at `left - reserve`.
      asyncio.CancelledError: If the task is cancelled during streaming.
    """
    left = self.session.time_left()
    is_main = messages is self.messages
    if is_main:
      max_output = self.output_limit()
      self.max_output = max_output
      if self.context_window and self.room() < MIN_OUTPUT:
        raise StreamBadRequest("request exceeds the available context window")
    elif self.context_window:
      # A summary or notes request has its own history. Apply main calibration
      # scale when measured on a substantial prefix, without mutating self.max_output.
      est_side = self.message_tokens(messages, tools=[] if no_tools else None)
      scale = 1.0
      measured_at = getattr(self, "measured_at", None)
      if self.prompt_tokens > 0 and measured_at is not None and 0 < measured_at <= len(self.messages):
        est_measured = self.message_tokens(self.messages[:measured_at])
        if est_measured >= 500 and self.prompt_tokens > est_measured:
          scale = min(2.0, self.prompt_tokens / est_measured)
      room = self.context_window - int(est_side * scale) - CONTEXT_MARGIN
      if room < MIN_OUTPUT:
        raise StreamBadRequest("side request exceeds the available context window")
      max_output = min(self.output_ceiling, room)
      self._side_max_output = max_output
    else:
      max_output = self.output_ceiling
      self._side_max_output = max_output
    # an override only changes an effort the worker sends; none is added
    self.sending_effort = (
        {"reasoning_effort": effort} if effort and self.effort and effort not in self.refused_efforts else self.effort
    )
    reply = Reply()

    async def read():
      if self.responses:
        await self.respond(reply, messages, tool_choice, no_tools=no_tools, max_output=max_output)
        return
      pinned_val = getattr(self, "pinned", None)
      shares_pinned = (
          is_main
          or (
              bool(pinned_val)
              and pinned_val < len(messages)
              and pinned_val <= len(self.messages)
              and all(messages[i] is self.messages[i] for i in range(pinned_val))
          )
      )
      pinned = pinned_val if shares_pinned else None
      body = dict(
          model=MODEL,
          messages=marked(messages, False if self.cache_off else None, pinned=pinned),
          stream=True,
          **({} if getattr(self, "stream_options_off", False) else {"stream_options": {"include_usage": True}}),
          **self.sending_effort,
          **{self.token_limit: max_output},
      )
      if not no_tools:
        body["tools"] = self.tools
        body["tool_choice"] = tool_choice
      self.check_request_bytes(body)
      stream = await client.chat.completions.create(**body)
      try:
        async for chunk in readable(stream, lambda: reply.finish is not None):
          reply.usage = chunk.usage or reply.usage
          if not chunk.choices:
            continue
          delta = chunk.choices[0].delta
          reply.finish = normal_finish(chunk.choices[0].finish_reason) or reply.finish
          if delta is None:
            continue
          reply.text += content_text(delta.content)
          reasoning_delta = getattr(delta, "reasoning_content", None)
          if reasoning_delta is None or reasoning_delta == "":
            reasoning_delta = getattr(delta, "reasoning", None)
          if reasoning_delta:
            reply.reasoning += _reasoning_text(reasoning_delta)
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
        if partial and not tool_turn:
          # Before a tool delta arrives, prose alone cannot establish final
          # intent. An earlier answer stays whole; the cut-off reply goes to the
          # run log (taskbridge.log_interruption), not into the graded message.
          if candidate and partial != candidate:
            self.session.cut_fragment = partial
          else:
            candidate = partial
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
    ids: set[str] = set()
    for n, call in reply.calls.items():
      if not call["id"] or call["id"] in ids:  # each result names its call by this id
        new_id = f"call_{n}_{next(_FALLBACK_CALL_IDS)}"
        _, sep, sig = (call["id"] or "").partition("__thought__")
        call["id"] = f"{new_id}{sep}{sig}" if sep else new_id
      ids.add(call["id"])
      # some open models leak chat-template tokens into it
      call["name"] = call["name"].split("<|")[0].strip()
    return reply

  async def respond(
      self,
      reply: Reply,
      messages: list[dict[str, Any]],
      tool_choice: str,
      no_tools: bool = False,
      max_output: int | None = None,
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
      no_tools: Omit `tools` and `tool_choice` when forcing a text-only reply.
      max_output: Per-call output token cap (defaults to `self.max_output`).

    Raises:
      StreamCut: If the stream reports a transient error.
      StreamBadRequest: If the stream reports a non-retryable bad request.
    """
    effort = self.sending_effort.get("reasoning_effort")
    body = dict(
        model=MODEL,
        input=response_input(messages),
        stream=True,
        store=False,
        include=["reasoning.encrypted_content"],
        max_output_tokens=self.max_output if max_output is None else max_output,
        **({"reasoning": {"effort": effort}} if effort else {}),
    )
    if not no_tools:
      body["tools"] = [
          {"type": "function", **t["function"], "strict": False}
          for t in self.tools
      ]
      body["tool_choice"] = tool_choice
    self.check_request_bytes(body)
    stream = await client.responses.create(**body)
    try:
      async for event in readable(stream, lambda: reply.finish is not None):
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
    prompt, cached, written, out = usage_counts(usage)
    fn = self.session.usage
    try:
      sig = inspect.signature(fn)
    except (TypeError, ValueError):
      sig = None
    if sig is not None:
      params = list(sig.parameters.values())
      for kw in ("cache_write_tokens", "cache_creation_tokens", "cache_written_tokens", "written"):
        if kw in sig.parameters:
          await fn(MODEL, prompt, out, cached, **{kw: written})
          return
      if len(params) >= 5 or any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params):
        await fn(MODEL, prompt, out, cached, written)
        return
    await fn(MODEL, prompt, out, cached)
