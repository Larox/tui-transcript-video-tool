"""Session storage + CLI for NotebookLM auth.

Login (one-time, needs the nblm-auth dependency group for Playwright):

    uv run --group nblm-auth tui-transcript-nblm login

Status check (no browser):

    uv run tui-transcript-nblm status
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

SESSION_DIR = Path.home() / ".tui_transcript" / "notebooklm"


def storage_state_path() -> Path:
    import tui_transcript.services.notebooklm.auth as auth  # late, for monkeypatching

    return auth.SESSION_DIR / "storage_state.json"


def session_exists() -> bool:
    return storage_state_path().is_file()


def _cmd_status() -> int:
    if session_exists():
        print(f"OK: sesión guardada en {storage_state_path()}")
        return 0
    print("Sin sesión. Ejecuta: uv run --group nblm-auth tui-transcript-nblm login")
    return 1


def _cmd_login() -> int:
    path = storage_state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    # notebooklm-py drives the Google sign-in and persists the session.
    # Exact call verified in Task 12 against the installed version's README.
    from notebooklm import login  # type: ignore[import-not-found]

    login(storage_state=str(path))
    path.chmod(0o600)
    print(f"Sesión guardada en {path}")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(prog="tui-transcript-nblm")
    parser.add_argument("command", choices=["login", "status"])
    args = parser.parse_args()
    sys.exit(_cmd_login() if args.command == "login" else _cmd_status())
