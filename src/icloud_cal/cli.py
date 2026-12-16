"""icloud-cal command-line interface.

Exit codes: 0 ok, 1 error, 2 usage, 3 auth failed or missing, 4 not found.
Every command accepts --json, which prints {"ok": true, "data": ...} or {"ok": false, "error": {...}}.
"""

from __future__ import annotations

import argparse
import getpass
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from icloud_cal import __version__
from icloud_cal.auth_web import run_web_auth
from icloud_cal.client import (
    ICLOUD_URL,
    AuthError,
    CliError,
    ICloudClient,
    NotFoundError,
    UsageError,
)
from icloud_cal.config import (
    config_dir,
    credentials_path,
    delete_credentials,
    load_credentials,
    save_credentials,
)
from icloud_cal.events import (
    apply_update,
    build_ics,
    component_to_record,
    matches_query,
    parse_when,
    resolve_tz,
    sort_key,
    window,
)
from icloud_cal.output import emit, fail, format_event_line

EXIT_OK, EXIT_ERROR, EXIT_USAGE, EXIT_AUTH, EXIT_NOT_FOUND = 0, 1, 2, 3, 4


# --------------------------------------------------------------------------- helpers


def _client() -> ICloudClient:
    creds = load_credentials()
    if creds is None:
        raise AuthError("not signed in. Run `icloud-cal auth` to connect your iCloud calendar.")
    return ICloudClient(creds.username, creds.app_password)


def _verify(username: str, password: str) -> None:
    ICloudClient(username, password).principal()


def _tz(args) -> Any:
    return resolve_tz(getattr(args, "tz", None))


