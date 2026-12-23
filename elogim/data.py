"""NFL team data and schedule management using SQLite."""

import os
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from elogim.elo import INITIAL_ELO, regress_to_mean, update_ratings, win_probability, elo_spread
from elogim.weeks import PHASE_PRESEASON, PHASE_REGULAR, SUPER_BOWL_WEEK, season_type_for

DB_PATH = Path(os.environ.get("ELOGIM_DB", Path(__file__).parent / "elogim.db"))

# Set DATABASE_URL (postgres://...) to use PostgreSQL instead of SQLite —
# needed on hosts without a persistent disk (e.g. Render's free tier).
DATABASE_URL = os.environ.get("DATABASE_URL", "")

# libpq waits indefinitely for a connection by default. A serverless Postgres
# that has scaled to zero (Neon's free tier does, after ~5 idle minutes) can
# take seconds to resume, and if it never does, the calling thread is pinned
# with no bound -- one of eight gunicorn threads, gone until the process dies.
# Ten seconds clears a normal resume comfortably and still leaves room inside
# the 30 s an external cron allows for the whole request. libpq raises anything
# below 2 to 2. Override with ELOGIM_DB_CONNECT_TIMEOUT; 0 restores the old
# unbounded wait.
DB_CONNECT_TIMEOUT = int(os.environ.get("ELOGIM_DB_CONNECT_TIMEOUT", "10"))

# Respect a timeout already spelled out in the URL rather than overriding it.
_HAS_CONNECT_TIMEOUT = re.compile(r"[?&]connect_timeout=")

USERNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.-]{0,23}$")

# Sign-in codes are exactly 4 digits, stored only as a werkzeug hash.
CODE_RE = re.compile(r"^\d{4}$")

MAX_FAILED_ATTEMPTS = 10
LOCKOUT_MINUTES = 15
# Each lockout in a row doubles the next one (15 min, 30, 1 h, 2 h ... ) up to
# a day. A flat 15-minute lockout still allowed ~960 guesses a day, enough to
# walk a 4-digit code in about a week; with doubling capped at a day, a full
# sweep of 10,000 codes takes years. A correct code, an admin unlock or a
# code reset clears the streak.
LOCKOUT_MAX_MINUTES = 24 * 60


def is_postgres() -> bool:
    return DATABASE_URL.startswith(("postgres://", "postgresql://"))


class PGConnection:
    """Adapter that lets psycopg accept the sqlite3-style '?' placeholders
    used throughout this module. Rows come back as dicts, which support the
    same row["col"] / .keys() access patterns as sqlite3.Row."""

    def __init__(self, conn):
        self._conn = conn

    def execute(self, sql: str, params=()):
        return self._conn.execute(sql.replace("?", "%s"), params)

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        self._conn.close()


Connection = "sqlite3.Connection | PGConnection"

NFL_TEAMS = {
    "ARI": {"name": "Arizona Cardinals", "conference": "NFC", "division": "West", "color": "#97233F"},
    "ATL": {"name": "Atlanta Falcons", "conference": "NFC", "division": "South", "color": "#A71930"},
    "BAL": {"name": "Baltimore Ravens", "conference": "AFC", "division": "North", "color": "#241773"},
    "BUF": {"name": "Buffalo Bills", "conference": "AFC", "division": "East", "color": "#00338D"},
    "CAR": {"name": "Carolina Panthers", "conference": "NFC", "division": "South", "color": "#0085CA"},
    "CHI": {"name": "Chicago Bears", "conference": "NFC", "division": "North", "color": "#0B162A"},
    "CIN": {"name": "Cincinnati Bengals", "conference": "AFC", "division": "North", "color": "#FB4F14"},
    "CLE": {"name": "Cleveland Browns", "conference": "AFC", "division": "North", "color": "#311D00"},
    "DAL": {"name": "Dallas Cowboys", "conference": "NFC", "division": "East", "color": "#041E42"},
    "DEN": {"name": "Denver Broncos", "conference": "AFC", "division": "West", "color": "#FB4F14"},
    "DET": {"name": "Detroit Lions", "conference": "NFC", "division": "North", "color": "#0076B6"},
    "GB": {"name": "Green Bay Packers", "conference": "NFC", "division": "North", "color": "#203731"},
    "HOU": {"name": "Houston Texans", "conference": "AFC", "division": "South", "color": "#03202F"},
    "IND": {"name": "Indianapolis Colts", "conference": "AFC", "division": "South", "color": "#002C5F"},
    "JAX": {"name": "Jacksonville Jaguars", "conference": "AFC", "division": "South", "color": "#006778"},
    "KC": {"name": "Kansas City Chiefs", "conference": "AFC", "division": "West", "color": "#E31837"},
    "LV": {"name": "Las Vegas Raiders", "conference": "AFC", "division": "West", "color": "#000000"},
    "LAC": {"name": "Los Angeles Chargers", "conference": "AFC", "division": "West", "color": "#0080C6"},
    "LAR": {"name": "Los Angeles Rams", "conference": "NFC", "division": "West", "color": "#003594"},
    "MIA": {"name": "Miami Dolphins", "conference": "AFC", "division": "East", "color": "#008E97"},
    "MIN": {"name": "Minnesota Vikings", "conference": "NFC", "division": "North", "color": "#4F2683"},
    "NE": {"name": "New England Patriots", "conference": "AFC", "division": "East", "color": "#002244"},
    "NO": {"name": "New Orleans Saints", "conference": "NFC", "division": "South", "color": "#D3BC8D"},
    "NYG": {"name": "New York Giants", "conference": "NFC", "division": "East", "color": "#0B2265"},
    "NYJ": {"name": "New York Jets", "conference": "AFC", "division": "East", "color": "#125740"},
    "PHI": {"name": "Philadelphia Eagles", "conference": "NFC", "division": "East", "color": "#004C54"},
    "PIT": {"name": "Pittsburgh Steelers", "conference": "AFC", "division": "North", "color": "#FFB612"},
    "SF": {"name": "San Francisco 49ers", "conference": "NFC", "division": "West", "color": "#AA0000"},
    "SEA": {"name": "Seattle Seahawks", "conference": "NFC", "division": "West", "color": "#002244"},
    "TB": {"name": "Tampa Bay Buccaneers", "conference": "NFC", "division": "South", "color": "#D50A0A"},
    "TEN": {"name": "Tennessee Titans", "conference": "AFC", "division": "South", "color": "#0C2340"},
    "WAS": {"name": "Washington Commanders", "conference": "NFC", "division": "East", "color": "#5A1414"},
}


def _pg_connect_kwargs() -> dict:
    if DB_CONNECT_TIMEOUT <= 0 or _HAS_CONNECT_TIMEOUT.search(DATABASE_URL):
        return {}
    return {"connect_timeout": DB_CONNECT_TIMEOUT}


def get_db():
    if is_postgres():
        import psycopg
        from psycopg.rows import dict_row

        return PGConnection(
            psycopg.connect(DATABASE_URL, row_factory=dict_row, **_pg_connect_kwargs())
        )
    db = sqlite3.connect(str(DB_PATH))
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    return db


