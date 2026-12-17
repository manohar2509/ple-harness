"""Offline adversarial tests for production tool routing and MCP outcomes."""
from __future__ import annotations

import asyncio
import base64
import json
import hashlib
import os
from pathlib import Path
import re
import sys
import subprocess
import tempfile
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault('MODEL_BASE_URL', 'http://127.0.0.1:9/v1')
os.environ.setdefault('MODEL_API_KEY', 'test-no-network')
os.environ.setdefault('MODEL_NAME', 'test-model')

import taskbridge
from harness import Agent
from core.tools import MCPServer, MCP_TOOLS, VIEW_TOOL
from core.util import named_outputs, parse_arguments, schema_problems
import core.tools as tool_module


def definition(name, description='', properties=None, readonly=None):
  item = {'name': name, 'description': description,
          'inputSchema': {'type': 'object', 'properties': properties or {}}}
  if readonly is not None:
    item['annotations'] = {'readOnlyHint': readonly}
  return item


class MemorySession:
  def __init__(self, tools=(), *, instruction='do it', mode='', servers=1):
    self.instruction, self.mode = instruction, mode
    self.workdir, self.limits, self.final_message = '/app', {}, ''
    self.mcp_servers = [{'name': f'office{i}', 'url': f'http://127.0.0.1/mcp/{i}/'} for i in range(servers)]
    self.tools, self.logs, self.files, self.calls, self.rpcs = list(tools), [], {}, [], []
  def time_left(self): return 20000
  async def log(self, text): self.logs.append(text)
  async def exec(self, command, timeout_sec=120):
    return {'ok': True, 'exit_code': 0, 'output': '', 'timed_out': False}
  async def write_file(self, path, data, append=False):
    data = data.encode() if isinstance(data, str) else data
    self.files[path] = self.files.get(path, b'') + data if append else data
    return len(self.files[path])
  async def read_file(self, path): return self.files[path]
  async def http(self, url, method='POST', headers=None, body=b'', timeout_sec=300):
    request = json.loads(body)
    self.rpcs.append(request)
    rpc = request['method']
    result = {}
    if rpc == 'initialize': result = {'protocolVersion': '2025-06-18'}
    elif rpc == 'notifications/initialized':
      return {'status': 202, 'headers': {}, 'body': b'', 'truncated': False}
    elif rpc == 'tools/list':
      cursor = request.get('params', {}).get('cursor')
      if self.mode == 'cycle':
        result = {'tools': self.tools, 'nextCursor': 'repeat'}
      elif self.mode == 'partial':
        if cursor: raise taskbridge.TaskError('upstream page failed')
        result = {'tools': self.tools, 'nextCursor': 'second'}
      elif self.mode == 'duplicate':
        result = {'tools': self.tools, **({'nextCursor': 'second'} if not cursor else {})}
      else: result = {'tools': self.tools}
    elif rpc == 'tools/call':
      self.calls.append(request['params'])
      target = request['params']['name']
      if target.startswith('get_'):
        result = {'content': [{'type': 'text', 'text': 'observed absent'}]}
      elif self.mode in ('truncated', 'malformed', 'missing', 'null', 'http500', 'rpc_internal'):
        if self.mode == 'http500': return {'status': 500, 'headers': {}, 'body': b'failed', 'truncated': False}
        if self.mode == 'rpc_internal':
          reply = {'jsonrpc': '2.0', 'id': request['id'], 'error': {'code': -32603, 'message': 'failed'}}
          return {'status': 200, 'headers': {}, 'body': json.dumps(reply).encode(), 'truncated': False}
        if self.mode in ('truncated', 'malformed'):
          return {'status': 200, 'headers': {}, 'body': b'{', 'truncated': self.mode == 'truncated'}
        result = None if self.mode == 'null' else {}
      else:
        result = {'content': [{'type': 'text', 'text': 'mutation accepted'}]}
    reply = {'jsonrpc': '2.0', 'id': request.get('id'), 'result': result}
    if rpc == 'tools/call' and self.mode == 'missing' and not request['params']['name'].startswith('get_'):
      reply['id'] = 9999
    return {'status': 200, 'headers': {}, 'body': json.dumps(reply).encode(), 'truncated': False}


