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

import re

from config import UNKNOWN_STAGE_ON

# the request was sent and nothing came back: it may have run
UNKNOWN = re.compile(
    r"unknown outcome|timed? ?out|timeout|no answer|did not respond|deadline|HTTP 504|gateway time",
    re.I,
)
# the request was sent, and what came back cannot be read or never came
UNKNOWN_STAGE = re.compile(
    r"larger than the protocol|response (?:is )?too large|too large to (?:carry|return)"
    r"|(?:unparse?able|unparseable|malformed|invalid|empty|missing) (?:json|reply|response|body)"
    r"|could not (?:parse|decode) (?:the )?(?:reply|response)|no (?:reply|response) (?:body|received)"
    r"|cancell?ed",
    re.I,
)
# a temporary failure of the connection or the server
TRANSIENT = re.compile(
    r"HTTP (?:429|5\d\d)|connection (?:reset|refused|closed|aborted|error)"
    r"|temporar|try again|unavailable|rate.?limit|broken pipe|network|\bEOF\b",
    re.I,
)
HINTS = {
    "transient": "a temporary failure; repeat it once only if it reads",
    "unknown outcome": "it may have run; look at its effect before repeating it",
}


def classify(body: str) -> str:
  """Returns `permanent`, `transient` or `unknown outcome` for an error text."""
  if UNKNOWN.search(body) or (UNKNOWN_STAGE_ON and UNKNOWN_STAGE.search(body)):
    return "unknown outcome"
  if TRANSIENT.search(body):
    return "transient"
  return "permanent"


def tag(result: str) -> str:
  """Returns `result` with its class when it is an `error: ...` text."""
  if not result.startswith("error: "):
    return result
  body = result[len("error: "):]
  kind = classify(body)
  hint = HINTS.get(kind)
  return f"error[{kind}]: {body}" + (f" ({hint})" if hint else "")
