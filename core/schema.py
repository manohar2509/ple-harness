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

"""A task tool's JSON schema, reduced to what every model endpoint takes as a function declaration.

Only the copy the model sees is reduced: calls are still checked against the server's own schema.
What the copy cannot express goes into the descriptions.
"""

import json
from typing import Any

MARK = "x-json-object"  # on a text field that stands for an object; never sent to the model
JSON_OBJECT = "JSON object:"  # marks a free-form object that the model is asked to send as text
KEPT = ("minItems", "maxItems", "minimum", "maximum", "minLength", "maxLength", "pattern", "default")
FORMATS = ("date-time", "int32", "int64", "float", "double")
MAX_REFS = 8


class _Recursive(Exception):
  """A schema that refers to itself cannot be written out."""


def model_schema(schema: Any, marked: bool = False) -> dict[str, Any] | None:
  """The model's copy of a schema, or None where the tool is reached through `mcp_call` only.

  `marked` keeps the private key that `json_objects` reads.
  """
  try:
    copy = _model_schema(schema)
  except Exception:  # pylint: disable=broad-exception-caught  # one server's bad schema must not hide its application
    return None
  return copy if marked or copy is None else _unmarked(copy)


def _unmarked(node: Any) -> Any:
  if isinstance(node, dict):
    return {k: _unmarked(v) for k, v in node.items() if not (k == MARK and v is True)}
  return [_unmarked(v) for v in node] if isinstance(node, list) else node


def _model_schema(schema: Any) -> dict[str, Any] | None:
  """The declaration's `parameters` for a server's inputSchema; None when it cannot be written out."""
  if not isinstance(schema, dict):
    return {"type": "object", "properties": {}}
  try:
    node = _reduce(schema, schema, 0)
  except (_Recursive, RecursionError):
    return None
  if node.get("type") != "object" or not node.get("properties"):
    return {"type": "object", "properties": {}}
  return node


def _resolve(node: dict, root: dict, refs: int) -> tuple[dict, int]:
  while isinstance(node.get("$ref"), str):
    refs += 1
    if refs > MAX_REFS:
      raise _Recursive()
    target: Any = root
    for part in node["$ref"].lstrip("#").strip("/").split("/"):
      target = target.get(part.replace("~1", "/").replace("~0", "~")) if isinstance(target, dict) else None
    rest = {k: v for k, v in node.items() if k != "$ref"}
    node = {**(target if isinstance(target, dict) else {}), **rest}
  return node, refs