def _schema_statements() -> list[str]:
    """Schema DDL, portable across SQLite and PostgreSQL."""
    if is_postgres():
        id_pk = "INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY"
        now_default = "CURRENT_TIMESTAMP"
        username_col = "TEXT NOT NULL"
    else:
        id_pk = "INTEGER PRIMARY KEY AUTOINCREMENT"
        now_default = "(datetime('now'))"
        username_col = "TEXT NOT NULL COLLATE NOCASE UNIQUE"

    return [
        """CREATE TABLE IF NOT EXISTS teams (
            abbr TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            conference TEXT NOT NULL,
            division TEXT NOT NULL,
            elo REAL NOT NULL DEFAULT 1500
        )""",
        f"""CREATE TABLE IF NOT EXISTS games (
            id {id_pk},
            season INTEGER NOT NULL,
            week INTEGER NOT NULL,
            home_team TEXT NOT NULL REFERENCES teams(abbr),
            away_team TEXT NOT NULL REFERENCES teams(abbr),
            home_score INTEGER,
            away_score INTEGER,
            completed INTEGER NOT NULL DEFAULT 0,
            espn_id TEXT,
            kickoff TEXT,
            season_type INTEGER NOT NULL DEFAULT 2,
            neutral INTEGER NOT NULL DEFAULT 0,
            elo_applied INTEGER NOT NULL DEFAULT 0,
            pregame_home_prob REAL,
            pregame_spread REAL
        )""",
        f"""CREATE TABLE IF NOT EXISTS users (
            id {id_pk},
            username {username_col},
            created_at TEXT NOT NULL DEFAULT {now_default},
            email TEXT,
            pin_hash TEXT,
            failed_attempts INTEGER NOT NULL DEFAULT 0,
            locked_until TEXT,
            session_epoch INTEGER NOT NULL DEFAULT 0,
            lockouts INTEGER NOT NULL DEFAULT 0
        )""",
        f"""CREATE TABLE IF NOT EXISTS picks (
            id {id_pk},
            user_id INTEGER NOT NULL REFERENCES users(id),
            game_id INTEGER NOT NULL REFERENCES games(id),
            picked_team TEXT NOT NULL REFERENCES teams(abbr),
            home_prob REAL NOT NULL DEFAULT 0.5,
            save_client TEXT,
            save_seq INTEGER,
            UNIQUE(user_id, game_id)
        )""",
        """CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )""",
        """CREATE TABLE IF NOT EXISTS model_predictions (
            model_name TEXT NOT NULL,
            game_id INTEGER NOT NULL REFERENCES games(id),
            home_prob REAL NOT NULL,
            spread REAL,
            PRIMARY KEY (model_name, game_id)
        )""",
        """CREATE TABLE IF NOT EXISTS elo_history (
            team TEXT NOT NULL REFERENCES teams(abbr),
            season INTEGER NOT NULL,
            week INTEGER NOT NULL,
            elo REAL NOT NULL,
            PRIMARY KEY (team, season, week)
        )""",
    ] + (
        # For SQLite these are handled in _migrate_sqlite (the espn_id index
        # must be created after old databases gain the column).
        [
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_games_espn_id ON games(espn_id) WHERE espn_id IS NOT NULL",
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_users_username ON users (LOWER(username))",
        ]
        if is_postgres()
        else []
    )


# Columns that arrived after the first release, in the order they were added.
# CREATE TABLE IF NOT EXISTS is a no-op against a database that already has
# the table, so each of these needs an explicit in-place add or a live
# database quietly stays a schema behind -- which is exactly how the deployed
# Neon database ended up without pregame_home_prob and pregame_spread while
# every SQLite copy had them. Both engines migrate from this one list, and
# tests/test_schema_drift.py fails if a column lands in _schema_statements()
# without an entry here.
ADDED_COLUMNS: dict[str, list[tuple[str, str]]] = {
    "games": [
        ("espn_id", "TEXT"),
        ("kickoff", "TEXT"),
        ("season_type", "INTEGER NOT NULL DEFAULT 2"),
        ("neutral", "INTEGER NOT NULL DEFAULT 0"),
        ("elo_applied", "INTEGER NOT NULL DEFAULT 0"),
        ("pregame_home_prob", "REAL"),
        ("pregame_spread", "REAL"),
    ],
    "users": [
        ("pin_hash", "TEXT"),
        # Both engines fill existing rows with the DEFAULT when adding a NOT
        # NULL column, so live accounts land on 0 attempts rather than NULL.
        ("failed_attempts", "INTEGER NOT NULL DEFAULT 0"),
        ("locked_until", "TEXT"),
        ("session_epoch", "INTEGER NOT NULL DEFAULT 0"),
        # Consecutive lockouts, which set how long the next one lasts.
        ("lockouts", "INTEGER NOT NULL DEFAULT 0"),
        # Vestigial: the emailed sign-in code was replaced by admin-assigned
        # 4-digit codes. Kept so databases that carry the column keep matching
        # the schema, and its unique index keeps holding.
        ("email", "TEXT"),
    ],
    "picks": [
        # Which page wrote the stored pick and that page's edit counter, so a
        # delayed save or a retry from the same page cannot put an older edit
        # back over a newer one. NULL for picks saved without them.
        ("save_client", "TEXT"),
        ("save_seq", "INTEGER"),
    ],
}

# Columns present since the first release, which therefore need no in-place
# add. Only tests/test_schema_drift.py reads this.
ORIGINAL_COLUMNS: dict[str, set[str]] = {
    "games": {
        "id", "season", "week", "home_team", "away_team",
        "home_score", "away_score", "completed",
    },
    "users": {"id", "username", "created_at"},
    # home_prob and user_id predate this list; _migrate_sqlite still carries
    # their own one-off upgrades.
    "picks": {"id", "user_id", "game_id", "picked_team", "home_prob"},
}


def table_columns(db, table: str) -> set[str]:
    """Column names a live database actually has for `table`."""
    if is_postgres():
        rows = db.execute(
            "SELECT column_name AS name FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = ?",
            (table,),
        ).fetchall()
        return {row["name"] for row in rows}
    return {row[1] for row in db.execute(f"PRAGMA table_info({table})").fetchall()}


def missing_columns(db) -> dict[str, list[str]]:
    """Columns the code expects that this database has not been given yet.

    init_db() adds them; this reports them without writing, so a check can
    run against a database that is a schema behind without erroring on the
    very columns it is looking for.
    """
    behind = {}
    for table, columns in ADDED_COLUMNS.items():
        present = table_columns(db, table)
        absent = [col for col, _ in columns if col not in present]
        if absent:
            behind[table] = absent
    return behind


