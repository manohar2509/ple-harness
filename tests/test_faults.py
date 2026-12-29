"""Small runtime faults: refused requests, streamed parts, what an application says of a failed call, the last answer."""

from __future__ import annotations

import asyncio
import os
import re
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for name, value in (("MODEL_NAME", "stub"), ("MODEL_API_KEY", "x"), ("MODEL_BASE_URL", "http://127.0.0.1:1/v1")):
  os.environ.setdefault(name, value)

import checks
import config
from core import errors
from core.actions import is_read_only
from core.gateway import Reply, StreamBadRequest, StreamCut, stream_error
from core.util import merged, named_outputs, thinking_blocks, usage_counts
from harness import Agent
from stages.quality import announces_work
import openai
try:
  import httpx2 as httpx  # what the pinned openai package brings
except ImportError:
  import httpx  # what an older one on a developer's machine brings


def bad_request(message, status=400):
  return openai.APIStatusError(message, response=httpx.Response(status, request=httpx.Request("POST", "http://x")), body=None)


def part(index=None, call_id=None, name=None, arguments=None, **extra):
  return types.SimpleNamespace(index=index, id=call_id, model_extra=extra or None,
                               function=types.SimpleNamespace(name=name, arguments=arguments, model_extra=None))


class Session:
  instruction, workdir, final_message = "Write `output/a.csv`.", "/tmp", ""

  def __init__(self):
    self.logs = []

  async def log(self, text):
    self.logs.append(text)

  def time_left(self):
    return 3000.0

  async def usage(self, *_):
    pass

  async def write_file(self, *_, **__):
    pass


