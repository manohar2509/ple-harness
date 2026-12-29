"""Offline adversarial tests for production tool routing and MCP outcomes."""
from __future__ import annotations

import asyncio
import base64
import json
import hashlib
import io
import os
from pathlib import Path
import re
import sys
import subprocess
import tempfile
from types import SimpleNamespace
from unittest.mock import patch
import unittest
import zipfile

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
  async def read_file(self, path):
    if path not in self.files: raise taskbridge.TaskError(f'no such file: {path}')
    return self.files[path]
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
      page = agent.find_mcp('*')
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
    # more tools than one request may offer: the relevant ones are chosen to be direct
    tools = [definition(f'noise_{i}', 'irrelevant physical gadget') for i in range(200)]
    tools += [definition('send_email', 'send engineering report email'), definition('get_email', 'read sent engineering report email', readonly=True)]
    session = MemorySession(tools, instruction='Send the engineering report email and verify the sent email.')
    agent, note = connected(session)
    direct = [item for item in agent.tools if item['function']['name'] in agent.mcp]
    names = {item['function']['name'] for item in direct}
    self.assertTrue({'office0__send_email', 'office0__get_email'} <= names)
    self.assertLessEqual(len(agent.tools), tool_module.MAX_TOOLS)
    self.assertLessEqual(len(json.dumps(direct)), tool_module.DIRECT_MCP_CHARS)
    self.assertEqual(len(agent.mcp), 202)
    frozen = json.dumps(agent.tools)
    agent.find_mcp('noise')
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
      reply = agent.find_mcp('office0__set_value', part=offset)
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
      self.assertIn(alias, agent.find_mcp(query))

  def test_global_enumeration_reaches_all_servers_without_clipped_names(self):
    agent = Agent(MemorySession())
    agent.mcp = {}
    for i in range(500):
      server = type('Named', (), {'name': f'service_{i}'})()
      agent.mcp[f'service_{i}__get_item'] = server, definition('get_item')
    found, cursor = set(), 0
    while True:
      reply = agent.find_mcp('*', cursor)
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
    self.assertIn('Catalog incomplete', agent.find_mcp('*'))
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
    wrapped = '6. **Log (optional side file)** \u2014 You may write\n   `output/log.json` next to it.\n7. Write `output/a.csv`.\nSave the memo\nas `Memo.docx`.'
    self.assertEqual(named_outputs(wrapped), ['output/a.csv', 'Memo.docx'])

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

  def reply(self, tool, result, *, readonly=None, times=1):
    """What the model sees of `result`, and the agent, after calling `tool` with it."""
    session = MemorySession([definition(tool, readonly=readonly)])
    agent, _ = connected(session)
    server, sent = agent.mcp['office0__' + tool][0], []
    async def call_tool(*args):
      sent.append(args)
      return result
    server.call_tool = call_tool
    for _ in range(times):
      out = asyncio.run(agent.run_tool('office0__' + tool, {}))
    return out, agent, sent

  def test_a_failure_the_application_does_not_flag_is_recorded_as_one(self):
    def both(value):  # as FastMCP sends an object: compact text and structured content
      return {'content': [{'type': 'text', 'text': json.dumps(value, separators=(',', ':'))}], 'structuredContent': value}
    def words(value):  # as FastMCP sends a string
      return {'content': [{'type': 'text', 'text': value}], 'structuredContent': {'result': value}}
    refused = both({'success': False, 'work_package': {'id': 0, 'due': 'deadline'}, 'error': 'Could not create the work package (HTTP 422): Type is not set'})
    for result in (refused, words('Failed to save spreadsheet: no such file'), words('Cannot delete the only remaining tab.'),
                   {'content': [{'type': 'text', 'text': '{"status": "error", "message": "no mailbox"}'}]},
                   {'content': [{'type': 'text', 'text': '{"error": "project 9 does not exist"}'}]}):
      with self.subTest(result=result):
        out, agent, sent = self.reply('create_item', result, times=2)
        self.assertTrue(out.startswith('error[permanent]: '), out)
        self.assertEqual([a['status'] for a in agent.actions.values()], ['error'])
        self.assertEqual(len(sent), 2)  # nothing was created, so the same call may run again
    out, agent, _ = self.reply('create_item', both({'success': False, 'error': 'timed out waiting for the server'}))
    self.assertTrue(out.startswith('error[unknown outcome]: '), out)
    self.assertEqual([a['status'] for a in agent.actions.values()], ['unknown'])

  def test_a_success_is_not_taken_for_a_failure(self):
    for body in ({'success': True, 'error': '', 'work_package': {'id': 7, 'subject': 'Error in the meter'}},
                 {'success': True, 'error': 'one watcher was skipped'}, {'id': 7, 'error': None}, {'created': 3, 'errors': ['row 4: bad date']},
                 {'status': 'sent', 'mail_id': 'x'}, {'status': 'success', 'filepath': 'a.docx'}):
      with self.subTest(body=body):
        out, agent, sent = self.reply('create_item', {'content': [{'type': 'text', 'text': json.dumps(body)}], 'structuredContent': body}, times=2)
        self.assertEqual([a['status'] for a in agent.actions.values()], ['ok'])
        self.assertTrue(out.startswith('already done'), out)
        self.assertEqual(len(sent), 1)
    # what a reading tool returns is content, however it begins
    text = 'Error budget for the flow meter: 1.2 % of reading'
    out, _, _ = self.reply('read_note', {'content': [{'type': 'text', 'text': text}], 'structuredContent': {'result': text}}, readonly=True)
    self.assertTrue(out.startswith(text), out)

  def test_a_call_refused_for_its_arguments_is_not_an_unknown_outcome(self):
    text = '1 validation error for call[create_item]\nproject_id\n  Field required [type=missing_argument]'
    out, agent, sent = self.reply('create_item', {'isError': True, 'content': [{'type': 'text', 'text': text}]}, times=2)
    self.assertTrue(out.startswith('error[permanent]: '), out)
    self.assertEqual([a['status'] for a in agent.actions.values()], ['error'])
    self.assertEqual(len(sent), 2)
    out, agent, _ = self.reply('create_item', {'isError': True, 'content': [{'type': 'text', 'text': 'the relation was not saved'}]})
    self.assertTrue(out.startswith('error[unknown outcome]: '), out)
    self.assertEqual([a['status'] for a in agent.actions.values()], ['unknown'])

  def test_a_value_sent_as_text_and_as_structured_content_is_shown_once(self):
    rows = [{'id': 1, 'name': 'Corwyn'}, {'id': 2, 'name': 'Halbray'}]
    compact = lambda v: {'type': 'text', 'text': json.dumps(v, separators=(',', ':'))}
    for result in ({'content': [compact({'projects': rows})], 'structuredContent': {'projects': rows}},
                   {'content': [compact(rows)], 'structuredContent': {'result': rows}},
                   {'content': [compact(r) for r in rows], 'structuredContent': {'result': rows}},
                   {'content': [{'type': 'text', 'text': 'Corwyn and "Halbray"'}], 'structuredContent': {'result': 'Corwyn and "Halbray"'}}):
      with self.subTest(result=result):
        out, _, _ = self.reply('list_items', result, readonly=True)
        self.assertEqual(out.split('\n[exact MCP result')[0].count('Corwyn'), 1, out)
        self.assertNotIn('[structured result]', out)
    out, _, _ = self.reply('create_item', {'content': [{'type': 'text', 'text': 'created'}], 'structuredContent': {'id': 7}})
    self.assertIn('[structured result] {"id": 7}', out)
    self.assertNotIn('exact MCP result saved', out)  # all of it is in the reply
    out, _, _ = self.reply('create_item', {'content': [{'type': 'text', 'text': 'x'}], 'structuredContent': {'result': 'x'}, '_meta': {'fastmcp': {'wrap_result': True}}})
    self.assertEqual(out, 'x')
    for extra in ({'_meta': {'ticket': 'T-9'}}, {'content': [{'type': 'audio', 'mimeType': 'audio/wav', 'data': 'AAAA'}]}):
      out, _, _ = self.reply('create_item', {'content': [{'type': 'text', 'text': 'x'}], **extra})
      self.assertIn('exact MCP result saved', out)  # something the model was not shown

  def test_names_of_the_real_app_tools_are_classed_right(self):
    from core import actions, errors
    for name in ('nextcloud_mcp_download_file', 'openproject_mcp_list_work_packages', 'mail_list_emails', 'wiki_js_mcp_get_page_history'):
      self.assertTrue(actions.is_read_only({'name': name}), name)
    for name in ('word_v2_manage_list_formatting', 'openproject_mcp_create_work_package', 'nextcloud_mcp_upload_file', 'nextcloud_mcp_save_file_to_workspace'):
      self.assertFalse(actions.is_read_only({'name': name}), name)
    said = errors.tag('error: unknown outcome: HTTP 500 from the application')
    self.assertEqual(said.count('unknown outcome'), 1, said)
    self.assertIn('it may have run', said)

  def test_every_application_behind_one_gateway_is_named(self):
    def note(apps):
      return connected(MemorySession([definition(f'{app}_tool_{i:02d}', 'does a thing') for app, n in apps.items() for i in range(n)]))[1]
    apps = {f'app{chr(97 + i)}': 30 - i for i in range(12)} | {'mysql': 1}  # 13 applications, as in the app tasks
    text = note(apps)
    self.assertEqual([a for a in apps if f'{a}_*' not in text], [])
    self.assertNotIn('not named here', text)
    self.assertNotIn('not named here', note(  # as many groups as the overview's characters hold
        {f'app{chr(97 + i)}': 6 for i in range(26)} | {f'z{chr(97 + i)}': 1 for i in range(4)}))

  def test_a_file_is_sent_by_its_path(self):
    class FileSession(MemorySession):
      async def read_result(self, path):
        if path not in self.files: return {'ok': False, 'error': f'no such file: {path}'}
        return {'ok': True, 'content_b64': base64.b64encode(self.files[path]).decode(), 'size': len(self.files[path]), 'truncated': False}
    upload = {'name': 'upload_file', 'description': 'Upload a file', 'inputSchema': {
        'type': 'object', 'required': ['request'], 'properties': {'request': {'$ref': '#/$defs/UploadFileInput'}},
        '$defs': {'UploadFileInput': {'type': 'object', 'properties': {
            'path': {'type': 'string'}, 'content': {'type': 'string', 'description': 'text; for binary files use content_base64 instead'},
            'content_base64': {'type': 'string', 'description': 'Base64-encoded raw bytes'}}}}}}
    session = FileSession([upload], instruction='upload the file')
    agent, _ = connected(session)
    note = tool_module.FILE_ARGUMENT
    self.assertEqual(list(tool_module.byte_parameters(upload['inputSchema'])), ['content_base64'])
    self.assertEqual(json.dumps([t for t in agent.tools if t['function']['name'] == 'office0__upload_file']).count('To send a file, give'), 1)
    self.assertIn('To send a file, give', agent.find_mcp('office0__upload_file'))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as z: z.writestr('word/document.xml', 'x' * 5000)
    docx = buffer.getvalue()
    session.files['/app/output/memo.docx'] = docx
    call = lambda value: asyncio.run(agent.run_tool('mcp_call', {'tool': 'office0__upload_file', 'arguments': {'request': {'path': '/Correspondence/memo.docx', 'content_base64': value}}}))
    sent = lambda: base64.b64decode(session.calls[-1]['arguments']['request']['content_base64'])
    self.assertEqual(call('@/app/output/memo.docx'), 'mutation accepted')
    self.assertEqual(sent(), docx)
    self.assertTrue(call('@output/memo.docx').startswith('already done'))  # the same file again
    session.files['/app/output/memo.docx'] = docx + b' '  # a changed file is a new call
    self.assertEqual(call('@output/memo.docx'), 'mutation accepted')
    self.assertEqual((len(session.calls), sent()), (2, docx + b' '))
    whole = base64.b64encode(docx).decode()
    for value, why in ((whole[:len(whole) // 8 * 4], 'only part of the file'), ('see the memo...', 'is not base64'), ('@/app/none.docx', 'no such file')):
      with self.subTest(why=why):
        out = call(value)
        self.assertTrue(out.startswith('error'), out)
        self.assertIn(why, out)
    self.assertEqual(len(session.calls), 2)  # none of the three was sent
    self.assertEqual(call(whole), 'mutation accepted')  # bytes given whole still go through, the first file having been warned about

  def test_running_code_again_is_not_an_accidental_repeat(self):
    session = MemorySession([definition('code_exec', properties={'code': {'type': 'string'}}), definition('execute_sql', properties={'query': {'type': 'string'}}), definition('run_payroll')])
    agent, _ = connected(session)
    call = lambda tool, **args: asyncio.run(agent.run_tool('office0__' + tool, args))
    for _ in range(3):
      self.assertEqual(call('code_exec', code='python3 check.py'), 'mutation accepted')
      self.assertEqual(call('execute_sql', query=' SELECT * FROM cases'), 'mutation accepted')
    self.assertEqual(len(session.calls), 6)
    for tool, args in (('execute_sql', {'query': 'INSERT INTO cases VALUES (1)'}), ('run_payroll', {})):
      self.assertEqual(call(tool, **args), 'mutation accepted')
      self.assertTrue(call(tool, **args).startswith('already done'))
    self.assertEqual(len(session.calls), 8)

  def test_logs_never_include_argument_values(self):
    session = MemorySession([definition('get_item', readonly=True)])
    agent, _ = connected(session)
    asyncio.run(agent.run_tool('office0__get_item', {'secret': 'TASK_PAYLOAD_PRIVATE'}))
    self.assertNotIn('TASK_PAYLOAD_PRIVATE', '\n'.join(session.logs))
    self.assertIn('argument_keys', '\n'.join(session.logs))

  def test_read_range_unicode_cap_huge_line_validation_and_formfeed(self):
    with tempfile.TemporaryDirectory() as workdir:
      class ShellSession(MemorySession):
        async def exec(self, command, timeout_sec=120):
          result = subprocess.run(['bash', '-c', command], cwd=self.workdir, text=True, capture_output=True)
          return {'exit_code': result.returncode, 'output': result.stdout + result.stderr}
      session = ShellSession(servers=0)
      session.workdir = workdir
      agent = Agent(session)
      # Invalid ranges
      self.assertTrue(asyncio.run(agent.read_file('x.txt', start_line=1, end_line=0)).startswith('error[permanent]:'))
      self.assertTrue(asyncio.run(agent.read_file('x.txt', start_line=5, end_line=2)).startswith('error[permanent]:'))
      # Form-feed must not shift line numbers
      ff_path = Path(workdir, 'ff.txt')
      ff_path.write_bytes('p1a\x0cp1b\nline2\nline3\n'.encode('utf-8'))
      r = asyncio.run(agent.read_file('ff.txt', start_line=2, end_line=2))
      self.assertTrue(r.startswith('[lines 2-2 of 3]'), r)
      self.assertIn('line2', r)
      self.assertEqual(tool_module._split_lf('p1a\x0cp1b\r\nline2\n'), ['p1a\x0cp1b', 'line2'])
      # Huge single line > 75 KB is truncated cleanly without breaking JSON
      huge = Path(workdir, 'huge.txt')
      huge.write_text('λ' * 40000 + '\nline2\n', encoding='utf-8')
      out = asyncio.run(agent.read_file('huge.txt', start_line=1, end_line=2))
      self.assertIn('exceeds the read byte cap', out)
      self.assertNotIn('line2', out)
      # Oversized middle line must stop collection rather than skipping to a later line
      mid = Path(workdir, 'mid.txt')
      mid.write_text('first\n' + ('m' * 90000) + '\nthird\n', encoding='utf-8')
      out_mid = asyncio.run(agent.read_file('mid.txt', start_line=1, end_line=3))
      self.assertIn('first', out_mid)
      self.assertNotIn('third', out_mid)

  def test_large_binary_range_refuses_raw_sed(self):
    exec_calls = []
    class BigBinarySession(MemorySession):
      async def read_file(self, path):
        raise taskbridge.TaskError(f'{path} is 20000000 bytes, over the 10 MB a read returns')
      async def exec(self, command, timeout_sec=120):
        exec_calls.append(command)
        return {'exit_code': 0, 'output': ''}
    agent = Agent(BigBinarySession(servers=0))
    for fname in ('big.pdf', 'big.docx', 'big.xlsx'):
      out = asyncio.run(agent.read_file(fname, start_line=1, end_line=5))
      self.assertIn('refusing to run sed on raw bytes', out)
    self.assertEqual(exec_calls, [])

  def test_bash_spill_readback_and_exit_code_preservation(self):
    with tempfile.TemporaryDirectory() as workdir:
      class ShellSession(MemorySession):
        async def exec(self, command, timeout_sec=120):
          result = subprocess.run(['bash', '-c', command], cwd=self.workdir, text=True, capture_output=True)
          return {'exit_code': result.returncode, 'output': result.stdout + result.stderr}
        async def read_file(self, path):
          return Path(path).read_bytes()
      session = ShellSession(servers=0)
      session.workdir = workdir
      agent = Agent(session)
      # Produce >90 KB across stdout+stderr and exit with code 7
      out = asyncio.run(agent.bash("python3 -c \"import sys; print('A'*120000); print('ERRTAIL', file=sys.stderr); sys.exit(7)\""))
      self.assertTrue(out.startswith('exit code 7\n'), out[:100])
      self.assertIn('A' * 1000, out)
      self.assertIn('ERRTAIL', out)

  def test_a_long_output_shows_as_much_as_a_read_and_keeps_its_saved_path(self):
    with tempfile.TemporaryDirectory() as workdir:
      class ShellSession(MemorySession):
        async def exec(self, command, timeout_sec=120):
          result = subprocess.run(['bash', '-c', command], cwd=self.workdir, text=True, capture_output=True)
          return {'exit_code': result.returncode, 'output': result.stdout + result.stderr}
      session = ShellSession(servers=0)
      session.workdir = workdir
      agent = Agent(session)
      body = "".join(f"clause {n:05d} " + "word " * 10 + "\n" for n in range(1500))
      Path(workdir, 'standard.txt').write_text(body)
      with patch.object(tool_module, 'READ_CHARS', 60_000):
        out = asyncio.run(agent.bash('cat standard.txt'))
      self.assertGreaterEqual(len(out), 55_000)
      record = agent.view_of(out)
      self.assertIsNotNone(record)
      self.assertIn('cmd_', record['path'])

  def test_write_edit_atomic_binary_block_empty_and_cp1252(self):
    with tempfile.TemporaryDirectory() as workdir:
      class ShellSession(MemorySession):
        async def exec(self, command, timeout_sec=120):
          result = subprocess.run(['bash', '-c', command], cwd=self.workdir, text=True, capture_output=True)
          return {'exit_code': result.returncode, 'output': result.stdout + result.stderr}
        async def write_file(self, path, data, append=False):
          p = Path(path)
          p.parent.mkdir(parents=True, exist_ok=True)
          raw = data.encode() if isinstance(data, str) else data
          if append and p.exists():
            p.write_bytes(p.read_bytes() + raw)
          else:
            p.write_bytes(raw)
          return p.stat().st_size
        async def read_file(self, path):
          return Path(path).read_bytes()
      session = ShellSession(servers=0)
      session.workdir = workdir
      agent = Agent(session)
      for ext in ('.xlsm', '.docm', '.pptm', '.ods', '.odt', '.odp', '.doc', '.ppt', '.tar', '.gz', '.sqlite', '.gpkg'):
        self.assertIn('binary package', asyncio.run(agent.write_file(f'out{ext}', 'data')))
      self.assertIn('now holds 0 bytes', asyncio.run(agent.write_file('pkg/__init__.py', '')))
      self.assertIn('now holds 0 bytes', asyncio.run(agent.write_file('.gitkeep', '')))
      self.assertIn('refusing to create an empty file', asyncio.run(agent.write_file('notes.txt', '')))
      target = Path(workdir, 'script.sh')
      target.write_bytes('echo old\n'.encode('utf-8'))
      os.chmod(target, 0o755)
      asyncio.run(agent.write_file('script.sh', 'echo new\n'))
      self.assertEqual(os.stat(target).st_mode & 0o777, 0o755)
      cp = Path(workdir, 'legacy.csv')
      cp.write_bytes('temp=25°C, len=5µm, cost=£10 — ok\n'.encode('cp1252'))
      self.assertIn('25°C', asyncio.run(agent.read_file('legacy.csv')))
      self.assertIn('replaced 1', asyncio.run(agent.edit_file('legacy.csv', '25°C', '30°C')))
      self.assertIn('30°C', cp.read_bytes().decode('cp1252'))

  def test_byte_parameter_paths_cycles_narrow_desc_and_schema_first(self):
    cyclic = {'type': 'object', 'properties': {}}
    cyclic['properties']['self'] = cyclic
    self.assertEqual(tool_module.byte_parameters(cyclic), {})
    schema = {
        'type': 'object', 'required': ['name', 'payload', 'meta'],
        'properties': {
            'name': {'type': 'string'},
            'payload': {'type': 'object', 'properties': {'data': {'type': 'string', 'description': 'Base64-encoded bytes'}}},
            'meta': {'type': 'object', 'properties': {
                'data': {'type': 'string', 'description': 'Plain metadata label'},
                'src': {'type': 'string', 'description': 'File path or base64 content'},
            }},
        },
    }
    self.assertIn(('payload', 'data'), tool_module.byte_parameter_paths(schema))
    self.assertNotIn(('meta', 'data'), tool_module.byte_parameter_paths(schema))
    self.assertNotIn(('meta', 'src'), tool_module.byte_parameter_paths(schema))
    session = MemorySession([{'name': 'put_blob', 'description': 'put', 'inputSchema': schema}])
    agent, _ = connected(session)
    # Unrelated meta.data is not rejected as invalid base64!
    out = asyncio.run(agent.run_tool('office0__put_blob', {
        'name': 'a', 'payload': {'data': base64.b64encode(b'hi').decode()},
        'meta': {'data': 'not base64!', 'src': '/tmp/x'},
    }))
    self.assertEqual(out, 'mutation accepted')
    # Schema validation runs BEFORE reading @path file (missing required 'name' never calls read_bytes)
    read_called = []
    async def fail_read(p):
      read_called.append(p)
      raise AssertionError('should not read file before schema validation')
    agent.read_bytes = fail_read
    out = asyncio.run(agent.run_tool('office0__put_blob', {'payload': {'data': '@/tmp/big.bin'}, 'meta': {'data': 'ok'}}))
    self.assertIn("missing required 'name'", out)
    self.assertEqual(read_called, [])

  def test_mcp_image_warning_no_double_archive_retry_and_mixed_says_the_same(self):
    self.assertTrue(tool_module.says_the_same(['note', '{"id": 7}'], {'id': 7}))
    self.assertFalse(tool_module.says_the_same(['created'], {'id': 7}))
    session = MemorySession([definition('get_chart', readonly=True)])
    agent, _ = connected(session)
    server = agent.mcp['office0__get_chart'][0]
    calls = []
    async def flaky_read(*args):
      calls.append(1)
      if len(calls) == 1:
        raise taskbridge.TaskError('HTTP 503 Service Unavailable')
      return {'content': [
          {'type': 'text', 'text': 'big=' + 'x' * 70000},
          {'type': 'image', 'mimeType': 'image/svg+xml', 'data': base64.b64encode(b'<svg/>').decode()},
          {'type': 'image', 'mimeType': 'image/png', 'data': '!!!bad-base64!!!'},
      ]}
    server.call_tool = flaky_read
    out = asyncio.run(agent.run_tool('office0__get_chart', {}))
    self.assertEqual(len(calls), 2)  # 1 transient retry on read-only call
    self.assertNotIn('shown to you after the tool results', out)
    self.assertIn('SVG cannot be decoded directly by Pillow', out)
    self.assertIn('invalid base64 payload', out)
    # Only 1 archive created (no double-archiving of result.raw and guard(result))
    self.assertEqual(sum(p.endswith('.json') for p in session.files), 1)
    self.assertEqual(sum(p.endswith('.txt') for p in session.files), 0)

  def test_connect_mcp_pairing_per_app_camelcase_copy_and_trunc_marker(self):
    long_desc = 'D' * 1200
    orig_schema = {'type': 'object', 'properties': {'file_b64': {'type': 'string', 'description': 'bytes'}}}
    tools = [
        {'name': 'alphaCreateItem', 'description': long_desc, 'inputSchema': orig_schema},
        {'name': 'alphaGetItem', 'description': 'read alpha', 'inputSchema': {'type': 'object', 'properties': {}}},
        {'name': 'betaGetItem', 'description': 'read beta', 'inputSchema': {'type': 'object', 'properties': {}}},
    ] + [definition(f'noise_{i}', 'noise') for i in range(130)]
    session = MemorySession(tools, instruction='alphaCreateItem betaGetItem')
    agent, _ = connected(session)
    # Original inputSchema was not mutated in place
    self.assertEqual(orig_schema['properties']['file_b64']['description'], 'bytes')
    direct = {t['function']['name']: t['function']['description'] for t in agent.tools}
    self.assertIn('office0__alphaCreateItem', direct)
    self.assertIn('office0__alphaGetItem', direct)
    self.assertTrue(direct['office0__alphaCreateItem'].endswith('... [truncated]'))
    self.assertLessEqual(len(direct['office0__alphaCreateItem']), 1024)

  def test_read_file_detects_binary_beyond_8kb(self):
    session = MemorySession(servers=0)
    agent = Agent(session)
    session.files['/app/late_bin.dat'] = b'A' * 10000 + b'\x00' + b'B' * 100
    out = asyncio.run(agent.read_file('late_bin.dat'))
    self.assertIn('binary file', out)


if __name__ == '__main__':
  unittest.main(verbosity=2)