def _migrate_sqlite(db) -> None:
    """In-place upgrades for pre-existing SQLite databases."""
    cols = {row[1] for row in db.execute("PRAGMA table_info(games)").fetchall()}
    for col, defn in ADDED_COLUMNS["games"]:
        if col not in cols:
            db.execute(f"ALTER TABLE games ADD COLUMN {col} {defn}")
    db.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_games_espn_id ON games(espn_id) WHERE espn_id IS NOT NULL"
    )

    # Migrate picks table: add home_prob if missing
    pick_cols = {row[1] for row in db.execute("PRAGMA table_info(picks)").fetchall()}
    if "home_prob" not in pick_cols:
        db.execute("ALTER TABLE picks ADD COLUMN home_prob REAL NOT NULL DEFAULT 0.5")

    # Migrate picks table from single-user (UNIQUE(game_id)) to multi-user.
    # SQLite can't alter constraints, so rebuild the table; any existing picks
    # are assigned to a "player1" user so local data survives the upgrade.
    if "user_id" not in pick_cols and pick_cols:
        old_picks = db.execute("SELECT game_id, picked_team, home_prob FROM picks").fetchall()
        db.execute("DROP TABLE picks")
        db.execute("""
            CREATE TABLE picks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id),
                game_id INTEGER NOT NULL REFERENCES games(id),
                picked_team TEXT NOT NULL REFERENCES teams(abbr),
                home_prob REAL NOT NULL DEFAULT 0.5,
                UNIQUE(user_id, game_id)
            )
        """)
        if old_picks:
            db.execute("INSERT OR IGNORE INTO users (username) VALUES ('player1')")
            legacy_id = db.execute(
                "SELECT id FROM users WHERE username = 'player1'"
            ).fetchone()["id"]
            for p in old_picks:
                db.execute(
                    "INSERT INTO picks (user_id, game_id, picked_team, home_prob) VALUES (?, ?, ?, ?)",
                    (legacy_id, p["game_id"], p["picked_team"], p["home_prob"]),
                )

    # After the rebuild above, which recreates picks without these columns.
    pick_cols = {row[1] for row in db.execute("PRAGMA table_info(picks)").fetchall()}
    for col, defn in ADDED_COLUMNS["picks"]:
        if col not in pick_cols:
            db.execute(f"ALTER TABLE picks ADD COLUMN {col} {defn}")

    # Games completed before the elo_applied column existed have already had
    # their Elo applied — mark them so sync doesn't re-apply.
    if "elo_applied" not in cols and cols:
        db.execute("UPDATE games SET elo_applied = 1 WHERE completed = 1")

    user_cols = {row[1] for row in db.execute("PRAGMA table_info(users)").fetchall()}
    if user_cols:
        for col, defn in ADDED_COLUMNS["users"]:
            if col not in user_cols:
                db.execute(f"ALTER TABLE users ADD COLUMN {col} {defn}")
        db.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email ON users(email) WHERE email IS NOT NULL"
        )


def init_db() -> None:
    db = get_db()
    for stmt in _schema_statements():
        db.execute(stmt)

    if is_postgres():
        for table, columns in ADDED_COLUMNS.items():
            for col, defn in columns:
                db.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {col} {defn}")
        db.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email ON users (email) WHERE email IS NOT NULL"
        )
    else:
        _migrate_sqlite(db)

    # Seed teams if empty
    existing = db.execute("SELECT COUNT(*) AS c FROM teams").fetchone()["c"]
    if existing == 0:
        for abbr, info in NFL_TEAMS.items():
            db.execute(
                "INSERT INTO teams (abbr, name, conference, division, elo) VALUES (?, ?, ?, ?, ?)",
                (abbr, info["name"], info["conference"], info["division"], INITIAL_ELO),
            )

    # Set default season
    row = db.execute("SELECT value FROM settings WHERE key = 'current_season'").fetchone()
    if not row:
        db.execute("INSERT INTO settings (key, value) VALUES ('current_season', '2026')")
        db.execute("INSERT INTO settings (key, value) VALUES ('current_week', '1')")
        row = db.execute("SELECT value FROM settings WHERE key = 'current_season'").fetchone()

    # Databases that predate the reversion marker already carry ratings for
    # the season they are pointing at -- backfill regresses into the upcoming
    # season itself. Without this, the first sync after deploying would treat
    # them as un-reverted and regress a second time.
    if db.execute(
        "SELECT value FROM settings WHERE key = ?", (REVERTED_SEASON_KEY,)
    ).fetchone() is None:
        db.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?)",
            (REVERTED_SEASON_KEY, row["value"]),
        )

    db.commit()
    db.close()


def get_or_create_user(db, username: str) -> dict:
    """Look up a user by name (case-insensitive), creating them if new."""
    username = username.strip()
    if not USERNAME_RE.match(username):
        raise ValueError(
            "Username must be 1-24 characters: letters, numbers, spaces, . _ -"
        )
    row = db.execute(
        "SELECT * FROM users WHERE LOWER(username) = LOWER(?)", (username,)
    ).fetchone()
    if row is None:
        row = db.execute(
            "INSERT INTO users (username) VALUES (?) RETURNING *", (username,)
        ).fetchone()
        db.commit()
    return dict(row)


def _col(row, key, default=None):
    """Read a column from either a sqlite3.Row or a dict.

    sqlite3.Row has no .get(), so anything that may be handed a raw row must
    go through here rather than assuming a dict."""
    if row is None:
        return default
    try:
        keys = row.keys()
    except AttributeError:
        return default
    return row[key] if key in keys else default


def set_user_code(db, user_id: int, code: str) -> None:
    """Hash and store a player's 4-digit code, clearing any lockout."""
    from werkzeug.security import generate_password_hash

    if not CODE_RE.match(code or ""):
        raise ValueError("Code must be exactly 4 digits.")
    # Bumping session_epoch signs the player out of every device they are
    # already on. Resetting someone's code is the lever you reach for when a
    # device should lose access, and a year-long session cookie would
    # otherwise ignore it completely.
    db.execute(
        """UPDATE users SET pin_hash = ?, failed_attempts = 0, locked_until = NULL,
                            lockouts = 0, session_epoch = session_epoch + 1
           WHERE id = ?""",
        (generate_password_hash(code), user_id),
    )
    db.commit()


# A real hash of a code nobody has, checked when a name is not on the
# roster so that path costs the same as a wrong code for a real player.
# Without it, an unknown name answered ~100x faster, and the response time
# alone confirmed which names exist. Built on first use, not at import.
_DUMMY_PIN_HASH: str | None = None


def _burn_a_hash_check(code: str) -> None:
    from werkzeug.security import check_password_hash, generate_password_hash

    global _DUMMY_PIN_HASH
    if _DUMMY_PIN_HASH is None:
        _DUMMY_PIN_HASH = generate_password_hash("not-a-player")
    check_password_hash(_DUMMY_PIN_HASH, code or "")


def verify_user_code(user, code: str) -> bool:
    from werkzeug.security import check_password_hash

    stored = _col(user, "pin_hash")
    return bool(stored) and check_password_hash(stored, code or "")


def create_player(db, username: str, code: str) -> dict:
    """Create a roster entry. Raises ValueError on a bad name, a bad code,
    or a name that already exists."""
    from werkzeug.security import generate_password_hash

    username = (username or "").strip()
    if not USERNAME_RE.match(username):
        raise ValueError("Name must be 1-24 characters: letters, numbers, spaces, . _ -")
    if not CODE_RE.match(code or ""):
        raise ValueError("Code must be exactly 4 digits.")

    existing = db.execute(
        "SELECT id FROM users WHERE LOWER(username) = LOWER(?)", (username,)
    ).fetchone()
    if existing is not None:
        raise ValueError(f"{username} is already on the roster.")

    # Name and code go in together: a half-created player with a NULL pin_hash
    # would be a roster entry nobody can sign in as, holding the name hostage.
    row = db.execute(
        "INSERT INTO users (username, pin_hash) VALUES (?, ?) RETURNING *",
        (username, generate_password_hash(code)),
    ).fetchone()
    db.commit()
    return dict(row)


def lockout_minutes(lockouts: int) -> int:
    """How long the lockout numbered `lockouts` (1 = first) lasts."""
    return min(LOCKOUT_MINUTES * 2 ** max(lockouts - 1, 0), LOCKOUT_MAX_MINUTES)


def _locked_until(user) -> datetime | None:
    """The stored lock expiry as an aware datetime, or None if unset or unreadable."""
    locked_until = _col(user, "locked_until")
    if not locked_until:
        return None
    if isinstance(locked_until, datetime):
        until = locked_until
    else:
        try:
            until = datetime.fromisoformat(str(locked_until))
        except (ValueError, TypeError):
            return None
    if until.tzinfo is None:
        # Everything we write is UTC; assume that for anything else too, so
        # the comparison below stays timezone-aware on both engines.
        until = until.replace(tzinfo=timezone.utc)
    return until


