"""Visual sign-in.

`icloud-cal auth` starts a small web page on a local address and prints its URL. Open it in any
browser (on this machine, or on another machine that can reach the host, such as your Mac over
Tailscale). Enter the Apple ID and app-specific password there. The server verifies them against
iCloud, stores them with 0600 permissions, and shuts down. The link carries a random one-time
token, and the password never appears in the terminal, in logs, or in the chat.
"""

from __future__ import annotations

import html
import http.server
import secrets
import threading
import urllib.parse
import webbrowser
from typing import Callable

from icloud_cal.client import AuthError, CliError

MAX_BODY = 8 * 1024

_STYLE = """
:root { color-scheme: light dark; }
body { margin: 0; min-height: 100vh; display: grid; place-items: center;
  font: 16px/1.5 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  background: #f5f5f7; color: #1d1d1f; }
@media (prefers-color-scheme: dark) { body { background: #1c1c1e; color: #f5f5f7; } }
main { width: min(440px, 92vw); padding: 32px; border-radius: 16px; background: rgba(127,127,127,.08); }
h1 { font-size: 22px; margin: 0 0 8px; }
p { margin: 0 0 16px; }
.muted { opacity: .75; font-size: 14px; }
label { display: block; font-weight: 600; margin: 14px 0 6px; }
input { width: 100%; box-sizing: border-box; padding: 10px 12px; font: inherit; border-radius: 10px;
  border: 1px solid rgba(127,127,127,.4); background: transparent; color: inherit; }
button { margin-top: 20px; width: 100%; padding: 12px; font: inherit; font-weight: 600; border: 0;
  border-radius: 10px; background: #0a84ff; color: #fff; cursor: pointer; }
button:hover { filter: brightness(1.08); }
.err { color: #ff453a; font-weight: 600; }
.ok { color: #30d158; font-weight: 600; }
code { font-size: 13px; }
"""


def _page(token: str, *, username: str = "", error: str | None = None) -> str:
    err = f'<p class="err">{html.escape(error)}</p>' if error else ""
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Connect iCloud Calendar</title><style>{_STYLE}</style></head>
<body><main>
<h1>Connect iCloud Calendar</h1>
<p class="muted">Use your Apple ID and an <strong>app-specific password</strong>. Your normal Apple
password will not work. Create one at <code>appleid.apple.com</code> &rarr; Sign-In and Security
&rarr; App-Specific Passwords.</p>
{err}
<form method="post" action="/submit" autocomplete="off">
  <input type="hidden" name="t" value="{html.escape(token)}">
  <label for="username">Apple ID</label>
  <input id="username" name="username" type="email" required autofocus
         autocomplete="username" value="{html.escape(username)}">
  <label for="password">App-specific password</label>
  <input id="password" name="password" type="password" required
         autocomplete="new-password" spellcheck="false">
  <button type="submit">Verify and save</button>
</form>
<p class="muted">Saved locally with 0600 permissions. The only network call is to Apple's CalDAV server.</p>
</main></body></html>"""


def _message(title: str, body: str, ok: bool) -> str:
    cls = "ok" if ok else "err"
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title><style>{_STYLE}</style></head>
<body><main><h1 class="{cls}">{html.escape(title)}</h1><p>{body}</p></main></body></html>"""


class _Session:
    def __init__(self, verify: Callable[[str, str], None], save: Callable[[str, str], object]):
        self.token = secrets.token_urlsafe(24)
        self._verify = verify
        self._save = save
        self._lock = threading.Lock()
        self.done = threading.Event()
        self.result: str | None = None

    def token_ok(self, candidate: str) -> bool:
        return (not self.done.is_set()) and secrets.compare_digest(candidate, self.token)

    def submit(self, username: str, password: str) -> str | None:
        """Verify, then save. Returns an error message for the user, or None on success."""
        try:
            self._verify(username, password)
        except AuthError as exc:
            return str(exc)
        except CliError as exc:
            return f"Could not reach iCloud right now: {exc}"
        with self._lock:
            if self.done.is_set():
                return "This sign-in link has already been used."
            self._save(username, password)
            self.result = username
            self.done.set()
        return None


class _Handler(http.server.BaseHTTPRequestHandler):
    server_version = "icloud-cal-auth"
    sys_version = ""

    def log_message(self, format, *args):  # noqa: A002 - keep the token out of logs
        return

    def _send(self, status: int, body: str) -> None:
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(data)

    def _expired(self) -> None:
        self._send(403, _message("Link expired", "This sign-in link is no longer valid. Run <code>icloud-cal auth</code> again.", ok=False))

    def do_GET(self):  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path != "/":
            self._send(404, _message("Not found", "Nothing here.", ok=False))
            return
        token = urllib.parse.parse_qs(parsed.query).get("t", [""])[0]
        session: _Session = self.server.session  # type: ignore[attr-defined]
        if not session.token_ok(token):
            self._expired()
            return
        self._send(200, _page(token))

    def do_POST(self):  # noqa: N802
        if urllib.parse.urlparse(self.path).path != "/submit":
            self._send(404, _message("Not found", "Nothing here.", ok=False))
            return
        session: _Session = self.server.session  # type: ignore[attr-defined]
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = -1
        if length < 0 or length > MAX_BODY:
            self._send(413, _message("Request too large", "Try again.", ok=False))
            return
        form = urllib.parse.parse_qs(self.rfile.read(length).decode("utf-8", "replace"), keep_blank_values=True)
        token = form.get("t", [""])[0]
        if not session.token_ok(token):
            self._expired()
            return
        username = form.get("username", [""])[0].strip()
        password = form.get("password", [""])[0].replace(" ", "").strip()
        if not username or not password:
            self._send(200, _page(token, username=username, error="Enter both your Apple ID and the app-specific password."))
            return
        error = session.submit(username, password)
        if error is None:
            self._send(200, _message("Connected", f"Signed in as <strong>{html.escape(username)}</strong>. You can close this tab.", ok=True))
            return
        self._send(200, _page(token, username=username, error=error))


class _Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def run_web_auth(
    *,
    verify: Callable[[str, str], None],
    save: Callable[[str, str], object],
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = True,
    timeout_s: int = 600,
    announce: Callable[[str], None] = print,
) -> str | None:
    """Run the sign-in page until success or timeout. Returns the signed-in Apple ID, or None."""
    session = _Session(verify, save)
    httpd = _Server((host, port), _Handler)
    httpd.session = session  # type: ignore[attr-defined]
    bound_port = httpd.server_address[1]
    url = f"http://{host}:{bound_port}/?t={session.token}"
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    announce(url)
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:  # noqa: BLE001 - no browser on a headless host is fine
            pass
    try:
        finished = session.done.wait(timeout_s)
    finally:
        httpd.shutdown()
        httpd.server_close()
    return session.result if finished else None
