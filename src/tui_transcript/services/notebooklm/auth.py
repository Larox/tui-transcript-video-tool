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
    # notebooklm-py (0.7.x) has NO public `login()` function — sign-in lives only
    # in its CLI as `notebooklm login --storage <path>` (a Click command that
    # drives a Playwright browser and writes storage_state.json to that path).
    # We invoke that CLI as a subprocess via the same interpreter; needs the
    # `nblm-auth` group (notebooklm-py[browser]) installed for Playwright.
    import subprocess
    import sys

    cmd = [sys.executable, "-m", "notebooklm", "login", "--storage", str(path)]
    result = subprocess.run(cmd)
    if result.returncode != 0:
        print(
            "Login de NotebookLM falló. Asegúrate de instalar el grupo de "
            "autenticación: uv run --group nblm-auth tui-transcript-nblm login"
        )
        return result.returncode
    if not path.is_file():
        print("Login terminó pero no se guardó la sesión. Inténtalo de nuevo.")
        return 1
    path.chmod(0o600)
    print(f"Sesión guardada en {path}")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(prog="tui-transcript-nblm")
    parser.add_argument("command", choices=["login", "status"])
    args = parser.parse_args()
    sys.exit(_cmd_login() if args.command == "login" else _cmd_status())
