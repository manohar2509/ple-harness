"""A request the endpoint refuses must not end a run: safe tool declarations and one fallback ladder.

Synthetic schemas and a fake endpoint. No evaluator, grader, answer key or model is used.
"""

import asyncio
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import openai

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("MODEL_NAME", "test-model")

from harness import Agent
from test_tool_broker import MemorySession
from test_gateway_budget import Session, Stream

ALLOWED = {"type", "format", "description", "nullable", "enum", "items", "properties", "required", "minItems",
           "maxItems", "minimum", "maximum", "minLength", "maxLength", "pattern", "anyOf", "default"}

HARD = {
    "$schema": "http://json-schema.org/draft-07/schema#",
    "type": "object", "additionalProperties": False,
    "$defs": {"who": {"type": "object", "properties": {"mail": {"type": "string", "format": "email"}}},
              "node": {"type": "object", "properties": {"child": {"$ref": "#/$defs/node"}}}},
    "properties": {
        "to": {"$ref": "#/$defs/who"},
        "note": {"anyOf": [{"type": "string"}, {"type": "null"}]},
        "kind": {"const": "memo"},
        "level": {"type": "integer", "enum": [1, 2], "exclusiveMinimum": 0},
        "tags": {"type": ["array", "null"]},
        "meta": {"type": "object", "description": "Free fields"},
        "either": {"oneOf": [{"type": "string"}, {"type": "integer"}]},
    },
    "required": ["to"],
}


def violations(schema, top=True, at="$"):
  out = [f"{at}: key {k}" for k in schema if k not in ALLOWED]
  if schema.get("type") == "object" and not top and not schema.get("properties"):
    out.append(f"{at}: empty object")
  if isinstance(schema.get("type"), list):
    out.append(f"{at}: type list")
  if any(not isinstance(v, str) for v in schema.get("enum", [])):
    out.append(f"{at}: enum of non-strings")
  if schema.get("type") == "null" or "anyOf" in schema and "type" in schema:
    out.append(f"{at}: type the subset does not take")
  made = {"date-time": ("string",), "int32": ("integer", "number"), "int64": ("integer", "number"),
          "float": ("integer", "number"), "double": ("integer", "number")}
  if "format" in schema and schema.get("type") not in made.get(schema["format"], ()):
    out.append(f"{at}: format that does not fit its type")
  if schema.get("type") == "array" and "items" not in schema:
    out.append(f"{at}: array without items")
  for name, sub in (schema.get("properties") or {}).items():
    out += violations(sub, False, f"{at}.{name}")
  for n, sub in enumerate(schema.get("anyOf") or []):
    out += violations(sub, False, f"{at}|{n}")
  if "items" in schema:
    out += violations(schema["items"], False, f"{at}[]")
  return out


def definition(name, schema):
  return {"name": name, "description": name, "inputSchema": schema}


def bad_request(message):
  response = __import__("httpx2").Response(400, request=__import__("httpx2").Request("POST", "http://x/v1"))
  return openai.BadRequestError(message, response=response, body=None)