def _reduce(node: Any, root: dict, refs: int) -> dict[str, Any]:
  if not isinstance(node, dict):
    return {"type": "string"}
  try:
    node, refs = _resolve(node, root, refs)
  except _Recursive:  # the tool stays native: what closes the cycle is sent as text
    return {"type": "string", "description": JSON_OBJECT, MARK: True}
  if isinstance(node.get("allOf"), list):
    merged = {k: v for k, v in node.items() if k != "allOf"}
    for part in node["allOf"]:
      if isinstance(part, dict):
        part, refs = _resolve(part, root, refs)
        properties = {**(merged.get("properties") or {}), **(part.get("properties") or {})}
        required = list(merged.get("required") or []) + list(part.get("required") or [])
        merged = {**part, **merged, **({"properties": properties} if properties else {}),
                  **({"required": required} if required else {})}
    node = merged
  out: dict[str, Any] = {}
  notes: list[str] = []
  kind = node.get("type")
  if isinstance(kind, list):
    kinds = [k for k in kind if k != "null"]
    if "null" in kind:
      out["nullable"] = True
    if len(kinds) > 1:
      out["anyOf"] = [_reduce({**({"items": node["items"]} if k == "array" and "items" in node else {}), "type": k},
                              root, refs) for k in kinds]
      kind = None
    else:
      kind = kinds[0] if kinds else "string"
  options = node.get("anyOf") or node.get("oneOf")
  if isinstance(options, list):
    real = [o for o in options if not (isinstance(o, dict) and o.get("type") == "null")]
    if len(real) < len(options):
      out["nullable"] = True
    if len(real) == 1:
      inner = _reduce(real[0], root, refs)
      texts = [node.get("description"), inner.get("description")]
      if inner.get(MARK):
        texts.reverse()  # what has to be sent comes first
      said = " ".join(filter(None, texts))
      return {**inner, **out, **({"description": said} if said else {})}
    out["anyOf"] = [_reduce(o, root, refs) for o in real]
  if "const" in node:
    value = node["const"]
    if isinstance(value, str):
      kind, out["enum"] = "string", [value]
    else:
      notes.append(f"Must be {json.dumps(value)}.")
      if isinstance(value, (int, float)) and not isinstance(value, bool):
        kind = "integer" if isinstance(value, int) else "number"
  if isinstance(node.get("enum"), list):
    if all(isinstance(v, str) for v in node["enum"]):
      kind, out["enum"] = kind or "string", node["enum"]
    else:
      notes.append("One of " + ", ".join(json.dumps(v) for v in node["enum"]) + ".")
  if kind is None and isinstance(node.get("properties"), dict):
    kind = "object"
  if node.get("format"):
    fits = ("string",) if node["format"] == "date-time" else ("integer", "number")
    if node["format"] in FORMATS and kind in fits:
      out["format"] = node["format"]
    else:
      notes.append(f"Format: {node['format']}.")
  for key in ("exclusiveMinimum", "exclusiveMaximum", "multipleOf", "uniqueItems", "examples"):
    if key in node:
      notes.append(f"{key}: {json.dumps(node[key])}.")
  out.update({k: node[k] for k in KEPT if k in node})
  if kind == "object":
    properties = node.get("properties")
    if isinstance(properties, dict) and properties:
      out["properties"] = {name: _reduce(sub, root, refs) for name, sub in properties.items()}
      required = [n for n in dict.fromkeys(node.get("required") or []) if n in properties]
      if required:
        out["required"] = required
    elif refs or node is not root:
      kind = "string"
      notes.insert(0, JSON_OBJECT)
      out[MARK] = True
  if kind == "null":
    kind, out["nullable"] = "string", True
  if kind == "array":
    items = node.get("items")
    tuple_of = node.get("prefixItems")
    if not isinstance(items, dict) and isinstance(tuple_of, list) and tuple_of and all(p == tuple_of[0] for p in tuple_of):
      items = tuple_of[0]
    out["items"] = _reduce(items, root, refs) if isinstance(items, dict) else {"type": "string"}
  if kind is None and "anyOf" not in out:
    kind = "string"
  if kind:
    out["type"] = kind
  description = node.get("description")
  if notes and notes[0] == JSON_OBJECT:
    said = " ".join([JSON_OBJECT, str(description or "")] + notes[1:]).strip()
  else:
    said = " ".join(filter(None, [str(description or "")] + notes))
  if said:
    out["description"] = said
  return out


def json_objects(declared: Any, value: Any) -> Any:
  """`value` with the objects a declaration asked for as text parsed again."""
  if not isinstance(declared, dict):
    return value
  if isinstance(value, float) and value.is_integer() and declared.get("type") == "integer":
    return int(value)
  options = declared.get("anyOf")
  if isinstance(options, list):  # "an object or a number": the object came as text, as its own branch asked
    if isinstance(value, str):
      if any(o.get("type") == "string" and not o.get(MARK) for o in options):
        return value  # a string is a value of its own here, and stays one
      marked = next((o for o in options if o.get(MARK)), None)
      return json_objects(marked, value) if marked else value
    for option in options:
      if option.get("type") == {dict: "object", list: "array"}.get(type(value)):
        return json_objects(option, value)
  if isinstance(value, str) and declared.get(MARK):
    try:
      parsed = json.loads(value, strict=False)
    except json.JSONDecodeError:
      return value
    return parsed if isinstance(parsed, dict) else value
  if isinstance(value, dict):
    properties = declared.get("properties") or {}
    return {k: json_objects(properties.get(k), v) for k, v in value.items()}
  if isinstance(value, list):
    return [json_objects(declared.get("items"), v) for v in value]
  return value
