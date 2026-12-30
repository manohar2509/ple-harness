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
import threading
import types
from typing import Any
from config import CACHE_MARK, IMAGE_MAX_SIDE, Image, NAMED_OUTPUT, OPTIONAL_NEAR, TOOL_RESULT_CHARS
try:
  from PIL import ImageOps
except ImportError:
  ImageOps = None


def clip(text: str, limit: int = TOOL_RESULT_CHARS) -> str:
  """Truncates `text` in the middle if it exceeds `limit` characters.

  Args:
    text: String to clip.
    limit: Maximum character length before truncation.

  Returns:
    The original string if within `limit`, or a middle-truncated string.
  """
  if limit <= 0:
    return ""
  if len(text) <= limit:
    return text
  head = limit * 2 // 3
  return (
      f"{text[:head]}\n[... {len(text) - limit} characters cut"
      f" ...]\n{text[-(limit - head):]}"
  )


def clip_lines(text: str, limit: int) -> tuple[str, tuple[int, int] | None]:
  """`text` without the lines in its middle that go beyond `limit` characters, and the first and last of these.

  Lines are counted by their line ends, as read_file counts them. Where one line is too long for a
  cut between lines, `clip` cuts anywhere, and no lines are named.
  """
  if len(text) <= limit:
    return text, None
  head = limit * 2 // 3
  end, start = text.rfind("\n", 0, head) + 1, text.find("\n", len(text) - (limit - head)) + 1
  if end < head // 2 or not start or len(text) - start < (limit - head) // 2:
    return clip(text, limit), None
  first, last = text.count("\n", 0, end) + 1, text.count("\n", 0, start)
  return f"{text[:end]}[... lines {first}-{last} are not shown here ...]\n{text[start:]}", (first, last)


def one_line(text: str, limit: int) -> str:
  """`text` on one line, cut at `limit` characters."""
  flat = " ".join(text[:limit * 8].split())
  return flat if len(flat) <= limit else flat[:limit - 1] + "…"


def call_words(function: dict[str, Any]) -> str:
  """A tool call in a few words: its name and its argument, or the start of its arguments."""
  arguments = str(function.get("arguments") or "")
  try:
    values = json.loads(arguments)
  except ValueError:
    values = None
  if isinstance(values, dict) and len(values) == 1 and isinstance(next(iter(values.values())), str):
    arguments = next(iter(values.values()))
  return f"{function.get('name', '?')}: {one_line(arguments, 200)}"


def unwrap(text: str) -> str:
  """`text` with its wrapped lines joined: a line break stays before a blank line, a list item, a heading or a table row."""
  return re.sub(r"(?<!\n)\n(?![ \t]*(?:\n|[-*#|>]|\d+[.)]|```))[ \t]*", " ", text or "")


def task_brief(agent: Any) -> str:
  """The task as it was given: the instruction, and the task and brief files that carry the rest of it."""
  instruction = agent.session.instruction or ""
  extra = str(getattr(agent, "brief_text", "")).strip()
  flat = lambda t: " ".join(t.split())
  return instruction + "\n" + extra if extra and flat(extra) not in flat(instruction) else instruction


def named_outputs(instruction: str) -> list[str]:
  """Returns the paths of the files `instruction` asks to be written."""
  instruction = unwrap(instruction)  # "you may write" can stand on the line above the file
  found: dict[str, None] = {}
  for match in NAMED_OUTPUT.finditer(instruction):
    path = match.group(1) or match.group(2)
    # the sentence that names the file, and in it only this file's clause, so
    # "a.csv, optionally b.csv" leaves a.csv required
    before = re.split(r"(?<=[.!?])\s+|\n", instruction[:match.start()])[-1]
    after = re.split(r"(?<=[.!?])\s+|\n", instruction[match.end():])[0]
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


_DECODING = threading.Lock()  # one picture is decoded at a time: an A0 scan takes most of a gigabyte while it is