class Requests(unittest.TestCase):
  """What happens to a request that the endpoint refuses."""

  def agent(self, error):
    agent = Agent(Session())
    agent.messages = [
        {"role": "system", "content": "s"}, {"role": "user", "content": "task"},
        {"role": "user", "content": [{"type": "text", "text": "a.png"}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]},
        {"role": "assistant", "content": "seen"}]
    self.sent = []

    async def stream(messages, *_, **__):
      self.sent.append(messages)
      if len(self.sent) == 1:
        raise error
      reply = Reply()
      reply.text, reply.finish = "An answer.", "stop"
      return reply
    agent.stream = stream
    return agent

  def pictures(self, agent):
    return sum(p.get("type") == "image_url" for m in agent.messages if isinstance(m["content"], list) for p in m["content"])

  def test_a_refused_picture_of_the_reviewer_leaves_the_worker_its_own(self):
    agent = self.agent(bad_request("image input is not supported for this request"))
    out = asyncio.run(agent.side_text("review", [{"type": "text", "text": "x"}, {"type": "image_url", "image_url": {"url": "data:,"}}]))
    self.assertEqual(("", 1), (out, len(self.sent)))
    self.assertEqual(1, self.pictures(agent))
    self.assertFalse(getattr(agent, "vision_unavailable", False))

  def test_the_worker_goes_on_without_pictures_when_its_own_are_refused(self):
    agent = self.agent(bad_request("image input is not supported by this model"))
    asyncio.run(agent.complete())
    self.assertEqual((0, 2), (self.pictures(agent), len(self.sent)))
    self.assertTrue(agent.vision_unavailable)

  def test_a_body_of_too_many_bytes_loses_pictures_not_history(self):
    for error in (bad_request("Request payload size exceeds the limit: 20971520 bytes."), StreamBadRequest("request body exceeds local byte budget (3 > 2)")):
      agent = self.agent(error)
      done = []

      async def shrink():
        done.append("shrink")
        return True

      async def compact(*_, **__):
        done.append("compact")
        return True
      agent.shrink_request, agent.compact = shrink, compact
      asyncio.run(agent.complete())
      self.assertEqual(["shrink"], done)

  def test_which_errors_mean_that_the_conversation_is_too_long(self):
    for text in ("This model's maximum context length is 32768 tokens. However, you requested 40000 tokens (8000 in the messages, 32000 in the completion).",
                 "The input token count (1200000) exceeds the maximum number of tokens allowed (1048576).",
                 "prompt is too long: 210000 tokens > 200000 maximum", "Input is too long for requested model.",
                 "input length and `max_tokens` exceed context limit: 190000 + 20000 > 200000"):
      self.assertTrue(config.CONTEXT_FULL.search(text), text)
      self.assertFalse(config.OUTPUT_FULL.search(text), text)
      self.assertIsInstance(stream_error({"message": text}), StreamBadRequest)
    for text in ("This request would exceed your organization's rate limit of 30000 input tokens per minute",
                 "Quota exceeded for generate_content_input_tokens", "Resource has been exhausted: token budget exceeded",
                 "Too many tokens, please wait before trying again."):
      self.assertFalse(config.CONTEXT_FULL.search(text), text)
      self.assertIsInstance(stream_error({"message": text}), StreamCut)

  def test_a_reply_limit_that_is_too_high_shortens_the_reply_only(self):
    agent = Agent(Session())
    agent.max_output = agent.output_ceiling = 100_000

    async def compact(*_, **__):
      raise AssertionError("the history is not the trouble")
    agent.compact = compact
    self.assertTrue(asyncio.run(agent.remedy("max_tokens (100000) exceeds the maximum number of output tokens 65536")))
    self.assertLess(agent.output_ceiling, 100_000)
    agent.max_output = 100_000
    self.assertTrue(asyncio.run(agent.remedy("The maximum tokens you requested exceeds the model limit of 8192. Try again with a lower value.")))
    self.assertEqual(8192, agent.output_ceiling)

  def test_a_refused_level_of_thinking_is_recognised(self):
    for text in ("Invalid value for thinking_level: 'high'", "Thinking level is not supported for this model.",
                 "Unsupported reasoning effort", "Unknown parameter: 'reasoning.effort'", "thinkingConfig is not enabled for this model"):
      agent = Agent(Session())
      agent.effort = {"reasoning_effort": "high"}
      self.assertTrue(agent.drop_effort(text), text)
      self.assertEqual({}, agent.effort)
    agent.effort = {"reasoning_effort": "high"}
    self.assertFalse(agent.drop_effort("a message needs content"))


  def test_a_refused_level_gives_way_to_the_next_one_named(self):
    for start, text, want in (("high", "reasoning_effort 'high' is not supported; supported values are 'low' and 'medium'", "medium"),
                              ("max", "Unsupported value for reasoning_effort. Supported values are: low, medium, high", "high"),
                              ("high", "thinking_level is not supported for this model", None)):
      agent = Agent(Session())
      agent.effort = {"reasoning_effort": start}
      self.assertTrue(agent.drop_effort(text))
      self.assertEqual(want, agent.effort.get("reasoning_effort"), text)


class Streams(unittest.TestCase):
  """Replies put together from their parts."""

  def calls(self, *parts):
    reply = Reply()
    for p in parts:
      reply.add_call(p)
    return [(c["id"], c["name"], c["arguments"]) for c in reply.calls.values()]

  def test_two_calls_with_one_id_stay_two(self):
    self.assertEqual([("x", "bash", '{"command": "ls"}'), ("x", "bash", '{"command": "pwd"}')], self.calls(
        part(0, "x", "bash", '{"command": "ls"}'), part(1, "x", "bash", '{"command": '), part(1, "x", None, '"pwd"}')))

  def test_a_call_whose_parts_change_their_index_stays_one(self):
    self.assertEqual([("x", "bash", '{"command": "ls"}')], self.calls(
        part(0, "x", "bash", '{"command": '), part(1, "x", "bash", '"ls"}')))

  def test_calls_that_share_an_index_are_told_apart_by_id(self):
    self.assertEqual([("a", "bash", "{}"), ("b", "bash", '{"c": 1}')], self.calls(
        part(0, "a", "bash", "{}"), part(0, "b", "bash", '{"c"'), part(0, "b", None, ": 1}")))

  def test_an_empty_field_does_not_wipe_a_signature(self):
    first = {"google": {"thought_signature": "abc"}}
    self.assertEqual(first, merged(first, {"google": {"thought_signature": ""}}))
    self.assertEqual({"google": {"thought_signature": "new"}}, merged(first, {"google": {"thought_signature": "new"}}))
    self.assertEqual(0, merged(5, 0))

  def test_a_signature_that_comes_alone_closes_its_block(self):
    blocks = thinking_blocks([], [{"type": "thinking", "thinking": "so"}, {"signature": "abc"}, {"type": "thinking", "thinking": "next"}])
    self.assertEqual([{"type": "thinking", "thinking": "so", "signature": "abc"}, {"type": "thinking", "thinking": "next"}], blocks)

  def test_cached_tokens_are_counted_in_either_shape(self):
    for details in ({"cached_tokens": 90}, types.SimpleNamespace(cached_tokens=90)):
      usage = types.SimpleNamespace(prompt_tokens=100, completion_tokens=5, prompt_tokens_details=details, model_extra=None)
      self.assertEqual((100, 90, 0, 5), usage_counts(usage))


