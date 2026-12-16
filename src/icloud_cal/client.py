"""Thin wrapper around the caldav library, with errors mapped to our own types."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

import caldav
from caldav.lib import error as dav_error

ICLOUD_URL = "https://caldav.icloud.com/"


class CliError(Exception):
    """Base error. `code` is a short machine-readable tag; `exit_code` is the process exit status."""

    code = "error"
    exit_code = 1


class AuthError(CliError):
    code = "auth_failed"
    exit_code = 3


class NotFoundError(CliError):
    code = "not_found"
    exit_code = 4


class UsageError(CliError):
    code = "usage"
    exit_code = 2


class ICloudClient:
    def __init__(self, username: str, app_password: str, url: str = ICLOUD_URL, timeout: int = 30):
        self._dav = caldav.DAVClient(url=url, username=username, password=app_password, timeout=timeout)
        self._principal: Any = None

    def principal(self) -> Any:
        if self._principal is None:
            try:
                self._principal = self._dav.principal()
            except dav_error.AuthorizationError as exc:
                raise AuthError(
                    "iCloud rejected these credentials. Use your Apple ID and an app-specific password "
                    "(appleid.apple.com > Sign-In and Security > App-Specific Passwords)."
                ) from exc
            except (dav_error.DAVError, OSError) as exc:
                raise CliError(f"could not reach iCloud CalDAV: {exc}") from exc
        return self._principal

    def calendars(self) -> list[tuple[str, Any]]:
        out = []
        try:
            for cal in self.principal().calendars():
                out.append((calendar_name(cal), cal))
        except dav_error.DAVError as exc:
            raise CliError(f"could not list calendars: {exc}") from exc
        return out

    def find_calendar(self, name: str) -> tuple[str, Any]:
        matches = [(n, c) for n, c in self.calendars() if n.lower() == name.lower()]
        if not matches:
            known = ", ".join(n for n, _ in self.calendars()) or "none"
            raise NotFoundError(f"no calendar named {name!r}. Known calendars: {known}")
        return matches[0]

    def search(self, start: datetime, end: datetime, calendar_names: list[str] | None = None):
        """Return (calendar_name, caldav_event) for every expanded event in the window."""
        wanted = {n.lower() for n in calendar_names} if calendar_names else None
        results = []
        for name, cal in self.calendars():
            if wanted is not None and name.lower() not in wanted:
                continue
            try:
                objs = cal.search(start=start, end=end, event=True, expand=True)
            except dav_error.DAVError as exc:
                raise CliError(f"search failed on calendar {name!r}: {exc}") from exc
            results.extend((name, obj) for obj in objs)
        return results

    def find_event(self, uid: str) -> tuple[str, Any]:
        for name, cal in self.calendars():
            try:
                return name, cal.object_by_uid(uid)
            except dav_error.NotFoundError:
                continue
            except dav_error.DAVError as exc:
                raise CliError(f"lookup failed on calendar {name!r}: {exc}") from exc
        raise NotFoundError(f"no event with uid {uid!r}")

    def save_new(self, calendar: Any, ics_text: str) -> Any:
        try:
            return calendar.save_event(ics_text)
        except dav_error.DAVError as exc:
            raise CliError(f"could not create event: {exc}") from exc


def calendar_name(cal: Any) -> str:
    try:
        name = cal.get_display_name()
    except dav_error.DAVError:
        name = None
    if name:
        return str(name)
    return str(cal.url).rstrip("/").rsplit("/", 1)[-1]


def is_all_day(value: Any) -> bool:
    return isinstance(value, date) and not isinstance(value, datetime)