def encode_image(data: bytes, page: int, box: list[float]) -> tuple[str, str]:
  """Crops and shrinks an image into a data URL.

  Args:
    data: The image file's bytes.
    page: Frame of a multi-page image, from 1.
    box: Region to keep, as fractions of the width and height.

  Returns:
    The data URL, and a note of the original and shown pixel sizes.
  """
  with _DECODING:
    image = Image.open(io.BytesIO(data))
    frames = getattr(image, "n_frames", 1)
    if not 1 <= page <= frames:
      raise ValueError(f"the image has {frames} page(s)")
    image.seek(page - 1)
    # a JPEG can be decoded at a fraction of its size: enough for the region that is shown
    if image.format == "JPEG":
      part = max(min(box[2] - box[0], box[3] - box[1]), 0.05)
      image.draft("RGB", (int(IMAGE_MAX_SIDE * 2 / part),) * 2)
    elif image.mode in ("RGBA", "LA", "PA") and image.width * image.height > 120_000_000:
      raise ValueError(f"the image is {image.width} x {image.height} pixels with transparency, too large to decode:"
                       " cut or shrink it with a script first")
    if ImageOps is not None:
      try:
        ImageOps.exif_transpose(image, in_place=True)
      except Exception:  # pylint: disable=broad-exception-caught
        pass
    width, height = image.size
    if box != [0.0, 0.0, 1.0, 1.0]:
      image = image.crop((
          int(box[0] * width),
          int(box[1] * height),
          max(int(box[2] * width), int(box[0] * width) + 1),
          max(int(box[3] * height), int(box[1] * height) + 1),
      ))
    if image.mode in ("I;16", "I;16L", "I;16B", "I;16S", "I", "F"):
      extrema = image.getextrema()
      if isinstance(extrema, tuple) and len(extrema) == 2:
        lo, hi = float(extrema[0]), float(extrema[1])
        if hi <= lo:
          image = Image.new("L", image.size, 0)
        elif lo >= 0.0 and hi <= 255.0:
          image = image.convert("L")
        else:
          scale = 255.0 / (hi - lo)
          # Pillow takes only a linear expression here; what lies outside 0..255 is clipped on conversion
          image = image.convert("F").point(lambda p: p * scale - lo * scale).convert("L")
      else:
        image = image.convert("L")
    elif image.mode == "P":
      image = image.convert("RGBA" if "transparency" in image.info else "RGB")
    elif image.mode not in ("RGB", "RGBA", "L", "LA"):
      image = image.convert("RGBA" if image.mode == "PA" else "RGB")
    # shrunk first: everything after this costs what the shown size costs, not what the scan's does
    image.thumbnail((IMAGE_MAX_SIDE, IMAGE_MAX_SIDE), Image.LANCZOS, reducing_gap=2.0)
    if image.mode in ("RGBA", "LA"):  # transparent areas show white
      image = image.convert("RGBA")
      white = Image.new("RGBA", image.size, "white")
      white.alpha_composite(image)
      image = white
    image = image.convert("RGB")
  out, kind = io.BytesIO(), "png"
  if image.width * image.height <= 1_500_000:
    image.save(out, "PNG", optimize=True)
  else:
    image.save(out, "PNG")
  if out.tell() > 1_000_000:  # a photo or a scan: smaller as JPEG, so that more of them stay in view
    small = io.BytesIO()
    image.save(small, "JPEG", quality=90)
    if small.tell() < out.tell():
      out, kind = small, "jpeg"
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
  parsed = json.loads(raw, parse_constant=reject, object_pairs_hook=object_pairs, strict=False)
  # Escaped unpaired surrogates are accepted by json.loads but cannot be sent
  # faithfully as UTF-8. Replacing them would change a path, ID or document.
  json.dumps(parsed, ensure_ascii=False, allow_nan=False).encode("utf-8")
  return parsed


def repair_arguments(raw: str, error: json.JSONDecodeError) -> dict[str, Any] | None:
  """Returns the arguments with stray closing brackets/braces removed, or None.

  Models sometimes append a stray `]` or `}` after a string value either at
  the very end (`"..."}` -> `"..."]}`) or right before a comma separating the
  next key (`"command": "..."], "timeout_sec": 120`). Only removes characters
  where a structural delimiter cleanly follows; any other defect is left for
  the model to resend.
  """
  text = raw
  for _ in range(3):
    pos = error.pos
    if pos >= len(text) or text[pos] not in "]}":
      return None
    tail = text[pos + 1:]
    if text[pos:].strip("]} \r\n\t") != "" and not re.match(r"^[}\]\s]*,", tail):
      return None
    text = text[:pos] + tail
    try:
      out = _json_arguments(text)
      return out if isinstance(out, dict) else None
    except json.JSONDecodeError as exc:
      error = exc
    except (ValueError, UnicodeError):
      return None
  return None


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
      fixed = repair_arguments(raw, exc)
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