class Applications(unittest.TestCase):
  """What an application says of a call that failed."""

  def test_either_flag_can_say_that_a_call_failed(self):
    said = lambda body: errors.reported_failure({"structuredContent": body})
    self.assertTrue(said({"success": None, "ok": False}))
    self.assertTrue(said({"success": True, "ok": False}))
    self.assertEqual("locked", said({"error": "locked"}))
    self.assertEqual("", said({"ok": True, "error": "2 warnings"}))
    self.assertEqual("", said({"success": None, "items": []}))

  def test_a_call_that_was_turned_away_can_be_sent_again(self):
    for text in ("error: HTTP 403 Forbidden: the project is locked", "error: permission denied for project 5",
                 "error: status code: 422", "error: 404 Not Found"):
      self.assertTrue(errors.refused(text), text)
    for text in ("error: created order 55, then HTTP 404 on its second line", "error: 3 of 5 rows posted, status 422 on row 4",
                 "error: item 404 has no price", "error: the server closed the connection"):
      self.assertFalse(errors.refused(text), text)

  def test_an_identical_call_runs_again_after_a_refusal_and_waits_after_an_unknown_end(self):
    class Result(str):
      failure, is_error = "", True

    for text, runs in (("error: HTTP 403 Forbidden: the project is locked", 2), ("error: the job stopped half way", 1)):
      sent = []

      class Server:
        async def call(self, name, args):
          sent.append(name)
          return Result(text)
      agent = Agent(Session())
      tool = {"name": "update_project", "inputSchema": {}}
      for _ in range(2):
        asyncio.run(agent.run_mcp("app__update_project", tool, Server(), {"id": 5}))
      self.assertEqual(runs, len(sent), text)


  def test_a_failed_record_that_was_read_is_content(self):
    record = {"structuredContent": {"id": 5, "name": "Night run", "status": "failed", "error": "row 14 has no unit"}}
    self.assertEqual("", errors.reported_failure(record, reads=True))
    self.assertEqual("row 14 has no unit", errors.reported_failure(record))
    self.assertEqual("not found", errors.reported_failure({"structuredContent": {"error": "not found"}}, reads=True))
    self.assertTrue(errors.reported_failure({"structuredContent": {"ok": False, "id": 5, "name": "x"}}, reads=True))

  def test_a_call_whose_reply_broke_the_harness_is_not_left_pending(self):
    class Server:
      async def call(self, name, args):
        raise ValueError("unreadable reply")
    agent = Agent(Session())
    with self.assertRaises(ValueError):
      asyncio.run(agent.run_mcp("app__update_project", {"name": "update_project", "inputSchema": {}}, Server(), {"id": 5}))
    self.assertEqual(["unknown"], [a["status"] for a in agent.actions.values()])

  def test_tools_that_store_or_drop_something_do_not_only_read(self):
    for name, reads in (
        ("fetch_and_store_file", False), ("list_and_purge", False),
        ("get_attachment", True), ("list_projects", True),
        ("confirm_order", False), ("allocate_budget", False),
        ("finalize_draft", False), ("escalate_ticket", False),
        ("dismiss_alert", False), ("upsert_record", False),
        ("acknowledge_event", False), ("mkdir_folder", False),
        ("check_in", False), ("view_and_log", False),
        ("log_check_result", False), ("file_status_update", False),
        ("open_preview", False),
        ("get_file", True), ("read_log", True), ("list_comments", True),
        ("get_issue", True), ("get_record", True), ("get_link", True),
        ("list_open_tickets", True), ("nextcloud_mcp_download_file", True),
    ):
      self.assertEqual(reads, is_read_only({"name": name}), name)

  def test_action_records_args_and_scopes_retry_by_app_prefix(self):
    class Server:
      def __init__(self):
        self.calls = []
      async def call(self, name, args):
        self.calls.append(name)
        if name == "openproject_create_work_package" and len(self.calls) == 1:
          raise RuntimeError("timed out")
        return "ok"
    srv = Server()
    agent = Agent(Session())
    mut = {"name": "openproject_create_work_package", "inputSchema": {}}
    other_reader = {"name": "calendar_list_events", "inputSchema": {}}
    same_reader = {"name": "openproject_list_work_packages", "inputSchema": {}}
    with self.assertRaises(RuntimeError):
      asyncio.run(agent.run_mcp("apps__openproject_create_work_package", mut, srv, {"title": "Beam", "id": 7}))
    entry = next(iter(agent.actions.values()))
    self.assertIn("Beam", entry["args"])
    asyncio.run(agent.run_mcp("apps__calendar_list_events", other_reader, srv, {}))
    blocked = asyncio.run(agent.run_mcp(
        "apps__openproject_create_work_package", mut, srv, {"title": "Beam", "id": 7}, retry_after_observation=True
    ))
    self.assertTrue(blocked.startswith("not run:"), blocked)
    asyncio.run(agent.run_mcp("apps__openproject_list_work_packages", same_reader, srv, {}))
    retried = asyncio.run(agent.run_mcp(
        "apps__openproject_create_work_package", mut, srv, {"title": "Beam", "id": 7}, retry_after_observation=True
    ))
    self.assertEqual(retried, "ok")

  def test_ordinary_app_errors_not_misclassified_as_transport_faults(self):
    for text in ("order already cancelled", "deadline must be in the future", "slot unavailable"):
      self.assertEqual("permanent", errors.classify(text), text)
    for text in ("context deadline exceeded", "request was cancelled", "timed out"):
      self.assertEqual("unknown outcome", errors.classify(text), text)
    for text in ("HTTP 503 Service Unavailable", "temporarily unavailable", "connection reset"):
      self.assertEqual("transient", errors.classify(text), text)

  def test_taskbridge_frame_init_session_and_truncated_read_only(self):
    import taskbridge
    with self.assertRaises(taskbridge.TaskError):
      taskbridge._frame({"type": "log", "text": float("nan")})

    class FakeSession:
      def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []
        self.execs = []
        self.closed = False
      async def http(self, url, method="POST", headers=None, body=b"", timeout_sec=120):
        import json as _j
        req = _j.loads(body.decode())
        self.requests.append((req.get("method"), dict(headers or {})))
        return self.responses.pop(0)
      async def request(self, kind, **fields):
        self.execs.append((kind, fields))
        return {"ok": True, "size": 10}
      async def exec(self, command, timeout_sec=120):
        self.execs.append(("exec", command))
        return {"exit_code": 0, "output": ""}

    # notifications/initialized returning 400 does not fail initialize()
    sess = FakeSession([
        {"status": 200, "headers": {"Mcp-Session-Id": "s1"}, "body": b'{"jsonrpc":"2.0","id":1,"result":{"protocolVersion":"2025-06-18"}}'},
        {"status": 400, "headers": {}, "body": b"ignored"},
    ])
    client = taskbridge.MCPClient(sess, "http://127.0.0.1:9999/mcp")
    asyncio.run(client.initialize())
    self.assertEqual(client.headers["Mcp-Session-Id"], "s1")

    # Expired Mcp-Session-Id recovers once via re-initialize
    sess2 = FakeSession([
        {"status": 404, "headers": {}, "body": b"session not found"},
        {"status": 200, "headers": {"Mcp-Session-Id": "s2"}, "body": b'{"jsonrpc":"2.0","id":2,"result":{"protocolVersion":"2025-06-18"}}'},
        {"status": 202, "headers": {}, "body": b""},
        {"status": 200, "headers": {}, "body": b'{"jsonrpc":"2.0","id":3,"result":{"tools":[]}}'},
    ])
    client2 = taskbridge.MCPClient(sess2, "http://127.0.0.1:9999/mcp")
    client2.headers["Mcp-Session-Id"] = "old"
    out = asyncio.run(client2.rpc("tools/list", {}))
    self.assertEqual(out, {"tools": []})
    self.assertEqual(client2.headers["Mcp-Session-Id"], "s2")

    # >10 MB truncated reply on read-only tool is outcome="rejected", not "unknown"
    sess3 = FakeSession([
        {"status": 200, "headers": {}, "body": b"", "truncated": True},
    ])
    client3 = taskbridge.MCPClient(sess3, "http://127.0.0.1:9999/mcp")
    client3.catalog_tools = [{"name": "list_rows", "annotations": {"readOnlyHint": True}}]
    with self.assertRaises(taskbridge.MCPError) as ctx:
      asyncio.run(client3.call_tool("list_rows", {}))
    self.assertEqual(ctx.exception.outcome, "rejected")
    self.assertIn("paginate", str(ctx.exception))

    # Multi-chunk write_file writes to temp path then moves atomically
    s_atomic = taskbridge.Session(None, {"instruction": "x", "workdir": "/tmp"})
    recorded = []
    async def fake_req(kind, **fields):
      recorded.append((kind, fields))
      return {"ok": True, "size": 5_000_000}
    async def fake_exec(cmd, timeout_sec=120):
      recorded.append(("exec", cmd))
      return {"exit_code": 0, "output": ""}
    s_atomic.request = fake_req
    s_atomic.exec = fake_exec
    asyncio.run(s_atomic.write_file("/tmp/big.bin", b"a" * (taskbridge.WRITE_CHUNK + 10)))
    self.assertTrue(recorded[0][1]["path"].startswith("/tmp/big.bin.ple_tmp_"))
    self.assertEqual(recorded[-1][0], "exec")
    self.assertIn("mv -f", recorded[-1][1])


