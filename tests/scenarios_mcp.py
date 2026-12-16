# --- MCP: connect, discovery, large catalogs, paging, overflow, commit-then-timeout.
# A fake transport stands in for the evaluator's http frame; the real MCPServer,
# MCPClient, connect_mcp and run_mcp run over it. Executed by run_scenarios.py.
import json as _j

class MCPWorld:
  """A scripted MCP server behind Session.http."""
  def __init__(self, tools, page=0, overflow=(), timeouts=(), sse=False, status=None):
    self.tools, self.page, self.overflow, self.timeouts, self.sse = tools, page, set(overflow), set(timeouts), sse
    self.status, self.calls, self.rpcs, self.committed = status or {}, [], [], []
  def reply(self, obj):
    body = _j.dumps(obj)
    if self.sse: body = f"event: message\ndata: {body}\n\n"
    return {"status": 200, "headers": {"mcp-session-id": "s1"}, "body": body.encode(), "truncated": False}
  async def http(self, url, method="POST", headers=None, body=None, timeout_sec=300):
    msg = _j.loads(body); m = msg["method"]; self.rpcs.append(m)
    if m in self.status: return {"status": self.status[m], "headers": {}, "body": b"nope", "truncated": False}
    if m == "notifications/initialized": return {"status": 202, "headers": {}, "body": b"", "truncated": False}
    if m == "initialize": return self.reply({"jsonrpc": "2.0", "id": msg["id"], "result": {"protocolVersion": "2025-06-18", "capabilities": {}}})
    if m == "tools/list":
      cur = int((msg.get("params") or {}).get("cursor") or 0)
      size = self.page or len(self.tools)
      out = {"tools": self.tools[cur:cur + size]}
      if cur + size < len(self.tools): out["nextCursor"] = str(cur + size)
      return self.reply({"jsonrpc": "2.0", "id": msg["id"], "result": out})
    if m == "tools/call":
      name = msg["params"]["name"]; self.calls.append((name, msg["params"]["arguments"]))
      if name in self.timeouts:
        self.committed.append(name); raise taskbridge.TaskError("the request timed out")
      if name in self.overflow:
        self.committed.append(name); return {"status": 200, "headers": {}, "body": b"{", "truncated": True}
      self.committed.append(name)
      return self.reply({"jsonrpc": "2.0", "id": msg["id"], "result": {"content": [{"type": "text", "text": f"{name} ok"}]}})
    return {"status": 404, "headers": {}, "body": b"", "truncated": False}

class MCPSession(Session):
  def __init__(self, world, names=("office",), **kw):
    super().__init__(**kw); self.world = world
    self.mcp_servers = [{"name": n, "url": f"http://127.0.0.1/mcp/{n}/", "transport": "streamable-http"} for n in names]
  async def http(self, *a, **k): return await self.world.http(*a, **k)

def catalog(n, wide=False):
  return [{"name": f"tool_{i}", "description": f"does thing {i}", "inputSchema": {"type": "object", "properties": {"x": {"type": "string", "description": "d" * (700 if wide else 5)}}}} for i in range(n)]

def connect(world, **kw):
  s = MCPSession(world, **kw); a = serve.Agent(s); text = asyncio.run(a.connect_mcp()); return a, s, text

