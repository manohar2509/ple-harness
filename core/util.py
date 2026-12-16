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

"""Pure helpers for messages, images and tool arguments."""

from __future__ import annotations

import base64
import io
import json
import posixpath
import re
import types
from typing import Any
from config import ARGS_LENIENT, ARGS_REPAIR, ASK_WORDS, NESTED_VALIDATE, NULL_STRICT, OUTPUT_CLAUSES, USAGE_UNIFIED, CACHE_MARK, IMAGE_MAX_SIDE, Image, NAMED_OPTIONAL, NAMED_OUTPUT, OPTIONAL_NEAR, TOOL_RESULT_CHARS


def clip(text: str, limit: int = TOOL_RESULT_CHARS) -> str:
  """Truncates `text` in the middle if it exceeds `limit` characters.

  Args:
    text: String to clip.
    limit: Maximum character length before truncation.

  Returns:
    The original string if within `limit`, or a middle-truncated string.
  """
  if len(text) <= limit:
    return text
  head = limit * 2 // 3
  return (
      f"{text[:head]}\n[... {len(text) - limit} characters cut"
      f" ...]\n{text[-(limit - head):]}"
  )


def named_outputs(instruction: str) -> list[str]:
  """Returns the paths of the files `instruction` asks to be written."""
  found: dict[str, None] = {}
  for match in NAMED_OUTPUT.finditer(instruction):
    path = match.group(1) or match.group(2)
    if NAMED_OPTIONAL:
      # the sentence that names the file
      before = re.split(r"(?<=[.!?])\s+|\n", instruction[:match.start()])[-1]
      after = re.split(r"(?<=[.!?])\s+|\n", instruction[match.end():])[0]
      if OUTPUT_CLAUSES:
        # only the clause of this file, so "a.csv, optionally b.csv" leaves a.csv required
        before = re.split(r"[;,]|\bbut\b|\band\b(?=\s+(?:also\s+)?(?:optionally|write|save))", before)[-1]
        after = re.split(r"[;,]|\bbut\b|\band\b", after)[0]
      if OPTIONAL_NEAR.search(before + " " + match.group(0) + " " + after):
        continue
    if not re.search(r"(^|/)(input|templates?)/", path):
      found.setdefault(path, None)
  # An unqualified name can refer to one explicit path. Two explicit paths
  # with the same basename are separate required deliverables.
  explicit: dict[str, list[str]] = {}
  for path in found:
    if "/" in path:
      explicit.setdefault(posixpath.basename(path), []).append(path)
  return [path for path in found if "/" in path or len(explicit.get(path, [])) != 1]


def parse_region(region: Any) -> list[float]:
  """Returns a `[left, top, right, bottom]` region in fractions, or raises."""
  if not region:
    return [0.0, 0.0, 1.0, 1.0]
  if isinstance(region, str):
    region = json.loads(region)
  box = [float(v) for v in region]
  if len(box) != 4 or not (0 <= box[0] < box[2] <= 1 and 0 <= box[1] < box[3] <= 1):
    raise ValueError(
        "region must be [left, top, right, bottom] fractions from 0 to 1"
    )
  return box


def encode_image(data: bytes, page: int, box: list[float]) -> tuple[str, str]:
  """Crops and shrinks an image into a data URL.

  Args:
    data: The image file's bytes.
    page: Frame of a multi-page image, from 1.
    box: Region to keep, as fractions of the width and height.

  Returns:
    The data URL, and a note of the original and shown pixel sizes.
  """
  image = Image.open(io.BytesIO(data))
  frames = getattr(image, "n_frames", 1)
  if not 1 <= page <= frames:
    raise ValueError(f"the image has {frames} page(s)")
  image.seek(page - 1)
  width, height = image.size
  if box != [0.0, 0.0, 1.0, 1.0]:
    image = image.crop((
        int(box[0] * width),
        int(box[1] * height),
        max(int(box[2] * width), int(box[0] * width) + 1),
        max(int(box[3] * height), int(box[1] * height) + 1),
    ))
  if image.mode in ("RGBA", "LA", "PA", "P"):  # transparent areas show white
    image = image.convert("RGBA")
    white = Image.new("RGBA", image.size, "white")
    white.alpha_composite(image)
    image = white
  image = image.convert("RGB")
  image.thumbnail((IMAGE_MAX_SIDE, IMAGE_MAX_SIDE), Image.LANCZOS)
  out, kind = io.BytesIO(), "png"
  image.save(out, "PNG", optimize=True)
  if out.tell() > 3_500_000:  # some endpoints refuse larger images
    out, kind = io.BytesIO(), "jpeg"
    image.save(out, "JPEG", quality=85)
  encoded = base64.b64encode(out.getvalue()).decode()
  note = f"{width}x{height} px, shown as {image.width}x{image.height}"
  return f"data:image/{kind};base64,{encoded}", note