class Loops(unittest.TestCase):
  """A call that gives nothing new, again and again."""

  def test_the_third_time_with_nothing_new_is_told(self):
    agent = Agent(Session())
    say = lambda command, result: agent.repeat_note("bash", {"command": command}, result)
    self.assertEqual(["", ""], [say("mkdir -p x", "exit code 0") for _ in range(2)])
    self.assertIn("3 times", say("mkdir -p x", "exit code 0"))

  def test_two_calls_in_turn_are_a_loop_as_well(self):
    agent = Agent(Session())
    say = lambda command: agent.repeat_note("bash", {"command": command}, "exit code 0")
    self.assertTrue(any([say(c) for _ in range(4) for c in ("a", "b")]))

  def test_a_checker_run_after_each_change_is_not_a_loop(self):
    agent = Agent(Session())
    for n in range(6):
      self.assertEqual("", agent.repeat_note("write_file", {"path": "a.py", "content": str(n)}, "ok"))
      for command in ("limits.py", "contacts.py", "verify.py"):
        self.assertEqual("", agent.repeat_note("bash", {"command": command}, "all pass"))


class Reads(unittest.TestCase):
  """A file of more than one part."""

  def test_two_reads_at_once_do_not_mix_their_parts(self):
    files = {"/a": b"a" * 20_000_000, "/b": b"b" * 19_000_000}
    disk = {}

    class Parts(Session):
      async def read_result(self, path):
        return {"ok": True, "truncated": True, "size": len(files[path])}

      async def exec(self, command, timeout=0):
        found = re.search(r"tail -c \+(\d+) (\S+) \| head -c (\d+) > (\S+)", command)
        if found:
          start, path, step, part = int(found[1]) - 1, found[2], int(found[3]), found[4]
          disk[part] = files[path][start:start + step]
        else:
          disk.pop(command.split()[-1], None)
        await asyncio.sleep(0.001)
        return {"exit_code": 0, "output": ""}

      async def read_file(self, path):
        return disk[path]
    agent = Agent(Parts())

    async def both():
      return await asyncio.gather(agent.read_bytes("/a"), agent.read_bytes("/b"))
    self.assertEqual([files["/a"], files["/b"]], asyncio.run(both()))
    self.assertEqual({}, disk)