def _is_locked(user) -> bool:
    """True while a player is inside their lockout window.

    Tolerates NULL, malformed and offset-less values: the stored column is
    plain TEXT, so it must never be able to raise."""
    until = _locked_until(user)
    return until is not None and datetime.now(timezone.utc) < until


def _wait_text(until: datetime) -> str:
    minutes = max(1, -(-int((until - datetime.now(timezone.utc)).total_seconds()) // 60))
    if minutes < 90:
        return f"{minutes} minute{'s' if minutes != 1 else ''}"
    return f"{round(minutes / 60)} hours"


def list_players(db) -> list[dict]:
    """The roster, for the admin panel.

    `has_code` distinguishes a player who can actually sign in from a legacy
    row with no code (get_or_create_user creates those, and seed_2026 leaves
    one behind). The admin panel shows them so they can be
    given a code or removed.
    """
    rows = db.execute(
        """SELECT id, username, pin_hash, failed_attempts, locked_until
           FROM users ORDER BY LOWER(username)"""
    ).fetchall()
    return [
        {
            "id": r["id"],
            "username": r["username"],
            "locked": _is_locked(r),
            "has_code": bool(_col(r, "pin_hash")),
        }
        for r in rows
    ]


# One message for an unknown name and a wrong code alike. The sign-in page no
# longer lists the roster, so it must not confirm names one guess at a time
# either: "that name isn't on the roster" versus "wrong code" would let anyone
# rebuild the list.
BAD_SIGNIN = "That name and code don't match."


def authenticate(db, username: str, code: str, trusted_device: bool = False) -> dict:
    """Verify a roster name and 4-digit code.

    Never creates accounts — an unknown name is an error, so nobody can typo
    themselves onto the roster. Raises ValueError on any failure.

    `trusted_device` is True when the request carries this player's own
    device cookie, issued under their current code (a browser they have signed
    in on since the last reset). Such a request
    ignores the account lockout and does not add to it: the lockout exists to
    stop strangers guessing, and without this exemption a stranger could keep
    any player -- the admin included -- locked out indefinitely just by
    typing wrong codes at their name. The per-IP limit still applies.
    """
    row = db.execute(
        "SELECT * FROM users WHERE LOWER(username) = LOWER(?)", ((username or "").strip(),)
    ).fetchone()
    if row is None:
        _burn_a_hash_check(code)
        raise ValueError(BAD_SIGNIN)
    user = dict(row)

    if trusted_device:
        if not verify_user_code(user, code):
            raise ValueError(BAD_SIGNIN)
        # Fall through to the success path, which also clears any lock a
        # stranger ran up against this account.
    elif _is_locked(user):
        raise ValueError(f"Too many wrong codes. Try again in {_wait_text(_locked_until(user))}.")

    if _col(user, "locked_until") is not None:
        # A stale lock: the window has passed (or the stored value is garbage).
        # Clear the counter too, so the player gets a full fresh allowance —
        # leaving it at the cap would let one typo re-lock them immediately,
        # every time, which is the opposite of a 15-minute lockout. The
        # lockouts streak is kept: it is what makes the next lock longer.
        db.execute(
            "UPDATE users SET failed_attempts = 0, locked_until = NULL WHERE id = ?",
            (user["id"],),
        )
        db.commit()
        user["failed_attempts"] = 0
        user["locked_until"] = None

    if not trusted_device and not verify_user_code(user, code):
        attempts = (user.get("failed_attempts") or 0) + 1
        locked_until = None
        lockouts = _col(user, "lockouts") or 0
        if attempts >= MAX_FAILED_ATTEMPTS:
            lockouts += 1
            locked_until = (
                datetime.now(timezone.utc) + timedelta(minutes=lockout_minutes(lockouts))
            ).isoformat()
        db.execute(
            "UPDATE users SET failed_attempts = ?, locked_until = ?, lockouts = ? WHERE id = ?",
            (attempts, locked_until, lockouts, user["id"]),
        )
        db.commit()
        raise ValueError(BAD_SIGNIN)

    db.execute(
        "UPDATE users SET failed_attempts = 0, locked_until = NULL, lockouts = 0 WHERE id = ?",
        (user["id"],),
    )
    db.commit()
    user["failed_attempts"] = 0
    user["locked_until"] = None
    return user


def unlock_user(db, username: str) -> bool:
    """Clear a lockout. Returns False if no such player exists."""
    row = db.execute(
        """UPDATE users SET failed_attempts = 0, locked_until = NULL, lockouts = 0
           WHERE LOWER(username) = LOWER(?) RETURNING id""",
        ((username or "").strip(),),
    ).fetchone()
    db.commit()
    return row is not None


def get_user(db, user_id: int) -> dict | None:
    row = db.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    return dict(row) if row else None


def set_setting(db, key: str, value: str) -> None:
    """Upsert a settings row. Caller is responsible for committing."""
    db.execute(
        """INSERT INTO settings (key, value) VALUES (?, ?)
           ON CONFLICT (key) DO UPDATE SET value = excluded.value""",
        (key, value),
    )


def get_setting(db, key: str) -> str | None:
    row = db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def get_current_season_week(db) -> tuple[int, int]:
    season = int(db.execute("SELECT value FROM settings WHERE key = 'current_season'").fetchone()["value"])
    week = int(db.execute("SELECT value FROM settings WHERE key = 'current_week'").fetchone()["value"])
    return season, week


def get_landing_week(db, season: int, current: int) -> int:
    """The week the site should open on.

    Normally the stored pointer, but it tracks whichever week ESPN names,
    and by the time the family sits down to pick that is often a slate
    already final. Landing there shows a page with nothing to do while the
    games they came for sit one click away. So walk forward past any week
    whose games are all played and stop at the first one still in progress
    or yet to kick off.

    Forward only, and never past the last week we hold: a single game that
    never gets a final score — postponed, or dropped by ESPN — must not be
    able to strand everyone in a week from a month ago, and running off the
    end of the schedule must not land them on an empty page.

    Preseason weeks are not part of the league, so a stored pointer still
    sitting in August is treated as Week 1.
    """
    from elogim.weeks import playable_week

    current = playable_week(current)
    rows = db.execute(
        """SELECT week, COUNT(*) AS total,
                  SUM(CASE WHEN completed = 1 THEN 1 ELSE 0 END) AS done
           FROM games WHERE season = ? AND week >= ?
           GROUP BY week ORDER BY week""",
        (season, current),
    ).fetchall()
    if not rows:
        return current
    for row in rows:
        if row["done"] < row["total"]:
            return row["week"]
    return rows[-1]["week"]


# The most teams the modern schedule puts on bye in a single week. Used as a
# sanity bound, not as a schedule rule: a regular-season week that appears to
# have more teams idle than this has almost certainly been only partly synced,
# and naming two dozen "bye" teams would be worse than naming none.
MAX_BYE_TEAMS = 6


def get_bye_teams(db, season: int, week: int) -> list[dict]:
    """Teams with no game in a regular-season week, in Elo order.

    Byes are a regular-season-only concept, so preseason and postseason weeks
    return nothing: a preseason week where two-thirds of the league sits out,
    or a Wild Card round where 18 teams are eliminated, is not a bye week and
    listing it as one would be nonsense.

    Returns [] rather than a wrong answer when the slate looks incomplete —
    see MAX_BYE_TEAMS. A half-synced week is the common case early on a
    Sunday, and it is the one case where this would otherwise mislead.
    """
    if season_type_for(week) != 2:
        return []

    playing = set()
    for row in db.execute(
        "SELECT home_team, away_team FROM games WHERE season = ? AND week = ?",
        (season, week),
    ).fetchall():
        playing.add(row["home_team"])
        playing.add(row["away_team"])

    if not playing:
        return []

    idle = [abbr for abbr in NFL_TEAMS if abbr not in playing]
    if len(idle) > MAX_BYE_TEAMS:
        return []

    rows = db.execute("SELECT abbr, elo FROM teams").fetchall()
    by_elo = {r["abbr"]: r["elo"] for r in rows}
    return sorted(
        ({"abbr": a, "name": NFL_TEAMS[a]["name"]} for a in idle),
        key=lambda t: -by_elo.get(t["abbr"], INITIAL_ELO),
    )


def get_team_ratings(db) -> list[dict]:
    rows = db.execute("SELECT * FROM teams ORDER BY elo DESC").fetchall()
    return [dict(r) for r in rows]


def get_week_games(
    db, season: int, week: int, user_id: int | None = None
) -> list[dict]:
    rows = db.execute(
        # `kickoff IS NULL` first keeps NULL kickoffs (manually added games) last
        # on both engines; bare `ORDER BY kickoff` sorts them first on SQLite
        # and last on PostgreSQL.
        "SELECT * FROM games WHERE season = ? AND week = ? "
        "ORDER BY kickoff IS NULL, kickoff, id",
        (season, week),
    ).fetchall()
    # Only currently registered models. Leftover "538 Elo" rows from the
    # retired built-in snapshot must not render next to live Elo.
    from elogim.models import get_models

    registered = {m.name for m in get_models()}
    games = []
    for row in rows:
        g = dict(row)
        home_elo = db.execute("SELECT elo FROM teams WHERE abbr = ?", (g["home_team"],)).fetchone()["elo"]
        away_elo = db.execute("SELECT elo FROM teams WHERE abbr = ?", (g["away_team"],)).fetchone()["elo"]
        is_neutral = bool(g.get("neutral", 0))
        g["home_elo"] = round(home_elo)
        g["away_elo"] = round(away_elo)
        # A graded game shows the forecast the model held before kickoff; live
        # ratings would show one that has already absorbed the result.
        if g.get("pregame_home_prob") is not None:
            home_win = g["pregame_home_prob"]
            spread = g["pregame_spread"]
        else:
            home_win = win_probability(home_elo, away_elo, is_neutral)
            spread = elo_spread(home_elo, away_elo, is_neutral)
        g["home_prob"] = round(home_win * 100, 1)
        g["away_prob"] = round((1 - home_win) * 100, 1)
        g["spread"] = round(spread, 1)
        g["elo_pick"] = g["home_team"] if g["home_prob"] > 50 else g["away_team"]
        g["is_neutral"] = is_neutral

        pick = None
        if user_id is not None:
            pick = db.execute(
                "SELECT picked_team, home_prob, save_client, save_seq FROM picks "
                "WHERE game_id = ? AND user_id = ?",
                (g["id"], user_id),
            ).fetchone()
        g["user_pick"] = pick["picked_team"] if pick else None
        g["user_home_prob"] = pick["home_prob"] if pick else None
        # Which edit wrote it. The page sends this back with its own edits,
        # so the server can tell an edit made against this pick from one made
        # before another device replaced it (see make_pick's `base`).
        g["user_pick_base"] = (
            {"client": pick["save_client"], "seq": pick["save_seq"]} if pick else None
        )

        # Once a game is locked, everyone's picks are public
        if is_game_locked(row):
            others = db.execute(
                """SELECT u.username, p.picked_team, p.home_prob
                   FROM picks p JOIN users u ON p.user_id = u.id
                   WHERE p.game_id = ? ORDER BY LOWER(u.username)""",
                (g["id"],),
            ).fetchall()
            g["all_picks"] = [dict(o) for o in others]
        else:
            g["all_picks"] = []

        g["home_name"] = NFL_TEAMS[g["home_team"]]["name"]
        g["away_name"] = NFL_TEAMS[g["away_team"]]["name"]
        g["home_color"] = NFL_TEAMS[g["home_team"]].get("color", "#000000")
        g["away_color"] = NFL_TEAMS[g["away_team"]].get("color", "#000000")
        g["locked"] = is_game_locked(g)

        if g.get("kickoff"):
            try:
                ko = datetime.fromisoformat(g["kickoff"].replace("Z", "+00:00"))
                # Server-rendered fallback only. Kickoffs are stored in UTC, so
                # an evening ET game renders here on the FOLLOWING day; the
                # label keeps that honest for the no-JS case. The template also
                # emits the raw ISO timestamp in data-kickoff, and the browser
                # rewrites this text into the viewer's own local timezone.
                g["kickoff_display"] = ko.strftime("%a %b %d, %I:%M %p UTC")
            except (ValueError, TypeError):
                g["kickoff_display"] = None
        else:
            g["kickoff_display"] = None

        preds = db.execute(
            "SELECT model_name, home_prob, spread FROM model_predictions WHERE game_id = ?",
            (g["id"],),
        ).fetchall()
        g["model_predictions"] = {
            row["model_name"]: {
                "home_prob": round(row["home_prob"] * 100, 1),
                "away_prob": round((1 - row["home_prob"]) * 100, 1),
                "spread": row["spread"],
            }
            for row in preds
            if row["model_name"] in registered
        }

        games.append(g)
    return games


def is_game_locked(game) -> bool:
    """Check if a game is locked (past kickoff or completed)."""
    if game["completed"]:
        return True
    kickoff = game["kickoff"] if "kickoff" in game.keys() else None
    if kickoff:
        try:
            ko = datetime.fromisoformat(kickoff.replace("Z", "+00:00"))
            if datetime.now(timezone.utc) >= ko:
                return True
        except (ValueError, TypeError):
            pass
    return False


# make_pick's default for `base`: no check, as for pages and callers that
# predate it. Distinct from None, which is "the page saw no pick".
UNCHECKED = object()


def stored_pick(db, user_id: int, game_id: int) -> dict | None:
    """The user's stored pick for a game and the page edit that wrote it."""
    row = db.execute(
        "SELECT home_prob, save_client, save_seq FROM picks WHERE user_id = ? AND game_id = ?",
        (user_id, game_id),
    ).fetchone()
    if row is None:
        return None
    return {"home_prob": row["home_prob"], "client": row["save_client"], "seq": row["save_seq"]}


def make_pick(
    db,
    user_id: int,
    game_id: int,
    home_prob: float,
    save_client: str | None = None,
    save_seq: int | None = None,
    base=UNCHECKED,
) -> bool:
    """Record a probabilistic pick for a game by a specific user.

    Args:
        home_prob: User's predicted probability that the home team wins (0.0-1.0).
        save_client, save_seq: The page that sent this edit and its edit
            counter. A save is skipped when the stored pick came from the same
            page with the same or a later counter: that is a delayed request
            or a retry arriving after a newer edit.
        base: The stored pick the page made this edit against, as
            (save_client, save_seq) -- either may be None for a pick saved
            without tags -- or None when the page saw no pick. A save over a
            pick from another page is skipped unless that pick is the base:
            otherwise the edit was chosen before the stored one and would put
            an older choice back. Left out, saves from another page always
            win, as before.

    Returns:
        False when the save was skipped. stored_pick() says what won.
    """
    game = db.execute("SELECT * FROM games WHERE id = ?", (game_id,)).fetchone()
    if not game:
        raise ValueError("Game not found")
    if (save_client is None) != (save_seq is None):
        raise ValueError("save_client and save_seq go together")
    if not 0.0 <= home_prob <= 1.0:
        raise ValueError("home_prob must be between 0.0 and 1.0")
    if save_client is not None:
        # A retry of an edit that is already stored, or an older one from the
        # same page, changes nothing, so it is answered before the lock: the
        # save its first copy made before kickoff stands, and "locked" would
        # tell the player it had not.
        stored = stored_pick(db, user_id, game_id)
        if stored and stored["client"] == save_client and stored["seq"] >= save_seq:
            return stored["seq"] == save_seq
    if is_game_locked(game):
        raise ValueError("Game is locked (past kickoff or completed)")
    if get_user(db, user_id) is None:
        raise ValueError("User not found")

    check_base = 0 if base is UNCHECKED else 1
    if base is None or base is UNCHECKED:
        # seq -1 matches no stored pick, tagged or not: a page that saw none
        # cannot replace one that another page has saved since.
        base_client, base_seq = None, -1
    else:
        base_client, base_seq = base

    picked_team = game["home_team"] if home_prob >= 0.5 else game["away_team"]
    db.execute(
        """INSERT INTO picks (user_id, game_id, picked_team, home_prob, save_client, save_seq)
           VALUES (?, ?, ?, ?, ?, ?)
           ON CONFLICT (user_id, game_id)
           DO UPDATE SET picked_team = excluded.picked_team,
                         home_prob = excluded.home_prob,
                         save_client = excluded.save_client,
                         save_seq = excluded.save_seq
           WHERE excluded.save_client IS NULL
              OR (picks.save_client = excluded.save_client
                  AND picks.save_seq < excluded.save_seq)
              OR ((picks.save_client IS NULL OR picks.save_client <> excluded.save_client)
                  AND (? = 0
                       OR (COALESCE(picks.save_client, '') = COALESCE(?, '')
                           AND COALESCE(picks.save_seq, -2) = COALESCE(?, -2))))""",
        (user_id, game_id, picked_team, home_prob, save_client, save_seq,
         check_base, base_client, base_seq),
    )
    stored = db.execute(
        "SELECT save_client, save_seq FROM picks WHERE user_id = ? AND game_id = ?",
        (user_id, game_id),
    ).fetchone()
    db.commit()
    return save_client is None or (
        stored["save_client"] == save_client and stored["save_seq"] == save_seq
    )


def snapshot_pregame_line(db, game) -> None:
    """Freeze what the model thought before this game's result moves ratings.

    The card's model line is computed from current team ratings, which is right
    for a game not yet played and wrong the instant one is graded: applying the
    result moves both teams, so a finished game showed a forecast the model had
    never actually made -- one that had already absorbed the outcome it was
    supposedly predicting, and drifted further for the rest of the season.

    Every path that applies a result calls this immediately BEFORE
    update_ratings, so the stored number is the one the model held going in.
    Writes once: re-grading a game must not overwrite the original forecast
    with a line computed from post-game ratings.
    """
    if game["pregame_home_prob"] is not None:
        return

    home_elo = db.execute(
        "SELECT elo FROM teams WHERE abbr = ?", (game["home_team"],)
    ).fetchone()["elo"]
    away_elo = db.execute(
        "SELECT elo FROM teams WHERE abbr = ?", (game["away_team"],)
    ).fetchone()["elo"]
    is_neutral = bool(game["neutral"]) if "neutral" in game.keys() else False

    db.execute(
        "UPDATE games SET pregame_home_prob = ?, pregame_spread = ? WHERE id = ?",
        (
            win_probability(home_elo, away_elo, is_neutral),
            elo_spread(home_elo, away_elo, is_neutral),
            game["id"],
        ),
    )


def backfill_pregame_lines(db) -> int:
    """Freeze the model line on finished games that never got one.

    snapshot_pregame_line fires at the moment a game is marked final, so games
    that finished before the columns reached this database have nothing
    stored, and their card keeps rendering live ratings that move all season.

    Current ratings are the right line to freeze only while nothing has moved
    them since those games were played. That holds when no result in the
    latest season has been applied to the ratings -- preseason games never
    apply one, a regular-season result always does. Anything else raises
    rather than guesses: a line computed from ratings that already absorbed
    the outcome is the exact bug the freeze exists to prevent.

    Returns the number of games given a line.
    """
    rows = db.execute(
        """SELECT * FROM games
           WHERE completed = 1 AND home_score IS NOT NULL
           AND pregame_home_prob IS NULL"""
    ).fetchall()
    if not rows:
        return 0

    latest = db.execute("SELECT MAX(season) AS s FROM games").fetchone()["s"]
    older = sorted({r["season"] for r in rows if r["season"] != latest})
    if older:
        raise ValueError(
            f"Games in season(s) {', '.join(str(s) for s in older)} have no "
            f"stored line, and season {latest} has been played since. Their "
            "pre-kickoff ratings are gone; leave them unset."
        )

    applied = db.execute(
        "SELECT COUNT(*) AS c FROM games WHERE season = ? AND elo_applied = 1",
        (latest,),
    ).fetchone()["c"]
    if applied:
        raise ValueError(
            f"{applied} result(s) in season {latest} have already moved the "
            "ratings, so today's ratings are not the line these games were "
            "played under."
        )

    for row in rows:
        snapshot_pregame_line(db, row)
    db.commit()
    return len(rows)


def apply_result(db, game_id: int) -> bool:
    """Move both teams' ratings for one finished game, exactly once.

    The only place a result reaches team ratings. The score poller (a
    background thread) and page-load syncs (request threads) can both reach
    the same game, and each used to read "elo_applied = 0", compute, then
    write -- so an unlucky interleaving applied a result twice. Here the
    claim is a conditional UPDATE in the same transaction as the rating
    change: whoever claims the game applies it, anyone else gets False.
    Preseason games are claimed but never move ratings (starters barely
    play). Returns True if this call applied the result.
    """
    claimed = db.execute(
        """UPDATE games SET elo_applied = 1
           WHERE id = ? AND elo_applied = 0 AND completed = 1
           AND home_score IS NOT NULL AND away_score IS NOT NULL""",
        (game_id,),
    )
    if claimed.rowcount != 1:
        db.commit()
        return False

    game = db.execute("SELECT * FROM games WHERE id = ?", (game_id,)).fetchone()
    # Before the ratings move -- see snapshot_pregame_line.
    snapshot_pregame_line(db, game)
    season_type = game["season_type"] if "season_type" in game.keys() else 2
    if season_type != 1:
        home_elo = db.execute("SELECT elo FROM teams WHERE abbr = ?", (game["home_team"],)).fetchone()["elo"]
        away_elo = db.execute("SELECT elo FROM teams WHERE abbr = ?", (game["away_team"],)).fetchone()["elo"]
        is_neutral = bool(game["neutral"]) if "neutral" in game.keys() else False
        new_home, new_away = update_ratings(
            home_elo, away_elo, game["home_score"], game["away_score"], is_neutral
        )
        db.execute("UPDATE teams SET elo = ? WHERE abbr = ?", (new_home, game["home_team"]))
        db.execute("UPDATE teams SET elo = ? WHERE abbr = ?", (new_away, game["away_team"]))
    db.commit()
    return True


def apply_completed_results(db, season: int, week: int) -> None:
    """Apply every finished, not-yet-applied regular or postseason game of a week."""
    rows = db.execute(
        """SELECT id FROM games
           WHERE season = ? AND week = ? AND completed = 1
           AND home_score IS NOT NULL AND elo_applied = 0
           AND season_type != 1""",
        (season, week),
    ).fetchall()
    for row in rows:
        apply_result(db, row["id"])


def enter_score(db, game_id: int, home_score: int, away_score: int) -> None:
    """Record a final score by hand and apply it to ratings.

    Re-entering a score for a game already applied records the new score but
    does not move ratings a second time.
    """
    game = db.execute("SELECT * FROM games WHERE id = ?", (game_id,)).fetchone()
    if not game:
        raise ValueError("Game not found")

    db.execute(
        "UPDATE games SET home_score = ?, away_score = ?, completed = 1 WHERE id = ?",
        (home_score, away_score, game_id),
    )
    apply_result(db, game_id)


def brier_points(prob: float, outcome: float) -> float:
    """538-style Brier points: 25 - 100*(prob - outcome)^2.

    Returns a value between -75 (100% confident and wrong) and +25 (100%
    confident and right).  A 50/50 pick scores 0.
    """
    return 25.0 - 100.0 * (prob - outcome) ** 2


def phase_clause(phase: str, alias: str = "g") -> str:
    """SQL fragment restricting games to one scoring phase.

    Preseason (season_type 1) scores on its own board; the regular board
    covers the regular season and playoffs together.
    """
    if phase == PHASE_PRESEASON:
        return f"AND {alias}.season_type = 1"
    return f"AND {alias}.season_type >= 2"


def get_scoreboard(db, season: int, user_id: int | None = None, phase: str = PHASE_REGULAR) -> dict:
    """Get a user's scoring for one phase of a season using 538 Brier points."""
    games = db.execute(
        "SELECT g.*, p.picked_team, p.home_prob AS user_home_prob "
        "FROM games g LEFT JOIN picks p ON g.id = p.game_id AND p.user_id = ? "
        f"WHERE g.season = ? AND g.completed = 1 {phase_clause(phase)}",
        (user_id, season),
    ).fetchall()

    user_points = 0.0
    user_correct = 0
    total = 0

    for g in games:
        if g["home_score"] is None or g["home_score"] == g["away_score"]:
            continue  # unplayed, or a tie: 538's game does not score ties
        total += 1
        home_won = g["home_score"] > g["away_score"]
        outcome = 1.0 if home_won else 0.0
        winner = g["home_team"] if home_won else g["away_team"]

        if g["user_home_prob"] is not None:
            user_points += brier_points(g["user_home_prob"], outcome)
            if g["picked_team"] == winner:
                user_correct += 1

    return {
        "total_games": total,
        "user_correct": user_correct,
        "user_points": round(user_points, 1),
        "user_pct": round(user_correct / total * 100, 1) if total > 0 else 0,
    }


def get_leaderboard(
    db, season: int, phase: str = PHASE_REGULAR, week: int | None = None
) -> list[dict]:
    """Rank all users by 538 Brier points for one phase of a season, tagged
    with each player's rank movement since the most recently completed week.

    Ranking is always on the season total. Pass `week` to have each entry also
    carry what that one week was worth — `week_points`, `week_picks` and
    `week_correct` — so a board can show the week and the season side by side
    without a second query.
    """
    rows = db.execute(
        f"""SELECT u.id, u.username, p.home_prob, g.home_score, g.away_score, g.week
           FROM users u
           LEFT JOIN picks p ON p.user_id = u.id
           LEFT JOIN games g ON g.id = p.game_id
               AND g.season = ? AND g.completed = 1 AND g.home_score IS NOT NULL
               {phase_clause(phase)}""",
        (season,),
    ).fetchall()

    def build(rows_subset):
        stats: dict[int, dict] = {}
        for r in rows_subset:
            s = stats.setdefault(
                r["id"],
                {"username": r["username"], "points": 0.0, "correct": 0, "picks": 0},
            )
            if r["home_score"] is None or r["home_score"] == r["away_score"]:
                continue  # unplayed, or a tie: not scored, as in 538's game
            home_won = r["home_score"] > r["away_score"]
            outcome = 1.0 if home_won else 0.0
            s["picks"] += 1
            s["points"] += brier_points(r["home_prob"], outcome)
            if (r["home_prob"] >= 0.5) == home_won:
                s["correct"] += 1
        return sorted(stats.values(), key=lambda s: (-s["points"], s["username"].lower()))

    board = build(rows)
    for s in board:
        s["points"] = round(s["points"], 1)

    # What the week being viewed was worth, alongside the season total.
    # None, not 0.0, for a player with nothing graded that week: 0.0 is a real
    # score (every pick a coin flip, or the wins and losses cancelling), and
    # "no games settled yet" is a different thing to say on a Thursday.
    weekly = (
        {s["username"]: s for s in build([r for r in rows if r["week"] == week])}
        if week is not None
        else {}
    )
    for s in board:
        w = weekly.get(s["username"])
        graded = w["picks"] if w else 0
        s["week_points"] = round(w["points"], 1) if graded else None
        s["week_picks"] = graded
        s["week_correct"] = w["correct"] if w else 0

    # Who had the best week, which is the other half of the question a
    # standings table cannot answer. Ties all get the flag; a week with
    # nothing graded gets none, rather than crowning whoever sorts first.
    scored = [s["week_points"] for s in board if s["week_points"] is not None]
    best = max(scored) if scored else None
    for s in board:
        s["week_best"] = best is not None and s["week_points"] == best

    weeks_played = {r["week"] for r in rows if r["week"] is not None}
    latest_week = max(weeks_played) if weeks_played else None
    prior_weeks_exist = bool(weeks_played - {latest_week}) if latest_week is not None else False

    if prior_weeks_exist:
        prior_rows = [r for r in rows if r["week"] is None or r["week"] < latest_week]
        prior_rank = {s["username"]: i + 1 for i, s in enumerate(build(prior_rows))}
        for i, s in enumerate(board):
            prev = prior_rank.get(s["username"])
            s["rank_delta"] = (prev - (i + 1)) if prev is not None else None
    else:
        for s in board:
            s["rank_delta"] = None

    return board


def get_pick_status(db, season: int, week: int) -> dict:
    """Who has picked the games of a week that can still be picked.

    Counts only, never which side: before kickoff a pick is private, and
    "Sam has 9 of 14 in" nudges without giving anything away. Only games
    still open count -- a game that kicked off without your pick is gone,
    and counting it would leave a Monday-night straggler looking behind
    all week for something they can no longer fix.

    Players are the roster entries with a code: a legacy row with no
    code cannot sign in, so it cannot pick, and listing it would only ever
    read as someone who never showed up.
    """
    rows = db.execute(
        "SELECT id, kickoff, completed FROM games WHERE season = ? AND week = ?",
        (season, week),
    ).fetchall()
    open_games = [r for r in rows if not is_game_locked(r)]
    open_ids = {r["id"] for r in open_games}

    kickoffs = sorted(r["kickoff"] for r in open_games if r["kickoff"])
    players = [p for p in list_players(db) if p["has_code"]]

    picked: dict[int, set[int]] = {}
    if open_ids:
        for r in db.execute(
            "SELECT p.user_id, p.game_id FROM picks p JOIN games g ON g.id = p.game_id "
            "WHERE g.season = ? AND g.week = ?",
            (season, week),
        ).fetchall():
            if r["game_id"] in open_ids:
                picked.setdefault(r["user_id"], set()).add(r["game_id"])

    status = []
    for p in players:
        mine = picked.get(p["id"], set())
        # The first open game this player has not picked: the deadline that
        # actually bites them, which is not always the week's next kickoff.
        unpicked = sorted(
            r["kickoff"] for r in open_games if r["id"] not in mine and r["kickoff"]
        )
        status.append(
            {
                "username": p["username"],
                "picked": len(mine),
                "open": len(open_ids),
                "missing": len(open_ids) - len(mine),
                "next_deadline": unpicked[0] if unpicked else None,
            }
        )
    # Furthest behind first: the list exists to say who still needs to pick.
    status.sort(key=lambda s: (-s["missing"], s["username"].lower()))

    return {
        "season": season,
        "week": week,
        "open_games": len(open_ids),
        "next_kickoff": kickoffs[0] if kickoffs else None,
        "players": status,
        "done": sum(1 for s in status if s["missing"] == 0),
    }


REVERTED_SEASON_KEY = "elo_reverted_for_season"


def apply_season_reversion(db, season: int) -> bool:
    """Regress every team's Elo 1/3 toward the mean for the start of `season`.

    Idempotent, and that is the whole point: the app can enter a new season
    by several routes (the admin pressing Advance, or an ESPN sync moving the
    pointer on its own), and the reversion must happen exactly once no matter
    which one gets there first. The season it was last applied for is recorded
    in settings; an equal or later marker makes this a no-op.

    Returns True if ratings were regressed, False if it was already done.
    """
    marker = get_setting(db, REVERTED_SEASON_KEY)
    if marker is not None and int(marker) >= season:
        return False

    for team in db.execute("SELECT abbr, elo FROM teams").fetchall():
        db.execute(
            "UPDATE teams SET elo = ? WHERE abbr = ?",
            (regress_to_mean(team["elo"]), team["abbr"]),
        )
    set_setting(db, REVERTED_SEASON_KEY, str(season))
    db.commit()
    return True


def set_current_season_week(db, season: int, week: int) -> None:
    """Point the app at a season/week, applying between-season Elo reversion
    if this is the move into a new season.

    Every caller that repoints the app — the ESPN sync routes, the background
    poller, and advance_week's rollover — goes through here, so reversion can
    never be skipped by taking a different route into the new season.
    """
    set_setting(db, "current_season", str(season))
    set_setting(db, "current_week", str(week))
    db.commit()
    apply_season_reversion(db, season)


def advance_week(db) -> None:
    season, week = get_current_season_week(db)
    incomplete = db.execute(
        "SELECT COUNT(*) AS c FROM games WHERE season = ? AND week = ? AND completed = 0",
        (season, week),
    ).fetchone()["c"]
    if incomplete > 0:
        raise ValueError(f"Cannot advance: {incomplete} games still incomplete in week {week}")

    # Find the next week in this season that actually has games. Skipping to
    # the next *populated* week matters because week 0 is never used and the
    # Pro Bowl week is always empty (its AFC/NFC teams are filtered out).
    next_row = db.execute(
        "SELECT MIN(week) AS w FROM games WHERE season = ? AND week > ?",
        (season, week),
    ).fetchone()
    next_week = next_row["w"] if next_row else None

    if next_week is not None:
        db.execute("UPDATE settings SET value = ? WHERE key = 'current_week'", (str(next_week),))
        db.commit()
        return

    # Nothing later in this season. Only the Super Bowl genuinely ends the
    # season. Anywhere else — an unsynced regular-season week, the
    # preseason/regular boundary, an unsynced playoff round, or the
    # always-empty Pro Bowl week — an empty "next week" only means ESPN has
    # not been synced that far yet, and rolling over would wrongly regress
    # every team's Elo toward the mean.
    if week < SUPER_BOWL_WEEK:
        raise ValueError(
            f"No games after week {week} in season {season}. "
            "Sync from ESPN before advancing."
        )

    # Reaching the Super Bowl week is not the same as having played it. The
    # sync paths set current_week = 23 the moment ESPN reports postseason
    # week 5, so an empty week 23 means the game has not been synced yet --
    # and the "no incomplete games" check above passes trivially when there
    # are no games at all.
    played = db.execute(
        "SELECT COUNT(*) AS c FROM games WHERE season = ? AND week = ? AND completed = 1",
        (season, week),
    ).fetchone()["c"]
    if played == 0:
        raise ValueError(
            f"Week {week} of season {season} has no completed games. "
            "Sync from ESPN before advancing."
        )

    set_current_season_week(db, season + 1, 1)


def snapshot_elo(db, season: int, week: int) -> None:
    """Store a snapshot of all team Elo ratings for historical tracking."""
    teams = db.execute("SELECT abbr, elo FROM teams").fetchall()
    for team in teams:
        db.execute(
            """INSERT INTO elo_history (team, season, week, elo)
               VALUES (?, ?, ?, ?)
               ON CONFLICT (team, season, week) DO UPDATE SET elo = excluded.elo""",
            (team["abbr"], season, week, team["elo"]),
        )
    db.commit()


def get_available_seasons(db) -> list[int]:
    """Get all seasons that have games in the database."""
    rows = db.execute(
        "SELECT DISTINCT season FROM games ORDER BY season DESC"
    ).fetchall()
    return [row["season"] for row in rows]


def add_game(db, season: int, week: int, home: str, away: str) -> int:
    """Add a manually-entered game.

    season_type is derived from the week rather than left to the column
    default: a game added at a preseason week must carry season_type = 1, or
    it would move team Elo and score on the regular leaderboard while being
    displayed under the preseason.
    """
    row = db.execute(
        """INSERT INTO games (season, week, home_team, away_team, season_type)
           VALUES (?, ?, ?, ?, ?) RETURNING id""",
        (season, week, home, away, season_type_for(week)),
    ).fetchone()
    db.commit()
    return row["id"]


def generate_sample_schedule(db, season: int) -> None:
    """Generate a sample Week 1 schedule for the given season."""
    week1_matchups = [
        ("KC", "BAL"),
        ("PHI", "GB"),
        ("SF", "NYJ"),
        ("DET", "LAR"),
        ("DAL", "CLE"),
        ("MIA", "JAX"),
        ("BUF", "ARI"),
        ("CIN", "NE"),
        ("HOU", "IND"),
        ("MIN", "NYG"),
        ("NO", "CAR"),
        ("PIT", "ATL"),
        ("SEA", "TB"),
        ("DEN", "LV"),
        ("LAC", "CHI"),
        ("WAS", "TEN"),
    ]
    for home, away in week1_matchups:
        add_game(db, season, 1, home, away)

    week2_matchups = [
        ("BAL", "KC"),
        ("GB", "PHI"),
        ("NYJ", "SF"),
        ("LAR", "DET"),
        ("CLE", "DAL"),
        ("JAX", "MIA"),
        ("ARI", "BUF"),
        ("NE", "CIN"),
        ("IND", "HOU"),
        ("NYG", "MIN"),
        ("CAR", "NO"),
        ("ATL", "PIT"),
        ("TB", "SEA"),
        ("LV", "DEN"),
        ("CHI", "LAC"),
        ("TEN", "WAS"),
    ]
    for home, away in week2_matchups:
        add_game(db, season, 2, home, away)