def _resolve_local_ref(ref: str, root: Any) -> dict[str, Any] | None:
  """Resolves a local `#/...` JSON Pointer against `root`, or returns None."""
  if not isinstance(ref, str) or not ref.startswith("#/") or not isinstance(root, dict):
    return None
  node: Any = root
  for raw_part in ref[2:].split("/"):
    part = raw_part.replace("~1", "/").replace("~0", "~")
    if isinstance(node, dict) and part in node:
      node = node[part]
    else:
      return None
  return node if isinstance(node, dict) else None


def schema_problems(
    schema: Any,
    args: Any,
    path: str = "",
    depth: int = 0,
    root: Any = None,
    _seen: frozenset[str] = frozenset(),
) -> list[str]:
  """Returns what is wrong with `args` against a tool's input schema.

  Checks required fields, types, enums, basic bounds (`minimum`/`maximum`,
  `minItems`/`maxItems`, `pattern`), shallow `$ref`/`anyOf`/`oneOf`, and nested
  objects and array items (down to `depth` 4) with cyclic-ref protection.
  """
  if root is None:
    root = schema
  here = f"{path} " if path else ""
  if not isinstance(args, dict):
    return [f"{here}must be an object"] if path else ["the arguments must be an object"]
  if not isinstance(schema, dict):
    return []
  if "$ref" in schema and isinstance(schema["$ref"], str):
    ref = schema["$ref"]
    if ref in _seen or len(_seen) >= 8:
      return []
    target = _resolve_local_ref(ref, root)
    if target is not None:
      merged_schema = {**target, **{k: v for k, v in schema.items() if k != "$ref"}}
      return schema_problems(merged_schema, args, path, depth, root, _seen | {ref})
  props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
  prefix = f"{path}." if path else ""
  out = [f"missing required '{prefix}{k}'" for k in schema.get("required") or [] if k not in args]
  kinds = {
      "string": str, "boolean": bool, "array": list, "object": dict,
      "integer": int, "number": (int, float),
  }

  def resolve(spec: dict[str, Any], seen: frozenset[str]) -> tuple[dict[str, Any], frozenset[str], bool]:
    cur = spec
    while isinstance(cur, dict) and isinstance(cur.get("$ref"), str):
      ref = cur["$ref"]
      if ref in seen or len(seen) >= 8:
        return {}, seen, False
      target = _resolve_local_ref(ref, root)
      if target is None:
        return {}, seen, False
      seen = seen | {ref}
      cur = {**target, **{k: v for k, v in cur.items() if k != "$ref"}}
    return (cur if isinstance(cur, dict) else {}), seen, True

  def nullable(spec: dict, seen: frozenset[str] = _seen) -> bool:
    want = spec.get("type")
    if bool(spec.get("nullable")) or want == "null" or (isinstance(want, list) and "null" in want):
      return True
    for k in ("anyOf", "oneOf"):
      for s in spec.get(k) or ():
        if isinstance(s, dict):
          rs, _, ok = resolve(s, seen)
          if ok and rs.get("type") == "null":
            return True
    return False

  def fits(spec: dict, value: Any, seen: frozenset[str] = _seen) -> bool:
    want = spec.get("type")
    if want == "null":
      return value is None
    wants = [w for w in ([want] if isinstance(want, str) else want or []) if w in kinds]
    return not wants or (value is None and nullable(spec, seen)) or any(
        isinstance(value, kinds[w]) and not (w in ("integer", "number") and isinstance(value, bool))
        for w in wants
    )

  def check_value(spec: dict[str, Any], value: Any, name: str, cur_depth: int, seen: frozenset[str]) -> list[str]:
    spec, seen, resolved = resolve(spec, seen)
    if not resolved or not spec:
      return []
    errs: list[str] = []
    if not fits(spec, value, seen):
      want = spec.get("type")
      return [f"'{name}' must be {' or '.join([want] if isinstance(want, str) else want)}, not {type(value).__name__}"]
    if isinstance(spec.get("enum"), list) and value not in spec["enum"]:
      return [f"'{name}' must be one of {spec['enum'][:12]}"]
    # Shallow anyOf/oneOf check when no explicit `type` already matched
    if "type" not in spec and cur_depth < 4:
      for comb in ("anyOf", "oneOf"):
        branches = spec.get(comb)
        if isinstance(branches, list) and branches:
          valid_branches = [b for b in branches if isinstance(b, dict)]
          if valid_branches and not any(not check_value(b, value, name, cur_depth + 1, seen) for b in valid_branches):
            return [f"'{name}' does not match any allowed schema in {comb}"]
    if isinstance(value, (int, float)) and not isinstance(value, bool):
      lo, hi = spec.get("minimum"), spec.get("maximum")
      if isinstance(lo, (int, float)) and not isinstance(lo, bool) and value < lo:
        errs.append(f"'{name}' must be >= {lo}")
      if isinstance(hi, (int, float)) and not isinstance(hi, bool) and value > hi:
        errs.append(f"'{name}' must be <= {hi}")
    if isinstance(value, str) and isinstance(spec.get("pattern"), str):
      try:
        if len(value) <= 20000 and not re.search(spec["pattern"], value):
          errs.append(f"'{name}' does not match pattern {spec['pattern']!r}")
      except re.error:
        pass
    if isinstance(value, list):
      min_items, max_items = spec.get("minItems"), spec.get("maxItems")
      if isinstance(min_items, int) and not isinstance(min_items, bool) and len(value) < min_items:
        errs.append(f"'{name}' must have at least {min_items} item(s)")
      if isinstance(max_items, int) and not isinstance(max_items, bool) and len(value) > max_items:
        errs.append(f"'{name}' must have at most {max_items} item(s)")
    if cur_depth < 4 and not errs:
      if isinstance(value, dict) and (spec.get("properties") or spec.get("required") or spec.get("additionalProperties") is False):
        errs += schema_problems(spec, value, name, cur_depth + 1, root, seen)
      elif isinstance(value, list) and isinstance(spec.get("items"), dict):
        item = spec["items"]
        for n, element in enumerate(value):
          item_errs = check_value(item, element, f"{name}[{n}]", cur_depth + 1, seen)
          if item_errs:
            errs += item_errs
            break
    return errs

  for key, value in args.items():
    spec = props.get(key)
    name = f"{prefix}{key}"
    if spec is None:
      if schema.get("additionalProperties") is False:
        out.append(f"unknown argument '{name}'")
      continue
    if not isinstance(spec, dict):
      continue
    out += check_value(spec, value, name, depth, _seen)
    if len(out) >= 6:
      break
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


