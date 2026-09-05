"""Reconcile a deployed database with the code running against it.

Two kinds of drift outlive a deploy. Schema changes reach an existing
database only through the in-place column adds in elogim.data -- a new column
in the CREATE TABLE alone never lands. And data left behind by a removed
feature never leaves on its own: the retired 538 Elo model's stored
predictions are still there long after the model was deleted.

    python -m elogim.reconcile             # report only, changes nothing
    python -m elogim.reconcile --apply     # migrate schema, freeze lines
    python -m elogim.reconcile --apply --drop-retired-models

--apply is safe to run repeatedly: adding a column that exists, or freezing a
line that is already frozen, is a no-op. --drop-retired-models deletes rows
and is therefore opt-in on its own flag.

Reads `.env`, like elogim.roster, so a local run hits Neon rather than the
leftover SQLite file next to the package.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from elogim.roster import _apply_dotenv, _target


def _report(db) -> list[str]:
    """Describe what the database and the code disagree about."""
    from elogim.data import missing_columns

    lines = []

    behind = missing_columns(db)
    for table, columns in behind.items():
        lines.append(
            f"{table} is missing {', '.join(columns)}; --apply adds the "
            "column(s) in place."
        )

    # Asking about the frozen line at all needs the column to exist.
    if "games" not in behind:
        unfrozen = db.execute(
            """SELECT COUNT(*) AS c FROM games
               WHERE completed = 1 AND home_score IS NOT NULL
               AND pregame_home_prob IS NULL"""
        ).fetchone()["c"]
        if unfrozen:
            lines.append(
                f"{unfrozen} finished game(s) have no frozen model line; their "
                "card follows live ratings instead of the forecast made before "
                "kickoff."
            )

    from elogim.models import get_models

    registered = {m.name for m in get_models()}
    for row in db.execute(
        "SELECT model_name, COUNT(*) AS c FROM model_predictions GROUP BY model_name"
    ).fetchall():
        if row["model_name"] not in registered:
            lines.append(
                f"{row['c']} stored prediction(s) from '{row['model_name']}', "
                "a model this code no longer registers. They are already kept "
                "off every card; --drop-retired-models deletes them."
            )

    with_email = 0
    if "users" not in behind:
        with_email = db.execute(
            "SELECT COUNT(*) AS c FROM users WHERE email IS NOT NULL"
        ).fetchone()["c"]
    if with_email:
        lines.append(
            f"{with_email} player(s) still carry an email address from the "
            "emailed-code sign-in that was replaced by admin-assigned codes. "
            "Nothing reads it."
        )

    return lines


def _drop_retired_models(db) -> int:
    from elogim.models import get_models

    registered = {m.name for m in get_models()}
    names = [
        row["model_name"]
        for row in db.execute(
            "SELECT DISTINCT model_name FROM model_predictions"
        ).fetchall()
        if row["model_name"] not in registered
    ]
    dropped = 0
    for name in names:
        dropped += db.execute(
            "SELECT COUNT(*) AS c FROM model_predictions WHERE model_name = ?",
            (name,),
        ).fetchone()["c"]
        db.execute("DELETE FROM model_predictions WHERE model_name = ?", (name,))
    db.commit()
    return dropped


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    apply = "--apply" in argv
    drop = "--drop-retired-models" in argv
    unknown = [a for a in argv if a not in ("--apply", "--drop-retired-models")]
    if unknown:
        print(__doc__)
        return 1

    from elogim.data import backfill_pregame_lines, get_db, init_db

    # init_db() is the schema migration: it adds every column an older
    # database is missing. Running it is the whole schema half of the job.
    if apply:
        init_db()

    db = get_db()
    try:
        print(f"Checking {_target()}.")
        if not apply:
            for line in _report(db) or ["Nothing to reconcile."]:
                print(f"  - {line}")
            print("\nRun again with --apply to fix what can be fixed.")
            return 0

        try:
            frozen = backfill_pregame_lines(db)
            print(f"  Froze the model line on {frozen} finished game(s).")
        except ValueError as e:
            print(f"  Left the missing model lines alone: {e}")

        if drop:
            print(f"  Deleted {_drop_retired_models(db)} retired model prediction(s).")

        for line in _report(db):
            print(f"  Still outstanding: {line}")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    _apply_dotenv(Path(__file__).resolve().parent.parent / ".env")
    import elogim.data as data

    data.DATABASE_URL = os.environ.get("DATABASE_URL", "")
    raise SystemExit(main())
