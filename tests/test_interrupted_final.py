"""Offline asynchronous regressions for interrupted answer provenance."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault('MODEL_BASE_URL', 'http://127.0.0.1:9/v1')
os.environ.setdefault('MODEL_API_KEY', 'test-no-network')
os.environ.setdefault('MODEL_NAME', 'test-model')

import taskbridge
import core.gateway as gateway


class Probe(gateway.Gateway):
  def __init__(self, prior='', *, responses=False):
    self.session = NS(final_message=prior, time_left=lambda: None)
    self.messages = [{'role': 'user', 'content': 'Complete the authorized work.'}]
    self.responses, self.context_window = responses, None
    self.output_ceiling, self.effort, self.tools = 128, {}, []
    self.token_limit, self.cache_off = 'max_completion_tokens', False
  def output_limit(self): return 128


def chunk(text='', *, call=False):
  calls = [NS(index=0, id='c1', function=NS(name='bash', arguments='{'))] if call else []
  return NS(usage=None, choices=[NS(finish_reason=None, delta=NS(content=text, tool_calls=calls))])


def provider(events, *, timeout=False):
  async def create(**kwargs):
    async def iterate():
      for event in events:
        yield event
      raise asyncio.TimeoutError() if timeout else asyncio.CancelledError()
    return iterate()
  return NS(chat=NS(completions=NS(create=create)), responses=NS(create=create))


class WebSocket:
  def __init__(self):
    self.incoming, self.sent = asyncio.Queue(), []
  async def recv(self):
    return json.dumps({'type': 'task', 'instruction': 'Complete the authorized work.', 'workdir': '/app'})
  def __aiter__(self): return self
  async def __anext__(self): return await self.incoming.get()
  async def send(self, frame): self.sent.append(json.loads(frame))


class InterruptedAnswers(unittest.IsolatedAsyncioTestCase):
  async def interrupted_stream(self, probe, events, *, timeout=False, head='', final_only=True):
    with patch.object(gateway, 'client', provider(events, timeout=timeout)), patch.object(gateway, 'FINAL_ONLY_ANSWERS', final_only):
      with self.assertRaises(gateway.CutOff if timeout else asyncio.CancelledError):
        await probe.stream(probe.messages, 'auto', 0, head=head)
    return probe.session.final_message

  def assert_unconfirmed(self, text):
    self.assertTrue(text.startswith(taskbridge.INTERRUPTED_NOTICE), text)
    self.assertEqual(text.count(taskbridge.INTERRUPTED_NOTICE), 1)

  async def test_known_tool_turn_does_not_replace_last_candidate(self):
    prior = 'Earlier calculation: demand = 18 kN; saved output/report.md.'
    for timeout in (False, True):
      with self.subTest(timeout=timeout):
        probe = Probe(prior)
        result = await self.interrupted_stream(probe, [chunk('Now update the remaining files.'), chunk(call=True)], timeout=timeout)
        self.assert_unconfirmed(result)
        self.assertIn(prior, result)
        self.assertNotIn('Now update', result)

  async def test_text_before_tool_intent_is_known_is_salvaged_with_caveat(self):
    probe = Probe('Earlier candidate.')
    result = await self.interrupted_stream(probe, [chunk('Partial calculation: 18 kN; next step')])
    self.assert_unconfirmed(result)
    self.assertIn('Partial calculation: 18 kN', result)
    self.assertIn('Earlier candidate.', result)
    self.assertIn('not a completed answer', result)
    self.assertIn('incomplete or outdated', result)

  async def test_truncated_prefix_and_partial_response_remain_labeled(self):
    result = await self.interrupted_stream(Probe(), [chunk('18 kN.')], timeout=True, head='Calculated demand: ')
    self.assert_unconfirmed(result)
    self.assertIn('Calculated demand: 18 kN.', result)

  async def test_tool_turn_with_no_candidate_keeps_saved_work_uncertainty(self):
    result = await self.interrupted_stream(Probe(), [chunk('Now update files.'), chunk(call=True)])
    self.assert_unconfirmed(result)
    self.assertIn('saved work remains available', result)
    self.assertNotIn('Now update', result)

  async def test_explicit_nonfinal_mode_still_labels_partial_tool_prose(self):
    result = await self.interrupted_stream(Probe(), [chunk('Partial tool-turn text.'), chunk(call=True)], final_only=False)
    self.assert_unconfirmed(result)
    self.assertIn('Partial tool-turn text.', result)

  async def test_side_request_cannot_replace_worker_candidate(self):
    probe = Probe('Worker candidate with evidence.')
    result = await self.interrupted_stream(probe, [chunk('Reviewer progress.')], head=None)
    self.assertEqual(result, 'Worker candidate with evidence.')

  async def test_responses_partial_function_intent_prevents_progress_promotion(self):
    for event in (
        NS(type='response.output_item.added', item=NS(type='function_call')),
        NS(type='response.function_call_arguments.delta', delta='{"command":'),
    ):
      with self.subTest(event=event.type):
        probe = Probe('Earlier accepted candidate.', responses=True)
        result = await self.interrupted_stream(probe, [NS(type='response.output_text.delta', delta='Now update the file.'), event])
        self.assert_unconfirmed(result)
        self.assertIn('Earlier accepted candidate.', result)
        self.assertNotIn('Now update', result)

  async def run_cancelled_session(self, handler):
    ws = WebSocket()
    ready = asyncio.Event()
    async def wrapped(session):
      session.final_message = 'Earlier accepted result with output/report.md.'
      ready.set()
      return await handler(session)
    real_wait = asyncio.wait
    async def short_grace(futures, *, timeout=None, **kwargs):
      return await real_wait(futures, timeout=0.01 if timeout in (2, 6) else timeout, **kwargs)
    with patch.object(taskbridge.asyncio, 'wait', short_grace):
      running = asyncio.create_task(taskbridge._session(ws, wrapped))
      await ready.wait()
      await ws.incoming.put(json.dumps({'type': 'cancel'}))
      await running
    done = [message for message in ws.sent if message['type'] == 'done']
    self.assertEqual(len(done), 1)
    self.assertEqual(set(done[0]), {'type', 'final_message'})
    return done[0]['final_message']

  async def test_external_cancel_labels_previous_candidate_after_forced_stop(self):
    async def handler(session): await asyncio.Future()
    result = await self.run_cancelled_session(handler)
    self.assert_unconfirmed(result)
    self.assertIn('Earlier accepted result with output/report.md.', result)

  async def test_external_cancel_labels_graceful_return_and_completion_race(self):
    async def handler(session):
      await session.cancelled.wait()
      return 'Useful result from graceful stop.'
    result = await self.run_cancelled_session(handler)
    self.assert_unconfirmed(result)
    self.assertIn('Useful result from graceful stop.', result)

  async def test_nested_interruption_notices_are_not_duplicated(self):
    async def handler(session):
      await session.cancelled.wait()
      return taskbridge.interrupted_final('Preserved partial calculation.')
    result = await self.run_cancelled_session(handler)
    self.assert_unconfirmed(result)
    self.assertIn('Preserved partial calculation.', result)

  async def test_normal_completion_is_not_marked_interrupted(self):
    ws = WebSocket()
    async def handler(session): return 'Completed and checked.'
    await taskbridge._session(ws, handler)
    done = [message for message in ws.sent if message['type'] == 'done']
    self.assertEqual(done, [{'type': 'done', 'final_message': 'Completed and checked.'}])

  async def test_handler_failure_labels_preserved_candidate(self):
    ws = WebSocket()
    async def handler(session):
      session.final_message = 'Earlier candidate before repair.'
      raise RuntimeError('repair interrupted')
    await taskbridge._session(ws, handler)
    done = [message for message in ws.sent if message['type'] == 'done']
    self.assertEqual(len(done), 1)
    self.assert_unconfirmed(done[0]['final_message'])
    self.assertIn('Earlier candidate before repair.', done[0]['final_message'])


if __name__ == '__main__':
  unittest.main(verbosity=2)
