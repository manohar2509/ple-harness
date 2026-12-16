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
import json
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

  async def guard(self, text: str) -> str:
    """Clips `text`, first saving the whole of a long one in the task container.

    Args:
      text: Tool result.

    Returns:
      `text` if short, else its clipped form with the path of the full copy.
    """
    if len(text) <= TOOL_RESULT_CHARS:
      return text
    self.saved_outputs += 1
    path = f"{OUTPUT_DIR}/{self.saved_outputs:04d}.txt"
    try:
      await self.session.exec(f"mkdir -p {OUTPUT_DIR}", 30)
      await self.session.write_file(path, text.encode("utf-8", "replace"))
    except taskbridge.TaskError:
      return clip(text) + (
          f"\n[clipped: the middle of {len(text)} characters is not shown and could not be saved]"
          if CLIP_MARK else ""
      )
    cut = INCOMPLETE in text
    shown = f"[clipped: {len(clip(text))} of {len(text)} characters shown; " if CLIP_MARK else "["
    return (
        f"{clip(text)}\n{shown}full output saved to {path}"
        + ("; the evaluator cut it first, so this copy is incomplete too" if cut and CLIP_MARK else "")
        + "; search it with grep or sed -n instead of running the command again]"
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
    added = sum(
        len(json.dumps({k: v for k, v in m.items() if k != "output_items"})) // 4
        for m in self.messages[at:]
        if not image_parts(m)
    ) + IMAGE_TOKENS * sum(len(image_parts(m)) for m in self.messages[at:])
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
    match = re.search(r"full output saved to (\S+?)[;\s]", text)
    path = match.group(1) if match else None
    if not path:
      self.saved_outputs += 1
      path = f"{OUTPUT_DIR}/{self.saved_outputs:04d}.txt"
      try:
        await self.session.exec(f"mkdir -p {OUTPUT_DIR}", 30)
        await self.session.write_file(path, text.encode("utf-8", "replace"))
      except taskbridge.TaskError:
        path = None
    return (
        text[:head]
        + f"\n[... {len(text)} characters cut to save context"
        + (f"; the whole result is in {path}: read it with grep or sed -n" if path else "")
        + ". Do not run the tool again to get it back: a call that changed something would change it twice.]"
    )

  def estimate_prompt_tokens(self) -> int:
    """Estimates prompt token count at four JSON characters per token.

    Skips `output_items`, which repeat a Responses API turn's text and calls
    plus encrypted reasoning whose length does not track its token count, and
    counts each image as `IMAGE_TOKENS`.

    Returns:
      Estimated number of tokens in `self.messages`.
    """
    characters = images = 0
    for m in self.messages:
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
      key = id(self.tools), len(self.tools)
      if getattr(self, "_schema_key", None) != key:
        self._schema_key = key
        self._schema_chars = len(json.dumps(self.tools))
      characters += self._schema_chars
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

  def drop_old_images(self, keep: int, end: int | None = None) -> int:
    """Replaces all but the newest `keep` images (before `end`) with a note."""
    held = [(m, n) for m in self.messages[:end] for n in image_parts(m)]
    old = held[: max(0, len(held) - keep)]
    for m, n in old:
      m["content"][n] = {"type": "text", "text": IMAGE_GONE}
    return len(old)

  def drop_images(self, error: str) -> bool:
    """Gives up on images when the endpoint's error says it cannot take them.

    Args:
      error: The error message of a failed call.

    Returns:
      `True` if images were removed, so the call can be retried.
    """
    if (
        CONTEXT_FULL.search(error)
        or not IMAGE_ERROR.search(error)
        or not self.drop_old_images(0)
    ):
      return False
    self.tools = [t for t in self.tools if t is not VIEW_TOOL]
    self.messages.append({
        "role": "user",
        "content": (
            "The model endpoint does not accept images, so view_image is no"
            " longer available. Get what you need from text and data instead,"
            " and say in your summary what you could not check."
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
      left, count = size, 0
      for m in old:
        if stop_at and left <= stop_at:
          break
        left -= (len(m["content"]) - 400) // 4
        m["content"] = await self.stub(m["content"])
        count += 1
      if count:
        old[:count] = []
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
    if NOTES_KEEP and self.notes_texts and self.messages[self.pinned]["content"].startswith(NOTES_HEAD):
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
    await cut_old()
    before = self.estimate_prompt_tokens()
    backup = self.messages
    saved = ""
    kept_notes = list(self.notes_texts)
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
        pass
    await self.session.log(
        f"context: replaced {cut - self.pinned} messages with notes"
    )
    self.prompt_tokens = after
    self.measured_at = None
    return True

  def deliverables_note(self) -> str:
    """Returns the files the task asks to be written, listed by code after a compaction."""
    names = named_outputs(self.session.instruction)
    return ("\n\nFiles the task asks to be written: " + ", ".join(names[:12])) if names and COMPACT_TX else ""

  def joined_notes(self) -> str:
    """Returns the notes of every compaction, the newest whole, within a limit."""
    room, parts = NOTES_CHARS, []
    for i in range(len(self.notes_texts) - 1, -1, -1):
      t = self.notes_texts[i]
      if len(t) > room:
        if room < 1500:
          break
        t = t[:room] + "\n[cut]"
      parts.append(f"[notes {i + 1} of {len(self.notes_texts)}]\n{t}")
      room -= len(t)
    return "\n\n".join(reversed(parts))

  def can_pin(self, size: int) -> bool:
    """Whether the head of the conversation may grow to `size` characters."""
    return size // 4 <= self.compact_at() * (PIN_SHARE if PIN_SHARE else 1)

  def cut_unread(self) -> bool:
    """Truncates unread tool results as a last resort when context is full.

    Clips each unread tool output exceeding `2 * UNREAD_KEEP` to an equal share
    of the remaining context window (or halves it when the window size is
    unknown).

    Returns:
      `True` if at least one unread tool result was shortened, else `False`.
    """
    unread = [m for m in self.unread() if len(m["content"]) > 2 * UNREAD_KEEP]
    if not unread:
      return bool(self.drop_old_images(1))
    share = None
    if self.context_window:
      rest = (
          self.estimate_prompt_tokens()
          - sum(len(m["content"]) for m in unread) // 4
      )
      share = (self.compact_at() - rest) * 4 // len(unread)
    for m in unread:
      size = len(m["content"])
      # a share within 100 characters of the size would barely shrink it
      keep = size // 2 if share is None or share >= size - 100 else share
      m["content"] = clip(m["content"], max(UNREAD_KEEP, keep))
    self.prompt_tokens = self.estimate_prompt_tokens()
    self.measured_at = None
    return True
