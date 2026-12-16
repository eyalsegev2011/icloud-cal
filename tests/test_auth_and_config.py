import json
import os
import stat
import threading
import urllib.error
import urllib.parse
import urllib.request

import pytest

from icloud_cal.client import AuthError
from icloud_cal.config import credentials_path, delete_credentials, load_credentials, save_credentials
from icloud_cal.auth_web import run_web_auth


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    monkeypatch.setenv("ICLOUD_CAL_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.delenv("ICLOUD_USERNAME", raising=False)
    monkeypatch.delenv("ICLOUD_APP_PASSWORD", raising=False)
    yield tmp_path


def test_save_and_load_round_trip_with_0600(isolated_config):
    save_credentials("person@example.com", "abcd-efgh-ijkl-mnop")
    path = credentials_path()
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    creds = load_credentials()
    assert creds.username == "person@example.com"
    assert creds.source == "file"


def test_env_vars_take_precedence(monkeypatch):
    save_credentials("file@example.com", "file-pass")
    monkeypatch.setenv("ICLOUD_USERNAME", "env@example.com")
    monkeypatch.setenv("ICLOUD_APP_PASSWORD", "env-pass")
    creds = load_credentials()
    assert creds.source == "env"
    assert creds.username == "env@example.com"


def test_repr_never_contains_the_secret():
    save_credentials("person@example.com", "super-secret-value")
    assert "super-secret-value" not in repr(load_credentials())


def test_delete_credentials(isolated_config):
    assert delete_credentials() is False
    save_credentials("a@b.c", "x")
    assert delete_credentials() is True
    assert load_credentials() is None


def _start_auth(verify, save=None):
    urls = []
    result = {}

    def run():
        result["account"] = run_web_auth(
            verify=verify,
            save=save or (lambda u, p: None),
            port=0,
            open_browser=False,
            timeout_s=20,
            announce=urls.append,
        )

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    while not urls:
        thread.join(0.05)
    return urls[0], thread, result


def _post(base, fields):
    data = urllib.parse.urlencode(fields).encode()
    req = urllib.request.Request(f"{base}/submit", data=data, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode()


def test_web_auth_rejects_bad_token_and_wrong_password_then_succeeds():
    def verify(username, password):
        if password != "good-pass":
            raise AuthError("iCloud rejected these credentials.")

    saved = []
    url, thread, result = _start_auth(verify, save=lambda u, p: saved.append((u, p)))
    parsed = urllib.parse.urlparse(url)
    base = f"{parsed.scheme}://{parsed.netloc}"
    token = urllib.parse.parse_qs(parsed.query)["t"][0]

    # Page loads with the right token.
    with urllib.request.urlopen(url, timeout=10) as resp:
        page = resp.read().decode()
    assert "App-specific password" in page

    # Wrong token is refused.
    status, _ = _post(base, {"t": "nope", "username": "a@b.c", "password": "x"})
    assert status == 403

    # Wrong password shows the error and does not echo the password back.
    status, body = _post(base, {"t": token, "username": "person@example.com", "password": "wrong-secret-123"})
    assert status == 200
    assert "rejected" in body
    assert "wrong-secret-123" not in body
    assert saved == []

    # Correct password saves and completes the flow.
    status, body = _post(base, {"t": token, "username": "person@example.com", "password": "good-pass"})
    assert status == 200
    assert "Connected" in body
    thread.join(10)
    assert result["account"] == "person@example.com"
    assert saved == [("person@example.com", "good-pass")]

    # After success the server shuts down, so the one-time link is unreachable.
    with pytest.raises(urllib.error.URLError):
        _post(base, {"t": token, "username": "person@example.com", "password": "good-pass"})


def test_web_auth_timeout_returns_none():
    url, thread, result = _start_auth(lambda u, p: None)
    thread.join(30)
    assert result["account"] is None