def connected(session):
  agent = Agent(session)
  note = asyncio.run(agent.connect_mcp())
  return agent, note


class ToolBrokerTests(unittest.TestCase):
  def test_minimum_budget_incomplete_catalog_enumeration_makes_progress(self):
    session = MemorySession([definition('get_item_' + 'x'*40, readonly=True)])
    agent, _ = connected(session)
    agent.mcp_catalog_status = ['office0: INCOMPLETE: upstream page failed']
    previous = tool_module.TOOL_RESULT_CHARS
    tool_module.TOOL_RESULT_CHARS = 1024
    try:
      page = agent.find_mcp2('*')
      self.assertIn('office0__get_item_', page)
      self.assertNotIn('cursor=0', page)
      self.assertLessEqual(len(page), 1024)
    finally:
      tool_module.TOOL_RESULT_CHARS = previous

  def test_small_catalog_direct_with_broker_fallback(self):
    agent, _ = connected(MemorySession([definition('get_item', readonly=True), definition('set_item')]))
    names = {item['function']['name'] for item in agent.tools}
    self.assertTrue({'mcp_find', 'mcp_call', 'office0__get_item', 'office0__set_item'} <= names)

  def test_native_schema_refusal_defers_once_without_losing_capabilities(self):
    agent, _ = connected(MemorySession([definition('get_item', readonly=True)]))
    self.assertFalse(agent.defer_mcp_tools('max_completion_tokens must be at most 8192'))
    self.assertTrue(agent.defer_mcp_tools("Invalid schema for function 'office0__get_item': unsupported anyOf"))
    names = {item['function']['name'] for item in agent.tools}
    self.assertNotIn('office0__get_item', names)
    self.assertTrue({'mcp_find', 'mcp_call'} <= names)
    self.assertIn('office0__get_item', agent.mcp)
    self.assertEqual(asyncio.run(agent.run_tool('mcp_call', {'tool': 'office0__get_item', 'arguments': {}})), 'observed absent')
    self.assertFalse(agent.defer_mcp_tools("Invalid schema for function 'office0__get_item'"))
    self.assertIn('remains available', agent.messages[-1]['content'])

  def test_tool_count_refusal_can_use_broker(self):
    agent, _ = connected(MemorySession([definition('get_item')]))
    self.assertTrue(agent.defer_mcp_tools("Invalid 'tools': array too long. Expected maximum length 128."))

  def test_hybrid_selects_relevant_tools_with_full_registry(self):
    tools = [definition(f'noise_{i}', 'irrelevant physical gadget') for i in range(80)]
    tools += [definition('send_email', 'send engineering report email'), definition('get_email', 'read sent engineering report email', readonly=True)]
    session = MemorySession(tools, instruction='Send the engineering report email and verify the sent email.')
    agent, note = connected(session)
    direct = [item for item in agent.tools if item['function']['name'] in agent.mcp]
    names = {item['function']['name'] for item in direct}
    self.assertTrue({'office0__send_email', 'office0__get_email'} <= names)
    self.assertLessEqual(len(direct), tool_module.MAX_DIRECT_MCP)
    self.assertLessEqual(len(json.dumps(direct)), tool_module.DIRECT_MCP_CHARS)
    self.assertEqual(len(agent.mcp), 82)
    frozen = json.dumps(agent.tools)
    agent.find_mcp2('noise')
    self.assertEqual(json.dumps(agent.tools), frozen)

  def test_one_huge_schema_does_not_hide_other_direct_tools(self):
    tools = [definition('send_email', 'send email'), definition('get_email', 'get email', readonly=True),
             definition('huge_email', 'email', {'payload': {'type': 'string', 'description': 'x' * 100000}})]
    agent, _ = connected(MemorySession(tools, instruction='send email and get email'))
    names = {item['function']['name'] for item in agent.tools}
    self.assertIn('office0__send_email', names)
    self.assertIn('office0__get_email', names)
    self.assertNotIn('office0__huge_email', names)
    self.assertIn('office0__huge_email', agent.mcp)

  def test_exact_tool_description_and_schema_recoverable_by_parts(self):
    description = 'd' * 35000 + ' critical_description_tail'
    agent, _ = connected(MemorySession([definition('set_value', description, {'x': {'type': 'string', 'description': 's' * 40000 + ' schema_tail'}})]))
    parts, offset = [], 0
    while True:
      reply = agent.find_mcp2('office0__set_value', part=offset)
      self.assertLessEqual(len(reply), tool_module.TOOL_RESULT_CHARS)
      parts.append(reply)
      match = re.search(r'part=(\d+)', reply)
      if not match: break
      self.assertGreater(int(match[1]), offset)
      offset = int(match[1])
    combined = ''.join(parts)
    self.assertIn('critical_description_tail', combined)
    self.assertIn('schema_tail', combined)

  def test_nested_parameter_and_original_name_search(self):
    name = 'prefix_' * 12 + 'rare_discriminator'
    item = definition(name, properties={'data': {'type': 'object', 'properties': {'phase_adjustment': {'type': 'string', 'enum': ['calibrated_state']}}}})
    agent, _ = connected(MemorySession([item]))
    alias = next(iter(agent.mcp))
    for query in ('rare_discriminator', 'phase_adjustment', 'calibrated_state', name):
      self.assertIn(alias, agent.find_mcp2(query))

  def test_global_enumeration_reaches_all_servers_without_clipped_names(self):
    agent = Agent(MemorySession())
    agent.mcp = {}
    for i in range(500):
      server = type('Named', (), {'name': f'service_{i}'})()
      agent.mcp[f'service_{i}__get_item'] = server, definition('get_item')
    found, cursor = set(), 0
    while True:
      reply = agent.find_mcp2('*', cursor)
      self.assertLessEqual(len(reply), tool_module.TOOL_RESULT_CHARS)
      found.update(re.findall(r'service_\d+__get_item', reply))
      match = re.search(r'cursor=(\d+)', reply)
      if not match: break
      self.assertGreater(int(match[1]), cursor)
      cursor = int(match[1])
    self.assertEqual(found, set(agent.mcp))

  def test_overview_bounded_across_many_servers(self):
    agent, note = connected(MemorySession([definition('get_item')], servers=180))
    # Wrapper prompt text is outside the catalog's own configured budget.
    self.assertLess(len(note), tool_module.MCP_CATALOG_CHARS + 1000)
    self.assertEqual(len(agent.mcp), 180)

  def test_pagination_cycle_and_duplicates_are_explicit(self):
    session = MemorySession([definition('get_item')], mode='cycle')
    agent, note = connected(session)
    server = next(iter(agent.mcp.values()))[0]
    self.assertFalse(server.catalog_complete)
    self.assertEqual(len(agent.mcp), 1)
    self.assertEqual(sum(x['method'] == 'tools/list' for x in session.rpcs), 2)
    self.assertIn('INCOMPLETE', note)
    self.assertIn('Catalog incomplete', agent.find_mcp2('*'))
    agent, _ = connected(MemorySession([definition('get_item')], mode='duplicate'))
    self.assertEqual(len(agent.mcp), 1)

  def test_mid_pagination_failure_preserves_known_tools_and_incompleteness(self):
    agent, note = connected(MemorySession([definition('get_item')], mode='partial'))
    self.assertEqual(len(agent.mcp), 1)
    self.assertIn('INCOMPLETE', note)

  def test_all_ambiguous_transport_outcomes_block_repeated_mutations(self):
    for mode in ('truncated', 'malformed', 'missing', 'null', 'http500', 'rpc_internal'):
      with self.subTest(mode=mode):
        session = MemorySession([definition('send_mail')], mode=mode)
        agent, _ = connected(session)
        first = asyncio.run(agent.run_tool('office0__send_mail', {}))
        self.assertTrue(first.startswith('error[unknown outcome]'), first)
        for _ in range(3):
          self.assertTrue(asyncio.run(agent.run_tool('office0__send_mail', {})).startswith('not run:'))
        self.assertEqual(len(session.calls), 1)

  def test_unknown_retry_requires_read_and_explicit_acknowledgment(self):
    session = MemorySession([definition('send_mail'), definition('get_sent', readonly=True)], mode='truncated')
    agent, _ = connected(session)
    asyncio.run(agent.run_tool('office0__send_mail', {}))
    retry = {'tool': 'office0__send_mail', 'arguments': {}, 'retry_after_observation': True}
    self.assertTrue(asyncio.run(agent.run_tool('mcp_call', retry)).startswith('not run:'))
    asyncio.run(agent.run_tool('office0__get_sent', {}))
    self.assertTrue(asyncio.run(agent.run_tool('office0__send_mail', {})).startswith('not run:'))
    session.mode = ''
    self.assertEqual(asyncio.run(agent.run_tool('mcp_call', retry)), 'mutation accepted')
    self.assertEqual(len(session.calls), 3)

  def test_unrelated_server_observation_does_not_unlock_unknown_retry(self):
    session = MemorySession([definition('send_mail'), definition('get_sent', readonly=True)], mode='truncated', servers=2)
    agent, _ = connected(session)
    asyncio.run(agent.run_tool('office0__send_mail', {}))
    asyncio.run(agent.run_tool('office1__get_sent', {}))
    retry = {'tool': 'office0__send_mail', 'arguments': {}, 'retry_after_observation': True}
    self.assertTrue(asyncio.run(agent.run_tool('mcp_call', retry)).startswith('not run:'))
    self.assertEqual(len(session.calls), 2)

  def test_rich_result_receipt_retains_large_tail_and_unknown_blocks(self):
    session = MemorySession([definition('create_item')])
    agent, _ = connected(session)
    server = agent.mcp['office0__create_item'][0]
    result = {'content': [{'type': 'text', 'text': 'created'}, {'type': 'resource', 'resource': {'uri': 'urn:item', 'text': 'x' * 31000 + ' RESOURCE_TAIL'}}, {'type': 'unfamiliar', 'exact': 'OPAQUE_ID'}],
              'structuredContent': {'body': 'x' * 5_000_100, 'record_id': 'ID_AT_TAIL'}}
    async def call_tool(*args): return result
    server.call_tool = call_tool
    reply = asyncio.run(agent.run_tool('office0__create_item', {}))
    paths = re.findall(r'exact MCP result saved to (\S+);', reply)
    self.assertEqual(len(paths), 1)
    self.assertEqual(json.loads(session.files[paths[0]]), result)
    self.assertIn('ID_AT_TAIL', reply)
    self.assertTrue(any(b'RESOURCE_TAIL' in data for data in session.files.values()))

  def test_parser_preserves_values_and_rejects_ambiguous_or_invalid_json(self):
    expected = {'path': '/app/output/x]}.txt', 'rows': [{'x': 1}], 'content': 'Unicode λ'}
    call = {'arguments': json.dumps(expected) + ']'}
    self.assertEqual(parse_arguments(call), expected)
    self.assertEqual(json.loads(call['arguments']), expected)
    for raw in ('{"x":NaN]}', '{"x":1e999]}', '{"x":1,"x":2}', '{"x":1,"x":2]}', '{"x":"\\ud800"}', '{"x": [1,]}', '{"x": 1,}'):
      with self.subTest(raw=raw):
        call = {'arguments': raw}
        self.assertIsInstance(parse_arguments(call), str)
        self.assertEqual(call['arguments'], '{}')

  def test_distinct_same_basename_outputs_remain_required(self):
    text = 'Write `output/a/report.md` and `output/b/report.md`.'
    self.assertEqual(named_outputs(text), ['output/a/report.md', 'output/b/report.md'])
    self.assertEqual(named_outputs('Write `output/report.md`. The `report.md` contains results.'), ['output/report.md'])

  def test_missing_task_directory_never_runs_in_evaluator_root(self):
    with tempfile.TemporaryDirectory() as workdir:
      class ShellSession(MemorySession):
        async def exec(self, command, timeout_sec=120):
          result = subprocess.run(['bash', '-c', command], cwd=self.workdir, text=True, capture_output=True)
          return {'exit_code': result.returncode, 'output': result.stdout + result.stderr}
      session = ShellSession(servers=0)
      session.workdir = workdir
      agent = Agent(session)
      agent.task_root = str(Path(workdir) / 'removed-task')
      result = asyncio.run(agent.bash('mkdir -p output; printf design > output/report.md'))
      self.assertTrue(result.startswith('exit code 1\n'), result)
      self.assertIn('removed-task', result)
      self.assertFalse((Path(workdir) / 'output').exists())

  def test_binary_source_read_uses_only_fresh_verified_extraction(self):
    session = MemorySession(servers=0)
    agent = Agent(session)
    source, extracted = b'%PDF-1.4 source bytes', b'Validation criterion\nClause 2.2: report error and uncertainty in minutes.\n'
    doc = {'path': 'criterion.pdf', 'copies': ['archive/criterion-copy.pdf'],
           'source_sha256': hashlib.sha256(source).hexdigest(),
           'text_sha256': hashlib.sha256(extracted).hexdigest(), 'cut': False}
    agent.intake = SimpleNamespace(root='/app', docs=[doc])
    session.files.update({'/app/criterion.pdf': source, '/app/archive/criterion-copy.pdf': source,
                          '/tmp/ple_work/text/criterion.pdf.txt': extracted})
    result = asyncio.run(agent.read_file('criterion.pdf'))
    self.assertIn('Clause 2.2: report error', result)
    self.assertIn('source and extraction match', result)
    sliced = asyncio.run(agent.read_file('criterion.pdf', 2, 2))
    self.assertTrue(sliced.startswith('[lines 2-2 of 2]'), sliced)
    self.assertIn('Clause 2.2:', sliced)
    self.assertIn('Clause 2.2:', asyncio.run(agent.read_file('archive/criterion-copy.pdf')))
    self.assertEqual(asyncio.run(agent.text_copy('archive/criterion-copy.pdf')), '/tmp/ple_work/text/criterion.pdf.txt')
    session.files['/app/criterion.pdf'] = b'%PDF-1.4 changed source bytes'
    stale = asyncio.run(agent.read_file('criterion.pdf'))
    self.assertIn('binary file', stale)
    self.assertNotIn('Clause 2.2:', stale)
    session.files['/app/criterion.pdf'] = source
    session.files['/tmp/ple_work/text/criterion.pdf.txt'] = b'cache was changed'
    self.assertNotIn('cache was changed', asyncio.run(agent.read_file('criterion.pdf')))

  def test_validation_checks_closed_empty_objects_and_all_array_items(self):
    self.assertTrue(schema_problems({'type': 'object', 'properties': {}, 'additionalProperties': False}, {'surprise': 1}))
    schema = {'type': 'object', 'properties': {'x': {'type': 'null'}, 'rows': {'type': 'array', 'items': {'type': 'integer'}}}}
    self.assertTrue(schema_problems(schema, {'x': 1}))
    self.assertTrue(schema_problems(schema, {'rows': [1] * 55 + ['wrong']}))

  def test_logs_never_include_argument_values(self):
    session = MemorySession([definition('get_item', readonly=True)])
    agent, _ = connected(session)
    asyncio.run(agent.run_tool('office0__get_item', {'secret': 'TASK_PAYLOAD_PRIVATE'}))
    self.assertNotIn('TASK_PAYLOAD_PRIVATE', '\n'.join(session.logs))
    self.assertIn('argument_keys', '\n'.join(session.logs))

  def test_inspection_receipts_require_successful_content_read(self):
    session = MemorySession()
    agent = Agent(session)
    async def respond(command, timeout_sec=120):
      return {'ok': True, 'exit_code': 1 if command.startswith('cat missing') else 0, 'output': 'some output', 'timed_out': False}
    session.exec = respond
    for command in ('ls -la', 'echo cat output/report.md', 'cat missing.txt'):
      asyncio.run(agent.run_tool('bash', {'command': command}))
    self.assertEqual(getattr(agent, 'inspection_ok', 0), 0)
    asyncio.run(agent.run_tool('bash', {'command': 'cat output/report.md'}))
    self.assertEqual(agent.inspection_ok, 1)

  def test_reviewer_shell_words_in_python_or_arguments_are_data(self):
    cases = [
        "python3 <<'PY'\nsource = '/app/input.csv'\nprint(6 > 5)\nPY",
        "python3 <<'PY'\nprint('source text bash sh eval xargs')\nprint(6 > 5)\nPY",
        'python3 -c "source = 6; print(source > 5)"',
        "printf '%s\\n' 'source text > threshold'",
        "env -u source python3 <<'PY'\nprint(6 > 5)\nPY",
        "env NOTE='source text' timeout -k 1s 5s python3 <<'PY'\nsource = 6\nprint(source > 5)\nPY",
        "python3 <<'PY-READ'\nsource = 6\nprint(source > 5)\nPY-READ",
    ]
    for command in cases:
      with self.subTest(command=command):
        session = MemorySession()
        agent = Agent(session)
        agent.reserve = 100
        result = asyncio.run(agent.run_tool('bash', {'command': command}))
        self.assertTrue(result.startswith('exit code 0'), result)

  def test_reviewer_cannot_write_task_files_even_when_workspace_is_under_tmp(self):
    session = MemorySession()
    session.workdir = '/tmp/task-workspace'
    agent = Agent(session)
    agent.reserve = 100
    result = asyncio.run(agent.run_tool('write_file', {'path': 'output/result.txt', 'content': 'changed'}))
    self.assertTrue(result.startswith('error'), result)
    self.assertNotIn('/tmp/task-workspace/output/result.txt', session.files)
    scratch = asyncio.run(agent.run_tool('write_file', {'path': '/tmp/ple_check/notes.txt', 'content': 'notes'}))
    self.assertFalse(scratch.startswith('error'), scratch)

  def test_reviewer_nested_shell_and_actual_workspace_writes_stay_blocked(self):
    cases = [
        "python3 <<'PY' > output/proof.txt\nsource = 6\nprint(source > 5)\nPY",
        "python3 -c \"open('output/proof.txt', 'w').write('x')\"",
        "bash -c 'printf changed > output/proof.txt'",
        "'bash' -c 'printf changed > output/proof.txt'",
        "env -i NOTE='source text' timeout -k 1s 5s /bin/bash -c 'printf changed > output/proof.txt'",
        "timeout --preserve-status 5s env -u SOURCE sh -c 'rm output/proof.txt'",
        "eval 'printf changed > output/proof.txt'",
        "xargs sh -c 'printf changed > output/proof.txt'",
        "find . -exec sh -c 'printf changed > output/proof.txt' \\;",
        "source /dev/stdin <<'SH'\nrm output/proof.txt\nSH",
        ". /dev/stdin <<'SH'\nrm output/proof.txt\nSH",
        "printf '%s' \"$(sh -c 'rm output/proof.txt')\"",
        "env -S \"sh -c 'rm output/proof.txt'\"",
        "printf '%s' '<<PY'\nrm output/proof.txt\nPY",
        "# literal <<PY\nrm output/proof.txt\nPY",
    ]
    for command in cases:
      with self.subTest(command=command):
        session = MemorySession()
        agent = Agent(session)
        agent.reserve = 100
        result = asyncio.run(agent.run_tool('bash', {'command': command}))
        self.assertIn('checker may not change files outside /tmp', result)


if __name__ == '__main__':
  unittest.main(verbosity=2)
