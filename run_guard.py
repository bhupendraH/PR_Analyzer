"""Claude Code StopFailure hook: close the backend execution when the run dies
on a Claude API error (usage limit, billing, overload, ...).

Run only by Claude Code (.claude/settings.json, hook "StopFailure"), never by
the agent. Claude Code runs it without the model, so it still works after the
usage limit is reached. It sends the same update `blob.py status` would have:
FAIL, credit_used 0, and a plain-English reason.

Skips (sends nothing) when: Windows | STATUS_API_URL unset | event is not
StopFailure | work/.status_sent exists (the run already reported, or this hook
already did) | no valid IDs in the fire payload. The IDs come only from the
first user message carrying a "transaction_id": "..." field, before the agent's
first reply; tool results, meta entries and compact summaries are never read.

Always exits 0 and prints nothing (hook output can reach the session). Writes
one line per firing to work/run_guard.log; exceptions are logged by type only.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Mapping, Optional

import blob

LOG_PATH = Path(__file__).resolve().parent / "work" / "run_guard.log"
MAX_LINES = 5000
LIMIT_ERRORS = ("rate_limit", "billing_error")
# Keep both texts identical across agents: the backend filters on the first one.
LIMIT_REASON = ("The run stopped because the Claude usage limit was reached. "
                "Please run it again after the limit resets.")
SERVICE_REASON = ("The run stopped because of a problem with the Claude service. "
                  "Please try again later.")

_RESET = re.compile(
    r"\bresets\s+(?:at\s+)?"
    r"((?:[A-Z][a-z]{2}\s+\d{1,2},?\s+(?:at\s+)?)?"   # optional date: "Dec 8, "
    r"\d{1,2}(?::\d{2})?\s?[ap]m"                       # time: "7:40pm"
    r"(?:\s+\([A-Za-z_]+(?:/[A-Za-z_+-]+)*\))?)",       # zone: "(Asia/Calcutta)"
    re.I)
_ERROR = re.compile(r"[A-Za-z0-9_]{1,64}")
_FIELDS = ("tenant_id", "agent_name", "transaction_id")
_FIELD = {name: re.compile(r'"%s"\s*:\s*"([^"\\]*)"' % name) for name in _FIELDS}


def _user_text(message) -> str:
    """Text the user typed: a string, or only the 'text' blocks (never tool results)."""
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b["text"] for b in content
                         if isinstance(b, dict) and b.get("type") == "text"
                         and isinstance(b.get("text"), str))
    return ""


def find_ids(transcript_path) -> Optional[tuple]:
    """(tenant_id, agent_name, transaction_id) from the fire payload, else None."""
    if not isinstance(transcript_path, str) or not transcript_path:
        return None
    try:
        with open(transcript_path, encoding="utf-8", errors="replace") as fh:
            for n, raw in enumerate(fh):
                if n >= MAX_LINES:
                    return None
                try:
                    entry = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(entry, dict):
                    continue
                kind = entry.get("type")
                if kind == "assistant":
                    return None
                if kind != "user" or entry.get("isMeta") or entry.get("isCompactSummary"):
                    continue
                text = _user_text(entry.get("message"))
                if not _FIELD["transaction_id"].search(text):
                    continue
                found = [_FIELD[name].search(text) for name in _FIELDS]
                if not all(found):
                    return None
                ids = tuple(m.group(1) for m in found)
                return ids if blob._ids_valid(ids) else None
    except OSError:
        return None
    return None


def fail_reason(hook: Mapping) -> str:
    if hook.get("error") not in LIMIT_ERRORS:
        return SERVICE_REASON
    for field in ("error_details", "last_assistant_message"):
        value = hook.get(field)
        m = _RESET.search(value) if isinstance(value, str) else None
        if m:
            return f"{LIMIT_REASON} Limit resets {' '.join(m.group(1).split())}."
    return LIMIT_REASON


def guard(hook: Mapping, environ: Mapping[str, str], platform: str = sys.platform,
          post: Optional[Callable] = None, sleep: Callable = time.sleep) -> Optional[str]:
    """Send the FAIL update if this firing should. Returns the log line, or None
    when the firing is not one to act on (nothing is logged then)."""
    if platform.startswith(("win", "cygwin", "msys")):
        return None
    url = environ.get("STATUS_API_URL", "")
    if not url or hook.get("hook_event_name") != "StopFailure":
        return None
    if blob.STATUS_MARKER.exists():
        return "StopFailure: skipped, status already sent"
    ids = find_ids(hook.get("transcript_path"))
    if ids is None:
        return "StopFailure: skipped, no valid IDs in transcript"
    error = hook.get("error")
    label = error if isinstance(error, str) and _ERROR.fullmatch(error) else "unknown"
    blob.write_status_marker()  # before the call: one update per run, whatever happens
    body = blob.execution_body(ids[2], "failed", [fail_reason(hook)], 0)
    reason = blob.notify_api(url, body, blob.status_headers(environ), post=post, sleep=sleep)
    result = f"ERROR status API failed ({reason})" if reason else "NOTIFIED"
    return f"StopFailure: sent FAIL for {ids[2]} ({label}): {result}"


def _log(line: str) -> None:
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with open(LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write(f"{stamp} {line}\n")
    except OSError:
        pass


def main(environ: Optional[Mapping[str, str]] = None, platform: Optional[str] = None,
         post: Optional[Callable] = None, sleep: Callable = time.sleep) -> int:
    try:
        text = sys.stdin.read()
        hook = json.loads(text) if text.strip() else None
        if not isinstance(hook, dict):
            return 0
        line = guard(hook, os.environ if environ is None else environ,
                     platform=sys.platform if platform is None else platform,
                     post=post, sleep=sleep)
    except Exception as exc:  # never log str(exc): it can carry URLs or the key
        line = f"run_guard failed: {type(exc).__name__}"
    if line:
        _log(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
