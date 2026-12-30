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

"""Keeps the conversation inside the model's window: compaction, images, output guard."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import os
import posixpath
import re
import openai
import taskbridge
from config import (BASIS_PATH, COMPACT_AT_TOKENS, COMPACT_LOW_SHARE, CONTEXT_FULL, CONTEXT_MARGIN, IMAGE_ERROR, IMAGE_GONE, IMAGE_HOLD,
                    IMAGE_HOLD_CHARS, IMAGE_TOKENS, INCOMPLETE, KEEP_IMAGES, KEEP_NOTES, KEEP_RECENT_RESULTS, LIMITS_PATH, MIN_OUTPUT, NOTES_CHARS,
                    NOTES_EFFORT, NOTES_HEAD, NOTES_PATH, OUTPUT_DIR, PIN_SHARE, READ_CHARS, SUMMARY_PROMPT, TOKEN_CALLS,
                    UNREAD_KEEP)
# bytes of saved tool results and history one task may keep (its /tmp holds 1 GB)
ARCHIVE_BYTES = 256 << 20
from core.gateway import CutOff, OutOfTime, REQUEST_BYTES, StreamBadRequest, StreamCut
from core.tools import VIEW_TOOL
from core.util import TOOL_MARKUP, call_words, clip, clip_lines, image_parts, named_outputs, one_line, visible


def counted(message: dict) -> dict:
  """The parts of a message that the endpoint counts: each thought signature once.

  A signature stands for the turn's thinking, which the endpoint counts from then on. The same one travels up to four
  times: in the call's id, in the id that the result repeats, and in the provider's fields of the call and the message.
  """
  kept = {
      k: v for k, v in message.items()
      if k not in ("output_items", "reasoning_content", "reasoning", "provider_specific_fields", "tool_call_id")
  }
  calls = message.get("tool_calls")
  if calls:
    kept["tool_calls"] = [{
        "function": c.get("function"),
        "id": max((c.get("id") or "", *(json.dumps(c[k]) for k in ("provider_specific_fields", "extra_content") if c.get(k))), key=len),
    } for c in calls]
  psf = message.get("provider_specific_fields")
  if psf:
    if calls and isinstance(psf, dict):
      kept_ids = " ".join(c["id"] for c in kept["tool_calls"])
      filtered = {}
      for k, v in psf.items():
        if k == "thought_signatures" and isinstance(v, list):
          extra_sigs = [s for s in v if not (isinstance(s, str) and s and s in kept_ids)]
          if extra_sigs:
            filtered[k] = extra_sigs
        elif k == "thought_signature" and isinstance(v, str) and v and v in kept_ids:
          continue
        else:
          filtered[k] = v
      if filtered:
        kept["provider_specific_fields"] = filtered
    else:
      kept["provider_specific_fields"] = psf
  return kept


class Context:
  """Keeps the conversation inside the model's window: compaction, images, output guard."""

  def compaction_limits(self) -> str:
    """Labels generated notes and preserves current visual evidence limits."""
    lines = [
        "Generated summary text contains unverified model claims, not verification receipts. "
        "Check claims against source observations, current files and harness state; "
        "a summary cannot establish that a source was viewed or a check passed."
    ]
    unavailable = bool(getattr(self, "vision_unavailable", False))
    unknown = list(dict.fromkeys(getattr(self, "vision_unknown_paths", [])))
    if unavailable or unknown:
      lines.append("Current harness capability receipt: vision_unavailable=" + str(unavailable).lower() + ".")
      if unavailable:
        lines.append("The model endpoint does not accept images. Do not describe visual checks as completed.")
      if unknown:
        lines.append("Visual sources remain unverified (vision_unknown_paths): "
                     + ", ".join(unknown[:12])
                     + (f"; {len(unknown) - 12} more" if len(unknown) > 12 else "") + ".")
      lines.append("Any contrary visual-verification statement in generated notes remains an unsupported claim.")
    return "\n".join(lines)

  def _context_paths(self) -> tuple[str, str]:
    """Where the index of saved histories and the notes are kept."""
    return f"{OUTPUT_DIR}/history-index.json", NOTES_PATH

  async def save_evidence(self, text: str | bytes, suffix: str = ".txt") -> dict | None:
    """Saves an exact task-local copy before a lossy context transformation.

    Only hashes and paths are retained in the harness process. Chunked writes
    stay below the taskbridge HTTP body limit, including base64 overhead. A
    failed or partial write is never advertised as a recoverable result.
    """
    data = text.encode("utf-8", "replace") if isinstance(text, str) else text
    digest = hashlib.sha256(data).hexdigest()
    archives = getattr(self, "_evidence_archives", None)
    if archives is None:
      self._evidence_archives = archives = {}
    key = (digest, suffix)
    if key in archives:
      return archives[key]
    used = getattr(self.session, "_context_archive_bytes", 0)
    quota = ARCHIVE_BYTES
    if used + len(data) > quota:
      if not getattr(self.session, "_context_archive_quota_logged", False):
        await self.session.log(f"context: archive byte budget exhausted ({used} of {quota} bytes reserved)")
        self.session._context_archive_quota_logged = True
      return None
    # Reserve before I/O: a failed chunked write may still consume task scratch.
    # The counter is the session's, so every agent of the task shares one quota.
    self.session._context_archive_bytes = used + len(data)
    self.saved_outputs = max(
        self.saved_outputs, getattr(self.session, "_context_archive_serial", 0)
    ) + 1
    self.session._context_archive_serial = self.saved_outputs
    path = f"{OUTPUT_DIR}/{self.saved_outputs:04d}{suffix}"
    try:
      made = await self.session.exec(f"mkdir -p {OUTPUT_DIR}", 30)
      if made.get("ok") is False or made.get("exit_code", 0) or made.get("timed_out"):
        return None
      # 6 MB becomes 8 MB in base64, leaving room for the request envelope.
      for offset in range(0, max(1, len(data)), 6_000_000):
        await self.session.write_file(
            path, data[offset:offset + 6_000_000], append=offset > 0
        )
    except taskbridge.TaskError:
      return None
    record = {
        "path": path, "sha256": digest,
        "characters": len(text) if isinstance(text, str) else None,
        "bytes": len(data), "incomplete": isinstance(text, str) and INCOMPLETE in text,
    }
    archives[key] = record
    return record

  def evidence_view(self, text: str, record: dict) -> str:
    """Registers a shortened view without trusting pointer text from a tool."""
    views = getattr(self, "_evidence_views", None)
    if views is None:
      self._evidence_views = views = {}
    views[hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()] = record
    return text

  _TRAILING_HARNESS_LINE = re.compile(
      r"\n(?:\[exact MCP result [^\n]*\]"
      r"|\[the image is saved at [^\n]*\]"
      r"|\[this exact call has given this same result [^\n]*\]"
      r"|\[\d+ minutes left\][^\n]*"
      r"|\[call \d+[^\n]*\]"
      r"|\[basis[^\n]*\]"
      r"|Your reply hit the \d+-token output limit;[^\n]*)\Z"
  )

  def rekey_view(self, old_text: str, new_text: str) -> None:
    """Moves a registered evidence-view entry from `old_text`'s hash to `new_text`'s."""
    if not old_text or old_text == new_text:
      return
    views = getattr(self, "_evidence_views", None)
    if not views:
      return
    old_key = hashlib.sha256(old_text.encode("utf-8", "replace")).hexdigest()
    record = views.get(old_key)
    if record is None:
      return
    new_key = hashlib.sha256(new_text.encode("utf-8", "replace")).hexdigest()
    views[new_key] = record
    if not any(m.get("content") == old_text for m in getattr(self, "messages", ())):
      views.pop(old_key, None)

  def receipt_of(self, text: str) -> str:
    """The receipt of the change whose result `text` is, whatever lines the harness has put after it."""
    receipts = getattr(self, "receipts", {})
    for _ in range(8):
      if text in receipts:
        return receipts[text]
      stripped = self._TRAILING_HARNESS_LINE.sub("", text)
      if stripped == text:
        break
      text = stripped
    return ""

  def view_of(self, text: str) -> dict | None:
    """The record of the saved result that `text` is a shortened view of, or None."""
    views = getattr(self, "_evidence_views", None)
    if not views:
      return None
    cur = text
    for _ in range(8):
      record = views.get(hashlib.sha256(cur.encode("utf-8", "replace")).hexdigest())
      if record is not None:
        return record
      stripped = self._TRAILING_HARNESS_LINE.sub("", cur)
      if stripped == cur:
        break
      cur = stripped
    return None

  def add_to_last(self, line: str) -> None:
    """Adds a line to the newest message, which stays a view of the result saved for it."""
    message = self.messages[-1]
    old = message["content"]
    message["content"] = old + line
    self.rekey_view(old, message["content"])

  async def guard(self, text: str, limit: int = READ_CHARS) -> str:
    """Clips `text`, first saving the whole of a long one in the task container.

    The note names the lines that are left out and the call that shows them. In the first paid
    run it only said where the whole output was: eleven were cut and not one was opened again.

    Args:
      text: Tool result.
      limit: The most characters shown.

    Returns:
      `text` if short, else its clipped form with the path of the full copy.
    """
    if len(text) <= limit:
      return text
    record = await self.save_evidence(text)
    if record is None:
      # Keeping the source lets later compaction retry the save. Silently
      # clipping here would lose evidence before the model has even read it.
      return text + "\n[context archive unavailable; this result has been kept whole]"
    path = record["path"]
    cut = INCOMPLETE in text
    view, hidden = clip_lines(text, limit)
    return self.evidence_view(
        f"{view}\n[clipped: {len(view)} of {len(text)} characters shown; full output saved to {path}"
        + ("; the evaluator cut it first, so this copy is incomplete too" if cut else "")
        + (f"; you have not seen its lines {hidden[0]}-{hidden[1]}: read_file(path=\"{path}\", start_line={hidden[0]}) shows them, "
           "grep searches them" if hidden else "; search it with grep or sed -n")
        + ". Do not run the command again for it]",
        record,
    )

  def next_tokens(self) -> int:
    """Returns the size of the next request: the last measured count plus what was added since.

    The endpoint's count of the last request does not include the tool results
    and notes appended after it, so a trigger that reads it alone runs late.
    """
    now = self.estimate_prompt_tokens()
    at = getattr(self, "measured_at", None)
    if at is None or at > len(self.messages):
      return max(now, self.prompt_tokens)
    added = self.message_tokens(self.messages[at:], tools=[])
    return max(now, self.prompt_tokens + added)

  async def stub(self, text: str, head: int = 400) -> str:
    """Returns the short form of an old tool result, with where all of it is kept.

    A result the guard already saved keeps its path. Any other is saved now, so
    nothing is lost to the cut. The wording never tells the model to run a tool
    again, which would repeat anything the tool changed.
    """
    record = self.view_of(text)
    preview = text
    lead = self.receipt_of(text)
    if record and text.startswith("[context evidence;"):
      preview = text.split("\n", 1)[1].rsplit("\n[... cut to save context.", 1)[0]
      if len(preview) <= head + 80:
        return text  # already at this excerpt budget; never archive a stub
    if record is None:
      record = await self.save_evidence(text)
    if record is None:
      return text  # never destroy the sole surviving copy
    return self.evidence_view(
        f"[context evidence; {record['characters']} characters; "
        + ("upstream output incomplete; " if record["incomplete"] else "")
        + f"sha256={record['sha256']}; the whole result is in {record['path']}: "
        + "read it with grep or sed -n]\n"
        + clip(preview if preview.startswith(lead) else lead + preview, head)
        + "\n[... cut to save context. Do not run the tool again to get it back: "
        + "a call that changed something would change it twice.]",
        record,
    )

  def estimate_prompt_tokens(self) -> int:
    """Estimates prompt token count at four JSON characters per token.

    Skips `output_items`, which repeat a Responses API turn's text and calls
    plus encrypted reasoning whose length does not track its token count, counts
    each thought signature once (`counted`) and each image as `IMAGE_TOKENS`.

    Returns:
      Estimated number of tokens in `self.messages`.
    """
    return self.message_tokens(self.messages)

  def message_tokens(self, messages: list[dict], tools: list | None = None) -> int:
    """Estimates the actual selected conversation, including multimodal text.

    Passing an empty tool list counts message deltas alone. Schema content is
    counted afresh: discovery can change a schema without changing list length.
    """
    characters = images = 0
    for m in messages:
      kept = counted(m)
      found = image_parts(m)
      if found:
        images += len(found)
        kept["content"] = [
            p for n, p in enumerate(m["content"]) if n not in found
        ]
      characters += len(json.dumps(kept, ensure_ascii=False).encode("utf-8", "replace"))
    # the tool definitions go with every request; a large catalog is most of it
    characters += len(json.dumps(self.tools if tools is None else tools, ensure_ascii=False).encode("utf-8", "replace"))
    return characters // 4 + images * IMAGE_TOKENS

  def room(self) -> int | None:
    """Returns remaining output token capacity in the known context window.

    Returns:
      Available tokens beside the prompt, or `None` if the window size is
      unknown.
    """
    return (
        self.context_window - self.next_tokens() - CONTEXT_MARGIN
        if self.context_window
        else None
    )

  def output_limit(self) -> int:
    """Computes the max output tokens to request on the next completion call.

    Returns:
      `output_ceiling`, clamped down to `room()` when known (never below
      `MIN_OUTPUT`).
    """
    room = self.room()
    return (
        self.output_ceiling
        if room is None
        else max(MIN_OUTPUT, min(self.output_ceiling, room))
    )

  def compact_at(self) -> int:
    """Returns the prompt token threshold at which to trigger compaction.

    Returns:
      `COMPACT_AT_TOKENS`, or a lower threshold when the known context window
      requires more room for output, or when the token budget has no room left
      for `TOKEN_CALLS` more calls of that size.
    """
    if self.context_window:
      room = min(self.output_ceiling, self.context_window // 2)
      least = self.context_window // 4
      at = max(least, min(COMPACT_AT_TOKENS, self.context_window - room - CONTEXT_MARGIN))
    else:
      at, least = COMPACT_AT_TOKENS, COMPACT_AT_TOKENS // 4
    left = self.tokens_left()
    return at if left is None else max(least, min(at, left // TOKEN_CALLS))

  def attach_images(self) -> None:
    """Appends the images opened this turn, dropping the older half when they are too many or too large for a request."""
    if not self.pending_images:
      return
    held = [len(m["content"][n]["image_url"]["url"]) for m in self.messages for n in image_parts(m)]
    new = sum(len(url) for _, url in self.pending_images)
    text_bytes = len(json.dumps(self.messages, ensure_ascii=False).encode("utf-8")) - sum(held)
    tools_bytes = len(json.dumps(getattr(self, "tools", []), ensure_ascii=False).encode("utf-8"))
    max_hold = IMAGE_HOLD
    if self.context_window:
      max_hold = max(1, min(IMAGE_HOLD, (self.compact_at() // 2) // max(1, IMAGE_TOKENS)))
    room = max(0, min(IMAGE_HOLD_CHARS, getattr(self, "image_room", IMAGE_HOLD_CHARS), REQUEST_BYTES - (1 << 20) - text_bytes - tools_bytes))
    if held and (len(held) + len(self.pending_images) > max_hold or sum(held) + new > room):
      keep, size = 0, new
      half_count = max(1, max_hold // 2)
      for chars in reversed(held):
        size += chars
        if size > room // 2 or keep + len(self.pending_images) >= half_count:
          break
        keep += 1
      # Only floor at KEEP_IMAGES if those held images plus new images actually fit in room.
      floor = min(KEEP_IMAGES, half_count)
      if sum(held[-floor:]) + new > room if floor else True:
        floor = keep
      self.drop_old_images(max(keep, floor if size <= room else 0))
    dropped = []
    if new > room:
      # Cap incoming batch so a single first batch cannot exceed REQUEST_BYTES.
      kept_new, used_new = [], 0
      for label, url in self.pending_images:
        if kept_new and used_new + len(url) > room:
          break
        kept_new.append((label, url))
        used_new += len(url)
      dropped = [label for label, _ in self.pending_images[len(kept_new):]]
      self.pending_images = kept_new
    content = [{"type": "text", "text": "Images from view_image:"}]
    if dropped:
      content.append({"type": "text", "text": f"Not shown, for room: {'; '.join(dropped)}. View them again, one at a time."})
    for label, url in self.pending_images:
      content.append({"type": "text", "text": label})
      content.append({"type": "image_url", "image_url": {"url": url}})
    self.messages.append({"role": "user", "content": content})
    self.pending_images = []

  def unseen_image_labels(self) -> list[str]:
    """The files of the images sent since the model last answered, which it has not seen."""
    last = max((n for n, m in enumerate(self.messages) if m["role"] == "assistant"), default=-1)
    root = (getattr(getattr(self, "intake", None), "root", "") or self.session.workdir).rstrip("/") + "/"
    labels = []
    for m in self.messages[last + 1:]:
      for n in image_parts(m):
        if n:
          label = m["content"][n - 1].get("text", "")
          label = label.rsplit(" (", 1)[0]
          label = re.sub(r", region \[[^\]]*\]$", "", label)
          label = posixpath.normpath(re.sub(r", page \d+$", "", label))
          label = label[len(root):] if label.startswith(root) else label  # as the scan names it
          if label and label != "." and label not in labels:
            labels.append(label)
    return labels

  def _recalibrate_after_shrink(self, before_est: int, anchored: int) -> None:
    """Preserves positive provider calibration after shrinking without overcounting.

    The new count covers every message now held, so only what is added later counts on top of it.
    """
    after = self.estimate_prompt_tokens()
    self.prompt_tokens = max(after, anchored - max(0, before_est - after))
    self.measured_at = len(self.messages)

  def drop_old_images(self, keep: int, end: int | None = None) -> int:
    """Replaces all but the newest `keep` images (before `end`) with a note."""
    held = [(m, n) for m in self.messages[:end] for n in image_parts(m)]
    old = held[: max(0, len(held) - keep)]
    before = self.estimate_prompt_tokens() if old else 0
    anchored = self.next_tokens() if old else 0
    for m, n in old:
      m["content"][n] = {"type": "text", "text": IMAGE_GONE}
    if old:
      self._recalibrate_after_shrink(before, anchored)
    return len(old)

  def drop_images(self, error: str) -> bool:
    """Gives up on images when the endpoint's error says it cannot take them.

    Args:
      error: The error message of a failed call.

    Returns:
      `True` if images were removed, so the call can be retried.
    """
    unseen_labels = self.unseen_image_labels()
    if (
        CONTEXT_FULL.search(error)
        or not IMAGE_ERROR.search(error)
        or re.search(r"(?:image|pixel)\s+(?:size|resolution|format|type|encoding)|decode|corrupt|base64", error, re.I)
        # A corrupt individual image or a transient image service error does
        # not establish that the endpoint lacks vision for the rest of a task.
        or not re.search(
            r"(?:not|does not|doesn't|cannot|can't)\s+(?:be\s+)?(?:supported|support|accept)"
            r"|unsupported|no\s+(?:vision|image|multimodal)\s+(?:support|capability)"
            r"|(?:provide|missing|load|require\w*)[^.\n]{0,60}mmproj",
            error, re.I,
        )
        or not self.drop_old_images(0)
    ):
      return False
    self.tools = [t for t in self.tools if t.get("function", {}).get("name") != "view_image"]
    self.vision_unavailable = True
    self.vision_unknown_paths = list(dict.fromkeys(unseen_labels))
    self.messages.append({
        "role": "user",
        "content": (
            "The model endpoint does not accept images, so view_image is no"
            " longer available. Get what you need from text and data instead,"
            " and say in your summary what you could not check."
            + (" Unviewed source images: " + ", ".join(self.vision_unknown_paths[:12]) if self.vision_unknown_paths else "")
        ),
    })
    return True

  async def compact(self, force: bool = False, mechanical_only: bool = False) -> bool:
    """Compacts conversation history without modifying unread tool results.

    Aims for `COMPACT_LOW_SHARE` of the threshold, so that the next turns leave
    the history alone. Truncates older read tool outputs (keeping
    `KEEP_RECENT_RESULTS` unless `force` is `True`) if that gets there, and
    otherwise summarizes older turns via a model call, from the outputs as they
    were unless the history no longer fits (`force`). When that call gives no
    usable notes, a list of the calls made by code replaces the turns. Claude's thinking blocks
    stay on the kept turns: a block's signature does not depend on the turns
    before it, and Claude refuses a tool loop whose newest turn lost its block.

    Args:
      force: Whether compaction was triggered by a context-full error.

    Returns:
      `True` if any tool results were truncated or turns were summarized.
    """
    unread = {id(m) for m in self.unread()}
    # images after the newest reply have not been seen yet
    seen = max(
        (n for n, m in enumerate(self.messages) if m["role"] == "assistant"),
        default=0,
    )
    results = [m for m in self.messages if m["role"] == "tool"]
    old = [
        m
        for m in (results if force else results[:-KEEP_RECENT_RESULTS])
        if len(m["content"]) > 600 and id(m) not in unread
    ]
    # the endpoint's own count wins when it is larger: the estimate can run low
    size = self.next_tokens()
    scale = max(1.0, size / max(1, self.estimate_prompt_tokens()))
    dropped = 0

    def now() -> int:
      return int(self.estimate_prompt_tokens() * scale)

    def evict_seen_images() -> int:
      nonlocal dropped, size, scale
      count = self.drop_old_images(KEEP_IMAGES, seen)
      if count:
        dropped += count
        size = self.next_tokens()
        scale = max(1.0, size / max(1, self.estimate_prompt_tokens()))
      return count

    async def cut_old(stop_at: int | None = None) -> int:
      before_est, anchored = self.estimate_prompt_tokens(), self.next_tokens()
      count = processed = 0
      for m in old:
        if stop_at and now() <= stop_at:
          break
        shortened = await self.stub(m["content"])
        processed += 1
        if len(shortened) < len(m["content"]):
          m["content"] = shortened
          count += 1
      old[:processed] = []
      if count or dropped:
        await self.session.log(f"context: cut {count} old tool results")
        if count:
          self._recalibrate_after_shrink(before_est, anchored)
      return count

    low = int(self.compact_at() * COMPACT_LOW_SHARE)
    # Actual stub size is ~400-char excerpt plus ~340-char header/footer (~740 chars).
    est_stub_chars = 740
    est_text_savings = int(sum(max(0, len(m["content"]) - est_stub_chars) for m in old) * scale) // 4
    seen_img_count = sum(len(image_parts(m)) for m in self.messages[:seen])
    seen_img_tokens = max(0, seen_img_count - KEEP_IMAGES) * IMAGE_TOKENS
    img_threshold = max(4 * IMAGE_TOKENS, int(self.compact_at() * 0.15))
    if not mechanical_only and seen_img_tokens > img_threshold:
      evict_seen_images()
    cut_any = bool(dropped)
    if force:
      before_force = size
      cut_any = bool(await cut_old(low if self.context_window else None)) or cut_any
      if now() > low:
        cut_any = bool(evict_seen_images()) or cut_any
      after_force = now()
      meaningful = (
          after_force <= low
          or (before_force - after_force) >= max(1000, int(before_force * 0.05))
      )
      if cut_any and meaningful and (
          not self.context_window or after_force <= self.compact_at()
      ):
        return True
      if mechanical_only:
        return cut_any  # no notes call, whatever was freed
    elif mechanical_only:
      # Never trigger a nested LLM notes call during wrap-up (`finish`, or `notes`
      # generation itself); shrink older tool payloads mechanically instead.
      cut_any = bool(await cut_old(low)) or cut_any
      if now() > low:
        cut_any = bool(evict_seen_images()) or cut_any
      if now() > self.compact_at():
        before_est, anchored = self.estimate_prompt_tokens(), self.next_tokens()
        trimmed = False
        for m in results:
          if now() <= low:
            break
          if id(m) not in unread and len(m["content"]) > 1200:
            shortened = await self.stub(m["content"], 800)
            if len(shortened) < len(m["content"]):
              m["content"] = shortened
              cut_any = True
              trimmed = True
        if trimmed:
          self._recalibrate_after_shrink(before_est, anchored)
      return cut_any
    elif size - est_text_savings <= low:
      return bool(await cut_old(low)) or cut_any  # the oldest first, and no more than it takes
    else:
      cut_any = bool(evict_seen_images()) or cut_any
      if size - est_text_savings <= low:
        return bool(await cut_old(low)) or cut_any

    async def give_up() -> bool:
      # down to `low`, not just under the threshold: each trim loses the prompt
      # cache, so it has to last for several turns
      changed = bool(await cut_old()) or cut_any
      if now() > self.compact_at():
        before_est, anchored = self.estimate_prompt_tokens(), self.next_tokens()
        trimmed = False
        for m in results[:-2]:
          if now() <= low:
            break
          if len(m["content"]) > 4000 and id(m) not in unread:
            shortened = await self.stub(m["content"], 1200)
            if len(shortened) < len(m["content"]):
              m["content"] = shortened
              changed = True
              trimmed = True
        if trimmed:
          self._recalibrate_after_shrink(before_est, anchored)
      return changed

    async def keep_turns(why: str) -> bool:
      # the turns could not be replaced: ask for notes again once the prompt has
      # grown by a tenth of the threshold, not on every turn
      self.notes_retry_at = size + self.compact_at() // 10
      await self.session.log(why)
      return await give_up()

    cut = len(self.messages) - 6
    # the kept turns must not start with tool results whose call was replaced by
    # the notes
    while cut > self.pinned + 1 and self.messages[cut]["role"] == "tool":
      cut -= 1
    if cut < self.pinned + 8:  # too few turns to be worth a notes call
      return await give_up()
    if not force and size < getattr(self, "notes_retry_at", 0):
      return await give_up()

    held = self.messages[:cut]
    notes, fault = None, ""
    notes_prompt = held + [{"role": "user", "content": self.compaction_limits() + self.todo_note() + "\n\n" + SUMMARY_PROMPT
                            + "\n\nReply directly in plain text with the notes only; do not call any tools."}]
    try:
      notes = await self.complete(
          "auto",
          messages=notes_prompt,
          effort=NOTES_EFFORT or None,
      )
      first_text = visible(notes.text) if notes else ""
      first_fault = ("the notes called tools" if getattr(notes, "calls", None) else "") or self.notes_fault(notes.finish, first_text)
      if first_fault and (getattr(notes, "calls", None) or not first_text):
        # Fall back to tool_choice="none" so gateway plain_fallback/plain_nudge defenses run.
        retry = await self.complete(
            "none",
            messages=notes_prompt,
            effort=NOTES_EFFORT or None,
        )
        retry_text = visible(retry.text) if retry else ""
        if retry_text and not self.notes_fault(retry.finish, retry_text):
          notes = retry
        elif not first_text:
          notes = retry
    except (OutOfTime, CutOff):
      # the closing summary is next, and is quickest from the prompt as it stands
      await self.session.log("context: no time left for notes")
      return cut_any
    except (
        openai.APIError,
        StreamBadRequest,
        StreamCut,
        asyncio.TimeoutError,
    ) as exc:
      fault = f"the notes failed ({str(exc)[:200]})"
    text = visible(notes.text) if notes else ""
    if getattr(notes, "calls", None) and not fault:
      fault = "the notes called tools"
    fault = fault or self.notes_fault(notes.finish, text)
    calls: list[str] = []  # the calls since the model's last notes, when the code lists them
    if fault:
      # Turns kept for want of notes would leave the prompt at its threshold, and
      # every turn after them would lose the cache. A list made by code stands in.
      await self.session.log(f"context: {fault}, so the code lists the turns")
      calls = self.call_list + await self.list_calls(self.messages[self.pinned:cut], self.call_list)
      text = self.listed_notes(calls)
    elif notes.finish == "length":
      text += "\n[These notes stop here, at the output limit. What they do not cover is in the saved history.]"
    before = self.estimate_prompt_tokens()
    anchored_before = self.next_tokens()
    backup = self.messages
    saved = ""
    kept_notes = list(self.notes_texts)
    # Notes are an index of decisions, not the canonical source. Keep the exact
    # removed messages (call IDs, receipts, signed fields and image labels
    # included) in task scratch before replacing any of them.
    prev_archive_bytes = getattr(self.session, "_context_archive_bytes", 0)
    prev_archive_keys = set(getattr(self, "_evidence_archives", {}))
    history = await self.save_evidence(
        json.dumps(self.messages[self.pinned:cut], ensure_ascii=False), ".json"
    )
    if history is None:
      return await keep_turns("context: exact history could not be saved; keeping the turns")

    async def rollback_history() -> None:
      key = (history["sha256"], ".json")
      if key in prev_archive_keys:
        return
      removed = False
      try:
        res = await self.session.exec(f"rm -f {json.dumps(history['path'])}", 15)
        removed = not (isinstance(res, dict) and (res.get("ok") is False or res.get("exit_code", 0) or res.get("timed_out")))
      except Exception:  # pylint: disable=broad-exception-caught
        removed = False
      if removed:
        try:
          await self.session.write_file(self._context_paths()[0], json.dumps(list(getattr(self, "_history_archives", []))))
        except taskbridge.TaskError:
          pass
        getattr(self, "_evidence_archives", {}).pop(key, None)
        cur_bytes = getattr(self.session, "_context_archive_bytes", prev_archive_bytes)
        self.session._context_archive_bytes = max(0, cur_bytes - int(history.get("bytes") or 0))
        if getattr(self.session, "_context_archive_bytes", 0) < ARCHIVE_BYTES:
          self.session._context_archive_quota_logged = False

    archives = list(getattr(self, "_history_archives", [])) + [history]
    index_path, notes_path = self._context_paths()
    try:
      await self.session.write_file(index_path, json.dumps(archives))
    except taskbridge.TaskError:
      await rollback_history()
      return await keep_turns("context: history index could not be saved; keeping the turns")
    images_stripped = any(
        isinstance(m.get("content"), list)
        and any(isinstance(p, dict) and p.get("text") == IMAGE_GONE for p in m["content"])
        for m in self.messages[self.pinned:cut]
    )
    history_note = (
        f"\n\nExact removed messages are saved to {history['path']}. "
        + ("(Text and tool receipts are archived; previously evicted binary image payloads were omitted—reopen source files with view_image if needed.) "
           if images_stripped else "")
        + f"All earlier history archives are indexed in {index_path}. "
        "Read these task-local files for exact evidence; do not repeat a mutation to recover its result."
    )
    self.notes_texts.append(text)
    text = self.joined_notes(max_blocks=KEEP_NOTES)
    saved = f"; all of them are saved in {notes_path}"
    # Tail stubbing is tentative until the shrink check accepts the candidate.
    # Copy the candidate, keeping the original dictionaries for rollback and
    # give_up()'s references. Carry unread identities onto their copies so an
    # unseen receipt is never mistaken for an already-read result.
    retained = copy.deepcopy(self.messages[cut:])
    retained_unread = {id(candidate) for original, candidate in zip(self.messages[cut:], retained)
                       if id(original) in unread}
    self.messages = (
        self.messages[: self.pinned]
        + [{
            "role": "user",
            "content": (
                NOTES_HEAD + " (earlier "
                f"turns were removed to save context{saved}):\n"
                + self.compaction_limits()
                + ("\n\n" if fault else "\n\nLLM summary (unverified claims):\n")
                + text
                + history_note
                + self.deliverables_note()
                + self.todo_note()
            ),
        }]
        + retained
    )
    if now() > low:
      # Also stub oversized already-read tool outputs in the kept tail so large
      # recent file reads (e.g. inside KEEP_RECENT_RESULTS) don't keep context
      # right against the compaction ceiling.
      for m in self.messages[self.pinned + 1 :]:
        if now() <= low:
          break
        if m.get("role") == "tool" and id(m) not in retained_unread and len(m["content"]) > 4000:
          shortened = await self.stub(m["content"], 1200)
          if len(shortened) < len(m["content"]):
            m["content"] = shortened
    after = self.estimate_prompt_tokens()
    if after >= before * 0.95:
      # a replacement that does not make the request smaller is not a compaction
      self.messages, self.notes_texts = backup, kept_notes
      await rollback_history()
      return await keep_turns(f"context: the notes would not shrink the request ({before} to {after} tokens), so the turns are kept")
    try:
      await self.session.write_file(
          notes_path,
          "\n\n".join(f"## Notes {i + 1}\n{t}" for i, t in enumerate(self.notes_texts)),
      )
    except taskbridge.TaskError:
      # The exact-history archive still preserves the canonical evidence.
      # Never advertise a notes file that failed to update.
      self.messages[self.pinned]["content"] = self.messages[self.pinned]["content"].replace(
          saved, "; the notes file could not be updated", 1
      )
      after = self.estimate_prompt_tokens()
    self._history_archives = archives
    self.call_list = calls
    if not fault:
      self.own_notes = visible(notes.text)
    await self.session.log(
        f"context: replaced {cut - self.pinned} messages with "
        + ("a list of their calls" if fault else "notes")
    )
    self._recalibrate_after_shrink(before, anchored_before)
    return True

  @staticmethod
  def notes_fault(finish: str | None, text: str) -> str:
    """Why notes cannot stand in for the turns they summarize, or ""."""
    if finish is None:
      return "the notes were cut short"
    if not text:
      return "the notes came back empty"
    if finish == "length" and len(text) < 2000:
      return "the notes hit the output limit"  # longer ones are kept, with a word on where they stop
    if TOOL_MARKUP.search(re.sub(r"`[^`\n]{1,60}`", lambda m: "CODE" if "<arg_key>" not in m.group(0) and "arguments" not in m.group(0) else m.group(0), text)):
      # a model that answers with a tool call is still working, not summarizing
      return "the notes came back as a tool call written as text"
    return "the notes are too short to stand in for the turns" if len(text) < 200 else ""

  async def list_calls(self, turns: list[dict], known: list[str]) -> list[str]:
    """One line for each call in `turns` that is not in `known` yet.

    A line says what was run, how its result starts and which file holds all of it.
    What the model wrote beside its calls is listed too: it can hold a decision.
    """
    lines, called = [], {}
    for m in turns:
      if m["role"] == "assistant":
        said = visible(m["content"]) if isinstance(m.get("content"), str) else ""
        line = "- you wrote: " + one_line(said, 300) if said else ""
        for call in m.get("tool_calls") or ():
          called[call.get("id")] = call_words(call.get("function") or {})
      elif m["role"] == "tool":
        text = m["content"]
        record = self.view_of(text) or (await self.save_evidence(text) if len(text) > 200 else None)
        if text.startswith("[context evidence;"):
          text = text.split("\n", 1)[-1]  # an earlier cut: the pointer is given below
        text = re.sub(r"\n(?:\[\d+ minutes left\]|\[call \d+|\[?\d+% of the time is used)[^\n]*\Z", "", text)
        line = (f"- {called.get(m.get('tool_call_id'), 'a call')} -> {one_line(text, 160)}"
                + (f" [all of it: {record['path']}]" if record else ""))
      else:
        continue
      if line and line not in known and line not in lines:
        lines.append(line)
    return lines

  def listed_notes(self, calls: list[str]) -> str:
    """Notes made by code: the last ones the model wrote, then its calls since, the newest first to be kept."""
    own = clip(self.own_notes, NOTES_CHARS // 2)
    head = "The latest turns could not be summarized, so the code lists them."
    if own:
      head += "\n\nThe last notes you wrote (unverified claims):\n" + own
    room, kept = NOTES_CHARS - len(head) - 400, []
    for line in reversed(calls):
      room -= len(line) + 1
      if room < 0:
        break
      kept.append(line)
    left_out = len(calls) - len(kept)
    return (head + "\n\nWhat you ran since, oldest first, with the start of each result (grep the file named for the rest):\n"
            + (f"({left_out} earlier calls are only in the saved history)\n" if left_out else "")
            + "\n".join(reversed(kept)))

  def deliverables_note(self) -> str:
    """Returns the files the task asks to be written, listed by code after a compaction."""
    names = self.required_outputs() if hasattr(self, "required_outputs") else named_outputs(self.session.instruction)
    text = ("\n\nFiles the task asks to be written: " + ", ".join(names[:12])) if names else ""
    if getattr(self, "basis_seen", ""):
      text += f"\n\nYour list of the requirements that bind this work: {BASIS_PATH}"
    if getattr(self, "limits_seen_at", -1) >= 0:
      text += f"\n\nYour limits checker script: {LIMITS_PATH}"
    if getattr(self, "saved_outputs", 0) > 0 or getattr(self, "_evidence_archives", None):
      text += f"\n\nSaved/spilled tool outputs and exact history archives: {OUTPUT_DIR}/"
    if getattr(self, "vision_unavailable", False):
      text += "\n\nVision is unavailable. Disclose any image-dependent checks you could not complete."
      if getattr(self, "vision_unknown_paths", []):
        text += " Unviewed source images: " + ", ".join(self.vision_unknown_paths[:12])
    return text

  def joined_notes(self, max_blocks: int | None = None) -> str:
    """Returns recent notes within the full character budget, labels included.

    Retains the newest note in full (or clipped with both ends visible when it
    alone exceeds `NOTES_CHARS`). When adding an older note block would exceed
    the remaining budget, clips that oldest included block cleanly into the
    space left instead of dropping it wholesale.
    """
    banner = "(Where these notes differ, the later ones hold.)\n\n"
    room, parts = NOTES_CHARS, []
    for i in range(len(self.notes_texts) - 1, -1, -1):
      if max_blocks and len(parts) >= max_blocks:
        break
      t = self.notes_texts[i]
      label = f"[notes {i + 1} of {len(self.notes_texts)}]\n"
      extra_banner = len(banner) if len(parts) == 1 else 0
      sep = 2 if parts else 0
      needed = len(label) + len(t) + sep + extra_banner
      if needed > room:
        avail = room - len(label) - sep - extra_banner - 80
        min_keep = 1 if not parts else 160
        if avail < min_keep:
          break
        t = clip(t, avail)
        part = label + t
        parts.append(part)
        room -= len(part) + sep + extra_banner
        break
      part = label + t
      parts.append(part)
      room -= len(part) + sep + extra_banner
    return (banner if len(parts) > 1 else "") + "\n\n".join(reversed(parts))

  def can_pin(self, size: int) -> bool:
    """Whether the head of the conversation may grow to `size` characters."""
    return size // 4 <= self.compact_at() * PIN_SHARE

  async def cut_unread(self) -> bool:
    """Truncates unread tool results as a last resort when context is full.

    Clips each unread tool output exceeding `2 * UNREAD_KEEP` to an equal share
    of the remaining context window (or halves it when the window size is
    unknown).

    Returns:
      `True` if at least one unread tool result was shortened, else `False`.
    """
    unread = [
        m for m in self.unread()
        if len(m["content"]) > 2 * UNREAD_KEEP
    ]
    if not unread:
      return bool(self.drop_old_images(1))
    share = None
    if self.context_window:
      rest = (
          self.estimate_prompt_tokens()
          - sum(len(m["content"]) for m in unread) // 4
      )
      share = (self.compact_at() - rest) * 4 // len(unread)
    before_est, anchored = self.estimate_prompt_tokens(), self.next_tokens()
    changed = False
    for m in unread:
      size = len(m["content"])
      # a share within 100 characters of the size would barely shrink it
      keep = size // 2 if share is None or share >= size - 100 else share
      # New tool results have not been read yet. A bounded excerpt is safe only
      # when the complete receipt has a stable, visible retrieval address.
      shortened = await self.stub(m["content"], max(UNREAD_KEEP, keep))
      if len(shortened) < size:
        m["content"] = shortened
        changed = True
    if changed:
      self._recalibrate_after_shrink(before_est, anchored)
    return changed