# a small catalog is exposed as direct functions
w = MCPWorld(catalog(5)); a, s, text = connect(w)
names = {t["function"]["name"] for t in a.tools}
check("mcp: a small catalog is direct with broker fallback", {"office__tool_0", "mcp_find", "mcp_call"} <= names and len(a.mcp) == 5, str(sorted(names))[:80])
check("mcp: the handshake ran in order", w.rpcs[:3] == ["initialize", "notifications/initialized", "tools/list"], str(w.rpcs))
# a large catalog goes behind find/call, and the prompt names the tools
w = MCPWorld(catalog(60, wide=True)); a, s, text = connect(w)
names = {t["function"]["name"] for t in a.tools}
check("mcp: a large catalog is deferred to mcp_find and mcp_call", {"mcp_find", "mcp_call"} <= names and "office__tool_0" not in names and len(a.mcp) == 60)
check("mcp: the prompt lists the tool names by server", "office__tool_59" in text and "office:" in text)
# pagination
w = MCPWorld(catalog(23), page=5); a, s, text = connect(w)
check("mcp: every page of tools/list is fetched", len(a.mcp) == 23 and w.rpcs.count("tools/list") == 5, f"{len(a.mcp)} {w.rpcs.count('tools/list')}")
# SSE replies
w = MCPWorld(catalog(3), sse=True); a, s, text = connect(w)
check("mcp: server-sent-event replies are read", len(a.mcp) == 3)
# two servers, colliding names are kept apart
w1 = MCPWorld(catalog(2)); w2 = MCPWorld(catalog(2)); sess = MCPSession(w1, names=("a", "b"))
async def _http(url, *x, **k): return await (w1 if "/mcp/a/" in url else w2).http(url, *x, **k)
sess.http = _http; a = serve.Agent(sess); asyncio.run(a.connect_mcp())
check("mcp: two servers keep their own names", {"a__tool_0", "b__tool_0"} <= set(a.mcp), str(list(a.mcp)))
# a server that fails to start is skipped, the other still works
w1 = MCPWorld(catalog(2), status={"initialize": 500}); w2 = MCPWorld(catalog(2)); sess = MCPSession(w1, names=("a", "b"))
sess.http = _http; a = serve.Agent(sess); asyncio.run(a.connect_mcp())
check("mcp: a server that fails to start is skipped", set(a.mcp) == {"b__tool_0", "b__tool_1"} and any("unavailable" in l for l in sess.logs), str(list(a.mcp)))
check("mcp: no servers means no tool section", asyncio.run(serve.Agent(Session()).connect_mcp()) == "")
# discovery over the real catalog
w = MCPWorld([{"name": "set_cell", "title": "Write a cell", "description": "write a value", "inputSchema": {"type": "object", "properties": {"sheet": {"type": "string", "enum": ["Q1", "Q2"]}}}}] + catalog(60, wide=True))
a, s, text = connect(w)
r = a.find_mcp2("Q2")
check("mcp: find reaches a tool by a parameter enum over a real connection", "office__set_cell" in r.split("\n\n")[0], r[:120])
# a call goes through, with its arguments
out = asyncio.run(a.run_tool("mcp_call", {"tool": "office__tool_3", "arguments": {"x": "1"}}))
check("mcp: mcp_call reaches the server with its arguments", out == "tool_3 ok" and w.calls[-1] == ("tool_3", {"x": "1"}), out)
check("mcp: an unknown tool name is an error that points at mcp_find", "use mcp_find" in asyncio.run(a.run_tool("mcp_call", {"tool": "office__nope", "arguments": {}})))
# commit-then-timeout: the mutation is not replayed
w = MCPWorld([{"name": "send_mail", "description": "send", "inputSchema": {"type": "object", "properties": {"to": {"type": "string"}}}}], timeouts={"send_mail"})
a, s, text = connect(w)
r1 = asyncio.run(a.run_tool("office__send_mail", {"to": "a"})); r2 = asyncio.run(a.run_tool("office__send_mail", {"to": "a"}))
check("mcp: after a timeout the mutation is reported as maybe done", "unknown outcome" in r1, r1[:90])
check("mcp: the replay is held back, the server saw one call", r2.startswith("not run:") and len(w.calls) == 1, r2[:90])
# commit-then-overflow: the oversized reply is unknown, not a refusal
w = MCPWorld([{"name": "send_mail", "description": "send", "inputSchema": {"type": "object", "properties": {}}}], overflow={"send_mail"})
a, s, text = connect(w)
r1 = asyncio.run(a.run_tool("office__send_mail", {})); r2 = asyncio.run(a.run_tool("office__send_mail", {}))
check("mcp: an oversized reply is an unknown outcome", "unknown outcome" in r1 and r2.startswith("not run:") and len(w.calls) == 1, f"{r1[:90]} | {r2[:50]}")
# a read-only tool is simply run again
w = MCPWorld([{"name": "get_mail", "description": "read", "inputSchema": {"type": "object", "properties": {}}, "annotations": {"readOnlyHint": True}}], timeouts={"get_mail"})
a, s, text = connect(w)
asyncio.run(a.run_tool("office__get_mail", {})); asyncio.run(a.run_tool("office__get_mail", {}))
check("mcp: a read is run again after a timeout", len(w.calls) == 2)

