"""Five fake application servers over the session's http, with failure knobs. No network and no model."""

import asyncio
import json

from test_tool_broker import MemorySession

TEXT, INT = {"type": "string"}, {"type": "integer"}


def tool(name, properties=None, required=(), read=None, **extra):
  schema = {"type": "object", "properties": properties or {}, "required": list(required), **extra}
  made = {"name": name, "description": name.replace("_", " "), "inputSchema": schema}
  if read is not None:
    made["annotations"] = {"readOnlyHint": read}
  return made


EMAIL = [  # zod style
    tool("search_messages", {"query": TEXT}, read=True, additionalProperties=False),
    tool("send_message", {"to": {"type": "string", "format": "email"}, "body": TEXT,
                          "attachment": {"type": "string", "contentEncoding": "base64"}}, ["to"], additionalProperties=False)]
DOCUMENTS = [  # pydantic style
    tool("get_document", {"id": INT, "version": {"anyOf": [INT, {"type": "null"}]}}, ["id"]),
    tool("upload_document", {"owner": {"$ref": "#/$defs/Owner"}, "content": {"type": "string", "contentEncoding": "base64"}},
         **{"$defs": {"Owner": {"type": "object", "properties": {"name": TEXT}}}})]
SHEET = [
    tool("read_range", {"range": {"type": ["string", "null"]}, "kind": {"const": "values"},
                        "styles": {"type": "object", "patternProperties": {"^x": TEXT}}}),
    tool("write_range", {"range": TEXT, "rows": {"type": "array"}}, ["range"])]
CAD = [
    tool("list_models"),
    tool("render_view", {"quality": {"type": "integer", "enum": [1, 2, 3]}, "options": {"type": "object"},
                         "target": {"oneOf": [TEXT, INT]}}),
    tool("get_tree", {"node": {"$ref": "#/$defs/Node"}},
         **{"$defs": {"Node": {"type": "object", "properties": {"child": {"$ref": "#/$defs/Node"}}}}})]
APPS = "crm erp mail chat docs sheet cad bim hr plm wms qms lims".split()
VERBS = ["get", "list", "search", "find", "read", "view", "show", "describe",
         "create", "update", "delete", "send", "approve", "close", "assign", "upload"]
GATEWAY = ([tool(f"{app}_{verb}_record", {"id": INT}) for app in APPS[:7] for verb in VERBS]
           + [tool(f"{verb}_{app}_record", {"id": INT}) for app in APPS[7:] for verb in VERBS])
SERVERS = {"email": EMAIL, "documents": DOCUMENTS, "sheet": SHEET, "cad": CAD, "gateway": GATEWAY}


class Apps(MemorySession):
  resources: dict = {}

  """One task server holding `tools`. `fail[method]` lists what the next requests of that method get."""

  def __init__(self, tools, *, sse=False):
    super().__init__([])
    self.catalog, self.sse, self.fail, self.ran, self.sessions = tools, sse, {}, [], set()
    self.count = 0

  async def http(self, url, method="POST", headers=None, body=b"", timeout_sec=300):
    message = json.loads(body)
    rpc, sid = message["method"], (headers or {}).get("Mcp-Session-Id")
    self.count += 1
    queued = self.fail.get(rpc) or []
    knob = queued.pop(0) if queued else None

    def answer(status, result=None, extra=None, text=b""):
      if result is not None:
        data = json.dumps({"jsonrpc": "2.0", "id": message.get("id"), "result": result})
        text = data.encode()
        if self.sse:
          progress = json.dumps({"jsonrpc": "2.0", "method": "notifications/progress", "params": {"progress": 1}})
          text = f"event: message\ndata: {progress}\n\nevent: message\ndata: {data}\n\n".encode()
      return {"status": status, "headers": extra or {}, "body": text, "truncated": False}

    if knob == "refuse":
      return answer(503)
    if knob == "closed":
      raise OSError("connection refused")
    if knob == "slow":
      await asyncio.sleep(0.05)
    if knob == "session 400":
      self.sessions.clear()
      return answer(400, text=b"Bad Request: No valid session ID provided")
    if rpc == "initialize":
      if sid:
        return answer(400, text=b"Server already initialized")  # as the TypeScript SDK does
      sid = f"s{self.count}"
      self.sessions.add(sid)
      hello = {"protocolVersion": "2025-06-18", **({"capabilities": {"resources": {}}} if self.resources else {})}
      return answer(200, hello, {"mcp-session-id": sid})
    if sid not in self.sessions:
      return answer(404, text=b"Session not found")
    if rpc == "notifications/initialized":
      return answer(202)
    if rpc == "resources/read":
      uri = message["params"]["uri"]
      return answer(200, {"contents": [{"uri": uri, "text": self.resources.get(uri, "")}]})
    if rpc == "tools/list":
      return answer(200, {"tools": self.catalog})
    self.ran.append(message["params"]["name"])
    if knob == "run then 502":
      return answer(502, text=b"Bad Gateway")
    if knob == "image":
      return answer(200, {"content": [{"type": "image", "mimeType": "image/png", "data": "iVBORw0KGgo="}]})
    if knob == "sse error":
      text = 'event: message\ndata: {"jsonrpc":"2.0","id":%s,"error":{"code":-32000,"message":"boom"}}\n\n' % message.get("id")
      return answer(200, text=text.encode())
    return answer(200, {"content": [{"type": "text", "text": "done"}]})
