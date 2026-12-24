"""Opt-in visible-transcript entrypoint; the default serve.py is unchanged.

Stage only: replace {src}/serve.py with {src}/diagnostic_serve.py in the
candidate submission.yaml. Watcher must retain uncapped live Docker logs and
copy /tmp/ple-visible-transcript.jsonl before cleanup: kit serve.log is 4 MiB,
Docker log rotation is 8 MB x 2. Decode with visible_transcript.py.

Completed reply text/native calls and model-facing observations are retained
subject to credential redaction. Interrupted partial replies and their usage
are unavailable at the stream hook; errors/end receipts explicitly name them.
"""

from __future__ import annotations

import json
import os
import shlex
import time

import taskbridge
from harness import Agent
from core.util import usage_counts
from visible_transcript import Transcript, known_secrets, project_messages, visible


MANIFEST = r'''
import hashlib,json,os,sys
root,named=sys.argv[1],json.loads(sys.argv[2]); files=[]
for folder,dirs,names in os.walk(root):
    dirs[:]=[d for d in dirs if d not in {'.git','node_modules','__pycache__','.venv'}]
    for n in names:
        p=os.path.join(folder,n)
        if os.path.isfile(p) and not os.path.islink(p):files.append(p)
out=[]; seen=set()
def describe(wanted,p):
    row={'requested':wanted,'path':p,'regular':os.path.isfile(p) and not os.path.islink(p)}
    if row['regular']:
        st=os.stat(p);row.update(bytes=st.st_size,mtime_ns=st.st_mtime_ns)
        if st.st_size<=95*(1<<20):
            h=hashlib.sha256()
            with open(p,'rb') as f:
                for block in iter(lambda:f.read(1<<20),b''):h.update(block)
            row['sha256']=h.hexdigest()
        else:row['hash_status']='not hashed: exceeds public 95MiB artifact cap'
    out.append(row);seen.add(p)
for wanted in named:
    p=wanted if os.path.isabs(wanted) else os.path.join(root,wanted)
    candidates=[p] if '/' in wanted else [f for f in files if os.path.basename(f)==wanted]
    for p in candidates or [p]:
        describe(wanted,p)
for p in sorted(files):
    if p not in seen and os.path.relpath(p,root).split('/')[0] in {'output','outputs','submission'}:
        describe(None,p)
print(json.dumps(out))
'''