# --- the reviewer reads the task's apps, and cannot change them
_mail_tools = [
  {"name": "send_mail", "description": "send", "inputSchema": {"type": "object", "properties": {"to": {"type": "string"}}}},
  {"name": "get_sent", "description": "list sent mail", "inputSchema": {"type": "object", "properties": {}}, "annotations": {"readOnlyHint": True}},
]
setg("CHECK_ROUNDS", 1); setg("CODE_CHECK_ROUNDS", 0); setg("REVIEW_MCP", True)
w = MCPWorld(_mail_tools); s = MCPSession(w, instruction="Send the report to ana@example.com.")
a, out = run(s, [call("office__send_mail", to="ana@example.com"), say("Sent."), call("office__get_sent"), say("Read back: one mail to ana. VERDICT: PASS"), say("Sent.")])
rev = [r for r in requests if r["messages"][0]["role"] == "system" and "independent engineering checker" in r["messages"][0]["content"]]
rtools = {t["function"]["name"] for t in rev[0]["tools"]} if rev else set()
check("review mcp: the reviewer is offered the read-only task tool only", "office__get_sent" in rtools and "office__send_mail" not in rtools, str(sorted(rtools)))
check("review mcp: its prompt says they only read", rev and "only those that read" in rev[0]["messages"][0]["content"])
check("review mcp: it read back through the app", ("get_sent", {}) in w.calls and w.calls.count(("send_mail", {"to": "ana@example.com"})) == 1, str(w.calls))
a = serve.Agent(MCPSession(MCPWorld(_mail_tools))); asyncio.run(a.connect_mcp()); a.reserve = 100.0
check("review mcp: a mutating tool is refused to the checker", "only reads" in asyncio.run(a.run_tool("office__send_mail", {"to": "x"})))
setg("REVIEW_MCP", False)
w = MCPWorld(_mail_tools); s = MCPSession(w, instruction="Send the report.")
a, out = run(s, [call("office__send_mail", to="a"), say("Sent."), say("looked. VERDICT: PASS"), say("Sent.")])
rev = [r for r in requests if r["messages"][0]["role"] == "system" and "independent engineering checker" in r["messages"][0]["content"]]
check("REVIEW_MCP=0: the reviewer has no task tools", rev and not any(t["function"]["name"].startswith("office__") for t in rev[0]["tools"]))
setg("REVIEW_MCP", True); setg("CHECK_ROUNDS", 0)

# --- ranked search, argument validation, a bounded catalog
def spec(name, desc="", props=None, required=(), title=""):
  return {"name": name, "title": title, "description": desc, "inputSchema": {"type": "object", "properties": props or {}, "required": list(required)}}
noise = [spec(f"misc_{i}", "this tool also mentions recipient and email and send in passing " * 3) for i in range(12)]
tools = noise + [spec("emailSend", "dispatch a message", {"recipient": {"type": "string"}, "body": {"type": "string"}}, ["recipient"], "Send an email"),
                 spec("calendar_add", "put an event on the calendar", {"when": {"type": "string"}}, ["when"])]
w = MCPWorld(tools); a, s, text = connect(w)
top = a.find_mcp2("send email to a recipient").split("\n\n")[0]
check("rank: the tool whose name, title and required parameter match comes first", "office__emailSend" in top.split("\n")[1], top[:160])
check("rank: a camelCase name is found by its words", "office__emailSend" in a.find_mcp2("email send").split("\n")[1])
check("rank: a plural query finds the singular", "office__calendar_add" in a.find_mcp2("events").split("\n")[1] or "office__calendar_add" in a.find_mcp2("events"))
setg("RANK_BM25", False)
old = a.find_mcp2("send email to a recipient").split("\n")[1]
setg("RANK_BM25", True)
check("RANK_BM25=0: the old counting is still there", old.startswith("[matches") is False and old.startswith("office__"), old[:80])
# validation before dispatch
st = [spec("set_cell", "write", {"cell": {"type": "string"}, "value": {"type": "number"}, "mode": {"type": "string", "enum": ["raw", "formula"]}, "force": {"type": "boolean"}}, ["cell", "value"])]
w = MCPWorld(st); a, s, text = connect(w)
bad = [({"cell": "A1"}, "missing required 'value'"), ({"cell": "A1", "value": "12"}, "must be number"), ({"cell": "A1", "value": True}, "must be number"),
       ({"cell": "A1", "value": 1, "mode": "weird"}, "must be one of"), ({"cell": "A1", "value": 1, "force": "yes"}, "must be boolean")]
for args, want in bad:
  r = asyncio.run(a.run_tool("office__set_cell", args)); check(f"validate: {want} is refused before sending", want in r and not w.calls, r[:120])
