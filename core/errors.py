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

"""Classifies the text of a failed tool call so the model knows what to do next."""

from __future__ import annotations

import json
import re
from typing import Any

# the request was sent and nothing came back: it may have run
UNKNOWN = re.compile(
    r"unknown outcome|timed? ?out|timeout|no answer|did not respond"
    r"|(?:rpc |request |context |call )?deadline(?: exceeded| expired| reached)"
    r"|context deadline|HTTP 504|gateway time",
    re.I,
)
# the request was sent, and what came back cannot be read or never came
UNKNOWN_STAGE = re.compile(
    r"larger than the protocol|response (?:is )?too large|too large to (?:carry|return)"
    r"|(?:unparse?able|unparseable|malformed|invalid|empty|missing) (?:json|reply|response|body)"
    r"|could not (?:parse|decode) (?:the )?(?:reply|response)|no (?:reply|response) (?:body|received)"
    r"|(?:request|call|context|operation|task|rpc|stream) (?:was )?cancell?ed"
    r"|\bcancell?ed (?:by|after|before|while|during)\b",
    re.I,
)
# a temporary failure of the connection or the server
TRANSIENT = re.compile(
    r"HTTP (?:429|5\d\d)|connection (?:reset|refused|closed|aborted|error)"
    r"|temporar(?:ily|y (?:failure|error))|try again later"
    r"|(?:service|server|upstream|backend|endpoint|network|gateway|database|db|rpc|mcp|model|host|cluster|system|temporarily)\s+unavailable"
    r"|unavailable\s*\(?(?:503|try again|temporar)"
    r"|status(?:_code)?[\"']?\s*[:=]\s*\"?unavailable"
    r"|\A\s*(?:error:\s*)?unavailable\b"
    r"|rate.?limit|broken pipe|network (?:is )?(?:error|unreachable|down|timeout|reset)|unexpected EOF|EOF occurred",
    re.I,
)
# the call was refused before it ran: its arguments or its name do not fit
REFUSED = re.compile(
    r"validation errors? for|missing required argument|unexpected keyword argument|unknown tool|input validation error",
    re.I,
)
# the same from an application that checks who calls, or what for, before it does anything
DENIED = re.compile(
    r"\b(?:HTTP|status(?: code)?|code)[ :=\"']{0,3}(?:400|401|403|404|405|406|410|415|422)\b"
    r"|\b(?:400 bad request|401 unauthori[sz]ed|403 forbidden|404 not found|405 method not allowed|422 unprocessable)\b"
    r"|\A\W*(?:error\W+)?(?:permission denied|access denied|forbidden|unauthori[sz]ed|not (?:authori[sz]ed|permitted|allowed))\b",
    re.I,
)
# words of a compound call that got part of the way
PARTLY = re.compile(
    r"\b(?:partial(?:ly)?|created|saved|updated|added|inserted|posted|submitted|completed|succeeded|\d+ of \d+)\b", re.I)
# how an application that was asked to change something says in plain text that it did not
FAILED_TEXT = re.compile(
    r"\A\W*(?:error|failed|failure|cannot|can't|could not|couldn't|unable to|invalid|no such|not found)\b", re.I,
)
HINTS = {
    "transient": "a temporary failure; repeat it once only if it reads",
    "unknown outcome": "it may have run; look at its effect before repeating it",
}


def refused(text: str) -> bool:
  """Whether an error text says that the call was turned away before it changed anything."""
  text = text[:2000]
  return bool(REFUSED.search(text) or DENIED.search(text) and not PARTLY.search(text))


# names of files, fields and things the message is about: their words say nothing about the failure
NAMES = re.compile(r"(?<!\S)\S*[\\/]\S*|\b\w+(?:_\w+)+\b|\b[\w-]+\.[A-Za-z]{1,5}\b|[\"'][A-Z][\w ]*[\"']")


def classify(body: str) -> str:
  """Returns `permanent`, `transient` or `unknown outcome` for an error text."""
  body = NAMES.sub(" ", body[:4000])  # an application may echo a whole table: the reason is at its start
  if UNKNOWN.search(body) or UNKNOWN_STAGE.search(body):
    return "unknown outcome"
  if TRANSIENT.search(body):
    return "transient"
  return "permanent"


def tag(result: str, said: str = "") -> str:
  """Returns `result` with its class when it is an `error: ...` text.

  Args:
    result: The tool's text.
    said: The words that state the failure, when the text holds other data too.
  """
  if not result.startswith("error: "):
    return result
  body = result[len("error: "):]
  kind = classify(said or body)
  hint = HINTS.get(kind)
  # the label already says it: "error[unknown outcome]: unknown outcome: ..." says it twice
  return f"error[{kind}]: {body.removeprefix(kind + ': ')}" + (f" ({hint})" if hint else "")


def reported_failure(result: dict[str, Any], reads: bool = False) -> str:
  """What an MCP result that is not flagged as an error says about its own failure, or "".

  Many applications answer a failed call with an ordinary result whose body says
  so: `{"success": false, "error": "..."}`, or a text such as "Failed to ...".

  Args:
    result: The `tools/call` result.
    reads: Whether the tool only reads; its text is then content, not a verdict.
  """
  body = result.get("structuredContent")
  if not isinstance(body, dict):
    items = result.get("content")
    texts = [str(i.get("text", "")) for i in items if isinstance(i, dict) and i.get("type") == "text"] if isinstance(items, list) else []
    if len(texts) != 1:
      return ""
    try:
      body = json.loads(texts[0])
    except ValueError:
      body = texts[0]
  if isinstance(body, dict) and set(body) == {"result"}:
    body = body["result"]  # how FastMCP wraps a value that is not an object
  if isinstance(body, str):
    return body.strip()[:300] if not reads and len(body) <= 2000 and FAILED_TEXT.match(body) else ""
  if not isinstance(body, dict):
    return ""
  flags = [body[k] for k in ("success", "ok") if isinstance(body.get(k), bool)]
  error_envelope = set(body.keys()) <= {"error", "error_message", "errors", "message", "code", "status", "detail", "details", "type"}
  if reads and not flags and not error_envelope:
    return ""  # a record that was read, such as a job or row with an error field: its status is content
  bad = False in flags or str(body.get("status", "")).lower() in ("error", "failed", "failure")
  said = body.get("error") or body.get("error_message")
  if bad or (said and not flags):
    return str(said or body.get("errors") or body.get("message") or "the application reports no success")[:300]
  return ""
