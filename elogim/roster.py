"""Roster bootstrap: create a player or reset a code from the command line.

The admin panel can only be reached by someone already signed in, so this is
how the first player gets onto a fresh deployment — and how anyone gets back
in if every account is locked out.

    python -m elogim.roster "Alex" 1234     # create, or reset an existing code
    python -m elogim.roster --list          # show the roster

Reads `.env` so a local run with DATABASE_URL in that file hits Neon, not
the leftover SQLite file next to the package.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def _apply_dotenv(path: Path) -> None:
    if not path.is_file():
        return
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if not key or key in os.environ:
            continue
        os.environ[key] = value.strip().strip('"').strip("'")


def _target() -> str:
    from elogim import data

    if data.is_postgres():
        return "the live Neon database"
    return f"local SQLite ({data.DB_PATH})"


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv

    from elogim.data import create_player, get_db, init_db, list_players, set_user_code

    init_db()
    db = get_db()
    try:
        if argv and argv[0] == "--list":
            players = list_players(db)
            if not players:
                print(f"No players on {_target()}.")
                return 0
            print(f"Players on {_target()}:")
            for p in players:
                print(f"{p['username']}{'  [locked]' if p['locked'] else ''}{'  [no code]' if not p['has_code'] else ''}")
            return 0

        if len(argv) != 2:
            print(__doc__)
            return 1

        name, code = argv
        row = db.execute(
            "SELECT id FROM users WHERE LOWER(username) = LOWER(?)", (name.strip(),)
        ).fetchone()
        try:
            if row is None:
                create_player(db, name, code)
                print(f"Created {name.strip()} on {_target()}.")
            else:
                set_user_code(db, row["id"], code)
                print(f"Reset the code for {name.strip()} on {_target()}.")
        except ValueError as e:
            print(f"Error: {e}")
            return 1
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    _apply_dotenv(Path(__file__).resolve().parent.parent / ".env")
    import elogim.data as data

    data.DATABASE_URL = os.environ.get("DATABASE_URL", "")
    raise SystemExit(main())