# A tool call a model wrote as text instead of making it, as some endpoints pass it
# through when a request allows no tool: GLM's <tool_call>name<arg_key>..., the
# <tool_call>{...}</tool_call> of Qwen and Hermes, Qwen-Coder's <function=name>,
# Kimi's <|tool_call_begin|>, DeepSeek's <｜tool▁calls▁begin｜>, gpt-oss's
# "to=functions.name", Mistral's [TOOL_CALLS], a reply that is one JSON call, or
# the harness's own marks for a past call and its result (gateway's record).
RECORD_TEXT, RECORD_CALL, RECORD_RESULT = "[wrote]", "[ran]", "[result]"
TOOL_MARKUP = re.compile(
    r"</?tool_call>|</?arg_key>|</?arg_value>|<function=[\w.\-]+>|<\|tool_calls?_"
    r"|<｜tool▁call|\bto=functions\.[\w\-]|\[TOOL_CALLS\]"
    r"|(?m:^[ \t]*(?:\[(?:wrote|ran|result)\] |\[Called tools?:))"
    r"|\A\s*\{\s*\"name\"\s*:\s*\"[\w.\-]+\"\s*,\s*\"(?:arguments|parameters)\"\s*:"
)


def drop_tool_markup(text: str) -> str:
  """`text` before the first tool call written in it as text (all of it when there is none)."""
  found = TOOL_MARKUP.search(text or "")
  return (text or "") if not found else text[:found.start()].rstrip()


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

  Merges dictionaries key-by-key, concatenates lists, and replaces scalars, though never
  by an empty one: a later part repeats a signature's field with nothing in it.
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
    out = list(old)
    for item in new:
      if item not in out:
        out.append(item)
    return out
  return old if old and new in ("", None) else new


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
        or b.get("type") and last.get("type") != b.get("type")  # a part with a signature alone may name no type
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
    kept = [b for b in message["thinking_blocks"] if unless(b)]
    if kept:
      message["thinking_blocks"] = kept
    else:
      del message["thinking_blocks"]
  fields = message.get("provider_specific_fields")
  if isinstance(fields, dict) and isinstance(
      fields.get("thinking_blocks"), list
  ):
    kept = [b for b in fields["thinking_blocks"] if unless(b)]
    if kept:
      message["provider_specific_fields"] = {**fields, "thinking_blocks": kept}
    else:
      message["provider_specific_fields"] = {
          k: v for k, v in fields.items() if k != "thinking_blocks"
      }
  return message


