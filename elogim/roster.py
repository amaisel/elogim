"""Roster: list players, or create one with a name and email.

People normally sign up themselves by email. This is the hatch for listing
who's on the board, or for creating a row from the command line.

    python -m elogim.roster --list
    python -m elogim.roster "Alex" alex@example.com
"""

import sys

from elogim.data import create_player, get_db, init_db, list_players


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv

    init_db()
    db = get_db()
    try:
        if argv and argv[0] == "--list":
            for p in list_players(db):
                extra = f"  {p['email']}" if p.get("email") else ""
                print(f"{p['username']}{extra}")
            return 0

        if len(argv) != 2:
            print(__doc__)
            return 1

        name, email = argv
        try:
            create_player(db, name, email)
            print(f"Created {name.strip()}.")
        except ValueError as e:
            print(f"Error: {e}")
            return 1
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