def image_parts(message: dict[str, Any]) -> list[int]:
  """Returns the positions of the images in a message's content."""
  content = message.get("content")
  if not isinstance(content, list):
    return []
  return [n for n, p in enumerate(content) if p.get("type") == "image_url"]


def _json_arguments(raw: str) -> Any:
  """Loads strict JSON without silently choosing duplicate keys or NaN values."""
  def reject(value):
    raise ValueError(f"{value} is not valid JSON")

  def object_pairs(pairs):
    out = {}
    for key, value in pairs:
      if key in out:
        raise ValueError(f"duplicate argument key {key!r}")
      out[key] = value
    return out

  # strict=False: a raw newline or tab inside a string, as some models write them, is
  # read as that character; the arguments are sent back re-encoded, so the
  # conversation stays valid JSON
  parsed = json.loads(raw, parse_constant=reject, object_pairs_hook=object_pairs, strict=not ARGS_LENIENT)
  # Escaped unpaired surrogates are accepted by json.loads but cannot be sent
  # faithfully as UTF-8. Replacing them would change a path, ID or document.
  json.dumps(parsed, ensure_ascii=False, allow_nan=False).encode("utf-8")
  return parsed


def repair_arguments(raw: str, error: json.JSONDecodeError) -> dict[str, Any] | None:
  """Returns the arguments with a stray closing bracket or brace taken out, or None.

  Some models end a call with `"]}` instead of `"}`. The text is otherwise a valid
  object, so the call the model meant is unambiguous; any other defect is left
  to the model to resend.
  """
  text = raw
  for _ in range(3):
    pos = error.pos
    if pos >= len(text) or text[pos] not in "]}" or text[pos:].strip("]} \r\n\t") != "":
      return None
    text = text[:pos] + text[pos + 1:]
    try:
      out = _json_arguments(text)
      return out if isinstance(out, dict) else None
    except json.JSONDecodeError as exc:
      error = exc
    except (ValueError, UnicodeError):
      return None
  return None


def instruction_asks(instruction: str, limit: int = 30) -> list[str]:
  """Returns the sentences of a task's instruction that ask for something.

  Args:
    instruction: The task text.
    limit: The most sentences returned.

  Returns:
    The sentences, in order, each cut to 280 characters.
  """
  asks = []
  # the output-location boilerplate that follows the task is not an ask
  instruction = re.split(r"\n#{1,6}\s*Where to put[^\n]*", instruction)[0]
  for part in re.split(r"(?<=[.?!])\s+|\n+", instruction):
    part = " ".join(part.split())
    if len(part) > 25 and ASK_WORDS.search(part):
      asks.append(part[:280])
  return asks[:limit]


def parse_arguments(call: dict[str, Any]) -> dict[str, Any] | str:
  """Parses a tool call's arguments into a dict or returns an error string.

  Rewrites `call["arguments"]` as canonical JSON (`"{}"` when invalid) because
  endpoints reject conversations containing malformed tool-call arguments.

  Args:
    call: Tool-call dictionary with an `arguments` JSON string field.

  Returns:
    The parsed arguments dictionary, or an error string for the model.
  """

  raw = call.get("arguments") or "{}"
  try:
    if not isinstance(raw, str):
      raise ValueError("the arguments field must be JSON text")
    try:
      args = _json_arguments(raw)
    except json.JSONDecodeError as exc:
      fixed = repair_arguments(raw, exc) if ARGS_REPAIR else None
      if fixed is None:
        near = raw[max(0, exc.pos - 40):exc.pos + 40]
        raise ValueError(f"{exc}; near {near!r}") from exc
      args = fixed
    if not isinstance(args, dict):
      raise ValueError("the arguments must be a JSON object")
    call["arguments"] = json.dumps(args, ensure_ascii=False, allow_nan=False)
    return args
  except (ValueError, UnicodeError) as exc:
    call["arguments"] = "{}"
    return (
        f"error: the arguments are not a valid JSON object ({exc}); send the"
        " call again"
    )


