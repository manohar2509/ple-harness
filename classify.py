"""Whether an MCP call only reads: the server's annotations first, then the tool's name, then a SQL argument.

One classifier for the whole entry (standard library only, as taskbridge.py uses it too). A read may run in
parallel, be repeated and be sent again after a failure; anything doubtful is a change.
"""

from __future__ import annotations

import re
from typing import Any

# a tool whose name starts with one of these only reads
READ_WORDS = frozenset({
    "get", "list", "search", "find", "read", "query", "describe", "show",
    "fetch", "check", "view", "lookup", "count", "status", "preview", "browse",
    "inspect", "calculate", "compute", "validate", "verify", "download",
})
# a name that reads in a way that can still write a file or an object
EXPORTS = frozenset({"export"})


# a word that makes a tool change something, wherever it is in the name
WRITE_WORDS = frozenset({
    "recalculate", "dispatch",
    "send", "create", "add", "insert", "update", "edit", "write", "delete",
    "remove", "close", "submit", "post", "put", "patch", "reply", "forward",
    "upload", "move", "copy", "set", "mark", "assign", "approve", "reject",
    "save", "cancel", "archive", "rename", "merge", "run", "execute", "apply",
    "import", "append", "replace", "clear", "reset", "publish", "invite", "share",
    "lock", "unlock", "commit", "push", "stage", "sign", "book", "order", "pay",
    "charge", "transfer", "trigger", "start", "stop", "restart", "enable", "disable",
    "install", "deploy", "schedule", "claim", "release", "grant", "revoke",
    "tag", "label", "flag", "pin", "star", "restore", "convert", "generate", "render",
    "build", "compile", "train", "sync", "refresh", "retry", "resolve", "complete",
    "manage", "modify", "change", "format",  # `manage_list_formatting` changes the document
    "store", "drop", "purge", "wipe", "erase", "destroy", "notify", "persist",
    "attach", "detach", "clone", "fork", "duplicate",
    "confirm", "allocate", "finalize", "escalate", "dismiss", "upsert",
    "acknowledge", "mkdir",
    "repair", "fix", "clean", "adjust", "toggle", "vote", "rate",
    "subscribe", "unsubscribe", "pause", "resume", "abort", "kill", "terminate",
    "refund", "redeem", "reserve", "renew", "activate", "deactivate",
    "reopen", "revert", "rollback", "extract", "unzip", "backup", "migrate", "seed",
    "annotate", "transition",
})
# Words that are nouns after a read verb (get_file, read_log, list_open_tickets)
# but mutate when used as the leading verb or after "and"/"then" (view_and_log).
VERB_OR_NOUN_WRITES = frozenset({
    "record", "log", "file", "comment", "issue", "open", "link",
})
WRITE_PHRASES = re.compile(
    r"(?:^|[_-])(?:check[_-]?in|check[_-]?out|sign[_-]?in|sign[_-]?out"
    r"|log[_-]?in|log[_-]?out|opt[_-]?in|opt[_-]?out|clock[_-]?in|clock[_-]?out)(?:$|[_-])",
    re.I,
)


# a read word that is as often a noun ("crm_log_status"): it does not vouch for the words before it
WEAK_READS = frozenset({"status", "check", "preview"})
CONNECTORS = frozenset({"and", "then", "or"})
SQL_CHANGE = re.compile(r"(?is)^(?:\s|\(|--[^\n]*\n|/\*.*?\*/)*(?:(?:insert|update|delete|create|drop|alter|merge|truncate|replace|grant|revoke)\b"
                        r"|with\b.*?\b(?:insert|update|delete|merge)\b)")
# a change after the first statement: "SELECT 1; DELETE FROM assets"; what stands in quotes or comments is no statement
SQL_QUIET = re.compile(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|--[^\n]*|/\*.*?\*/", re.S)


def name_words(name: str) -> list[str]:
  return [w.lower() for w in re.findall(r"[A-Za-z][a-z]*|[A-Z]+(?![a-z])", name or "")]


def is_read_only(tool: dict[str, Any], args: Any = None) -> bool:
  """Whether calling `tool` (with `args`, when they are known) only reads."""
  annotations = tool.get("annotations")
  annotations = annotations if isinstance(annotations, dict) else {}
  if isinstance(annotations.get("readOnlyHint"), bool):
    return annotations["readOnlyHint"]
  if annotations.get("destructiveHint") is True:
    return False
  if isinstance(args, dict) and any(
      isinstance(args.get(key), str) and (SQL_CHANGE.match(args[key]) or any(
          SQL_CHANGE.match(part) or re.match(r"(?i)\s*(?:exec(?:ute)?|call)\b", part) for part in SQL_QUIET.sub(" ", args[key][:20000]).split(";")[1:]))
      for key in ("query", "sql", "statement")):
    return False
  return _name_reads(str(tool.get("name") or ""))


# the names whose first word says plainly that nothing is changed
PLAIN_READS = ("get", "list", "read", "describe", "find")


def may_retry(tool: dict[str, Any], args: Any = None) -> bool:
  """Whether a call that failed in passing may be sent a second time without asking.

  Four decisions about a call are separate. Running it beside others, and letting a reviewer make it, go by
  is_read_only. Sending it twice needs more: the server's word that it only reads or is safe to repeat, or a
  name that opens with a plain read word on a call that is_read_only also takes. query_update only looks like
  a read. Whether a change that may have run did run is settled by reading back, never by sending it again.
  """
  hints = tool.get("annotations")
  if isinstance(hints, dict) and (hints.get("readOnlyHint") is True or hints.get("idempotentHint") is True):
    return True
  first = re.split(r"[_-]", str(tool.get("name") or "").split("__")[-1].lower())[0]
  return first in PLAIN_READS and is_read_only(tool, args)


def _name_reads(name: str) -> bool:
  low = name_words(name)
  if not low or WRITE_PHRASES.search(name) or EXPORTS & set(low):
    return False
  changing = WRITE_WORDS | VERB_OR_NOUN_WRITES
  if any(low[i] in changing and low[i - 1] in CONNECTORS for i in range(1, len(low))):
    return False
  verb = next((w for w in low if w in WRITE_WORDS or w in READ_WORDS - WEAK_READS), None)
  if verb in READ_WORDS:  # `get_work_order`, `list_change_orders`: what follows the verb is what is read
    return low[0] not in VERB_OR_NOUN_WRITES
  if verb is not None:
    return False
  if low[0] in VERB_OR_NOUN_WRITES:
    return False
  if len(low) >= 2 and low[0] not in READ_WORDS and low[1] in VERB_OR_NOUN_WRITES:
    if len(low) < 3 or low[2] not in READ_WORDS - WEAK_READS:
      return False
  return any(w in READ_WORDS for w in low)
