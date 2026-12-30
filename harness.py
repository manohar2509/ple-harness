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

"""The agent: one tool-calling loop, the workspace read first, the work checked at the finish."""

from __future__ import annotations

import asyncio
import checks
import hashlib
import json
import re

import openai
import clauses
import traceback
import taskbridge
from typing import Any
from config import (CONTEXT_TOKENS, CONTINUE_ROUNDS, EFFORT, EFFORT_ORDER, EMPTY_PERSIST, EMPTY_TIME_SHARE,
                    FINISH_CHECK_MIN_SEC, FINISH_MARGIN_SEC, FOLDER_NOTE, LENGTH_EFFORTS, LIMITS_CHECK, MAX_IMAGES, MAX_OUTPUT_TOKENS, MODEL,
                    NARRATE_ROUNDS, LIMITS_HINT, LIMITS_PROSE, OBJECTIVE_HINT, REGISTER_HINT, RESPONSES_MODELS, SETUP, SOLIDS_HINT, SYSTEM, TOKEN_BUDGET, TURN_RESULT_CHARS, UNREAD_KEEP, VIEW_IMAGES, VISION_HINT)
from core.actions import Actions, is_read_only
from core.actions import as_object, text_calls_on
from core.budget import Budget
from core.context import Context
from core.gateway import CutOff, Gateway, OutOfTime, OutOfTokens, StreamBadRequest, StreamCut, recover_text_tool_call
from core.tools import MCPServer, TODO_TOOL, TOOLS, Tools, VIEW_TOOL
from core.telemetry import Telemetry, tool_state
from core.util import named_outputs, parse_arguments, visible
from stages.basis import Basis
from stages.limits import scored_quantity
from stages.intake import Intake
from stages.quality import Quality, announces_work


MALFORMED_MAX = 8  # malformed tool calls in a row after which the model is taken to be stuck
LOOP_RECOVERIES = 3  # how often the loop is taken up again after an unexpected exception


def prompt_sections(brief: str, apps: bool, scored: bool, solids_needed: bool) -> dict[str, str]:
  """The sections of the system prompt that this form of task uses; the others are left out."""
  register = clauses.applies(brief) or bool(re.search(r"(?i)\bregister\b|\bmatrix\b|compliance (?:list|checklist)|traceab", brief))
  named = named_outputs(brief)
  made = any(not p.lower().endswith(LIMITS_PROSE) for p in named) or bool(re.search(r"(?i)\.zip\b", brief))
  limits = made or scored or solids_needed or register or not named and not apps
  return {"register": REGISTER_HINT if register else "", "limits": LIMITS_HINT if limits else ""}