def schema_problems(schema: Any, args: Any, path: str = "", depth: int = 0) -> list[str]:
  """Returns what is wrong with `args` against a tool's input schema.

  Checks required fields, types, enums and, in nested objects and in the items of
  arrays, the same again (down to `depth` 4).
  """
  here = f"{path} " if path else ""
  if not isinstance(args, dict):
    return [f"{here}must be an object"] if path else ["the arguments must be an object"]
  if not isinstance(schema, dict):
    return []
  props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
  prefix = f"{path}." if path else ""
  out = [f"missing required '{prefix}{k}'" for k in schema.get("required") or [] if k not in args]
  kinds = {
      "string": str, "boolean": bool, "array": list, "object": dict,
      "integer": int, "number": (int, float),
  }

  def nullable(spec: dict) -> bool:
    want = spec.get('type')
    return bool(spec.get('nullable')) or want == 'null' or (isinstance(want, list) and 'null' in want) or any(
        isinstance(s, dict) and s.get('type') == 'null' for k in ('anyOf', 'oneOf') for s in spec.get(k) or [])

  def fits(spec: dict, value: Any) -> bool:
    want = spec.get("type")
    if want == "null":
      return value is None
    wants = [w for w in ([want] if isinstance(want, str) else want or []) if w in kinds]
    return not wants or (value is None and (not NULL_STRICT or nullable(spec))) or any(
        isinstance(value, kinds[w]) and not (w in ("integer", "number") and isinstance(value, bool))
        for w in wants
    )

  for key, value in args.items():
    spec = props.get(key)
    name = f"{prefix}{key}"
    if spec is None:
      if schema.get("additionalProperties") is False:
        out.append(f"unknown argument '{name}'")
      continue
    if not isinstance(spec, dict):
      continue
    if not fits(spec, value):
      want = spec.get("type")
      out.append(f"'{name}' must be {' or '.join([want] if isinstance(want, str) else want)}, not {type(value).__name__}")
    elif isinstance(spec.get("enum"), list) and value not in spec["enum"]:
      out.append(f"'{name}' must be one of {spec['enum'][:12]}")
    elif depth < 4 and NESTED_VALIDATE:
      if isinstance(value, dict) and (spec.get("properties") or spec.get("required")):
        out += schema_problems(spec, value, name, depth + 1)
      elif isinstance(value, list) and isinstance(spec.get("items"), dict):
        item = spec["items"]
        for n, element in enumerate(value):
          if not fits(item, element):
            out.append(f"'{name}[{n}]' must be {item.get('type')}, not {type(element).__name__}")
            break
          if isinstance(item.get("enum"), list) and element not in item["enum"]:
            out.append(f"'{name}[{n}]' must be one of {item['enum'][:12]}")
            break
          if isinstance(element, dict) and (item.get("properties") or item.get("required")):
            out += schema_problems(item, element, f"{name}[{n}]", depth + 1)
  return out[:6]


def unique_name(name: str, taken: Any) -> str:
  """Truncates `name` to 64 chars and appends `_2`, `_3`, ... if in `taken`.

  Args:
    name: Desired function name.
    taken: Collection or mapping of already-used function names.

  Returns:
    A unique function name of at most 64 characters.
  """
  candidate, n = name[:64], 1
  while candidate in taken:
    n += 1
    candidate = f"{name[:63 - len(str(n))]}_{n}"
  return candidate


def visible(text: str) -> str:
  """Strips `<think>...</think>` reasoning blocks from `text`.

  Args:
    text: Assistant response content string.

  Returns:
    The trimmed response text with inline `<think>` blocks removed.
  """
  return re.sub(r"<think>.*?(</think>|$)", "", text or "", flags=re.S).strip()


