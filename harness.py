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

"""The phase runner: one `Agent` made of the core and stage mixins."""

from __future__ import annotations

import checks
import intake
import openai
import os
import taskbridge
from typing import Any
from config import AUDIT, AUDIT_ROUNDS, AUDIT_STALL, FOLDER_NOTE, LEDGER_SEED, READ_GUARD, READ_GUARD_ROUNDS, START_ROUNDS, TASK_ROOT
from config import CLAIM_ROUNDS, EARLY_ROUNDS, EARLY_SHARE, EMPTY_PERSIST, EMPTY_TIME_SHARE, INSTRUCTION_ROUNDS, INTAKE_IMAGES, LEDGER_FRESH, REVIEW_MCP, NEXT_BUDGET, TURN_RESULT_CHARS, TEXT_CALLS, EMPTY_GATES, FINAL_ONLY_ANSWERS, HEAD_RESET, UNREAD_CYCLE, REPAIR_GUARD, REPAIR_RECHECK, LEDGER_REQUIRED, TEXT_CALLS_STRICT, START_MANIFEST_ON, LENGTH_EFFORT, LENGTH_PERSIST, STRICT_READS, TOOL_ERROR_CLASSES, TOOL_ERRORS_CLASSED, TOOL_ERRORS_PLAIN, SHEET_HINT, SHEET_VALUES, ANNOUNCE_ROUNDS, ANNOUNCES_WORK, CHECK_ROUNDS, CODE_CHECK_ROUNDS, EFFORT, FINISH_MARGIN_SEC, LEDGER, LEDGER_HINT, LEDGER_PATH, MODEL, OUTPUT_CHECK, RESPONSES_MODELS, START_MARK, SYSTEM, UNREAD_CHARS, UNREAD_ROUNDS, VIEW_IMAGES, VISION_HINT
from core.actions import Actions, is_read_only, text_calls_on
from core.budget import Budget
from core.context import Context
from core.gateway import CutOff, Gateway, OutOfTime, StreamBadRequest, StreamCut, recover_text_tool_call
from core.tools import MCPServer, TOOLS, Tools, VIEW_TOOL
from core.telemetry import Telemetry
from core.util import parse_arguments, visible
from stages.intake import Intake
from stages.ledger import LEDGER_TOOL, Ledger
from stages.quality import Quality
from stages.review import Review
from config import REVIEW_MAX_CALLS