def marked(
    messages: list[dict[str, Any]],
    mark: bool | None = None,
    pinned: int | None = None,
) -> list[dict[str, Any]]:
  """Returns the messages a Chat Completions call sends.

  For Claude, this is a copy whose static prefix (system prompt and optional
  end of pinned intake) and newest message carry `cache_control` (up to 3 of
  Claude's 4 breakpoints), so turns read prior conversation from cache. The
  stored conversation stays untouched.

  The mark goes on the last text part of a message, never on an image part.

  Args:
    messages: The conversation so far.
    mark: Whether to mark; `None` marks for Claude only (`CACHE_MARK`).
    pinned: Optional index count of static head messages to add a breakpoint at.

  Returns:
    `messages` itself for other models, or the marked copy for Claude.
  """
  if not (CACHE_MARK if mark is None else mark) or not messages:
    return messages
  out = list(messages)
  indices = {0, len(out) - 1}
  if pinned and 1 < pinned < len(out):
    indices.add(pinned - 1)
  for i in sorted(indices):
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
      if last is not None and content[last].get("text"):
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
  out_details = getattr(usage, "output_tokens_details", None)
  ns = types.SimpleNamespace(
      prompt_tokens=usage.input_tokens or 0,
      completion_tokens=usage.output_tokens or 0,
      prompt_tokens_details=types.SimpleNamespace(
          cached_tokens=getattr(details, "cached_tokens", 0) or 0
      ),
  )
  rt = getattr(out_details, "reasoning_tokens", None)
  if rt is not None:
    ns.completion_tokens_details = types.SimpleNamespace(reasoning_tokens=rt or 0)
  return ns


def _field(obj: Any, name: str, default: Any = None) -> Any:
  if isinstance(obj, dict):
    return obj.get(name, default)
  return getattr(obj, name, default)


def usage_counts(usage: Any) -> tuple[int, int, int, int]:
  """Returns (prompt, cached, cache written, output) tokens of a reply's usage.

  Reads the cache counts from `prompt_tokens_details` and, as Claude proxies
  give them, from `cache_read_input_tokens` and `cache_creation_input_tokens`.
  Detects native Anthropic usage (`input_tokens` without `prompt_tokens`) so
  cached and written tokens are always added even when `input_tokens >= cached +
  written`. For OpenAI-shaped responses, adds them only when `prompt_tokens` is
  smaller than `cached + written`.
  """
  if usage is None:
    return 0, 0, 0, 0
  extra = _field(usage, "model_extra", None) or {}
  details = _field(usage, "prompt_tokens_details", None)
  held = _field(details, "cached_tokens", 0) if details is not None else 0
  cached = held or _field(usage, "cache_read_input_tokens", 0) or extra.get("cache_read_input_tokens", 0) or 0
  written = _field(usage, "cache_creation_input_tokens", 0) or extra.get("cache_creation_input_tokens", 0) or 0
  raw_prompt = _field(usage, "prompt_tokens", None)
  raw_input = _field(usage, "input_tokens", None)
  if raw_input is None and isinstance(extra, dict):
    raw_input = extra.get("input_tokens")
  if raw_prompt is None and raw_input is not None:
    # Native Anthropic usage: `input_tokens` always excludes cached and written tokens.
    prompt = (raw_input or 0) + cached + written
  else:
    prompt = raw_prompt or 0
    if prompt < cached + written:
      prompt += cached + written
  out = _field(usage, "completion_tokens", None)
  if out is None:
    out = _field(usage, "output_tokens", None)
  if out is None and isinstance(extra, dict):
    out = extra.get("output_tokens")
  return prompt, cached, written, out or 0