def extra_fields(part: Any, known: set[str]) -> dict[str, Any]:
  """Extracts non-null extra fields from a streamed SDK object `part`.

  The OpenAI SDK stores undeclared provider fields in `part.model_extra`.

  Args:
    part: Streamed Pydantic model object (delta, tool call, or function).
    known: Set of standard field names to exclude.

  Returns:
    Dictionary of extra fields not in `known` whose values are not `None`.
  """
  fields = getattr(part, "model_extra", None) or {}
  return {k: v for k, v in fields.items() if k not in known and v is not None}


def merged(old: Any, new: Any, key: str = "") -> Any:
  """Merges a single delta's extra field value `new` into `old`.

  Merges dictionaries key-by-key, concatenates lists, and replaces scalars.
  Delegates `thinking_blocks` lists to `thinking_blocks()`.

  Args:
    old: Accumulated field value so far.
    new: Incoming delta field value.
    key: Field name being merged.

  Returns:
    The merged field value.
  """
  if key == "thinking_blocks" and isinstance(new, list):
    return thinking_blocks(old if isinstance(old, list) else [], new)
  if isinstance(old, dict) and isinstance(new, dict):
    return {**old, **{k: merged(old.get(k), v, k) for k, v in new.items()}}
  if isinstance(old, list) and isinstance(new, list):
    return old + new
  return new


def thinking_blocks(
    blocks: list[dict[str, Any]], new: list[Any]
) -> list[dict[str, Any]]:
  """Accumulates streamed Claude `thinking_blocks` deltas.

  Joins consecutive deltas into the current block until a `signature` closes it;
  redacted blocks (containing `data`) arrive whole and are kept separate.

  Args:
    blocks: Existing list of accumulated thinking blocks.
    new: New list of thinking block deltas from the stream chunk.

  Returns:
    Updated list of thinking block dictionaries.
  """
  out = [dict(b) for b in blocks]
  for b in new:
    if not isinstance(b, dict):
      continue
    last = out[-1] if out else None
    if (
        last is None
        or last.get("signature")
        or last.get("data")
        or b.get("data")
        or last.get("type") != b.get("type")
    ):
      out.append(dict(b))
      continue
    last["thinking"] = (last.get("thinking") or "") + (b.get("thinking") or "")
    if b.get("signature"):
      last["signature"] = b["signature"]
  return out


def signed(block: Any) -> bool:
  """Returns whether `block` has a `signature` or redacted `data` field.

  Args:
    block: Candidate thinking block dictionary.

  Returns:
    `True` if Claude will accept `block` in a subsequent turn, else `False`.
  """
  return isinstance(block, dict) and bool(
      block.get("signature") or block.get("data")
  )


def drop_thinking(
    message: dict[str, Any], unless: Any = lambda block: False
) -> dict[str, Any]:
  """Filters `thinking_blocks` in `message`, keeping blocks matching `unless`.

  Args:
    message: Assistant message dictionary to modify in place.
    unless: Predicate `unless(block)` returning `True` for blocks to keep.

  Returns:
    The modified `message` dictionary.
  """
  if isinstance(message.get("thinking_blocks"), list):
    message["thinking_blocks"] = [
        b for b in message["thinking_blocks"] if unless(b)
    ]
  fields = message.get("provider_specific_fields")
  if isinstance(fields, dict) and isinstance(
      fields.get("thinking_blocks"), list
  ):
    message["provider_specific_fields"] = {
        **fields,
        "thinking_blocks": [b for b in fields["thinking_blocks"] if unless(b)],
    }
  return message


def marked(
    messages: list[dict[str, Any]], mark: bool | None = None
) -> list[dict[str, Any]]:
  """Returns the messages a Chat Completions call sends.

  For Claude, this is a copy whose system prompt and newest message carry
  `cache_control` (2 of Claude's 4 cache breakpoints), so every turn reads the
  conversation so far from the cache instead of paying for all of it again.
  The stored conversation stays as it is.

  The mark goes on the last text part of a message, never on an image part.

  Args:
    messages: The conversation so far.
    mark: Whether to mark; `None` marks for Claude only (`CACHE_MARK`).

  Returns:
    `messages` itself for other models, or the marked copy for Claude.
  """
  if not (CACHE_MARK if mark is None else mark):
    return messages
  out = list(messages)
  for i in {0, len(out) - 1}:
    m, content = out[i], out[i].get("content")
    if isinstance(content, str) and content:
      out[i] = {
          **m,
          "content": [{
              "type": "text",
              "text": content,
              "cache_control": {"type": "ephemeral"},
          }],
      }
    elif isinstance(content, list) and content:
      last = max(
          (j for j, p in enumerate(content) if p.get("type") == "text"),
          default=None,
      )
      if last is not None:
        marked_part = {**content[last], "cache_control": {"type": "ephemeral"}}
        out[i] = {
            **m,
            "content": content[:last] + [marked_part] + content[last + 1:],
        }
    # a message with no text takes no mark: a mark beside the content is refused
    # by some endpoints, and one refusal turns marking off for the whole run
  return out