class DiagnosticAgent(Agent):
  def __init__(self, session):
    super().__init__(session)
    if not hasattr(session, "_visible_trace"):
      session._visible_trace = Transcript(secrets=known_secrets(os.environ), run_id=os.environ.get("VISIBLE_TRACE_RUN_ID", ""))
      session._visible_trace.emit("transcript_start", run_id=os.environ.get("VISIBLE_TRACE_RUN_ID", ""), workdir=session.workdir,
          limits={"exec_return_bytes": 100000, "read_return_bytes": 10000000,
                  "kit_serve_log_bytes": 4 << 20, "docker_rotation": "8 MB x 2"},
          scope="Completed model reply text/native calls and model-facing observations, except credential redactions. Interrupted partial replies/usage are unavailable at this hook and reported as gaps. Upstream cuts and omitted opaque blocks remain explicit.")
    self.trace = session._visible_trace
    self.trace.agents += 1
    self.trace_agent = self.trace.agents

  def actor(self, side=False):
    return "notes" if side else getattr(self, "role", "worker")

  async def stream(self, messages, tool_choice, reserve, head=None, effort=None, *, no_tools=False):
    self.trace.calls += 1
    call = self.trace.calls
    started = time.monotonic()
    requested_effort = effort or self.effort.get("reasoning_effort", "")
    self.trace.emit("model_request", agent=self.trace_agent, actor=self.actor(messages is not self.messages), call=call,
        message_refs=[self.trace.blob(m) for m in project_messages(messages, self.trace.redact)],
        tools_ref=self.trace.blob([] if no_tools else self.tools), tool_choice=tool_choice, no_tools=no_tools, head=visible(head),
        effort=requested_effort)
    try:
      reply = await super().stream(messages, tool_choice, reserve, head, effort, no_tools=no_tools)
    except BaseException as exc:
      sent_effort = getattr(self, "sending_effort", None)
      actual_effort = sent_effort.get("reasoning_effort", "") if isinstance(sent_effort, dict) else requested_effort
      self.trace.emit("model_error", agent=self.trace_agent, actor=self.actor(messages is not self.messages), call=call,
                      seconds=time.monotonic() - started, error_type=type(exc).__name__, usage_reported=False,
                      partial_reply_unavailable=True, usage_unknown=True, effort=actual_effort,
                      visible_candidate=visible(self.session.final_message))
      raise
    sent_effort = getattr(self, "sending_effort", None)
    actual_effort = sent_effort.get("reasoning_effort", "") if isinstance(sent_effort, dict) else requested_effort
    prompt, cached, written, output = usage_counts(reply.usage)
    self.trace.emit("model_reply", agent=self.trace_agent, actor=self.actor(messages is not self.messages), call=call,
        seconds=time.monotonic() - started, finish=reply.finish, text=visible(reply.text), effort=actual_effort,
        tool_calls=[{"id": c.get("id"), "name": c.get("name"), "arguments": self.trace.redact.arguments(c.get("arguments", ""))}
                    for c in reply.calls.values()],
        usage={"input_tokens": prompt, "cache_read_tokens": cached, "cache_write_tokens": written,
               "output_tokens": output, "reported": reply.usage is not None})
    return reply

  async def run_tool(self, name, args):
    started = time.monotonic()
    self.trace.emit("tool_start", agent=self.trace_agent, actor=self.actor(), name=name, arguments=args)
    try:
      result = await super().run_tool(name, args)
    except BaseException as exc:
      self.trace.emit("tool_error", agent=self.trace_agent, actor=self.actor(), name=name,
                      seconds=time.monotonic() - started, error_type=type(exc).__name__)
      raise
    self.trace.emit("tool_result", agent=self.trace_agent, actor=self.actor(), name=name,
                    seconds=time.monotonic() - started, observation=result)
    return result

  async def leave(self, text):
    self.trace.emit("exit_requested", agent=self.trace_agent, actor=self.actor(),
                    termination_reason=getattr(self, "termination_reason", ""), finish_check=list(self.last_check),
                    finish_rounds=self.finish_rounds)
    return await super().leave(text)

  async def run(self):
    self.trace.emit("agent_start", agent=self.trace_agent, actor=self.actor())
    try:
      result = await super().run()
      self.trace.emit("agent_finish", agent=self.trace_agent, actor=self.actor(), text=visible(result),
                      termination_reason=getattr(self, "termination_reason", ""))
      return result
    except BaseException as exc:
      self.trace.emit("agent_error", agent=self.trace_agent, actor=self.actor(), error_type=type(exc).__name__)
      raise
    finally:
      try:
        remaining = self.session.time_left()
        if remaining is not None and remaining < 6:
          raise RuntimeError("manifest time unavailable")
        command = "python3 -c " + shlex.quote(MANIFEST) + " " + shlex.quote(self.root()) + " " + shlex.quote(json.dumps(self.required_outputs()))
        observed = await self.session.exec(command, min(30, int(remaining) - 2) if remaining is not None else 30)
        manifest = json.loads(observed.get("output", "")) if not observed.get("timed_out") and observed.get("exit_code", 0) == 0 else None
        self.trace.emit("output_manifest", agent=self.trace_agent, requested=self.required_outputs(), files=manifest,
                        verified=manifest is not None)
      except Exception as exc:
        self.trace.emit("output_manifest", agent=self.trace_agent, requested=self.required_outputs(), verified=False,
                        error_type=type(exc).__name__)
      self.trace.emit("transcript_end", agent=self.trace_agent, final_text=visible(self.session.final_message),
                      termination_reason=getattr(self, "termination_reason", ""))


async def solve(session):
  return await DiagnosticAgent(session).run()


if __name__ == "__main__":
  taskbridge.run(solve)