def _read_env_file(path: Path) -> tuple[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, _, value = line.partition("=")
            values[key.strip()] = value.strip().strip('"').strip("'")
    user = values.get("ICLOUD_USERNAME", "")
    password = values.get("ICLOUD_APP_PASSWORD", "")
    if not user or not password:
        raise UsageError(f"{path} must contain ICLOUD_USERNAME and ICLOUD_APP_PASSWORD")
    return user, password


# --------------------------------------------------------------------------- auth


def cmd_auth(args) -> int:
    as_json = args.json
    if args.from_env_file:
        username, password = _read_env_file(Path(args.from_env_file).expanduser())
        _verify(username, password)
        path = save_credentials(username, password)
        emit({"account": username, "stored_at": str(path), "method": "env-file"}, as_json=as_json,
             text=f"Signed in as {username}. Stored at {path}.")
        return EXIT_OK

    if args.stdin:
        username = args.username or input("Apple ID: ").strip()
        password = sys.stdin.readline().strip()
        if not username or not password:
            raise UsageError("--stdin needs --username and the app-specific password on stdin")
        _verify(username, password)
        path = save_credentials(username, password)
        emit({"account": username, "stored_at": str(path), "method": "stdin"}, as_json=as_json,
             text=f"Signed in as {username}. Stored at {path}.")
        return EXIT_OK

    if as_json:
        # Agents get the URL as data; the page is still served until success or timeout.
        announce = lambda url: print(f'{{"ok": true, "status": "waiting", "url": "{url}"}}', flush=True)  # noqa: E731
    else:
        announce = lambda url: print(f"Open this link to connect iCloud Calendar:\n  {url}\nWaiting for sign-in (Ctrl-C to cancel)...", flush=True)  # noqa: E731

    account = run_web_auth(
        verify=_verify,
        save=save_credentials,
        host=args.host,
        port=args.port,
        open_browser=not args.no_browser,
        timeout_s=args.timeout,
        announce=announce,
    )
    if account is None:
        return fail("sign-in was not completed before the timeout", code="auth_timeout", exit_code=EXIT_AUTH, as_json=as_json)
    if not as_json:
        print(f"Signed in as {account}. Credentials stored at {credentials_path()}.")
    return EXIT_OK


def cmd_status(args) -> int:
    creds = load_credentials()
    if creds is None:
        raise AuthError("not signed in. Run `icloud-cal auth`.")
    client = ICloudClient(creds.username, creds.app_password)
    cals = client.calendars()
    data = {
        "account": creds.username,
        "credential_source": creds.source,
        "calendars": len(cals),
        "server": ICLOUD_URL,
    }
    emit(data, as_json=args.json, text=f"Signed in as {creds.username} ({creds.source}). {len(cals)} calendars.")
    return EXIT_OK


def cmd_logout(args) -> int:
    removed = delete_credentials()
    emit({"removed": removed}, as_json=args.json,
         text="Stored credentials removed." if removed else "No stored credentials found.")
    return EXIT_OK


def cmd_doctor(args) -> int:
    checks = []

    def check(name: str, ok: bool, detail: str) -> None:
        checks.append({"check": name, "ok": ok, "detail": detail})

    creds = load_credentials()
    check("credentials", creds is not None, f"source={creds.source}" if creds else "run `icloud-cal auth`")
    path = credentials_path()
    if path.exists():
        mode = oct(path.stat().st_mode & 0o777)
        check("credentials file mode", mode == "0o600", f"{path} is {mode} (want 0o600)")
    check("config dir", config_dir().exists(), str(config_dir()))
    if creds is not None:
        try:
            cals = ICloudClient(creds.username, creds.app_password).calendars()
            check("iCloud login", True, f"{len(cals)} calendars")
        except CliError as exc:
            check("iCloud login", False, str(exc))
    ok = all(c["ok"] for c in checks)
    lines = [f"{'ok ' if c['ok'] else 'FAIL'} {c['check']}: {c['detail']}" for c in checks]
    emit({"ok": ok, "checks": checks}, as_json=args.json, text="\n".join(lines))
    return EXIT_OK if ok else EXIT_ERROR


# --------------------------------------------------------------------------- calendars


def cmd_calendars(args) -> int:
    client = _client()
    rows = [{"name": name, "url": str(getattr(cal, "url", ""))} for name, cal in client.calendars()]
    text = "\n".join(f"{r['name']}" for r in rows) or "(no calendars)"
    emit(rows, as_json=args.json, text=text)
    return EXIT_OK


# --------------------------------------------------------------------------- events


def _records_in_window(client: ICloudClient, args) -> list[dict[str, Any]]:
    tz = _tz(args)
    start, end = window(args.start, args.end, args.days, tz)
    hits = client.search(start, end, args.calendar or None)
    records = []
    for cal_name, obj in hits:
        try:
            comp = obj.icalendar_component
        except Exception:  # noqa: BLE001 - skip malformed objects instead of failing the list
            continue
        if comp is None or comp.name != "VEVENT":
            continue
        records.append(component_to_record(comp, cal_name, tz))
    seen, unique = set(), []
    for rec in records:
        key = (rec["uid"], rec["start"])
        if key not in seen and matches_query(rec, args.query):
            seen.add(key)
            unique.append(rec)
    unique.sort(key=lambda r: sort_key(r, tz))
    if args.limit:
        unique = unique[: args.limit]
    return unique


def cmd_events_list(args) -> int:
    client = _client()
    records = _records_in_window(client, args)
    text = "\n".join(format_event_line(r) for r in records) or "No events in this range."
    emit(records, as_json=args.json, text=text)
    return EXIT_OK


def cmd_events_get(args) -> int:
    client = _client()
    cal_name, obj = client.find_event(args.uid)
    record = component_to_record(obj.icalendar_component, cal_name, _tz(args))
    emit(record, as_json=args.json, text=format_event_line(record))
    return EXIT_OK


def cmd_events_create(args) -> int:
    tz = _tz(args)
    client = _client()
    cal_name, cal = client.find_calendar(args.calendar) if args.calendar else _default_calendar(client)
    start = parse_when(args.start, tz)
    end = parse_when(args.end, tz) if args.end else None
    if args.all_day:
        start = start if not isinstance(start, datetime) else start.astimezone(tz).date()
        end = (end if not isinstance(end, datetime) else end.astimezone(tz).date()) if end else None
    uid, ics = build_ics(
        title=args.title,
        start=start,
        end=end,
        location=args.location,
        notes=args.notes,
        rrule=args.rrule,
    )
    client.save_new(cal, ics)
    record = component_to_record(_parse_first_vevent(ics), cal_name, tz)
    emit(record, as_json=args.json, text=f"Created: {format_event_line(record)}")
    return EXIT_OK


def _default_calendar(client: ICloudClient):
    cals = client.calendars()
    if not cals:
        raise NotFoundError("no calendars available on this account")
    return cals[0]


def _parse_first_vevent(ics: str):
    from icalendar import Calendar

    return Calendar.from_ical(ics).walk("VEVENT")[0]


def cmd_events_update(args) -> int:
    tz = _tz(args)
    client = _client()
    cal_name, obj = client.find_event(args.uid)
    start = parse_when(args.start, tz) if args.start else None
    end = parse_when(args.end, tz) if args.end else None
    new_ics = apply_update(
        obj.data,
        args.uid,
        title=args.title,
        start=start,
        end=end,
        location=args.location,
        notes=args.notes,
        rrule=args.rrule,
        tz=tz,
    )
    obj.data = new_ics
    obj.save()
    record = component_to_record(obj.icalendar_component, cal_name, tz)
    emit(record, as_json=args.json, text=f"Updated: {format_event_line(record)}")
    return EXIT_OK


def cmd_events_delete(args) -> int:
    if not args.yes:
        raise UsageError("deleting is permanent. Re-run with --yes to confirm.")
    client = _client()
    cal_name, obj = client.find_event(args.uid)
    title = component_to_record(obj.icalendar_component, cal_name, _tz(args))["title"]
    obj.delete()
    emit({"deleted": args.uid, "title": title}, as_json=args.json, text=f"Deleted: {title} [{args.uid}]")
    return EXIT_OK


# --------------------------------------------------------------------------- parser


def _common() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", help="machine-readable output (use this from agents)")
    common.add_argument("--tz", metavar="ZONE", help="IANA timezone, e.g. Asia/Jerusalem (default: ICLOUD_CAL_TZ or local)")
    return common


def build_parser() -> argparse.ArgumentParser:
    common = _common()
    parser = argparse.ArgumentParser(
        prog="icloud-cal",
        description="Read and write iCloud Calendar from the terminal. Built for scripts and AI agents.",
        parents=[common],
    )
    parser.add_argument("--version", action="version", version=f"icloud-cal {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    p_auth = sub.add_parser("auth", parents=[common], help="connect your iCloud account (visual sign-in by default)")
    p_auth.add_argument("--host", default="127.0.0.1", help="address for the sign-in page (use a Tailscale IP to open it from another machine)")
    p_auth.add_argument("--port", type=int, default=8765)
    p_auth.add_argument("--no-browser", action="store_true", help="do not try to open a browser")
    p_auth.add_argument("--timeout", type=int, default=600, help="seconds to wait for sign-in")
    p_auth.add_argument("--stdin", action="store_true", help="read the app-specific password from stdin (no page)")
    p_auth.add_argument("--username", help="Apple ID, used with --stdin")
    p_auth.add_argument("--from-env-file", metavar="PATH", help="import ICLOUD_USERNAME and ICLOUD_APP_PASSWORD from a file")
    p_auth.set_defaults(func=cmd_auth)

    sub.add_parser("status", parents=[common], help="check that the saved login works").set_defaults(func=cmd_status)
    sub.add_parser("logout", parents=[common], help="delete the stored credentials").set_defaults(func=cmd_logout)
    sub.add_parser("doctor", parents=[common], help="diagnose setup problems").set_defaults(func=cmd_doctor)
    sub.add_parser("calendars", parents=[common], help="list calendars").set_defaults(func=cmd_calendars)

    p_events = sub.add_parser("events", parents=[common], help="list, read, create, update or delete events")
    ev_sub = p_events.add_subparsers(dest="events_command", metavar="ACTION", required=True)

    p_list = ev_sub.add_parser("list", parents=[common], help="events in a date range")
    p_list.add_argument("--from", dest="start", metavar="WHEN", help="start (default: today). Accepts YYYY-MM-DD, now, +3d ...")
    p_list.add_argument("--to", dest="end", metavar="WHEN", help="end, exclusive (a bare date includes that whole day)")
    p_list.add_argument("--days", type=int, default=7, help="window length when --to is not given (default 7)")
    p_list.add_argument("--calendar", action="append", help="limit to a calendar name (repeatable)")
    p_list.add_argument("--query", help="case-insensitive text match on title, location and notes")
    p_list.add_argument("--limit", type=int, default=0)
    p_list.set_defaults(func=cmd_events_list)

    p_get = ev_sub.add_parser("get", parents=[common], help="show one event by uid")
    p_get.add_argument("uid")
    p_get.set_defaults(func=cmd_events_get)

    p_create = ev_sub.add_parser("create", parents=[common], help="create an event")
    p_create.add_argument("--title", required=True)
    p_create.add_argument("--start", required=True, metavar="WHEN")
    p_create.add_argument("--end", metavar="WHEN", help="default: one hour later (timed) or one day later (all-day)")
    p_create.add_argument("--all-day", action="store_true", help="treat --start/--end as dates")
    p_create.add_argument("--calendar", help="calendar name (default: first calendar)")
    p_create.add_argument("--location")
    p_create.add_argument("--notes")
    p_create.add_argument("--rrule", help='recurrence, e.g. "FREQ=WEEKLY;COUNT=10"')
    p_create.set_defaults(func=cmd_events_create)

    p_update = ev_sub.add_parser("update", parents=[common], help="change fields of an event")
    p_update.add_argument("uid")
    p_update.add_argument("--title")
    p_update.add_argument("--start", metavar="WHEN")
    p_update.add_argument("--end", metavar="WHEN")
    p_update.add_argument("--location", help='set, or "" to clear')
    p_update.add_argument("--notes", help='set, or "" to clear')
    p_update.add_argument("--rrule", help='set, or "" to remove recurrence')
    p_update.set_defaults(func=cmd_events_update)

    p_delete = ev_sub.add_parser("delete", parents=[common], help="delete an event (needs --yes)")
    p_delete.add_argument("uid")
    p_delete.add_argument("--yes", action="store_true")
    p_delete.set_defaults(func=cmd_events_delete)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return EXIT_USAGE
    as_json = getattr(args, "json", False)
    try:
        return args.func(args)
    except UsageError as exc:
        return fail(str(exc), code=exc.code, exit_code=EXIT_USAGE, as_json=as_json)
    except AuthError as exc:
        return fail(str(exc), code=exc.code, exit_code=EXIT_AUTH, as_json=as_json)
    except NotFoundError as exc:
        return fail(str(exc), code=exc.code, exit_code=EXIT_NOT_FOUND, as_json=as_json)
    except CliError as exc:
        return fail(str(exc), code=exc.code, exit_code=EXIT_ERROR, as_json=as_json)
    except KeyboardInterrupt:
        return fail("cancelled", code="cancelled", exit_code=EXIT_ERROR, as_json=as_json)