def response_input(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
  """Converts Chat Completions messages into Responses API input items.

  Assistant turns produced by the Responses API are replayed using their saved
  output items (including encrypted reasoning). Each function call takes its id
  and name from the turn's stored tool call, and its arguments as
  `parse_arguments` rewrote them.

  Args:
    messages: Conversation messages in Chat Completions format.

  Returns:
    The `input` list for a Responses API call.
  """
  items = []
  for m in messages:
    if m["role"] == "tool":
      items.append({
          "type": "function_call_output",
          "call_id": m["tool_call_id"],
          "output": m["content"],
      })
    elif m["role"] != "assistant":
      content = m["content"]
      if isinstance(content, list):
        content = [
            {"type": "input_image", "image_url": p["image_url"]["url"]}
            if p["type"] == "image_url"
            else {"type": "input_text", "text": p["text"]}
            for p in content
        ]
      items.append({"role": m["role"], "content": content})
    elif "output_items" in m:
      calls = iter(m.get("tool_calls") or [])
      for item in m["output_items"]:
        call = None
        if item.get("type") == "function_call":
          call = next(calls, None)
        if call:
          item = {
              **item,
              "call_id": call["id"],
              "name": call["function"]["name"],
              "arguments": call["function"]["arguments"],
          }
        items.append(item)
      # a call the harness recovered from text is in no output item
      items += [
          {
              "type": "function_call",
              "call_id": c["id"],
              "name": c["function"]["name"],
              "arguments": c["function"]["arguments"],
          }
          for c in calls
      ]
    else:
      if m.get("content"):
        items.append({"role": "assistant", "content": m["content"]})
      items += [
          {
              "type": "function_call",
              "call_id": c["id"],
              "name": c["function"]["name"],
              "arguments": c["function"]["arguments"],
          }
          for c in m.get("tool_calls") or []
      ]
  return items


def chat_usage(usage: Any) -> Any:
  """Returns Responses API `usage` in the shape `record` and `report` read.

  Args:
    usage: A Responses API usage object, or None.

  Returns:
    An object with `prompt_tokens`, `completion_tokens` and
    `prompt_tokens_details.cached_tokens`, as Chat Completions reports them, or
    None.
  """
  if usage is None:
    return None
  details = getattr(usage, "input_tokens_details", None)
  return types.SimpleNamespace(
      prompt_tokens=usage.input_tokens or 0,
      completion_tokens=usage.output_tokens or 0,
      prompt_tokens_details=types.SimpleNamespace(
          cached_tokens=getattr(details, "cached_tokens", 0) or 0
      ),
  )


def usage_counts(usage: Any) -> tuple[int, int, int, int]:
  """Returns (prompt, cached, cache written, output) tokens of a reply's usage.

  Reads the cache counts from `prompt_tokens_details` and, as Claude proxies
  give them, from `cache_read_input_tokens` and `cache_creation_input_tokens`.
  A prompt count that is smaller than what was read from or written to the
  cache excludes them (as the Anthropic API does), so they are added.
  """
  if usage is None:
    return 0, 0, 0, 0
  extra = getattr(usage, "model_extra", None) or {}
  details = getattr(usage, "prompt_tokens_details", None)
  cached = getattr(details, "cached_tokens", 0) or extra.get("cache_read_input_tokens", 0) or 0
  written = extra.get("cache_creation_input_tokens", 0) or 0
  prompt = getattr(usage, "prompt_tokens", 0) or 0
  if USAGE_UNIFIED and prompt < cached + written:
    prompt += cached + written
  return prompt, cached, written, getattr(usage, "completion_tokens", 0) or 0