class Agent(Gateway, Context, Tools, Actions, Budget, Telemetry, Intake, Basis, Quality):
  """Runs the model's tool-calling loop until it answers and the finish check accepts the work."""

  def __init__(self, session: taskbridge.Session):
    self.session = session
    self.tools = list(TOOLS) + ([VIEW_TOOL] if VIEW_IMAGES else []) + [TODO_TOOL]
    self.messages: list[dict[str, Any]] = []
    self.mcp: dict[str, tuple[MCPServer, dict[str, Any]]] = {}
    self.mcp_note = ""
    self.actions: dict[str, dict[str, Any]] = {}  # task-tool calls that change something, by key
    self.pending_images: list[tuple[str, str]] = []  # images view_image opened this turn
    self.events: list[str] = []  # structured events not yet written
    self.todo: list[dict[str, str]] = []  # the model's checklist (the todo tool)
    self.intake = None  # what the workspace scan found
    self.named_text = ""  # text of the files the instruction names
    self.task_root = ""  # the task folder, when the instruction names one (find_task_root)
    # the endpoint: each call asks for output_limit(), which is output_ceiling
    # (MAX_OUTPUT_TOKENS, lowered when an endpoint refuses that many) or less when
    # the window has less room beside the prompt
    self.prompt_tokens = 0
    self.output_ceiling = MAX_OUTPUT_TOKENS
    self.max_output = self.output_ceiling  # the limit the last call asked for
    self.context_window: int | None = CONTEXT_TOKENS or None
    self.token_limit = "max_completion_tokens"  # max_tokens once an endpoint refuses this one
    self.effort = {"reasoning_effort": EFFORT} if EFFORT else {}  # empty once an endpoint refuses it
    self.effort_once: str | None = None  # a lower effort, until the model writes something
    self.sending_effort: dict[str, str] = {}  # effort of the call in flight
    self.refused_efforts: set[str] = set()  # levels the endpoint refused for a side call
    self.responses = MODEL.lower().startswith(RESPONSES_MODELS)  # the Responses API, not Chat Completions
    self.cache_off = False  # set once an endpoint refuses cache_control
    self.stream_options_off = False
    self.flat_history, self.ladder_rung = False, 0  # what the last resort for refusals has changed (Gateway.ladder)
    self.finish_margin = self.margin_floor = FINISH_MARGIN_SEC
    self.call_seconds: list[float] = []  # how long the last five calls of the worker took
    self.draft_marks = 0  # marks of the time reminder passed so far
    # compaction
    self.pinned = 2  # messages at the head of the conversation that compaction never removes
    self.notes_texts: list[str] = []  # the notes of each compaction, kept whole
    self.own_notes = ""  # the last notes the model wrote
    self.call_list: list[str] = []  # the calls since then, where the code had to list them
    self.saved_outputs = 0
    # counts
    self.calls_made = 0  # model calls logged so far
    self.output_reported = False  # the endpoint has reported output: the task is then graded as it stands
    self.tool_calls_run = 0  # turns with tool calls
    self.tools_ok = 0  # tool calls that did not fail
    self.tools_used = 0  # tool calls with valid arguments
    self.time_total: float | None = None  # seconds left when the model started
    # the finish check and the answer
    self.narrations = 0  # replies that only announced work, sent on
    self.start_rounds = 0  # answers sent back because no tool had run
    self.finish_rounds = 0  # finish notes sent
    self.checked_at = -1  # tool_calls_run when the last finish note was sent
    self.last_check: list[str] = []  # what the last finish check found
    self.notes_sent: set[str] = set()  # the points of the notes that went back (note_parts)
    self.unchecked: list[str] = []  # files the code checks could not inspect
    self.check_notes: list[str] = []  # what the code checks found worth a look
    self.empty_checked = False  # the finish check ran before an exit on empty replies
    self.full_answer = ""  # the latest complete answer
    self.touched: set[str] = set()  # workspace documents that a tool call has named
    self.results_seen: set[tuple[str, str]] = set()  # each tool call with its result, by their digests
    self.repeats: dict[str, int] = {}  # how often a call gave a known result since the last new one
    self.reviewed = False  # the second look has been taken
    self.review_sent = False  # and it sent doubts back
    self.before_review: tuple[str, ...] = ()  # the files' text and the answer as they stood then
    self.limit_rounds = 0  # notes on limits sent (stages/limits.py)
    self.limits_left: list[str] = []  # what the last run of the limits checker left open

  async def _exit(self, text: str) -> str:
    await self.session.log(
        f"run summary: calls={self.calls_made}, tokens={self.tokens_used}, tool_turns={self.tool_calls_run},"
        f" tools_used={self.tools_used}, tools_ok={self.tools_ok}"
    )
    await self.flush_events(force=True)
    return await self.soft("leave", self.leave(text), text)

  def answer_open_calls(self) -> None:
    """Gives every tool call still without a result one, as an endpoint requires."""
    answered = {m.get("tool_call_id") for m in self.messages if m.get("role") == "tool"}
    for n in range(len(self.messages) - 1, -1, -1):
      if self.messages[n].get("role") == "assistant":
        for call in self.messages[n].get("tool_calls") or ():
          if call.get("id") not in answered:
            self.messages.append({"role": "tool", "tool_call_id": call.get("id"),
                                  "content": "error: an internal failure; check whether this call took effect"})
        return

  async def run(self) -> str:
    """Runs the tool-calling loop until the task is complete.

    Returns:
      The final answer: the model's own summary of the work.
    """
    self.session.on_close = lambda: self.flush_events(force=True)
    self.mcp_note = await self.soft("connect_mcp", self.connect_mcp())
    await self.soft("find_task_root", self.find_task_root(), None)
    try:
      made = await self.session.exec(SETUP, 30)
      if str(made.get("output", "")).strip():
        await self.session.log(f"setup: {str(made['output']).strip()[:300]}")
    except taskbridge.TaskError as exc:
      await self.session.log(f"startup setup failed: {str(exc)[:300]}")
    try:
      await self.session.exec(checks.manifest_command(self.session.workdir), 120)
    except taskbridge.TaskError as exc:
      await self.session.log(f"startup manifest failed: {str(exc)[:300]}")
    left = self.session.time_left()
    # time kept for the final summary: FINISH_MARGIN_SEC, or a quarter of a short task's time
    self.margin_floor = FINISH_MARGIN_SEC if left is None else min(FINISH_MARGIN_SEC, max(left, 0) / 4)
    self.finish_margin = self.margin_floor
    # Run preflight BEFORE scored_quantity / SYSTEM / place_contact_test / list_asks
    # so tasks that delegate their brief to task.md or named files feed those steps.
    self.messages = [
        {"role": "system", "content": ""},
        {"role": "user", "content": self.session.instruction},
    ]
    if left is None or left > self.finish_margin:
      await self.soft("preflight_task_files", self.preflight_task_files(), None)
    left = self.session.time_left()
    if left is None or left > self.finish_margin:
      await self.soft("preflight_named", self.preflight_named(), None)
    left = self.session.time_left()
    brief_parts = [self.session.instruction, self.named_text]
    for msg in self.messages[2:]:
      content = str(msg.get("content", ""))
      if content.startswith("Harness preflight completed"):
        brief_parts.append(content.split("Task files (", 1)[0])
    brief_text = "\n".join(p for p in brief_parts if p)
    scored = scored_quantity(brief_text, 2)
    self.scored_in_system = scored  # what a later reading replaces, word for word
    objective_hint = ""
    if scored:
      objective_hint = OBJECTIVE_HINT.format(quote=" / ".join(scored))
    solids_needed = False
    if left is None or left > self.finish_margin + 30:
      solids_needed = await self.soft("place_contact_test", self.place_contact_test(), False)
    sections = prompt_sections(brief_text, bool(getattr(self, "mcp", None)), bool(scored), solids_needed)
    self.messages[0]["content"] = SYSTEM.format(
        register=sections["register"].format(), limits=sections["limits"].replace("{{", "{").replace("}}", "}"),
        workdir=self.root(),
        folder_note=FOLDER_NOTE if self.task_root else "",
        image_tool=", view_image" if VIEW_IMAGES else "",
        mcp=self.mcp_note,
        vision=VISION_HINT if VIEW_IMAGES else "",
        solids=SOLIDS_HINT if solids_needed else "",
        objective=objective_hint,
        minutes=int(left / 60) if left else "unlimited",
    )
    if self.pinned > 2 and hasattr(self, "can_pin") and not self.can_pin(
        sum(len(str(m.get("content", ""))) for m in self.messages[:self.pinned])
    ):
      self.pinned = 2
    left = self.session.time_left()
    if left is None or left > self.finish_margin:
      await self.soft("scan_workspace", self.scan_workspace(), None)
    left = self.session.time_left()
    if left is None or left > self.finish_margin:
      await self.soft("list_asks", self.list_asks(), None)
    self.time_total = self.session.time_left()
    for recovery in range(LOOP_RECOVERIES + 1):
      try:
        return await self.work()
      except (openai.OpenAIError, taskbridge.Cancelled):
        raise  # a model that never answered is reported as the error it is
      except Exception as exc:  # pylint: disable=broad-exception-caught
        await self.session.log(f"internal error ({recovery + 1}): {type(exc).__name__}: {exc}\n"
                               f"{traceback.format_exc()[-1500:]}")
        self.event("stage_failed", stage="loop")
        if not self.session.final_message:
          last = next((m for m in reversed(self.messages) if m.get("role") == "assistant"), {})
          if not last.get("tool_calls"):
            self.session.final_message = visible(str(last.get("content") or ""))
        self.answer_open_calls()
        self.messages.append({"role": "user", "content": "An internal check failed. Continue the task."})
    self.termination_reason = "internal errors ended the run before completion could be confirmed"
    return await self._exit(self.session.final_message)

  async def work(self) -> str:
    """The loop itself: model calls and tool calls until an answer is accepted."""
    head = ""  # the start of an answer cut off at the output limit
    filtered = ""  # the longest reply that a content filter cut
    blocked = 0  # replies that a content filter stopped before any text
    continued = 0  # how often it was asked to go on
    empty = 0  # replies in a row with neither text nor a tool call
    thought_out = 0  # those of them that the output limit cut off
    narration_fallback = ""  # latest reply held back by announces_work, kept if next call fails
    empty_retries = 0  # finish_note("") retries allowed after early file_note exit
    malformed = 0  # malformed tool calls in a row
    while True:  # every exit goes through self._exit -> self.leave
      left = self.session.time_left()
      self.finish_margin = self.closing_margin()
      if left is not None and left < self.finish_margin:
        if not self.session.final_message and narration_fallback:
          self.session.final_message = narration_fallback
        return await self._exit(await self.finish("Time is almost up."))
      try:
        reply = await self.complete(head=head, effort=self.effort_once)
      except OutOfTime as exc:
        if not self.session.final_message and narration_fallback:
          self.session.final_message = narration_fallback
        if isinstance(exc, OutOfTokens):
          await self.session.log(f"token budget: {exc}")
          return await self._exit(await self.finish("The token limit of this task is almost used up."))
        answer = await self.finish("Time is almost up, and the model is not answering.")
        if not answer and not self.output_reported and not any(m["role"] == "assistant" for m in self.messages):
          raise  # no reply ever came, and nothing was written: say so
        return await self._exit(answer)
      except CutOff:  # what it streamed is the answer if the summary call fails too
        if not self.session.final_message and narration_fallback:
          self.session.final_message = narration_fallback
        return await self._exit(await self.finish("Time is almost up."))
      except (openai.OpenAIError, StreamBadRequest, StreamCut) as exc:
        # nothing was generated or written: the error says more than an empty answer (it is graded all the same)
        if not self.output_reported and not any(m["role"] == "assistant" for m in self.messages):
          raise
        if not self.session.final_message and narration_fallback:
          self.session.final_message = narration_fallback
        await self.session.log(f"model call failed for good: {str(exc)[:300]}")
        self.termination_reason = "model requests ended before completion could be confirmed"
        return await self._exit(self.session.final_message)
      if reply.calls or visible(reply.text):
        self.effort_once = None
      if not reply.calls and text_calls_on():
        allowed, vet = self.text_call_policy()
        recover_text_tool_call(reply, allowed, vet)
      raw_args = [call.get("arguments") or "{}" for call in reply.calls.values()]
      arguments = [parse_arguments(call) for call in reply.calls.values()]
      repaired_indices: set[int] = set()
      if reply.finish == "length":
        for idx, (call, raw, parsed) in enumerate(zip(reply.calls.values(), raw_args, arguments)):
          if isinstance(parsed, dict) and isinstance(raw, str):
            try:
              json.loads(raw, strict=False)
            except json.JSONDecodeError:
              repaired_indices.add(idx)
              await self.session.log(
                  f"warning: tool call {call['name']} had truncated/repaired JSON at finish=length"
              )
              self.event("repaired_at_length", name=call["name"], chars=len(raw))
              if call["name"] in ("write_file", "edit_file"):
                arguments[idx] = (
                    f"error: reply hit the {self.max_output}-token output limit and {call['name']}"
                    " arguments were truncated/repaired; call refused to avoid a partial write."
                    " Write large files in smaller parts or via a script."
                )
      for call, parsed in zip(reply.calls.values(), arguments):
        if not isinstance(parsed, dict):
          # the model sees the parse error in its tool result; the log gets its size only
          chars = len(str(call["arguments"] or ""))
          await self.session.log(f"tool call {call['name']} rejected: invalid arguments, {chars} chars,"
                                 f" finish {reply.finish} ({str(parsed)[:160]})")
          self.event("bad_arguments", name=call["name"], chars=chars, finish=reply.finish)
      if visible(reply.text) or reply.calls:
        # A turn with neither (unclosed <think>, hidden reasoning only, or a content
        # filter) is not sent back: endpoints refuse empty assistant turns and unclosed
        # <think> blocks pollute history.
        self.messages.append(reply.message())
      if reply.calls:
        head, empty, continued, thought_out, malformed = "", 0, 0, 0, 0
        narration_fallback = ""
        self.empty_checked = False
        empty_retries = 0
        await self.run_calls(reply, arguments, repaired_indices)
        continue
      wrote = bool(visible(reply.text))
      # a continuation that wrote nothing is an empty reply; the start of the answer waits for the rest
      text = visible(head + reply.text) if wrote else ""
      if text and reply.finish in ("length", "content_filter"):
        if continued < CONTINUE_ROUNDS:
          # cut off at the output limit: ask for the rest
          # after a filter the next reply is a new wording of the whole, so nothing is joined to it
          if reply.finish == "content_filter":
            filtered = max(filtered, reply.text, key=len)
            head = ""
          else:
            head += reply.text
          continued += 1
          empty = thought_out = 0
          if reply.finish == "content_filter":
            prompt = ("Your reply was stopped by a content filter. Write your complete answer again from the start,"
                      " in your own words, without quoting source text.")
          elif continued == CONTINUE_ROUNDS:
            prompt = (
                f"Your reply was cut off at the {self.max_output}-token output limit. This is your last"
                " continuation round: finish concisely now with the remaining key results and deliverables"
                " so your reply is not cut off, and put long content in files with write_file."
            )
          else:
            prompt = (
                f"Your reply was cut off at the {self.max_output}-token output limit. Continue where it stopped,"
                " and put long content in files with write_file rather than in a reply."
            )
          self.messages.append({"role": "user", "content": prompt})
          continue
        if reply.finish == "content_filter":
          text = visible(max(filtered, reply.text, key=len))
        await self.session.log(
            f"warning: reply still truncated at finish={reply.finish} after {CONTINUE_ROUNDS} continuation rounds"
            f" ({len(text)} chars)"
        )
        self.event("reply_truncated", continued=continued, chars=len(text), max_output=self.max_output)
      if wrote:
        head, continued, thought_out = "", 0, 0
      if text and self.tool_calls_run and self.narrations < NARRATE_ROUNDS and announces_work(text) and (
          left is None or left > FINISH_CHECK_MIN_SEC) and (len(text) <= 1500 or await self.missing_outputs()):
        # a reply that only says what it will do next: it is not the answer, so send it on without
        # using up a finish round; preserve a fallback copy in case the next model call fails.
        self.narrations += 1
        empty = 0
        if len(text) >= len(narration_fallback):
          narration_fallback = text
        await self.session.log(f"a reply that announces work was sent on ({self.narrations} of {NARRATE_ROUNDS})")
        self.messages.append({"role": "user", "content": (
            "That reply says what you will do next. Do it now by calling your tools; answer only when the"
            " deliverables exist, and then give your complete final answer.")})
        continue
      if reply.finish == "malformed_function_call":
        # counted apart from empty replies: this is mostly one large file written late in a run
        malformed += 1
        if malformed >= MALFORMED_MAX:
          if not self.session.final_message and narration_fallback:
            self.session.final_message = narration_fallback
          return await self._exit(await self.finish("The model's tool calls keep failing."))
        await self.session.log(f"model returned malformed_function_call ({malformed} in a row)")
        narration_fallback = max(narration_fallback, text, key=len)  # what it wrote may be the rest of the answer
        note = ("Your last tool call was malformed and did not execute. Retry with valid JSON arguments"
                " (write large payloads in smaller chunks or via a short script).")
        if malformed >= 2:
          self.effort_once = self.lower_effort("medium")
          note = ("Your tool calls keep arriving malformed, and none of them ran. Do not pass a whole large file in one call:"
                  " write it with bash in parts (cat >> file <<'EOF', about 200 lines at a time) or with a short Python script.")
        self.messages.append({"role": "user", "content": note})
        continue
      limit = EMPTY_PERSIST if left is not None and self.time_total and left > EMPTY_TIME_SHARE * self.time_total else 2
      if text:
        empty = malformed = 0
        narration_fallback = ""
        self.record_answer(text)
        note = await self.finish_note(text)
        if note:
          self.messages.append({"role": "user", "content": note})
          continue
        return await self._exit(self.session.final_message)
      # an empty reply: the run ends on one that follows `limit` empty replies in a row
      if empty >= limit:
        # the model has stopped answering: the finish check gets one look before the run ends
        if visible(head):
          self.record_answer(visible(head))  # the start of an answer is better than none
        note = "" if self.empty_checked else await self.finish_note("")
        file_note_exit = bool(
            note
            and getattr(self, "checked_at", -1) == self.tool_calls_run
            and (getattr(self, "file_faults", None) or getattr(self, "missing_left", None))
        )
        if file_note_exit and empty_retries < 1:
          empty_retries += 1
        else:
          self.empty_checked = True
        if not note:
          if not self.session.final_message and narration_fallback:
            self.session.final_message = narration_fallback
          return await self._exit(self.session.final_message)
        empty = thought_out = 0
        self.messages.append({"role": "user", "content": note})
        continue
      if reply.finish == "content_filter" and blocked < CONTINUE_ROUNDS:
        blocked += 1
        self.messages.append({"role": "user", "content": "Your reply was blocked by a content filter before any text"
                              " arrived. Write it again in your own words; quote no source text."})
        continue
      empty += 1
      if reply.finish == "length" and self.effort:
        # with two tries left at most, the effort steps down at once, so that the lower ones are reached
        idx = min(thought_out + (1 if limit <= 2 else 0), len(LENGTH_EFFORTS) - 1)
        self.effort_once = self.lower_effort(LENGTH_EFFORTS[idx])
        thought_out += 1
        content = (f"Your reply ran out of its output limit ({self.max_output} tokens) while thinking, before it wrote anything,"
                   " and that thinking is lost. Take one small step now and call a tool for it: let a script work out or"
                   " compare what you were weighing up, or write down the part that is settled. Leave the rest for the"
                   " next turns. If all the work is done, answer with your summary of the deliverables.")
      elif empty >= 2:
        content = ("Your last replies were empty: no text and no tool call. Do the next step now by calling a tool"
                   + (" (list the workspace and read the task's documents)." if not self.tool_calls_run
                      else " (open or write a file).")
                   + " Do not stop until the deliverables the task names exist.")
      else:
        content = "Continue the task; when it is done, answer with your summary of the deliverables."
      self.messages.append({"role": "user", "content": content})

  def lower_effort(self, level: str | None) -> str | None:
    """`level`, when it is below the worker's own effort; None keeps the worker's."""
    own = self.effort.get("reasoning_effort")
    if level is None or own not in EFFORT_ORDER or EFFORT_ORDER.index(level) >= EFFORT_ORDER.index(own):
      return None
    return level

  def _mcp_tool_name(self, call: dict[str, Any], args: Any) -> str | None:
    name = call["name"]
    if name in self.mcp:
      return name
    if name == "mcp_call" and isinstance(args, dict) and isinstance(args.get("tool"), str) and args["tool"] in self.mcp:
      return args["tool"]
    return None

  def parallel_ok(self, call: dict[str, Any], args: Any) -> bool:
    """Whether a call only reads, so it may run at the same time as its neighbours."""
    if not isinstance(args, dict):
      return False
    name = call["name"]
    if name == "read_file":
      return True
    if name == "view_image":
      return True
    mcp_name = self._mcp_tool_name(call, args)
    if mcp_name:
      tool_def = self.mcp[mcp_name][1]
      if "download" in str(tool_def.get("name", "")).lower():
        return False
      return is_read_only(tool_def, args if name in self.mcp else as_object(args.get("arguments")))
    return False

  def repeat_note(self, name: str, args: Any, result: str) -> str:
    """A word on a call that gives the same result for the third time while nothing new came of any other: a loop."""
    if name in ("todo", "view_image") or not isinstance(args, dict):
      return ""
    key, seen = (hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()
                 for text in (json.dumps([name, args], sort_keys=True, default=str), str(result)))
    if (key, seen) not in self.results_seen:  # something new: an edit, another command, another result
      self.results_seen.add((key, seen))
      self.repeats = {key: 1}
      return ""
    self.repeats[key] = times = self.repeats.get(key, 0) + 1
    return (f"\n[this exact call has given this same result {times} times with nothing changed in between: unless you are"
            " waiting for something, take another way]" if times >= 3 else "")

  async def call_tool(self, call: dict[str, Any], args: Any) -> str:
    """Runs one call, or returns the parse error of arguments that were not valid JSON."""
    if not isinstance(args, dict):
      return args
    self.tools_used += 1
    self.note_touched(args)
    return await self.timed_tool(call["name"], args)

  async def run_calls(self, reply: Any, arguments: list[Any], repaired_indices: set[int] | None = None) -> None:
    """Runs a turn's tool calls, the read-only ones next to each other at once, and adds their results."""
    self.tool_calls_run += 1
    calls = list(reply.calls.values())
    results: list[Any] = [None] * len(calls)
    repaired_indices = repaired_indices or set()
    index = 0
    while index < len(calls):
      end = index + 1
      if self.parallel_ok(calls[index], arguments[index]):
        seen_views: set[str] = set()
        if calls[index]["name"] == "view_image" and isinstance(arguments[index], dict):
          seen_views.add(self.path(str(arguments[index].get("path", ""))))
        view_room = max(0, MAX_IMAGES - len(getattr(self, "pending_images", ())))
        view_count = 1 if seen_views else 0
        while end < len(calls) and self.parallel_ok(calls[end], arguments[end]):
          if calls[end]["name"] == "view_image":
            vpath = self.path(str(arguments[end].get("path", "")))
            if vpath in seen_views or view_count >= view_room:
              break
            seen_views.add(vpath)
            view_count += 1
          end += 1
      outs = await asyncio.gather(*(self.call_tool(calls[k], arguments[k]) for k in range(index, end)))
      results[index:end] = outs
      index = end
    turn_chars = 0  # the tool results this turn has added
    for idx, (call, args, result) in enumerate(zip(calls, arguments, results)):
      if isinstance(args, dict) and tool_state(result)[0]:
        self.tools_ok += 1
      if reply.finish == "length" and isinstance(args, str):
        result += f" Your reply hit the {self.max_output}-token output limit; write large files in parts."
      elif idx in repaired_indices:
        result += (
            f"\n[warning: your reply hit the {self.max_output}-token output limit and"
            f" {call['name']} arguments required JSON repair; verify the call ran as intended]"
        )
      keep = 4000 if turn_chars < TURN_RESULT_CHARS else UNREAD_KEEP
      if turn_chars + len(result) > TURN_RESULT_CHARS and len(result) > keep:
        # this turn's results are over their share of the window: the rest is kept on disk
        result = await self.stub(result, keep)
      try:  # bookkeeping: the result goes to the model whether or not it can be noted
        self.note_shown(str(result))
        repeat = self.repeat_note(call["name"], args, result)
        if repeat:
          before = result
          record = self.view_of(before) if hasattr(self, "view_of") else None
          result = before + repeat
          if hasattr(self, "rekey_view"):
            self.rekey_view(before, result)
          elif record and hasattr(self, "evidence_view"):
            self.evidence_view(result, record)
      except Exception as exc:  # pylint: disable=broad-exception-caught
        if not getattr(self, "note_failed", False):
          self.note_failed = True
          await self.session.log(f"internal error in bookkeeping: {type(exc).__name__}: {str(exc)[:200]}")
      turn_chars += len(result)
      self.messages.append({"role": "tool", "tool_call_id": call["id"], "content": result})
    left = self.session.time_left()
    meta_parts = [f"call {self.tool_calls_run}"]
    if TOKEN_BUDGET and getattr(self, "tokens_used", 0) and self.tokens_word():
      meta_parts.append(f"{self.tokens_used / 1e6:.1f}/{TOKEN_BUDGET / 1e6:.0f}M tok")
    meta = f" [{' | '.join(meta_parts)}]"
    if left is not None and left < self.finish_margin + 600 and not getattr(self, "late_said", False):
      self.late_said = True
      meta += " [under ten minutes of work left: bring every deliverable and any zip to its final state now]"
    if left is not None:
      self.add_to_last(f"\n[{int(left // 60)} minutes left]{meta}" + self.tokens_word() + await self.soft("draft_reminder", self.draft_reminder()))
    else:
      self.add_to_last(f"\n{meta.strip()}" + self.tokens_word() + await self.soft("draft_reminder", self.draft_reminder()))
    word = await self.soft("basis_word", self.basis_word(arguments))
    if word:
      self.add_to_last(word)
    self.attach_images()
    if self.next_tokens() > self.compact_at():
      await self.soft("compact", self.compact(), False)