class Declarations(unittest.TestCase):
  def connect(self, *tools):
    agent = Agent(MemorySession(tools))
    asyncio.run(agent.connect_mcp())
    return agent

  def test_every_declaration_is_in_the_subset_the_endpoint_takes(self):
    agent = self.connect(definition("send", HARD), definition("9lives", {"type": "object", "properties": {}}))
    for tool in agent.tools:
      function = tool["function"]
      if function["name"] in agent.mcp or function["name"] == "mcp_call":
        self.assertEqual([], violations(function["parameters"]), function["name"])
      self.assertRegex(function["name"], r"^[A-Za-z_][A-Za-z0-9_.:-]{0,63}$")

  def test_the_original_schema_still_validates_the_call(self):
    agent = self.connect(definition("send", HARD))
    name = next(n for n in agent.mcp)
    result = asyncio.run(agent.run_tool(name, {"to": {"mail": "a@b.c"}, "extra": 1}))
    self.assertIn("extra", result)
    self.assertEqual([], agent.session.calls)

  def test_the_broker_takes_arguments_as_text_or_as_an_object(self):
    schema = {"type": "object", "properties": {"id": {"type": "integer"}}}
    agent = self.connect(definition("get_item", schema))
    name = next(n for n in agent.mcp)
    broker = next(t for t in agent.tools if t["function"]["name"] == "mcp_call")
    self.assertEqual("string", broker["function"]["parameters"]["properties"]["arguments"]["type"])
    for arguments in ('{"id": 7}', {"id": 8}):
      asyncio.run(agent.run_tool("mcp_call", {"tool": name, "arguments": arguments}))
    self.assertEqual([{"id": 7}, {"id": 8}], [c["arguments"] for c in agent.session.calls])

  def test_an_object_declared_as_text_is_sent_as_an_object(self):
    agent = self.connect(definition("get_item", HARD))
    name = next(n for n in agent.mcp)
    asyncio.run(agent.run_tool(name, {"to": {}, "meta": '{"a": 1}'}))
    self.assertEqual({"a": 1}, agent.session.calls[0]["arguments"]["meta"])


class Ladder(unittest.TestCase):
  def worker(self, messages=None):
    class Logged(Session):
      async def log(self, text):
        pass
    worker = Agent(Logged())
    worker.messages = messages or [{"role": "user", "content": "worker"}]
    worker.effort = {"reasoning_effort": "high"}
    return worker

  def run_against(self, worker, accepts):
    seen = []
    async def create(**body):
      seen.append(body)
      if not accepts(body):
        raise bad_request("Request contains an invalid argument.")
      return Stream()
    with patch("core.gateway.client.chat.completions.create", create):
      return asyncio.run(worker.complete()), seen

  def test_a_400_of_unknown_wording_is_retried_without_the_optional_fields(self):
    result, seen = self.run_against(self.worker(), lambda body: "reasoning_effort" not in body)
    self.assertEqual("Done.", result.text)
    self.assertIn("max_tokens", seen[-1])
    self.assertNotIn("stream_options", seen[-1])

  def test_refused_tool_turns_are_sent_as_a_record(self):
    turns = [{"role": "user", "content": "worker"},
             {"role": "assistant", "content": "", "tool_calls": [{"id": "a", "type": "function",
                                                                  "function": {"name": "bash", "arguments": "{}"}}]},
             {"role": "tool", "tool_call_id": "a", "content": "ok"}]
    plain = lambda body: not any(m["role"] == "tool" or m.get("tool_calls") for m in body["messages"])
    result, seen = self.run_against(self.worker(turns), plain)
    self.assertEqual("Done.", result.text)
    self.assertIn("tools", seen[-1])

  def test_an_endpoint_that_refuses_everything_still_raises(self):
    with self.assertRaises(openai.BadRequestError):
      self.run_against(self.worker(), lambda body: False)


class FirstReply(unittest.TestCase):
  def run_failing(self, reported):
    with tempfile.TemporaryDirectory() as directory:
      from test_correctness import Session as Workspace
      agent = Agent(Workspace(Path(directory), "Write `output/a.txt`."))
      for name in ("preflight_task_files", "preflight_named", "scan_workspace"):
        setattr(agent, name, AsyncMock())
      agent.connect_mcp = AsyncMock(return_value="")
      agent.finish_note = AsyncMock(return_value="")
      async def complete(*args, **kwargs):
        agent.output_reported = reported
        raise openai.APIConnectionError(request=__import__("httpx2").Request("POST", "http://x/v1"))
      agent.complete = complete
      return asyncio.run(agent.run())

  def test_after_output_was_reported_the_run_ends_normally(self):
    self.assertIsInstance(self.run_failing(True), str)

  def test_with_no_output_reported_the_task_is_run_again(self):
    with self.assertRaises(openai.APIConnectionError):
      self.run_failing(False)


if __name__ == "__main__":
  unittest.main(verbosity=2)
