# icloud-cal

Read and write iCloud Calendar from the terminal. Built for scripts and AI agents: every command
has `--json`, exit codes are documented, and the sign-in is a visual page instead of a password
typed into a shell.

It talks CalDAV to `caldav.icloud.com`, so it works with any Apple ID that uses an
app-specific password.

## Install

Requires Python 3.10 or newer.

```bash
pipx install git+https://github.com/eyalsegev2011/icloud-cal   # or: pip install .
```

For development:

```bash
git clone https://github.com/eyalsegev2011/icloud-cal && cd icloud-cal
python -m venv .venv && . .venv/bin/activate
pip install -e '.[test]' && pytest
```

## Sign in

You need an **app-specific password**. Your normal Apple password does not work with CalDAV.
Create one at **appleid.apple.com → Sign-In and Security → App-Specific Passwords**.

Then run:

```bash
icloud-cal auth
```

It prints a link. Open it in any browser, enter your Apple ID and the app-specific password, and
click **Verify and save**. The password is checked against iCloud before it is stored. The link
carries a one-time token, and the page closes itself after a successful sign-in.

Other ways to sign in:

| Situation | Command |
|---|---|
| Sign-in page on another machine (e.g. over Tailscale) | `icloud-cal auth --host 100.x.y.z` and open the printed link from that machine |
| No browser at all | `printf '%s\n' "$APP_PW" \| icloud-cal auth --stdin --username you@example.com` |
| Already have an env file | `icloud-cal auth --from-env-file ~/.config/icloud-cal.env` |
| CI or containers | set `ICLOUD_USERNAME` and `ICLOUD_APP_PASSWORD`; these override the stored file |

Credentials are stored in `~/.config/icloud-cal/credentials.json` (or `$ICLOUD_CAL_CONFIG_DIR`),
with mode `0600`. `icloud-cal logout` deletes them.

Check the setup any time with `icloud-cal doctor`.

## Usage

```bash
icloud-cal calendars
icloud-cal events list                          # next 7 days
icloud-cal events list --from today --days 3 --calendar Work
icloud-cal events list --from 2026-12-18 --to 2026-12-25 --query math
icloud-cal events get <uid>
icloud-cal events create --title "Dentist" --start 2026-12-21T16:00 --end 2026-12-21T16:45 --location "Clinic"
icloud-cal events create --title "Birthday" --start 2026-12-23 --all-day
icloud-cal events create --title "Lesson" --start 2026-12-18T08:30 --rrule "FREQ=WEEKLY;COUNT=10"
icloud-cal events update <uid> --start 2026-12-21T17:00 --notes "bring forms"
icloud-cal events delete <uid> --yes
```

Dates accept `YYYY-MM-DD`, `YYYY-MM-DDTHH:MM[:SS][±HH:MM]`, `today`, `tomorrow`, `now`, and relative
offsets such as `+3d`, `+12h` or `+2w`. Naive times are read in `--tz` (or `ICLOUD_CAL_TZ`, or the
local zone). Stored times are always written in UTC.

### For agents

```bash
icloud-cal --json events list --days 7
```

Output is always one JSON object:

```json
{"ok": true, "data": [...]}
{"ok": false, "error": {"code": "not_found", "message": "no event with uid '...'"}}
```

Exit codes:

| Code | Meaning |
|---|---|
| 0 | success |
| 1 | general error (network, CalDAV) |
| 2 | usage error (bad date, missing flag, delete without `--yes`) |
| 3 | not signed in, or iCloud rejected the credentials |
| 4 | calendar or event not found |

Event records look like:

```json
{"uid": "...", "calendar": "Work", "title": "...", "start": "2026-12-18T08:30:00+02:00",
 "end": "2026-12-18T09:15:00+02:00", "all_day": false, "location": null, "notes": null,
 "recurring": false, "rrule": null}
```

Recurring events are expanded into their occurrences in `events list`. `events update` edits the
master event.

## Security notes

- The sign-in page binds to `127.0.0.1` by default. Choose `--host` deliberately; binding to a
  network address exposes the page to that network until sign-in finishes or times out.
- The token is random, single use, and the page answers nothing else. The password is never
  echoed back, logged, or printed.
- The repository ignores `credentials.json` and `.env` files. Never commit either.

## Limits

- Only the first calendar is used by `events create` unless `--calendar` is given.
- Calendars cannot be created or deleted; that is not part of CalDAV for iCloud as used here.
- Attendees, alarms and attachments are not yet supported.

## License

MIT. See [LICENSE](LICENSE).