r = asyncio.run(a.run_tool("mcp_call", {"tool": "office__set_cell", "arguments": {"cell": "A1"}}))
check("validate: the same through mcp_call", "missing required" in r and not w.calls)
check("validate: a valid call goes through", asyncio.run(a.run_tool("office__set_cell", {"cell": "A1", "value": 3.5, "mode": "raw", "force": False})) == "set_cell ok" and len(w.calls) == 1)
check("validate: a refusal is not an unknown outcome and can be repeated", "unknown outcome" not in asyncio.run(a.run_tool("office__set_cell", {"cell": "A1"})))
setg("MCP_VALIDATE", False)
asyncio.run(a.run_tool("office__set_cell", {"cell": "A1"}))
check("MCP_VALIDATE=0: an incomplete call is sent", len(w.calls) == 2)
setg("MCP_VALIDATE", True)
# a long catalog is described by groups
big = [spec(f"{g}_{i}", f"{g} thing {i}") for g in ("docs", "sheets", "email", "cad") for i in range(60)]
w = MCPWorld(big); a, s, text = connect(w)
check("catalog: 240 tools are described as groups, not 240 names", "240 tools in 4 groups" in text and "docs_* (60" in text and len(text) < 2500 and "office__docs_59" not in text, f"{len(text)} {text[:200]}")
check("catalog: the full names are still one * away", "office__docs_59" in a.find_mcp2("*") or "more" in a.find_mcp2("*"))
setg("CATALOG_BOUNDED", False)
w = MCPWorld(big); a, s, text2 = connect(w)
check("CATALOG_BOUNDED=0: every name is listed", "office__docs_59" in text2 and len(text2) > 3500)
setg("CATALOG_BOUNDED", True)

# --- a task-tool call may not run into the final-summary reserve
w = MCPWorld(catalog(2)); s = MCPSession(w, left=100.0); a = serve.Agent(s); asyncio.run(a.connect_mcp()); a.finish_margin = 60
asyncio.run(a.run_tool("office__tool_0", {"x": "1"})); srv = a.mcp["office__tool_0"][0]
check("mcp time: the call's timeout is the time left less the reserve", srv.timeout_sec == 40, str(srv.timeout_sec))
s.left = 1000.0; asyncio.run(a.run_tool("office__tool_0", {"x": "1"}))
check("mcp time: never above the usual 300 s", srv.timeout_sec == 300, str(srv.timeout_sec))
s.left = 30.0; asyncio.run(a.run_tool("office__tool_0", {"x": "1"}))
check("mcp time: never below 5 s", srv.timeout_sec == 5, str(srv.timeout_sec))
setg("MCP_TIME_CAP", False); s.left = 100.0; asyncio.run(a.run_tool("office__tool_0", {"x": "1"}))
check("MCP_TIME_CAP=0: left as it was", srv.timeout_sec == 5)
setg("MCP_TIME_CAP", True)

# --- nested argument validation
nest = {"type": "object", "properties": {
  "rows": {"type": "array", "items": {"type": "object", "properties": {"cell": {"type": "string"}, "value": {"type": "number"}}, "required": ["cell"]}},
  "style": {"type": "object", "properties": {"bold": {"type": "boolean"}, "align": {"type": "string", "enum": ["left", "right"]}}, "required": ["bold"]},
  "tags": {"type": "array", "items": {"type": "string", "enum": ["a", "b"]}}}, "required": ["rows"]}
from core.util import schema_problems as _sp
check("nested: a valid nested call has no problems", _sp(nest, {"rows": [{"cell": "A1", "value": 2}], "style": {"bold": True}, "tags": ["a"]}) == [])
check("nested: a row missing its required field", any("missing required 'rows[1].cell'" in p for p in _sp(nest, {"rows": [{"cell": "A1"}, {"value": 1}]})), str(_sp(nest, {"rows": [{"cell": "A1"}, {"value": 1}]})))
check("nested: a wrong type inside a row", any("'rows[0].value' must be number" in p for p in _sp(nest, {"rows": [{"cell": "A1", "value": "x"}]})))
check("nested: a nested object's required field", any("missing required 'style.bold'" in p for p in _sp(nest, {"rows": [], "style": {}})))
check("nested: a nested enum", any("'style.align' must be one of" in p for p in _sp(nest, {"rows": [], "style": {"bold": True, "align": "up"}})))
check("nested: an array item enum", any("'tags[1]' must be one of" in p for p in _sp(nest, {"rows": [], "tags": ["a", "z"]})))
check("nested: an array of the wrong item type", any("'tags[0]' must be string" in p for p in _sp(nest, {"rows": [], "tags": [3]})))
setg("NESTED_VALIDATE", False)
check("NESTED_VALIDATE=0: the top level only", _sp(nest, {"rows": [{"value": "x"}]}) == [])
setg("NESTED_VALIDATE", True)
