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
import hashlib
import json
import os
import posixpath
import re
import openai
import taskbridge
from config import COMPACT_TX, NEXT_BUDGET, CLIP_MARK, COMPACT_POINTER, INCOMPLETE, COUNT_SCHEMAS, NOTES_CHARS, NOTES_HEAD, NOTES_KEEP, NOTES_PATH, PIN_SHARE, SIDE_EFFORT, COMPACT_AT_TOKENS, COMPACT_LOW_SHARE, CONTEXT_FULL, CONTEXT_MARGIN, IMAGE_ERROR, IMAGE_GONE, IMAGE_HOLD, IMAGE_TOKENS, KEEP_IMAGES, KEEP_RECENT_RESULTS,  MIN_OUTPUT, OUTPUT_DIR, SUMMARY_PROMPT, TOOL_RESULT_CHARS, UNREAD_KEEP
from core.gateway import OutOfTime, StreamBadRequest, StreamCut
from core.tools import VIEW_TOOL
from core.util import named_outputs, clip, image_parts, visible


class Context:
  """Keeps the conversation inside the model's window: compaction, images, output guard."""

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
    quota = max(0, int(os.environ.get("CONTEXT_ARCHIVE_BYTES", "268435456")))
    if used + len(data) > quota:
      if not getattr(self.session, "_context_archive_quota_logged", False):
        await self.session.log(f"context: archive byte budget exhausted ({used} of {quota} bytes reserved)")
        self.session._context_archive_quota_logged = True
      return None
    # Reserve before I/O: a failed chunked write may still consume task scratch.
    # The session counter also covers the worker and its isolated reviewer.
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

  async def guard(self, text: str) -> str:
    """Clips `text`, first saving the whole of a long one in the task container.

    Args:
      text: Tool result.

    Returns:
      `text` if short, else its clipped form with the path of the full copy.
    """
    if len(text) <= TOOL_RESULT_CHARS:
      return text
    record = await self.save_evidence(text)
    if record is None:
      # Keeping the source lets later compaction retry the save. Silently
      # clipping here would lose evidence before the model has even read it.
      return text + "\n[context archive unavailable; this result has been kept whole]"
    path = record["path"]
    cut = INCOMPLETE in text
    shown = f"[clipped: {len(clip(text))} of {len(text)} characters shown; " if CLIP_MARK else "["
    return self.evidence_view(
        f"{clip(text)}\n{shown}full output saved to {path}"
        + ("; the evaluator cut it first, so this copy is incomplete too" if cut and CLIP_MARK else "")
        + "; search it with grep or sed -n instead of running the command again]",
        record,
    )

  def next_tokens(self) -> int:
    """Returns the size of the next request: the last measured count plus what was added since.

    The endpoint's count of the last request does not include the tool results
    and notes appended after it, so a trigger that reads it alone runs late.
    """
    now = self.estimate_prompt_tokens()
    at = getattr(self, "measured_at", None)
    if not NEXT_BUDGET or at is None or at > len(self.messages):
      return max(now, self.prompt_tokens)
    added = self.message_tokens(self.messages[at:], tools=[])
    return max(now, self.prompt_tokens + added)

  async def stub(self, text: str, head: int = 400) -> str:
    """Returns the short form of an old tool result, with where all of it is kept.

    A result the guard already saved keeps its path. Any other is saved now, so
    nothing is lost to the cut. The wording never tells the model to run a tool
    again, which would repeat anything the tool changed.
    """
    if not COMPACT_POINTER:
      return (
          text[:400]
          + "\n[... removed to save context; run the tool again if needed ...]"
      )
    record = getattr(self, "_evidence_views", {}).get(
        hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()
    )
    preview = text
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
        + clip(preview, head)
        + "\n[... cut to save context. Do not run the tool again to get it back: "
        + "a call that changed something would change it twice.]",
        record,
    )

  def estimate_prompt_tokens(self) -> int:
    """Estimates prompt token count at four JSON characters per token.

    Skips `output_items`, which repeat a Responses API turn's text and calls
    plus encrypted reasoning whose length does not track its token count, and
    counts each image as `IMAGE_TOKENS`.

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
      kept = {k: v for k, v in m.items() if k != "output_items"}
      found = image_parts(m)
      if found:
        images += len(found)
        kept["content"] = [
            p for n, p in enumerate(m["content"]) if n not in found
        ]
      characters += len(json.dumps(kept))
    if COUNT_SCHEMAS:
      # the tool definitions go with every request; a large catalog is most of it
      characters += len(json.dumps(self.tools if tools is None else tools))
    return characters // 4 + images * IMAGE_TOKENS

  def room(self) -> int | None:
    """Returns remaining output token capacity in the known context window.

    Returns:
      Available tokens beside the prompt, or `None` if the window size is
      unknown.
    """
    return (
        self.context_window - (self.next_tokens() if NEXT_BUDGET else self.prompt_tokens) - CONTEXT_MARGIN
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
      requires more room for output.
    """
    if not self.context_window:
      return COMPACT_AT_TOKENS
    room = min(self.output_ceiling, self.context_window // 2)
    return max(
        self.context_window // 4,
        min(COMPACT_AT_TOKENS, self.context_window - room - CONTEXT_MARGIN),
    )

  def attach_images(self) -> None:
    """Appends the images opened this turn, dropping old ones past the limit."""
    if not self.pending_images:
      return
    held = sum(len(image_parts(m)) for m in self.messages)
    if held + len(self.pending_images) > IMAGE_HOLD:
      self.drop_old_images(KEEP_IMAGES)
    content = [{"type": "text", "text": "Images from view_image:"}]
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
          label = posixpath.normpath(re.sub(r", page \d+$", "", label.rsplit(" (", 1)[0]))
          label = label[len(root):] if label.startswith(root) else label  # as the scan names it
          if label and label != "." and label not in labels:
            labels.append(label)
    return labels

  def drop_old_images(self, keep: int, end: int | None = None) -> int:
    """Replaces all but the newest `keep` images (before `end`) with a note."""
    held = [(m, n) for m in self.messages[:end] for n in image_parts(m)]
    old = held[: max(0, len(held) - keep)]
    before = self.estimate_prompt_tokens() if old else 0
    anchored = self.next_tokens() if old else 0
    # Intake may have queued a source image just before an overflowing request.
    # Removing that unseen image must roll back its optimistic read receipt.
    last = max(
        (n for n, m in enumerate(self.messages) if m["role"] == "assistant"),
        default=-1,
    )
    unseen = {id(m) for m in self.messages[last + 1:]}
    source_index = getattr(self, "intake", None)
    if source_index:
      for m, n in old:
        if id(m) not in unseen or n == 0:
          continue
        label = m["content"][n - 1].get("text", "")
        label = re.sub(r", page \d+$", "", label.rsplit(" (", 1)[0])
        label = posixpath.normpath(label)
        for doc in source_index.docs:
          if label in (doc["path"], posixpath.join(getattr(source_index, "root", "") or self.session.workdir, doc["path"])):
            source_index.opened.discard(doc["path"])
    for m, n in old:
      m["content"][n] = {"type": "text", "text": IMAGE_GONE}
    if old:
      after = self.estimate_prompt_tokens()
      # Keep the provider-vs-estimator calibration while subtracting the
      # removed payload. Otherwise a now-fitting retry retains a stale full
      # prompt count and can be rejected locally forever.
      self.prompt_tokens = max(after, anchored - max(0, before - after))
      self.measured_at = len(self.messages)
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
    source_index = getattr(self, "intake", None)
    self.vision_unknown_paths = list(dict.fromkeys((
        [d["path"] for d in source_index.unread() if re.search(r"\.(png|jpe?g|tiff?|gif|bmp|webp|pdf)$", d["path"], re.I)]
        if source_index else []
    ) + unseen_labels))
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

  async def compact(self, force: bool = False) -> bool:
    """Compacts conversation history without modifying unread tool results.

    Aims for `COMPACT_LOW_SHARE` of the threshold, so that the next turns leave
    the history alone. Truncates older read tool outputs (keeping
    `KEEP_RECENT_RESULTS` unless `force` is `True`) if that gets there, and
    otherwise summarizes older turns via a model call, from the outputs as they
    were unless the history no longer fits (`force`). Claude's thinking blocks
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
    dropped = self.drop_old_images(KEEP_IMAGES, seen)
    results = [m for m in self.messages if m["role"] == "tool"]
    old = [
        m
        for m in (results if force else results[:-KEEP_RECENT_RESULTS])
        if len(m["content"]) > 600 and id(m) not in unread
    ]
    # the endpoint's own count wins when it is larger: the estimate can run low
    size = max(self.estimate_prompt_tokens(), self.prompt_tokens)

    async def cut_old(stop_at: int | None = None) -> int:
      count = processed = 0
      for m in old:
        if stop_at and self.estimate_prompt_tokens() <= stop_at:
          break
        shortened = await self.stub(m["content"])
        processed += 1
        if len(shortened) < len(m["content"]):
          m["content"] = shortened
          count += 1
      old[:processed] = []
      if count or dropped:
        await self.session.log(f"context: cut {count} old tool results")
        self.prompt_tokens = self.estimate_prompt_tokens()
        self.measured_at = None  # this count already includes every message
      return count

    low = int(self.compact_at() * COMPACT_LOW_SHARE)
    cut_any = bool(dropped)
    if force:
      cut_any = bool(await cut_old(low if self.context_window else None)) or cut_any
      if cut_any and (
          not self.context_window or self.prompt_tokens <= self.compact_at()
      ):
        return True
    elif size - sum((len(m["content"]) - 400) // 4 for m in old) <= low:
      return bool(await cut_old()) or cut_any

    async def give_up() -> bool:
      return bool(await cut_old()) or cut_any

    cut = len(self.messages) - 6
    # the kept turns must not start with tool results whose call was replaced by
    # the notes
    while cut > self.pinned + 1 and self.messages[cut]["role"] == "tool":
      cut -= 1
    if cut < self.pinned + 8:  # too few turns to be worth a notes call
      return await give_up()
    held = self.messages[:cut]
    if (NOTES_KEEP and self.notes_texts
        and isinstance(self.messages[self.pinned].get("content"), str)
        and self.messages[self.pinned]["content"].startswith(NOTES_HEAD)):
      # the earlier notes are kept as they are, not summarized again
      held = self.messages[: self.pinned] + self.messages[self.pinned + 1 : cut]
    try:
      notes = await self.complete(
          "none",
          messages=held
          + [{"role": "user", "content": SUMMARY_PROMPT}],
          effort=SIDE_EFFORT or None,
      )
    except (
        OutOfTime,
        openai.APIError,
        StreamBadRequest,
        StreamCut,
        asyncio.TimeoutError,
    ) as exc:
      await self.session.log(
          f"context: notes failed ({str(exc)[:200] or 'out of time'})"
      )
      return await give_up()
    if notes.finish is None:
      await self.session.log(
          "context: the notes were cut short, so the turns are kept"
      )
      return await give_up()
    text = visible(notes.text)
    if not text:
      await self.session.log(
          "context: the notes came back empty, so the turns are kept"
      )
      return await give_up()
    if COMPACT_TX:
      # the history is replaced only by notes that can stand in for it
      if notes.finish == "length":
        await self.session.log("context: the notes hit the output limit, so the turns are kept")
        return await give_up()
      if len(text) < 200:
        await self.session.log("context: the notes are too short to stand in for the turns, so they are kept")
        return await give_up()
    elif notes.finish == "length":
      text += "\n[the notes were cut off at the output limit]"
    before = self.estimate_prompt_tokens()
    backup = self.messages
    saved = ""
    kept_notes = list(self.notes_texts)
    # Notes are an index of decisions, not the canonical source. Keep the exact
    # removed messages (call IDs, receipts, signed fields and image labels
    # included) in task scratch before replacing any of them.
    history = await self.save_evidence(
        json.dumps(self.messages[self.pinned:cut], ensure_ascii=False), ".json"
    )
    if history is None:
      await self.session.log("context: exact history could not be saved; keeping the turns")
      return await give_up()
    archives = list(getattr(self, "_history_archives", [])) + [history]
    index_path = f"{OUTPUT_DIR}/history-index.json"
    try:
      await self.session.write_file(index_path, json.dumps(archives))
    except taskbridge.TaskError:
      await self.session.log("context: history index could not be saved; keeping the turns")
      return await give_up()
    history_note = (
        f"\n\nExact removed messages are saved to {history['path']}. "
        f"All earlier history archives are indexed in {index_path}. "
        "Read these task-local files for exact evidence; do not repeat a mutation to recover its result."
    )
    if NOTES_KEEP:
      self.notes_texts.append(text)
      text = self.joined_notes()
      saved = f"; all of them are saved in {NOTES_PATH}"
    self.messages = (
        self.messages[: self.pinned]
        + [{
            "role": "user",
            "content": (
                NOTES_HEAD + " (earlier "
                f"turns were removed to save context{saved}):\n"
                + text
                + history_note
                + self.deliverables_note()
                + self.ledger_note()
            ),
        }]
        + self.messages[cut:]
    )
    after = self.estimate_prompt_tokens()
    if COMPACT_TX and after >= before * 0.95:
      # a replacement that does not make the request smaller is not a compaction
      self.messages, self.notes_texts = backup, kept_notes
      await self.session.log(f"context: the notes would not shrink the request ({before} to {after} tokens), so the turns are kept")
      return await give_up()
    if NOTES_KEEP:
      try:
        await self.session.write_file(
            NOTES_PATH,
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
    await self.session.log(
        f"context: replaced {cut - self.pinned} messages with notes"
    )
    self.prompt_tokens = after
    self.measured_at = None
    return True

  def deliverables_note(self) -> str:
    """Returns the files the task asks to be written, listed by code after a compaction."""
    names = self.required_outputs() if hasattr(self, "required_outputs") else named_outputs(self.session.instruction)
    text = ("\n\nFiles the task asks to be written: " + ", ".join(names[:12])) if names and COMPACT_TX else ""
    if getattr(self, "vision_unavailable", False):
      text += "\n\nVision is unavailable. Disclose any image-dependent checks you could not complete."
      if getattr(self, "vision_unknown_paths", []):
        text += " Unviewed source images: " + ", ".join(self.vision_unknown_paths[:12])
    return text

  def joined_notes(self) -> str:
    """Returns recent notes within the full character budget, labels included.

    Prefer whole blocks over fragments of old notes. When a newest note alone
    is too large, expose both ends and an explicit omission marker; the exact
    source messages remain in the history archive.
    """
    room, parts = NOTES_CHARS, []
    for i in range(len(self.notes_texts) - 1, -1, -1):
      t = self.notes_texts[i]
      label = f"[notes {i + 1} of {len(self.notes_texts)}]\n"
      needed = len(label) + len(t) + (2 if parts else 0)
      if needed > room:
        if parts or room < len(label) + 100:
          break
        # clip() adds a variable-length marker; reserve room for that too.
        t = clip(t, max(1, room - len(label) - 80))
      part = label + t
      parts.append(part)
      room -= len(part) + (2 if len(parts) > 1 else 0)
    return "\n\n".join(reversed(parts))

  def can_pin(self, size: int) -> bool:
    """Whether the head of the conversation may grow to `size` characters."""
    return size // 4 <= self.compact_at() * (PIN_SHARE if PIN_SHARE else 1)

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
    self.prompt_tokens = self.estimate_prompt_tokens()
    self.measured_at = None
    return changed