class Answers(unittest.TestCase):
  """Which reply is the answer, and whether it is still up to date."""

  def test_a_reply_that_announces_work_is_told_from_an_answer(self):
    for text in ("Next, I will write the workbook.", "The table is done. Let me now build the zip.",
                 "Findings. " * 200 + "\nI'll now create the report.", "Once the table is fixed, I'll proceed to the zip."):
      self.assertTrue(announces_work(text), text[-60:])
    for text in ("Memo issued. Once you approve, I will proceed with the purchase order.",
                 "If the owner confirms the load, I'll then update sheet 4.",
                 "I will now expect the survey on site. " + "The memo and its three tables are complete. " * 60):
      self.assertFalse(announces_work(text), text[-60:])

  def test_the_complete_answer_is_asked_for_once_per_change_when_an_addition_came_later(self):
    agent = Agent(Session())

    async def nothing(*_, **__):
      return ""
    for name in ("file_note", "limits_note", "settle_version", "improve_note", "second_look"):
      setattr(agent, name, nothing)
    agent.tool_calls_run = 4
    full = "The routed length is 392.9 m. " * 60
    agent.record_answer(full)
    self.assertEqual("", asyncio.run(agent.finish_note(full)))
    agent.record_answer("Nothing to add.")
    self.assertEqual("", asyncio.run(agent.finish_note("Nothing to add.")))  # no work since the full answer
    agent.tool_calls_run = 6
    agent.record_answer("The length is now 224.4 m.")
    self.assertEqual(config.FULL_ANSWER_NOTE, asyncio.run(agent.finish_note("The length is now 224.4 m.")))
    self.assertIn("392.9 m", agent.session.final_message)  # kept, in case no better answer comes
    new = "The routed length is 224.4 m. " * 50
    agent.record_answer(new)
    self.assertEqual("", asyncio.run(agent.finish_note(new)))
    self.assertEqual(new, agent.session.final_message)
    agent.tool_calls_run = 8
    agent.record_answer("Tidied a name.")
    self.assertEqual(config.FULL_ANSWER_NOTE, asyncio.run(agent.finish_note("Tidied a name.")))  # once per change
    self.assertEqual("", asyncio.run(agent.finish_note("Tidied a name.")))  # not twice for the same one


  def test_a_review_needs_time_not_a_share_of_a_long_budget(self):
    agent = Agent(Session())
    agent.tool_calls_run = 5
    for total, left, due in ((21600, 6000, True), (21600, 2000, False), (3600, 1200, True), (3600, 1000, False)):
      agent.time_total, agent.session.time_left = total, lambda left=left: left
      self.assertEqual(due, agent.review_due(), (total, left))


class Files(unittest.TestCase):
  """Rules on delivered files."""

  def test_a_file_in_an_outputs_folder_is_a_deliverable(self):
    self.assertEqual(["outputs/report.md"], named_outputs("Write `outputs/report.md`."))

  def test_what_the_task_says_of_formulas(self):
    for text in ("Fill the workbook. No formula may return #REF! or #N/A. Totals must be formulas.",
                 "Do not paste values instead of formulas in the xlsx.", "Do not overwrite the existing formulas in the template.",
                 "Use formulas in the total column, without formula errors."):
      self.assertEqual("wanted", checks.formula_rule(text), text)
    for text in ("Write numbers, not formulas, in each cell.", "Provide values instead of formulas.", "No formulas may be used in the sheet.",
                 "Write the workbook.", "The workbook must have no formula errors."):
      self.assertEqual("", checks.formula_rule(text), text)


if __name__ == "__main__":
  unittest.main()