class Agent(Gateway, Context, Tools, Actions, Budget, Telemetry, Intake, Ledger, Quality, Review):
  """Manages the conversation, tool execution, and context compaction loop."""

  def __init__(self, session: taskbridge.Session):
    self.session = session
    self.tools = list(TOOLS) + ([VIEW_TOOL] if VIEW_IMAGES else [])
    if LEDGER:
      self.tools.append(LEDGER_TOOL)
    self.ledger: dict[str, dict[str, str]] = {}
    self.ledger_checked = False
    self.shown_unread: set[str] = set()  # unread documents already shown
    self.repair_rechecked = False  # the repair got one look for faults
    self.verdict: dict[str, str] = {}  # the last review: state and artifact hash
    self.ledger_asked = False  # the empty list was pointed out once
    self.reviews = 0
    # seconds a reviewer must leave for the repair (None: this is the worker)
    self.reserve: float | None = None
    self.extra_task = ""
    # images view_image has opened, to follow this turn's tool results
    self.pending_images: list[tuple[str, str]] = []
    self.mcp: dict[str, tuple[MCPServer, dict[str, Any]]] = {}
    self.messages: list[dict[str, Any]] = []
    self.prompt_tokens = 0
    # Each call asks for output_limit(): output_ceiling (MAX_OUTPUT_TOKENS,
    # lowered by shrink_output when the endpoint refuses that many), or less
    # when the context window has less room beside the prompt.
    self.output_ceiling = int(os.environ.get("MAX_OUTPUT_TOKENS", "32000"))
    # Set a tested route profile proactively; endpoint errors can refine it.
    self.context_window: int | None = int(os.environ.get("MODEL_CONTEXT_TOKENS", "0")) or None
    self.max_output = self.output_ceiling  # the limit the last call asked for
    # max_tokens once an endpoint refuses this one
    self.token_limit = "max_completion_tokens"
    # empty once an endpoint refuses it
    self.effort = {"reasoning_effort": EFFORT} if EFFORT else {}
    # whether calls go to the Responses API rather than Chat Completions
    self.responses = MODEL.lower().startswith(RESPONSES_MODELS)
    self.finish_margin = FINISH_MARGIN_SEC
    # set once an endpoint refuses `cache_control`
    self.cache_off = False
    self.saved_outputs = 0
    self.tool_calls_run = 0
    self.unchecked: list[str] = []  # what the code checks did not look at
    self.mcp_note = ""
    self.events: list[str] = []  # structured events not yet written
    self.ledger_fresh_done = False
    self.incumbent: dict | None = None  # the last passing files and their answer
    self.tools_ok = 0  # the calls that did not fail
    self.tools_used = 0  # every tool call this agent made, a reviewer's too
    self.half_time_noted = False
    # messages at the head of the conversation that compaction never removes
    self.pinned = 2
    self.notes_texts: list[str] = []  # the notes of each compaction, kept whole
    self.intake = None  # what the workspace scan found
    self.unread_rounds = 0
    self.code_check_rounds = 0
    self.instruction_rounds = 0
    self.claim_rounds = 0
    self.early_rounds = 0
    self.time_total: float | None = None  # seconds left when the loop began
    self.outputs_checked = False
    self.actions: dict[str, dict[str, Any]] = {}  # MCP calls by their key
    self.calls_made = 0  # model calls logged so far
    self.sending_effort: dict[str, str] = {}  # effort of the call in flight
    self.empty_gated = False  # the finish checks ran before an empty-turn exit
    self.effort_once: str | None = None  # effort for the next call only
    self.named_text = ""  # text of the files the instruction names
    self.repairing = False  # a reviewer's findings are being repaired
    self.review_faults: list[str] | None = None  # the faults themselves
    self.review_baseline: int | None = None  # faults when the review began
    self.review_answer = ""  # the worker's answer when the review began
    self.task_root = ""  # the task folder, when the instruction names one (see find_task_root)
    self.start_rounds = 0  # replies sent back because no tool had run yet
    self.audit_rounds = 0  # completion audits sent
    self.audit_stalls = 0  # audits answered without running a tool
    self.audit_calls_at = -1  # tool_calls_run when the last audit was sent
    self.audit_open: list[str] = []  # the deficits the last audit found
    self.audit_stop_reason = ""  # a bounded audit exit is not a clean completion
    self.read_guard_hits = 0  # tool calls sent back for writing before reading
    self.audit_noted: set[str] = set()  # the check notes already sent (each is sent once)

  async def run(self) -> str:
    """Runs the agent tool-calling loop until the task is complete.

    Returns:
      The final summary message produced by the agent.
    """
    reviewing = self.reserve is not None
    mcp = (
        "" if reviewing and not REVIEW_MCP
        else await self.connect_mcp(read_only=reviewing)
    )
    self.mcp_note = mcp
    if not reviewing and TASK_ROOT:
      await self.find_task_root()
    if not reviewing and (CHECK_ROUNDS or CODE_CHECK_ROUNDS):
      try:
        await self.session.exec(
            f"mkdir -p /tmp/ple_work/scratch && touch {START_MARK}", 30
        )
        if START_MANIFEST_ON:
          await self.session.exec(checks.manifest_command(self.session.workdir), 120)
      except taskbridge.TaskError:
        pass
    budget = left = self.session.time_left()
    # time kept for the final summary: FINISH_MARGIN_SEC, or a quarter of a
    # short task's time
    self.finish_margin = (
        FINISH_MARGIN_SEC
        if left is None
        else min(FINISH_MARGIN_SEC, max(left, 0) / 4)
    )
    if reviewing:
      self.finish_margin = max(self.finish_margin, self.reserve)
    self.messages = [
        {
            "role": "system",
            "content": SYSTEM.format(
                workdir=self.root(),
                folder_note=FOLDER_NOTE if TASK_ROOT else "",
                mcp=mcp,
                vision=VISION_HINT if VIEW_IMAGES else "",
                ledger=LEDGER_HINT if LEDGER else "",
                sheets=SHEET_HINT if SHEET_VALUES else "",
                tool_errors=(
                    TOOL_ERRORS_CLASSED if TOOL_ERROR_CLASSES else TOOL_ERRORS_PLAIN
                ),
                minutes=int(left / 60) if left else "unlimited",
            ),
        },
        {"role": "user", "content": self.session.instruction},
    ]
    if reviewing:
      self.messages = await self.review_messages(left)
    else:
      await self.preflight_task_files()
      await self.preflight_named()
      await self.scan_workspace()
      if LEDGER and LEDGER_SEED and AUDIT:
        await self.seed_ledger()
    # head: the text of an answer cut off at the output limit
    nudges, head, announce_nudges = 0, "", 0
    keep_head = False  # set only where the reply asked for is the rest of a cut answer
    while True:  # every exit goes through self.leave
      if HEAD_RESET and not keep_head:
        head = ""  # a gate asked for a whole new answer: no prefix of the old one
      keep_head = False
      left = self.session.time_left()
      if self.time_total is None and left is not None:
        self.time_total = left
      if left is not None and left < self.finish_margin:
        return await self.leave(reviewing, await (
            self.review_finish("The review's time share is over.") if reviewing
            else self.finish("Time is almost up.")))
      if reviewing and ((REVIEW_MAX_CALLS and self.calls_made >= REVIEW_MAX_CALLS)
                         or getattr(self, "review_stop_requested", False)):
        await self.session.log("checker: bounded inspection ended; collecting current findings without tools")
        return await self.leave(True, await self.review_finish("The bounded inspection budget is over."))
      try:
        reply = await self.complete(
            head=None if reviewing else head, effort=self.effort_once
        )
        if not LENGTH_PERSIST or reply.calls or visible(reply.text):
          self.effort_once = None
      except OutOfTime:
        return await self.leave(reviewing, await (
            self.review_finish("The review model did not answer within its time share.") if reviewing
            else self.finish("Time is almost up, and the model is not answering.")))
      # what it streamed is the answer if the summary call fails too
      except CutOff:
        return await self.leave(reviewing, await (
            self.review_finish("The review call was interrupted.") if reviewing
            else self.finish("Time is almost up.")))
      except (openai.OpenAIError, StreamBadRequest, StreamCut) as exc:
        # Before the first reply, fail: the evaluator then runs the task again.
        if not any(m["role"] == "assistant" for m in self.messages):
          raise
        await self.session.log(f"model call failed for good: {str(exc)[:300]}")
        self.termination_reason = "model requests ended before completion could be confirmed"
        return await self.leave(reviewing, "" if reviewing else self.session.final_message)
      if not reply.calls and text_calls_on():
        allowed, vet = self.text_call_policy()
        recover_text_tool_call(reply, allowed, vet)
      raw_arguments = [str(call["arguments"] or "") for call in reply.calls.values()]
      arguments = [parse_arguments(call) for call in reply.calls.values()]
      for call, raw, parsed in zip(reply.calls.values(), raw_arguments, arguments):
        if not isinstance(parsed, dict):
          # Log rejection metadata only; the model sees detailed parse errors in its tool result.
          await self.session.log(
              f"tool call {call['name']} rejected: invalid arguments, {len(raw)} chars, finish {reply.finish}"
              f" ({str(parsed)[:160]})"
          )
          self.event("bad_arguments", name=call["name"], chars=len(raw), finish=reply.finish)
      if reply.text or reply.calls:
        # A turn with neither (its output went to hidden reasoning, or a content
        # filter stopped it) is not sent back: endpoints refuse an assistant
        # message with null content and no tool calls.
        self.messages.append(reply.message())
      text = visible(head + reply.text)
      if text and not reviewing and (not reply.calls or not FINAL_ONLY_ANSWERS):
        self.session.final_message = text
      if not reply.calls:
        if (
            reply.finish != "length"
            and ANNOUNCES_WORK.search(visible(reply.text))
            and announce_nudges < ANNOUNCE_ROUNDS
        ):
          announce_nudges += 1
          self.messages.append({
              "role": "user",
              "content": (
                  "Your reply announces work that is still to be done. Do it"
                  " now with your tools, and answer without a tool call only"
                  " when the task is complete."
              ),
          })
          continue
        if (
            START_ROUNDS
            and not reviewing
            and self.tool_calls_run == 0
            and reply.finish != "length"
            and visible(reply.text)
            and self.start_rounds < START_ROUNDS
        ):
          # nothing has been read or written yet: no finish check has anything to look at
          self.start_rounds += 1
          nudges, head = 0, ""
          await self.session.log(f"start: an answer before any tool ran, sent back ({self.start_rounds} of {START_ROUNDS})")
          self.messages.append({"role": "user", "content": (
              "No tool has run yet, so nothing is done: no file has been read or written. Start now with a tool"
              " call, for example bash to list the task folder (find . -type f | sort | head -300) or read_file"
              " on the task's instruction file, and keep working with tools until the deliverables exist."
              " Answer without a tool call only when the work is complete."
          )})
          continue
        if (
            AUDIT
            and not reviewing
            and reply.finish != "length"
            and visible(reply.text)
            # after work started, or once the start nudges are spent (or off)
            and (self.tool_calls_run > 0 or self.start_rounds >= START_ROUNDS)
        ):
          note = await self.audit_note(text)
          if note:
            nudges, head = 0, ""
            self.messages.append({"role": "user", "content": note})
            self.attach_images()
            continue
        if (
            reply.finish != "length"
            and visible(reply.text)
            and not reviewing
            and not AUDIT
            and (self.tool_calls_run > 0 or not START_ROUNDS)
            and self.intake
            and self.unread_rounds < UNREAD_ROUNDS
            and self.intake.unread()
        ):
          self.unread_rounds += 1
          self.messages.append({"role": "user", "content": await self.unread_note()})
          self.attach_images()
          continue
        if (
            reply.finish != "length"
            and visible(reply.text)
            and not reviewing
            and LEDGER
            and LEDGER_REQUIRED
            and not AUDIT
            and self.intake
            and self.intake.docs
            and not self.ledger
            and not self.ledger_asked
            and self.tool_calls_run > 0
            and (self.session.time_left() is None or self.session.time_left() > 600)
        ):
          # the model never made the list: ask once, before it finishes
          self.ledger_asked = True
          await self.session.log("requirement list is empty at the finish")
          self.messages.append({
              "role": "user",
              "content": (
                  "You have not recorded the task's requirements. Before you"
                  " finish: list every requirement the task and its governing"
                  " documents set (limits, values, formats, files to deliver)"
                  " with record_requirements, each with its source and clause."
                  " Then check each against the deliverables by opening them,"
                  " fix what fails, mark each met, and answer with your"
                  " summary."
              ),
          })
          continue
        if (
            reply.finish != "length"
            and visible(reply.text)
            and not reviewing
            and not AUDIT
            and not self.ledger_checked
            and self.open_requirements()
        ):
          self.ledger_checked = True
          open_ids = self.open_requirements()
          self.messages.append({
              "role": "user",
              "content": (
                  f"{len(open_ids)} recorded requirements are not marked met:"
                  f" {', '.join(open_ids[:60])}. See {LEDGER_PATH}. Check each"
                  " against the deliverables by opening them, fix what fails,"
                  " and update their status. Then, if the task asks for a"
                  " register, regenerate it from the list, and answer with your"
                  " summary."
              ),
          })
          continue
        if (
            reply.finish != "length"
            and visible(reply.text)
            and not reviewing
            and not AUDIT
            and LEDGER_FRESH
            and self.ledger
            and not self.ledger_fresh_done
        ):
          self.ledger_fresh_done = True
          later = await self.changed_since_ledger()
          if later:
            self.messages.append({
                "role": "user",
                "content": (
                    "These files changed after you last updated the requirement list, so"
                    " its 'met' marks may no longer hold:\n"
                    + "\n".join(f"- {p}" for p in later[:12])
                    + f"\nCheck each requirement they affect against the changed files, record the results ({LEDGER_PATH}),"
                    " and answer with your summary."
                ),
            })
            continue
        if (
            reply.finish != "length"
            and visible(reply.text)
            and not reviewing
            and not AUDIT
            and OUTPUT_CHECK
            and not self.outputs_checked
        ):
          self.outputs_checked = True
          missing = await self.missing_outputs()
          if missing:
            self.messages.append({
                "role": "user",
                "content": (
                    "These files named in the task do not exist:"
                    f" {', '.join(missing)}. If the task requires them, create"
                    " and check them now. If they are optional or delivered"
                    " another way, answer again with your summary."
                ),
            })
            continue
        if visible(reply.text) and reply.finish == "length":
          # cut off at the output limit: ask for the rest, and reset the
          # empty-turn count
          nudges, head = 0, head + reply.text
          keep_head = True
          self.messages.append({
              "role": "user",
              "content": (
                  f"Your reply was cut off at the {self.max_output}-token"
                  " output limit. Continue where it stopped, and put long"
                  " content in files with write_file rather than in a reply."
              ),
          })
          continue
        if (
            reply.finish != "length"
            and visible(reply.text)
            and not reviewing
            and not AUDIT
            and self.code_check_rounds < CODE_CHECK_ROUNDS
        ):
          faults = await self.code_faults()
          if faults:
            self.code_check_rounds += 1
            self.messages.append({
                "role": "user",
                "content": (
                    "Automatic checks of the files found these faults:\n"
                    + "\n".join(f"- {f}" for f in faults)
                    + "\nFix each in the deliverables. If one is intended or"
                    " not required, leave it. Then answer again with a summary"
                    " that is complete in itself."
                ),
            })
            continue
        if (
            reply.finish != "length"
            and visible(reply.text)
            and not reviewing
            and not AUDIT
            and self.early_rounds < EARLY_ROUNDS
            and self.time_total
            and left is not None
            and (self.time_total - left) < EARLY_SHARE * self.time_total
        ):
          self.early_rounds += 1
          used = int(self.time_total - left)
          await self.session.log(f"early finish: answer after {used} s of {int(self.time_total)} s; sent back once")
          nudges, head = 0, ""
          self.messages.append({"role": "user", "content": (
              f"You are finishing after {used // 60} minutes of a budget of {int(self.time_total) // 3600} hours."
              " Before you answer again: reread the task and list every distinct item it names (each case, circuit,"
              " section, file, question). Open the deliverable and check that each one is present and complete, with"
              " values taken from the source documents, not assumed or repeated from a template. Read the documents"
              " you have not opened that bear on them. Fix what is missing, then answer with a complete summary."
          )})
          continue
        if (
            reply.finish != "length"
            and visible(reply.text)
            and not reviewing
            and not AUDIT
            and self.tool_calls_run > 0
            and self.instruction_rounds < INSTRUCTION_ROUNDS
        ):
          note = self.instruction_note()
          if note:
            self.instruction_rounds += 1
            await self.session.log("instruction check: the task's asks sent back for a check against the files")
            nudges, head = 0, ""
            self.messages.append({"role": "user", "content": note})
            continue
        if visible(reply.text) and not reviewing and reply.finish != "length":
          if self.claim_rounds < CLAIM_ROUNDS and not AUDIT:
            claim_note = await self.final_claim_note(text)
            if claim_note:
              self.claim_rounds += 1
              self.messages.append({"role": "user", "content": claim_note})
              continue
          await self.consider_incumbent(text)
        if (
            visible(reply.text)
            and not reviewing
            and self.review_due()
        ):
          findings = await self.review()
          if findings:
            self.repairing = True
            nudges, head = 0, ""
            self.messages.append({"role": "user", "content": findings})
            continue
        if not visible(reply.text) and nudges >= 2 and not reviewing and EMPTY_GATES and not self.empty_gated:
          # two empty turns must not skip the finish checks
          self.empty_gated = True
          note = await self.empty_exit_gate()
          if note:
            nudges = 0
            self.messages.append({"role": "user", "content": note})
            continue
        # empty turns end the run after 2 in a row, or after EMPTY_PERSIST while most of the time is left
        empty_limit = 2
        if (EMPTY_PERSIST > 2 and not reviewing and left is not None and self.time_total
            and left > EMPTY_TIME_SHARE * self.time_total):
          empty_limit = EMPTY_PERSIST
        if visible(reply.text) or nudges >= empty_limit:
          if self.repairing and not reviewing and REPAIR_RECHECK and REPAIR_GUARD and not self.repair_rechecked:
            self.repair_rechecked = True
            note = await self.repair_gate()
            if note:
              nudges = 0
              self.messages.append({"role": "user", "content": note})
              continue
          return await self.leave(reviewing, text or ("" if reviewing else self.session.final_message), True)
        nudges += 1  # only consecutive empty turns end the run
        if reply.finish == "length" and LENGTH_EFFORT and self.effort:
          # its output went to hidden reasoning: think less on the next call
          self.effort_once = LENGTH_EFFORT
          self.messages.append({
              "role": "user",
              "content": (
                  "Your reply ran out of its output limit while thinking,"
                  " before it wrote anything. Think briefly, then act: call"
                  " a tool, or answer with your summary of the deliverables."
              ),
          })
          continue
        if nudges >= 2 and empty_limit > 2:
          # the model keeps answering with nothing: say what to do, and think a little more
          if self.effort and not self.effort_once:
            self.effort_once = "medium"
          self.messages.append({"role": "user", "content": (
              "Your last replies were empty: no text and no tool call. Do the next step now by calling a tool"
              + (" (list the workspace and read the task's documents)." if not self.tool_calls_run
                 else " (open or write a file).")
              + " Do not stop until the deliverables the task names exist."
          )})
          continue
        self.messages.append({
            "role": "user",
            "content": (
                "Continue the task; when it is done, answer with "
                "your summary of the deliverables."
            ),
        })
        continue
      nudges, head = 0, ""
      turn_chars = 0  # the tool results this turn has added
      for call, args in zip(reply.calls.values(), arguments):
        if self.intake and not STRICT_READS:
          self.intake.saw(call["arguments"])
        self.tools_used += isinstance(args, dict)
        early = self.write_before_read(call["name"], args) if isinstance(args, dict) else ""
        if early:
          await self.session.log(f"read guard: a write before any project document was read, sent back ({self.read_guard_hits} of {READ_GUARD_ROUNDS})")
        result = (
            early or await self.timed_tool(call["name"], args)
            if isinstance(args, dict)
            else args
        )
        if self.intake and STRICT_READS:
          self.intake.saw(call["arguments"], call["name"], result, True)
        if isinstance(args, dict) and not early and not str(result).startswith("error"):
          self.tools_ok += 1
        if reviewing:
          progress = self.review_progress_note(str(result))
          if progress:
            result = str(result) + "\n\n" + progress
        if reply.finish == "length" and isinstance(args, str):
          result += (
              f" Your reply hit the {self.max_output}-token output limit; write"
              " large files in parts."
          )
        if NEXT_BUDGET and TURN_RESULT_CHARS and isinstance(result, str):
          if turn_chars + len(result) > TURN_RESULT_CHARS and len(result) > 4000:
            # this turn's results are over their share of the window: the rest is kept on disk
            result = await self.stub(result, 4000)
          turn_chars += len(result)
        self.messages.append(
            {"role": "tool", "tool_call_id": call["id"], "content": result}
        )
      self.messages[-1]["content"] += (
          "" if reviewing else self.draft_note(budget)
      )
      left = self.session.time_left()
      if left is not None:
        if reviewing:  # its own share, not the task's
          left = max(left - self.finish_margin, 0)
        self.messages[-1]["content"] += f"\n[{int(left // 60)} minutes left]"
      self.attach_images()
      if (self.next_tokens() if NEXT_BUDGET else self.prompt_tokens) > self.compact_at():
        await self.compact()
