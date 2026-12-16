"""Credential storage.

Credentials come from, in order:
1. Environment variables ICLOUD_USERNAME and ICLOUD_APP_PASSWORD (for CI and agents).
2. The credentials file in the config directory, written with mode 0600.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

APP_NAME = "icloud-cal"


def config_dir() -> Path:
    override = os.environ.get("ICLOUD_CAL_CONFIG_DIR")
    if override:
        return Path(override).expanduser()
    base = os.environ.get("XDG_CONFIG_HOME")
    root = Path(base).expanduser() if base else Path.home() / ".config"
    return root / APP_NAME


def credentials_path() -> Path:
    return config_dir() / "credentials.json"


@dataclass(frozen=True)
class Credentials:
    username: str
    app_password: str
    source: str  # "env" or "file"

    def __repr__(self) -> str:  # never leak the secret into logs or tracebacks
        return f"Credentials(username={self.username!r}, source={self.source!r})"


def load_credentials() -> Credentials | None:
    username = os.environ.get("ICLOUD_USERNAME", "").strip()
    password = os.environ.get("ICLOUD_APP_PASSWORD", "").strip()
    if username and password:
        return Credentials(username, password, "env")

    path = credentials_path()
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("username") and data.get("app_password"):
        return Credentials(data["username"], data["app_password"], "file")
    return None


def save_credentials(username: str, app_password: str) -> Path:
    directory = config_dir()
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = credentials_path()
    tmp = path.with_suffix(".tmp")
    if tmp.exists():
        tmp.unlink()
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump({"username": username, "app_password": app_password}, fh)
    os.replace(tmp, path)
    os.chmod(path, 0o600)
    return path


def delete_credentials() -> bool:
    path = credentials_path()
    if path.exists():
        path.unlink()
        return True
    return False
