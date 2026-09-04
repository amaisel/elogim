"""Roster bootstrap: create a player or reset a code from the command line.

The admin panel can only be reached by someone already signed in, so this is
how the first player gets onto a fresh deployment — and how anyone gets back
in if every account is locked out.

    python -m elogim.roster "Alex" 1234     # create, or reset an existing code
    python -m elogim.roster --list          # show the roster
"""

import sys

from elogim.data import create_player, get_db, init_db, list_players, set_user_code


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv

    init_db()
    db = get_db()
    try:
        if argv and argv[0] == "--list":
            for p in list_players(db):
                print(f"{p['username']}{'  [locked]' if p['locked'] else ''}")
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
                print(f"Created {name.strip()}.")
            else:
                set_user_code(db, row["id"], code)
                print(f"Reset the code for {name.strip()}.")
        except ValueError as e:
            print(f"Error: {e}")
            return 1
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
