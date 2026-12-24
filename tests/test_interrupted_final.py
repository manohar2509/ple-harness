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
  """An interrupted run sends the model's preserved answer, unlabeled, and logs the interruption."""

  async def interrupted_stream(self, probe, events, *, timeout=False, head=''):
    with patch.object(gateway, 'client', provider(events, timeout=timeout)):
      with self.assertRaises(gateway.CutOff if timeout else asyncio.CancelledError):
        await probe.stream(probe.messages, 'auto', 0, head=head)
    return probe.session.final_message

  def assert_unlabeled(self, text):
    """The graded text holds no harness label: the interruption goes to the run log."""
    for label in (taskbridge.INTERRUPTED_NOTICE, 'Interrupted', 'not a completed answer', 'saved work remains'):
      self.assertNotIn(label, text)

  def notices(self, sent):
    return [m for m in sent if m['type'] == 'log' and m['text'] == taskbridge.INTERRUPTED_NOTICE]

  async def test_known_tool_turn_does_not_replace_last_candidate(self):
    prior = 'Earlier calculation: demand = 18 kN; saved output/report.md.'
    for timeout in (False, True):
      with self.subTest(timeout=timeout):
        probe = Probe(prior)
        result = await self.interrupted_stream(probe, [chunk('Now update the remaining files.'), chunk(call=True)], timeout=timeout)
        self.assertEqual(prior, result)
        self.assert_unlabeled(result)

  async def test_cut_reply_after_an_answer_keeps_the_answer_and_logs_the_fragment(self):
    probe = Probe('Earlier candidate.')
    result = await self.interrupted_stream(probe, [chunk('Partial calculation: 18 kN; next step')])
    self.assertEqual('Earlier candidate.', result)
    self.assertEqual('Partial calculation: 18 kN; next step', probe.session.cut_fragment)

  async def test_cut_reply_with_no_earlier_answer_is_kept_unlabeled(self):
    result = await self.interrupted_stream(Probe(), [chunk('18 kN.')], timeout=True, head='Calculated demand: ')
    self.assertEqual('Calculated demand: 18 kN.', result)
    self.assert_unlabeled(result)

  async def test_tool_turn_with_no_candidate_adds_no_harness_text(self):
    result = await self.interrupted_stream(Probe(), [chunk('Now update files.'), chunk(call=True)])
    self.assertEqual('', result)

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
        self.assertEqual('Earlier accepted candidate.', result)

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
    self.assertEqual(len(self.notices(ws.sent)), 1, ws.sent)
    self.assertLess(ws.sent.index(self.notices(ws.sent)[0]), ws.sent.index(done[0]))
    return done[0]['final_message']

  async def test_external_cancel_sends_previous_candidate_and_logs_the_interruption(self):
    async def handler(session): await asyncio.Future()
    result = await self.run_cancelled_session(handler)
    self.assertEqual('Earlier accepted result with output/report.md.', result)

  async def test_external_cancel_sends_graceful_return_and_logs_the_interruption(self):
    async def handler(session):
      await session.cancelled.wait()
      return 'Useful result from graceful stop.'
    result = await self.run_cancelled_session(handler)
    self.assertEqual('Useful result from graceful stop.', result)

  async def test_preserved_answer_passes_through_unlabeled_and_is_logged_once(self):
    async def handler(session):
      await session.cancelled.wait()
      return taskbridge.interrupted_final('  Preserved partial calculation.  ')
    result = await self.run_cancelled_session(handler)
    self.assertEqual('Preserved partial calculation.', result)

  async def test_normal_completion_is_not_marked_interrupted(self):
    ws = WebSocket()
    async def handler(session): return 'Completed and checked.'
    await taskbridge._session(ws, handler)
    self.assertEqual(ws.sent, [{'type': 'done', 'final_message': 'Completed and checked.'}])

  async def test_fragment_cut_by_the_deadline_is_logged_before_done(self):
    ws = WebSocket()
    async def handler(session):
      session.cut_fragment = 'Revised total: 19'
      return 'Total demand is 18 kN.'
    await taskbridge._session(ws, handler)
    self.assertEqual(ws.sent[-1], {'type': 'done', 'final_message': 'Total demand is 18 kN.'})
    logs = [m['text'] for m in ws.sent if m['type'] == 'log']
    self.assertEqual(logs, ['A reply cut off at the deadline was left out of the final message: Revised total: 19'])

  async def test_handler_failure_sends_preserved_candidate_and_logs_the_failure(self):
    ws = WebSocket()
    async def handler(session):
      session.final_message = 'Earlier candidate before repair.'
      raise RuntimeError('repair interrupted')
    await taskbridge._session(ws, handler)
    done = [message for message in ws.sent if message['type'] == 'done']
    self.assertEqual(len(done), 1)
    self.assertEqual('Earlier candidate before repair.', done[0]['final_message'])
    logs = [m['text'] for m in ws.sent if m['type'] == 'log']
    self.assertTrue(any(text.startswith('harness error after its summary') for text in logs), logs)
    self.assertEqual(len(self.notices(ws.sent)), 1, logs)


if __name__ == '__main__':
  unittest.main(verbosity=2)
