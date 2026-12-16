"""Output helpers. Every command supports --json; agents should always use it."""

from __future__ import annotations

import json
import sys
from typing import Any


def emit(payload: Any, *, as_json: bool, text: str | None = None) -> None:
    if as_json:
        print(json.dumps({"ok": True, "data": payload}, ensure_ascii=False, indent=2))
    else:
        print(text if text is not None else json.dumps(payload, ensure_ascii=False, indent=2))


def fail(message: str, *, code: str, exit_code: int, as_json: bool) -> int:
    if as_json:
        print(json.dumps({"ok": False, "error": {"code": code, "message": message}}, ensure_ascii=False, indent=2))
    else:
        print(f"error: {message}", file=sys.stderr)
    return exit_code


def format_event_line(record: dict[str, Any]) -> str:
    when = record["start"] or ""
    if record["all_day"]:
        stamp = f"{when}  all day"
    else:
        stamp = when.replace("T", " ")[:16]
    where = f"  @ {record['location']}" if record.get("location") else ""
    rec = " (repeats)" if record.get("recurring") else ""
    return f"{stamp:<22} {record['calendar']:<12} {record['title']}{where}{rec}  [{record['uid']}]"
