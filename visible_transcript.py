"""Checksummed, credential-redacted visible diagnostic traces; no runtime hooks.

Decode a diagnostic container log with:
  python visible_transcript.py decode serve.full.log --output visible-trace.jsonl

The normal harness never imports this module. Diagnostic traces retain only
explicitly projected visible fields. Checksums cover the redacted payload.
Completed model replies are captured. A failed/interrupted stream can lose its
partial reply at this hook; model_error and the final receipt name that gap.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time
import uuid
import zlib

MARKER = "PLE_VISIBLE_TRACE_V1 "
BACKUP = "/tmp/ple-visible-transcript.jsonl"
AUTH_FIELDS = {"authorization", "proxy-authorization", "api_key", "apikey", "api-key", "x-api-key",
               "access_token", "refresh_token", "password", "secret", "secret_access_key", "session_token"}


def visible(text):
  # Strip inline reasoning without stripping ordinary answer whitespace.
  return re.sub(r"<think>.*?(</think>|$)", "", str(text or ""), flags=re.S)


_NON_SECRET_ENV = re.compile(
    r"(?:TOKEN_LIMIT|TOKEN_BUDGET|TOKEN_COUNT|TOKEN_CAP|TOKEN_SIZE|TOKEN_MAX|TOKEN_WINDOW|TOKENIZER"
    r"|(?:MAX|MIN|COMPACT_AT|CONTEXT|MODEL_CONTEXT|OUTPUT|INPUT|PROMPT|COMPLETION|CLOSING|IMAGE)_TOKENS?)$",
    re.I,
)


def known_secrets(environment):
  """Returns values only; environment names/values are never emitted."""
  return sorted({
      v for k, v in environment.items()
      if len(v) >= 8
      and not _NON_SECRET_ENV.search(k)
      and re.search(
          r"(?:API_KEY|PROXY_KEY|(?:^|_)KEY$|PASSWORD|PASSWD|SECRET|CREDENTIAL|ACCESS_KEY"
          r"|(?:^|_)(?:AUTH_|ACCESS_|REFRESH_|SESSION_|BEARER_|API_|BOT_|CLIENT_|OAUTH_|PAT_)?TOKENS?$)",
          k, re.I,
      )
  }, key=len, reverse=True)


class Redactor:
  def __init__(self, secrets=()):
    self.secrets = tuple(secrets)

  def __call__(self, value):
    if isinstance(value, str):
      for secret in self.secrets:
        value = value.replace(secret, "[REDACTED_CREDENTIAL]")
      return value
    if isinstance(value, list):
      return [self(v) for v in value]
    if isinstance(value, dict):
      return {str(k): ("[REDACTED_AUTH_FIELD]" if str(k).casefold() in AUTH_FIELDS else self(v))
              for k, v in value.items()}
    if value is None or isinstance(value, (int, float, bool)):
      return value
    raise TypeError("diagnostic traces accept explicit JSON values only")

  def arguments(self, text):
    """Preserve original JSON spelling unless authentication fields need redaction."""
    text = str(text or "")
    try:
      parsed = json.loads(text)
      protected = self(parsed)
      if parsed != protected:
        return json.dumps(protected, ensure_ascii=True, separators=(",", ":"))
    except (ValueError, TypeError):
      pass
    return self(text)


def _project_image_block(block):
  """Replaces base64 data URIs with mime, approximate byte size, and label."""
  out = {"type": block.get("type")}
  if "detail" in block:
    out["detail"] = block["detail"]
  label = block.get("label") or block.get("name")
  if label:
    out["label"] = label
  raw_url = block.get("image_url")
  url = raw_url.get("url") if isinstance(raw_url, dict) else raw_url
  if isinstance(url, str):
    match = re.match(r"^data:([^;,]+);base64,(.*)$", url, re.S)
    if match:
      mime, payload = match.group(1), re.sub(r"\s+", "", match.group(2))
      pad = 2 if payload.endswith("==") else (1 if payload.endswith("=") else 0)
      byte_count = max(0, (len(payload) * 3) // 4 - pad)
      summary = {"mime": mime, "bytes": byte_count, "omitted": "base64 image payload omitted from trace"}
      if isinstance(raw_url, dict) and raw_url.get("detail"):
        summary["detail"] = raw_url["detail"]
      out["image_url"] = summary
    else:
      out["image_url"] = raw_url
  return out


def project_messages(messages, redactor):
  """Whitelist visible content and native calls; omit all opaque/reasoning fields."""
  result = []
  for message in messages:
    out = {"role": message.get("role", "")}
    content = message.get("content")
    if isinstance(content, str):
      out["content"] = visible(content) if out["role"] == "assistant" else content
    elif isinstance(content, list):
      blocks = []
      for block in content:
        if not isinstance(block, dict):
          continue
        kind = block.get("type")
        if kind in {"text", "input_text", "output_text"}:
          blocks.append({"type": kind, "text": visible(block.get("text", "")) if out["role"] == "assistant" else block.get("text", "")})
        elif kind in {"image_url", "input_image"}:
          blocks.append(_project_image_block(block))
        elif kind in {"thinking", "reasoning", "redacted_thinking"}:
          continue
        else:
          blocks.append({"type": kind, "diagnostic_omission": "unrecognized content block; opaque payload not logged"})
      out["content"] = blocks
    else:
      out["content"] = None
    if message.get("tool_call_id"):
      out["tool_call_id"] = message["tool_call_id"]
    if message.get("tool_calls"):
      out["tool_calls"] = [{"id": c.get("id"), "type": "function", "function": {
          "name": c.get("function", {}).get("name", ""),
          "arguments": redactor.arguments(c.get("function", {}).get("arguments", ""))}}
          for c in message["tool_calls"]]
    result.append(redactor(out))
  return result


class Transcript:
  def __init__(self, *, stream=None, backup=BACKUP, secrets=(), run_id=""):
    self.stream = stream if stream is not None else sys.stderr
    self.backup = Path(backup) if backup else None
    self.redact = Redactor(secrets)
    self.identifier, self.sequence, self.calls, self.agents = uuid.uuid4().hex, 0, 0, 0
    self.started = time.monotonic()
    self.blobs = set()
    self.gaps = []
    self.run_id = run_id

  def emit(self, kind, **fields):
    self.sequence += 1
    if kind == "model_error" and fields.get("partial_reply_unavailable"):
      self.gaps.append({"kind": "partial_model_reply_unavailable", "agent": fields.get("agent"),
                        "call": fields.get("call"), "usage_unknown": bool(fields.get("usage_unknown"))})
    if kind == "transcript_end":
      fields["capture_receipt"] = {"frames_complete_through_end": True, "known_gaps": list(self.gaps),
                                   "completed_model_replies_captured": True,
                                   "no_known_visible_capture_gaps": not bool(self.gaps),
                                   "all_received_values_captured": False,
                                   "scope": "visible fields only; hidden reasoning, headers and credentials excluded"}
    payload = self.redact({"kind": kind, "stream": self.identifier, "sequence": self.sequence,
                           "time": time.time(), "elapsed": time.monotonic() - self.started, **fields})
    raw = json.dumps(payload, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode()
    digest = hashlib.sha256(raw).hexdigest()
    encoded = base64.b64encode(zlib.compress(raw, 6)).decode("ascii")
    chunks = [encoded[i:i + 6000] for i in range(0, len(encoded), 6000)] or [""]
    lines = [MARKER + json.dumps({"stream": self.identifier, "seq": self.sequence, "part": i,
             "parts": len(chunks), "sha256": digest, "codec": "zlib+base64", "data": chunk}, separators=(",", ":"))
             for i, chunk in enumerate(chunks)]
    # Persist first: a live runner can docker-cp this file if Docker log tails
    # rotate or Harbor's 4 MiB serve.log capture drops a middle segment.
    if self.backup:
      try:
        with self.backup.open("a", encoding="utf-8") as target:
          target.write("\n".join(lines) + "\n")
          target.flush()
      except OSError:
        pass  # stderr remains the recovery channel; never break task execution
    for line in lines:
      print(line, file=self.stream, flush=True)

  def blob(self, value):
    clean = self.redact(value)
    digest = hashlib.sha256(json.dumps(clean, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    if digest not in self.blobs:
      self.blobs.add(digest)
      self.emit("visible_blob", sha256=digest, value=clean)
    return digest


def decode(lines, *, require_end=True):
  """Verifies frames and sequence completeness; returns events or raises."""
  groups = {}
  for line in lines:
    if MARKER not in line:
      continue
    frame = json.loads(line.split(MARKER, 1)[1])
    key = (frame["stream"], frame["seq"])
    group = groups.setdefault(key, {"parts": frame["parts"], "sha256": frame["sha256"], "chunks": {}})
    if group["parts"] != frame["parts"] or group["sha256"] != frame["sha256"]:
      raise ValueError("conflicting transcript frame metadata")
    old = group["chunks"].setdefault(frame["part"], frame["data"])
    if old != frame["data"]:
      raise ValueError("conflicting duplicate transcript chunk")
  if not groups:
    raise ValueError("no diagnostic transcript frames found")
  events, last, ended = [], {}, set()
  for (stream, sequence), group in sorted(groups.items()):
    if sequence != last.get(stream, 0) + 1:
      raise ValueError("missing transcript event sequence")
    last[stream] = sequence
    if set(group["chunks"]) != set(range(group["parts"])):
      raise ValueError("missing transcript chunk")
    raw = zlib.decompress(base64.b64decode("".join(group["chunks"][i] for i in range(group["parts"])), validate=True))
    if hashlib.sha256(raw).hexdigest() != group["sha256"]:
      raise ValueError("transcript checksum mismatch")
    event = json.loads(raw)
    if event["stream"] != stream or event["sequence"] != sequence:
      raise ValueError("transcript event/frame identity mismatch")
    events.append(event)
    if event["kind"] == "transcript_end":
      ended.add(stream)
  if require_end and set(last) != ended:
    raise ValueError("transcript has no end receipt; capture may be incomplete")
  return events


def main():
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("command", choices=["decode"])
  parser.add_argument("logs", nargs="+")
  parser.add_argument("--output", required=True)
  parser.add_argument("--allow-incomplete", action="store_true")
  args = parser.parse_args()
  # Combining live stderr and copied backups safely merges identical chunks.
  lines = (line for path in args.logs for line in Path(path).read_text(errors="replace").splitlines())
  events = decode(lines, require_end=not args.allow_incomplete)
  Path(args.output).write_text("".join(json.dumps(e, ensure_ascii=True) + "\n" for e in events))
  known_gaps = [g for e in events if e["kind"] == "transcript_end"
                for g in e.get("capture_receipt", {}).get("known_gaps", [])]
  print(json.dumps({"events": len(events), "streams": len({e["stream"] for e in events}),
                    "verified_chunks": True, "known_capture_gaps": len(known_gaps)}))


if __name__ == "__main__":
  main()
