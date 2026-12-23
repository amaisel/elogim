"""Flask application for the NFL Elo prediction game."""

import bisect
import hmac
import ipaddress
import logging
import os
from datetime import timedelta

from itsdangerous import BadSignature, URLSafeTimedSerializer
from werkzeug.middleware.proxy_fix import ProxyFix

from elogim import ratelimit

from flask import (
    Flask,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from elogim.data import (
    _col,
    add_game,
    advance_week,
    BAD_SIGNIN,
    authenticate,
    create_player,
    enter_score,
    get_available_seasons,
    get_bye_teams,
    get_current_season_week,
    get_db,
    get_landing_week,
    get_leaderboard,
    get_pick_status,
    get_scoreboard,
    get_setting,
    get_team_ratings,
    get_user,
    get_week_games,
    init_db,
    set_current_season_week,
    list_players,
    UNCHECKED,
    make_pick,
    stored_pick,
    set_setting,
    set_user_code,
    snapshot_elo,
    unlock_user,
    NFL_TEAMS,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)

log = logging.getLogger(__name__)

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY")
if not app.secret_key:
    app.secret_key = "dev-only-insecure-key"
    log.warning("SECRET_KEY not set — using an insecure dev key. Set it in production!")

# Family devices stay signed in — the 4-digit code is the only gate, and
# re-entering it on every visit is exactly the friction this replaces.
app.permanent_session_lifetime = timedelta(days=365)

# The session cookie must not ride along on a cross-site request. This is the
# project's CSRF mitigation: every POST route here is form-driven and there is
# no dependency budget for real per-form tokens, but SameSite=Lax stops another
# origin's form from carrying the cookie in the first place.
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_HTTPONLY"] = True

# Comma-separated list of usernames allowed to use admin actions (advance
# week, sync a week, add game, manual scores, manage the roster).
ADMIN_USERS = {
    u.strip().lower() for u in os.environ.get("ELOGIM_ADMIN_USERS", "").split(",") if u.strip()
}

# An unset allowlist must NOT mean "everyone is an admin" on a real deploy:
# ELOGIM_ADMIN_USERS is declared `sync: false` in render.yaml, so forgetting
# to fill it in would otherwise hand every family member the buttons that
# reset other people's sign-in codes and advance the week.
#
# It stays open for local play, where requiring configuration is pure
# friction. "Local" is judged the same way the SECRET_KEY warning above
# already judges it: a process with neither a real SECRET_KEY nor an external
# database is a dev box, not a deployment.
IS_LOCAL = not os.environ.get("SECRET_KEY") and not os.environ.get("DATABASE_URL")
OPEN_ADMIN = IS_LOCAL and not ADMIN_USERS

# Who is signing in, for the per-IP limit on wrong codes (elogim/ratelimit.py).
#
# Behind a proxy, request.remote_addr is the proxy, not the player, and the
# left end of X-Forwarded-For is whatever the client chose to send. Render
# fronts services with Cloudflare, whose CF-Connecting-IP header carries the
# real address and cannot be forged (Cloudflare rejects a request that sends
# its own); X-Forwarded-For there ends in Cloudflare's and Render's internal
# hops, so the usual "trust the last entry" would see 10.x for everyone. So:
#
#   * On Render (Render sets RENDER), read CF-Connecting-IP.
#   * Elsewhere, ELOGIM_CLIENT_IP_HEADER names a header to trust instead, or
#     ProxyFix takes the client from the last ELOGIM_PROXY_HOPS entries of
#     X-Forwarded-For (default 1 on a deploy, e.g. Fly; 0 locally).
#
# Either way, if the address that comes out is not a public one on a real
# deploy, the detection is wrong and every player would share one bucket --
# letting one guesser lock the whole family out of signing in. _client_ip
# returns None then, the per-IP limit stands down, and the per-player lockout
# (in the database, independent of IPs) still applies.
CLIENT_IP_HEADER = os.environ.get(
    "ELOGIM_CLIENT_IP_HEADER", "CF-Connecting-IP" if os.environ.get("RENDER") else ""
).strip()
PROXY_HOPS = int(os.environ.get("ELOGIM_PROXY_HOPS", "0" if IS_LOCAL else "1"))
if PROXY_HOPS > 0 and not CLIENT_IP_HEADER:
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=PROXY_HOPS)

_warned_ip_detection = False


def _client_ip() -> str | None:
    """The player's address for rate limiting, or None if it can't be trusted."""
    global _warned_ip_detection
    raw = (
        request.headers.get(CLIENT_IP_HEADER, "") if CLIENT_IP_HEADER else request.remote_addr
    ) or ""
    try:
        addr = ipaddress.ip_address(raw.split(",")[0].strip())
    except ValueError:
        addr = None
    if addr is None or (not IS_LOCAL and not addr.is_global):
        if not _warned_ip_detection:
            _warned_ip_detection = True
            log.warning(
                "Sign-in sees client address %r, which is not a public IP: the per-IP "
                "limit on wrong codes is off. Set ELOGIM_CLIENT_IP_HEADER or "
                "ELOGIM_PROXY_HOPS for this host (see DEPLOY.md). Per-player "
                "lockouts still apply.",
                raw,
            )
        return None
    return str(addr)

# Never send the session cookie over plain HTTP on a real deploy. Left off
# locally, where the dev server is http:// and a secure cookie would simply
# never be sent.
app.config["SESSION_COOKIE_SECURE"] = not IS_LOCAL

if not ADMIN_USERS and not IS_LOCAL:
    log.warning(
        "ELOGIM_ADMIN_USERS is not set on a production-like deploy — NO ONE has "
        "admin access. Set it to a comma-separated list of usernames (e.g. "
        "ELOGIM_ADMIN_USERS=Alex) and restart to restore the admin controls."
    )

# Optional token that lets an external cron (e.g. a GitHub Actions schedule)
# hit POST /sync without a login: ?token=... or "Authorization: Bearer ...".
SYNC_TOKEN = os.environ.get("ELOGIM_SYNC_TOKEN", "")


def _has_sync_token() -> bool:
    if not SYNC_TOKEN:
        return False
    supplied = request.args.get("token", "")
    auth = request.headers.get("Authorization", "")
    if auth.startswith("Bearer "):
        supplied = supplied or auth[len("Bearer "):]
    # Constant-time, so response timing cannot be used to recover the token a
    # character at a time.
    return hmac.compare_digest(supplied.encode(), SYNC_TOKEN.encode())


# When a cron-driven /sync last ran in full. In-process, like the poller's
# own state -- one gunicorn worker -- and forgotten on restart, so the first
# ping after a wake always does the full sync.
_last_full_cron_sync = None


def _cron_sync_can_rest() -> bool:
    """Whether a token GET to /sync can answer without the database.

    The cron jobs ping /sync every 5-10 minutes to keep the instance awake,
    and before_request opens a connection for each one -- which on its own
    kept Neon awake whenever the app was, the same cost the quiet poller was
    written to stop. While the poller has confirmed the scoreboard within
    ten minutes, the ping has nothing to add but the extras only /sync does
    (backfill, model predictions, Elo snapshots, last_espn_ok), and those
    keep for QUIET_RESYNC. The freshness alarm allows six hours.
    """
    from datetime import datetime, timedelta, timezone

    from elogim.tasks import QUIET_RESYNC, confirmed_fresh_within

    if _last_full_cron_sync is None or not confirmed_fresh_within(timedelta(minutes=10)):
        return False
    return datetime.now(timezone.utc) - _last_full_cron_sync < QUIET_RESYNC


@app.after_request
def _security_headers(resp):
    """Stop other sites framing the app (the admin forms act on one click),
    stop MIME sniffing, and keep page URLs out of outbound Referer headers."""
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Content-Security-Policy", "frame-ancestors 'none'")
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "same-origin")
    return resp


@app.before_request
def before_request():
    if request.endpoint in ("login", "static", "health"):
        return
    if (
        request.endpoint == "do_sync"
        and request.method == "GET"
        and _has_sync_token()
        and _cron_sync_can_rest()
    ):
        # 200 like every other /sync answer, so it never counts towards
        # cron-job.org's auto-disable; the ping has already done its real
        # job, which is keeping the instance awake.
        return jsonify({"ok": True, "rested": True})
    g.db = get_db()
    from elogim.models import init_models
    init_models(g.db)

    g.user = None
    g.is_admin = False
    if request.endpoint in ("do_sync", "sync_freshness", "pick_status") and _has_sync_token():
        return

    user_id = session.get("user_id")
    if user_id is not None:
        g.user = get_user(g.db, user_id)
        # A session minted before the player's code was reset is stale --
        # see set_user_code. Treat it as signed out.
        #
        # Missing defaults to 0, which matches a user who has never had a
        # reset: sessions predating this check stay valid across the deploy
        # rather than signing the whole family out at once.
        if g.user is not None and session.get("epoch", 0) != _col(g.user, "session_epoch", 0):
            g.user = None
    if g.user is None:
        session.pop("user_id", None)
        if request.path.startswith("/api/"):
            return jsonify({"error": "Not logged in"}), 401
        return redirect(url_for("login"))
    g.is_admin = OPEN_ADMIN or g.user["username"].lower() in ADMIN_USERS


@app.teardown_appcontext
def close_db(exception):
    db = getattr(g, "db", None)
    if db is not None:
        db.close()


# A browser a player has signed in on before carries a signed device cookie
# naming them. It does two jobs:
#
#   * The sign-in page greets that player by name, so a returning phone is one
#     field (the code) rather than two. Nobody else's name is ever shown: the
#     page no longer lists the roster, which used to publish every player's
#     name to anyone who found the URL.
#   * It exempts the player from their own account lockout (see
#     data.authenticate). Without that, a stranger who knew a name could keep
#     that player locked out for as long as they liked.
#
# The cookie identifies; it never authenticates. The code is still required.
#
# It also carries the session_epoch it was issued under. A code reset bumps
# that, so an old cookie still gets the greeting but loses the lockout
# exemption: otherwise a browser cut off by a reset could go on guessing the
# new code with only the per-IP limit in its way. Cookies from before the
# epoch was added hold a bare user id and are treated the same way, until the
# next sign-in replaces them.
DEVICE_COOKIE = "n4l_device"
DEVICE_MAX_AGE = 365 * 24 * 60 * 60
_device_signer = URLSafeTimedSerializer(app.secret_key, salt="n4l-device")


def _device_user(db):
    """(player, trusted): who this browser's device cookie names, or None, and
    whether they signed in on it with their current code."""
    raw = request.cookies.get(DEVICE_COOKIE)
    if not raw:
        return None, False
    try:
        value = _device_signer.loads(raw, max_age=DEVICE_MAX_AGE)
    except BadSignature:
        return None, False
    user_id, epoch = value if isinstance(value, list) and len(value) == 2 else (value, None)
    user = get_user(db, user_id) if isinstance(user_id, int) else None
    return user, user is not None and epoch == _col(user, "session_epoch", 0)


def _set_device_cookie(resp, user) -> None:
    resp.set_cookie(
        DEVICE_COOKIE,
        _device_signer.dumps([user["id"], _col(user, "session_epoch", 0)]),
        max_age=DEVICE_MAX_AGE,
        httponly=True,
        secure=app.config["SESSION_COOKIE_SECURE"],
        samesite="Lax",
    )


@app.route("/login", methods=["GET", "POST"])
def login():
    error = None
    db = get_db()
    try:
        # ?switch drops the greeting, for a shared phone: "Not Alex?"
        device_user, current = (None, False) if "switch" in request.args else _device_user(db)

        if request.method == "POST":
            username = request.form.get("username", "").strip()
            code = request.form.get("code", "")
            ip = _client_ip()
            trusted = current and (
                device_user["username"].lower() == username.lower()
            )
            try:
                if ratelimit.is_blocked(ip):
                    # Not counted: a blocked address hammering away must not
                    # grow the in-memory record without bound.
                    raise PermissionError(
                        "Too many wrong codes from this network. Try again in an hour."
                    )
                user = authenticate(db, username, code, trusted_device=trusted)
                session["user_id"] = user["id"]
                # Pin the session to the code that minted it; set_user_code
                # bumps session_epoch, which invalidates this session.
                session["epoch"] = _col(user, "session_epoch", 0)
                session.permanent = True
                resp = redirect(url_for("index"))
                _set_device_cookie(resp, user)
                return resp
            except PermissionError as e:
                error = str(e)
            except ValueError as e:
                error = str(e)
                ratelimit.record_failure(ip)

        # Greet only the player this device already belongs to. Nothing the
        # request names (a ?name=, a posted username) is ever echoed back as a
        # greeting, since that would confirm whether a name is on the roster.
        selected = device_user["username"] if device_user else ""
        return render_template(
            "login.html",
            error=error,
            selected=selected,
            roster_empty=not any(p["has_code"] for p in list_players(db)),
        )
    finally:
        db.close()


@app.route("/logout", methods=["POST"])
def logout():
    session.pop("user_id", None)
    return redirect(url_for("login"))


@app.route("/health")
def health():
    return jsonify({"ok": True})


def _render_week(season: int, week: int | None = None):
    from elogim.models import get_model_accuracy, get_models
    from elogim.weeks import (
        PHASE_PRESEASON,
        group_weeks,
        phase_for,
        week_label,
        week_name,
        week_title,
    )

    current_season, current_week = get_current_season_week(g.db)
    # /week/<n> always means the current season, so a past season's week
    # links carry the year or they would land back in this one.
    week_base = "/week/" if season == current_season else f"/season/{season}/week/"
    all_weeks = g.db.execute(
        "SELECT DISTINCT week FROM games WHERE season = ? ORDER BY week", (season,)
    ).fetchall()
    weeks = [r["week"] for r in all_weeks]
    if week is None:
        week = current_week if current_week in weeks else (weeks[0] if weeks else 1)

    phase = phase_for(week)

    # The weeks either side of this one, taken from the same list the week nav
    # renders so a "next week" link can never land on a week with nothing on
    # it. Preseason weeks are excluded for the same reason group_weeks drops
    # them: they are not part of the league.
    #
    # By position rather than by lookup, so a week that is not in the list at
    # all still gets its neighbours: an unsynced week deep in the season keeps
    # the way back, and a preseason slate points forward to Week 1.
    nav_weeks = [w for w in weeks if w >= 1]
    at = bisect.bisect_left(nav_weeks, week)
    after = at + 1 if at < len(nav_weeks) and nav_weeks[at] == week else at
    prev_week = nav_weeks[at - 1] if at > 0 else None
    next_week = nav_weeks[after] if after < len(nav_weeks) else None

    # Where you stand is the number people open the app for, and it is the one
    # the scoreboard strip did not carry. Computed here rather than in the
    # template: the ordering is already in hand, and finding your own position
    # in Jinja means .index(), which raises into a 500 for a player who has no
    # graded picks yet rather than simply having no rank.
    standings = get_leaderboard(g.db, season, phase=phase, week=week)
    user_rank = next(
        (i for i, p in enumerate(standings, start=1) if p["username"] == g.user["username"]),
        None,
    )

    return render_template(
        "index.html",
        season=season,
        week=week,
        week_base=week_base,
        current_week=current_week,
        phase=phase,
        is_preseason=phase == PHASE_PRESEASON,
        prev_week=prev_week,
        next_week=next_week,
        week_label=week_label,
        week_title=week_title,
        week_name=week_name,
        games=get_week_games(g.db, season, week, g.user["id"]),
        bye_teams=get_bye_teams(g.db, season, week),
        ratings=get_team_ratings(g.db),
        scoreboard=get_scoreboard(g.db, season, g.user["id"], phase=phase),
        leaderboard=standings,
        user_rank=user_rank,
        player_count=len(standings),
        model_accuracy=get_model_accuracy(g.db, season, phase=phase),
        model_names=[m.name for m in get_models()],
        # Grouped, not flat: the nav renders the phases separately. Nothing
        # in the template consumes a bare week list any more.
        week_groups=group_weeks(weeks),
        seasons=get_available_seasons(g.db),
        teams=NFL_TEAMS,
        user=g.user,
        is_admin=g.is_admin,
        players=list_players(g.db),
        # Admin-only: who has and has not picked is for whoever runs the
        # league to chase, not for the whole family to see.
        pick_status=get_pick_status(g.db, season, week) if g.is_admin else None,
    )


def _sync_if_stale(db, max_age_minutes: int = 10) -> None:
    """Refresh scores inline if the background poller hasn't run recently.

    On free hosting the app spins down when idle, taking the APScheduler
    poller down with it. This catches the app up on the first visit after
    a wake-up. Failures are swallowed — a stale scoreboard beats a 500.

    Score-only, with one exception: an upcoming week with no games at all
    gets pulled. This runs inside somebody's page load, so every ESPN
    request here is latency they pay for, and a schedule already on record
    is not worth any. A schedule that is *missing* is — DEPLOY.md records
    whole days where the cron never woke the instance, and a family opening
    the site to find nothing to pick is the failure this costs a second to
    avoid. One week per visit, so the wait stays bounded; a second missing
    week is picked up by the next visit, the poller, or the cron.
    """
    from datetime import datetime, timedelta, timezone

    from elogim.data import get_setting
    from elogim.tasks import confirmed_fresh_within

    # The poller skips the database, last_score_sync included, while the
    # scoreboard stands still -- so that timestamp goes stale for hours at a
    # time with nothing to catch up on.
    if confirmed_fresh_within(timedelta(minutes=max_age_minutes)):
        return

    last = get_setting(db, "last_score_sync")
    now = datetime.now(timezone.utc)
    if last:
        try:
            if now - datetime.fromisoformat(last) < timedelta(minutes=max_age_minutes):
                return
        except ValueError:
            pass

    # Timestamp before syncing so concurrent requests don't stampede ESPN
    set_setting(db, "last_score_sync", now.isoformat())
    db.commit()

    try:
        from elogim.espn import EspnUnavailable, get_current_nfl_week, sync_scores
        from elogim.weeks import espn_to_internal, playable_week

        espn_season, espn_week, espn_st = get_current_nfl_week()
        if espn_st not in (1, 2, 3):
            return  # offseason
        internal_week = playable_week(espn_to_internal(espn_week, espn_st))
        try:
            sync_scores(db, espn_season, internal_week)
        finally:
            # Its own ESPN answer can be older than the one the poller
            # fingerprinted (a live score going backwards), so the poller
            # must not keep treating the stored week as its own.
            from elogim.tasks import forget_last_write

            forget_last_write()
        _update_elo_for_completed(db, espn_season, internal_week)
        _pull_one_missing_upcoming_week(db, espn_season, internal_week)
    except EspnUnavailable as e:
        # Weather, not a bug -- the same reasoning as the two paths below,
        # and this is the one that needs it most: it runs on every page load
        # past the 10-minute mark, so a traceback here is a traceback per
        # visit for the hours an outage lasts. The alarm for this is
        # last_espn_ok and the failure counter, not the log.
        log.warning("Stale-sync on page load skipped -- ESPN unreachable: %s", e)
    except Exception:
        log.exception("Stale-sync on page load failed")


def _pull_one_missing_upcoming_week(db, season: int, week: int) -> None:
    """Fetch the first of the upcoming weeks that has no games stored."""
    from elogim.espn import EspnUnavailable, sync_week
    from elogim.weeks import upcoming_weeks

    for upcoming in upcoming_weeks(week, SYNC_AHEAD_WEEKS):
        stored = db.execute(
            "SELECT COUNT(*) AS c FROM games WHERE season = ? AND week = ?",
            (season, upcoming),
        ).fetchone()["c"]
        if stored:
            continue
        try:
            sync_week(db, season, upcoming)
            _store_model_predictions(db, season, upcoming)
        except EspnUnavailable as e:
            # Weather, not a bug. A traceback per page load for the hours an
            # ESPN outage lasts buries the lines that mean something.
            log.warning("Missing week %s not pulled -- ESPN unreachable: %s", upcoming, e)
        except Exception:
            log.exception("Could not pull missing upcoming week %s", upcoming)
        return


@app.route("/")
def index():
    _sync_if_stale(g.db)
    season, week = get_current_season_week(g.db)
    # Open on the slate people can still pick, not on last week's finished
    # one. Only the landing page does this — /week/<n> stays literal, or the
    # week nav could not reach a completed week at all.
    return _render_week(season, get_landing_week(g.db, season, week))


@app.route("/week/<int(signed=True):week>")
def view_week(week):
    if week < 1:
        return redirect(url_for("index"))
    season, _ = get_current_season_week(g.db)
    return _render_week(season, week)


@app.route("/season/<int:season_year>")
def view_season(season_year):
    """View a past season's data."""
    return _render_week(season_year)


@app.route("/season/<int:season_year>/week/<int(signed=True):week>")
def view_season_week(season_year, week):
    """One week of any season; the week strip links here for past seasons."""
    if week < 1:
        return redirect(url_for("view_season", season_year=season_year))
    return _render_week(season_year, week)


@app.route("/pick", methods=["POST"])
def submit_pick():
    # Parsed defensively: a missing or non-numeric field is a bad request, not
    # a server error. Unguarded, "game_id=abc" raised ValueError out of the
    # view and answered 500.
    try:
        game_id = int(request.form["game_id"])
        home_prob = float(request.form["home_prob"])
    except (KeyError, ValueError):
        return jsonify({"error": "game_id and home_prob are required"}), 400
    try:
        make_pick(g.db, g.user["id"], game_id, home_prob)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return redirect(url_for("index"))


@app.route("/api/pick", methods=["POST"])
def api_pick():
    # get_json() still answers 415 for a body that is not JSON at all; what is
    # caught here is JSON that is missing a field or carrying the wrong type,
    # which used to raise KeyError out of the view and answer 500. The page
    # reports a 500 as "Failed to save pick" and keeps the unsaved marker, so
    # the player is told the truth either way -- but the log said the server
    # broke when the request was simply incomplete.
    data = request.get_json()
    try:
        game_id = int(data["game_id"])
        home_prob = float(data["home_prob"])
    except (KeyError, TypeError, ValueError):
        return jsonify({"error": "game_id and home_prob are required"}), 400
    # The page tags every edit with its own id and a counter, so the server
    # can tell a delayed save or a retry from the newer edit it already has.
    # Optional: a request without them simply overwrites, as it always did.
    save_client = data.get("client")
    save_seq = data.get("seq")
    if save_client is not None or save_seq is not None:
        if not (
            isinstance(save_client, str)
            and 0 < len(save_client) <= 64
            and type(save_seq) is int
            and 0 <= save_seq < 2**31
        ):
            return jsonify({"error": "client and seq must be sent together"}), 400
    # And the stored pick the edit was made against, so a save chosen before
    # another page's newer one cannot replace it. Optional as well.
    base = UNCHECKED
    if "base" in data:
        base = data["base"]
        if save_client is None:
            return jsonify({"error": "base needs client and seq"}), 400
        if base is not None:
            # Both keys, always: null and null for a pick saved without tags.
            has_both = isinstance(base, dict) and "client" in base and "seq" in base
            tag_client, tag_seq = (base["client"], base["seq"]) if has_both else (None, None)
            well_formed = has_both and (
                (tag_client is None and tag_seq is None)
                or (
                    isinstance(tag_client, str)
                    and 0 < len(tag_client) <= 64
                    and type(tag_seq) is int
                    and 0 <= tag_seq < 2**31
                )
            )
            if not well_formed:
                return jsonify({"error": "base must be null or a client and seq"}), 400
            base = (tag_client, tag_seq)
    user_id = g.user["id"]
    try:
        if make_pick(g.db, user_id, game_id, home_prob, save_client, save_seq, base):
            return jsonify({"ok": True})
    except ValueError as e:
        # With what is stored, so the page puts that back rather than what it
        # held when it loaded: another device may have changed it since.
        return jsonify({"error": str(e), "pick": stored_pick(g.db, user_id, game_id)}), 400
    stored = stored_pick(g.db, user_id, game_id)
    if stored and stored["client"] == save_client:
        # A newer edit from the same page is already stored, so this one was
        # dropped. Still a success for the player: nothing more is owed.
        return jsonify({"ok": True, "stale": True})
    # Another page saved a pick this edit was not made against: it was chosen
    # before that one, and putting it back would undo the newer choice.
    return jsonify({
        "error": "This pick was changed on another device or tab. Showing that one now.",
        "pick": stored,
    }), 409


@app.route("/score", methods=["POST"])
def submit_score():
    if not g.is_admin:
        return jsonify({"error": "Admin only"}), 403
    game_id = int(request.form["game_id"])
    home_score = int(request.form["home_score"])
    away_score = int(request.form["away_score"])
    try:
        enter_score(g.db, game_id, home_score, away_score)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return redirect(url_for("index"))


# One /sync call must stay short enough for the game-day cron, which cuts the
# connection at 30 seconds -- cron-job.org's free-tier maximum, not a number we
# chose. (The retired GitHub Actions ping allowed 90 s; that budget left with
# it.) A cold start alone costs 30-60 s, so a request that arrives while the
# free instance is asleep can never finish inside the timeout: the cron windows
# in DEPLOY.md open hours early so the wake-up happens long before kickoff,
# and every ping that matters lands on a warm process.
#
# A long backlog of never-synced weeks is therefore pulled a few at a time
# across successive calls rather than in one request that would run past the
# 30 s a warm request actually gets.
#
# Backfill is the part of that budget worth trading away: it is history, it
# catches up over the next few pings either way, and the weeks people are
# waiting to *pick* are not. Five plus the current week plus SYNC_AHEAD_WEEKS
# is the same worst-case request count this had when it pulled six and one.
MAX_BACKFILL_WEEKS = 5

# How many future weeks every sync pulls. One was the old behaviour and it
# only ever held up for someone who opened the app weekly: pick a fortnight
# out, or open it the Tuesday after a slate went final, and the week you
# wanted was not on the board. Two keeps the next two slates pickable at all
# times -- and re-pulling them is how a flexed kickoff time reaches us, so
# they are worth the request even once they are on record.
SYNC_AHEAD_WEEKS = 2


def _weeks_needing_sync(db, season: int, current: int) -> tuple[list[int], int]:
    """Weeks /sync should pull, oldest first, and how many were left over.

    The week in progress and the next SYNC_AHEAD_WEEKS after it are always
    pulled: that is where live scores and the slates still to pick come from.
    Earlier weeks are pulled only while they are unfinished — no games stored
    at all, or some still without a final score — so a season already on
    record costs no extra ESPN requests on every cron ping.
    """
    from elogim.weeks import playable_week, upcoming_weeks

    current = playable_week(current)
    rows = db.execute(
        """SELECT week, COUNT(*) AS total,
                  SUM(CASE WHEN completed = 1 THEN 1 ELSE 0 END) AS done
           FROM games WHERE season = ? GROUP BY week""",
        (season,),
    ).fetchall()
    finished = {r["week"] for r in rows if r["total"] > 0 and r["done"] == r["total"]}

    backlog = [w for w in range(1, current) if w not in finished]
    remaining = max(0, len(backlog) - MAX_BACKFILL_WEEKS)

    weeks = backlog[:MAX_BACKFILL_WEEKS] + [current]
    weeks += upcoming_weeks(current, SYNC_AHEAD_WEEKS)
    return weeks, remaining


# Freshness bookkeeping. These are deliberately separate from
# last_score_sync, which _sync_if_stale writes *before* it syncs as a
# stampede guard -- it records that an attempt started, never that one
# worked, so it cannot answer "is our data current?".
ESPN_OK_KEY = "last_espn_ok"
ESPN_FAIL_KEY = "last_espn_failure"
ESPN_FAIL_COUNT_KEY = "consecutive_espn_failures"


def _record_espn_ok(db) -> None:
    """ESPN answered with real data, so the clock restarts."""
    from datetime import datetime, timezone

    set_setting(db, ESPN_OK_KEY, datetime.now(timezone.utc).isoformat())
    set_setting(db, ESPN_FAIL_COUNT_KEY, "0")


def _note_espn_trouble(db, detail: str) -> None:
    """Record what went wrong, without claiming the sync came back empty.

    Kept apart from the counter because a sync that fetched some weeks and
    was refused others is not a blackout: the board is current, and the
    trouble is still worth being able to read.
    """
    from datetime import datetime, timezone

    set_setting(
        db,
        ESPN_FAIL_KEY,
        f"{datetime.now(timezone.utc).isoformat()} {detail}"[:300],
    )


def _record_espn_failure(db, detail: str) -> None:
    """A sync that got nothing at all from ESPN. Only these are counted."""
    _note_espn_trouble(db, detail)
    try:
        n = int(get_setting(db, ESPN_FAIL_COUNT_KEY) or 0)
    except (TypeError, ValueError):
        n = 0
    set_setting(db, ESPN_FAIL_COUNT_KEY, str(n + 1))


@app.route("/sync/freshness")
def sync_freshness():
    """Report how current our ESPN data is, for an external watcher.

    Behind the sync token rather than public: it is a read, but it tells an
    unauthenticated caller when the app was last working, which is a nudge
    towards the windows where it is asleep.

    It only reports. Deciding what is too stale belongs to the caller,
    because the answer depends on the calendar -- hours matter during a
    Sunday slate and not at all in June -- and baking a threshold in here
    would mean redeploying the app to change an alerting rule.
    """
    from datetime import datetime, timezone

    season, week = get_current_season_week(g.db)
    last_ok = get_setting(g.db, ESPN_OK_KEY)
    age = None
    if last_ok:
        try:
            age = int(
                (datetime.now(timezone.utc) - datetime.fromisoformat(last_ok)).total_seconds()
            )
        except (TypeError, ValueError):
            # Unparseable, or stored without a timezone -- subtracting a
            # naive datetime raises TypeError. Report the age as unknown
            # rather than 500: this is the endpoint the alarm reads, so it
            # has to keep answering when something is off.
            pass
    try:
        fails = int(get_setting(g.db, ESPN_FAIL_COUNT_KEY) or 0)
    except (TypeError, ValueError):
        fails = 0

    return jsonify(
        {
            "season": season,
            "week": week,
            "last_espn_ok": last_ok,
            "last_espn_ok_age_seconds": age,
            "last_espn_failure": get_setting(g.db, ESPN_FAIL_KEY),
            "consecutive_espn_failures": fails,
            "last_score_sync": get_setting(g.db, "last_score_sync"),
            # So a watcher can tell "no games to be current about" from
            # "we have gone quiet during a slate".
            "upcoming_games": g.db.execute(
                "SELECT COUNT(*) AS c FROM games WHERE season = ? AND completed = 0",
                (season,),
            ).fetchone()["c"],
        }
    )


@app.route("/picks/status")
def pick_status():
    """Who still has picks to make on the slate that is open now.

    For whoever is keeping the league honest: an admin, or the external
    reminder holding the sync token -- not every player, who would otherwise
    see who is behind. How many, never which side, for the week the landing
    page opens on, which is the one people can still pick.
    """
    if g.user is not None and not g.is_admin:
        return jsonify({"error": "Admin only"}), 403
    season, week = get_current_season_week(g.db)
    return jsonify(get_pick_status(g.db, season, get_landing_week(g.db, season, week)))


@app.route("/sync", methods=["GET", "POST"])
def do_sync():
    """Bring the season up to date from ESPN in one action.

    Pulls the week in progress, the following week's schedule, and any
    earlier week still missing results. This is deliberately the only sync
    control the page offers: a separate per-week "Fetch" button made the
    admin decide which of two similar-looking actions they wanted, when
    what they always wanted was "catch everything up".

    GET is accepted only when the request carries the sync token. External
    uptime and cron services drive endpoints with GET and often cannot be
    made to POST, and this is the endpoint that has to be reachable from one
    -- but a tokenless GET must stay inert, or a crawler, a link prefetcher
    or a browser's address bar could drive a state change. (A tokenless GET
    from a signed-out client never reaches here at all; before_request
    bounces it to /login.)
    """
    from datetime import datetime, timezone

    if request.method == "GET" and not _has_sync_token():
        return jsonify({"error": "POST required, or GET with the sync token."}), 405

    from elogim.espn import EspnUnavailable, get_current_nfl_week, sync_week
    from elogim.weeks import espn_to_internal, playable_week

    try:
        try:
            espn_season, espn_week, espn_st = get_current_nfl_week()
        except EspnUnavailable as e:
            # Answer 200 deliberately. A 5xx here would count towards
            # cron-job.org's 25-consecutive-failure auto-disable, so a long
            # ESPN outage would switch the sync window off and leave it off
            # after ESPN recovered -- trading a silent failure for a
            # self-inflicted one. The alarm is the body and the recorded
            # counter, which the freshness workflow reads; see
            # .github/workflows/espn-freshness.yml.
            _record_espn_failure(g.db, str(e))
            g.db.commit()
            log.warning("Sync could not reach ESPN: %s", e)
            return jsonify(
                {"ok": False, "espn_unavailable": True, "detail": str(e)}
            ), 200
        if espn_st not in (1, 2, 3):
            # True offseason — nothing live to sync. ESPN still answered, so
            # this counts as a good fetch: without it last_espn_ok ages
            # unbounded from July to September and any game left at
            # completed = 0 keeps upcoming_games above zero, which is the
            # freshness alarm firing hourly all summer. It also clears a
            # failure streak that would otherwise sit above the threshold
            # for the whole offseason.
            _record_espn_ok(g.db)
            g.db.commit()
            return jsonify(
                {"ok": True, "inserted": 0, "updated": 0, "completed": 0, "remaining": 0}
            )
        internal_week = playable_week(espn_to_internal(espn_week, espn_st))

        weeks, remaining = _weeks_needing_sync(g.db, espn_season, internal_week)
        totals = {"inserted": 0, "updated": 0, "completed": 0}
        synced = []
        espn_unavailable = 0
        for w in weeks:
            try:
                result = sync_week(g.db, espn_season, w)
            except EspnUnavailable as e:
                # Not this week's fault and not fatal to the others, but it
                # must not read as "synced, nothing changed".
                log.warning("Could not reach ESPN for week %s: %s", w, e)
                espn_unavailable += 1
                continue
            except Exception:
                # One week failing — an ESPN hiccup, or a slate it has no
                # data for — must not cost us the weeks after it, and the
                # live week is the last thing we can afford to skip.
                log.exception("Could not sync week %s", w)
                continue
            for key in totals:
                totals[key] += result.get(key, 0)
            _store_model_predictions(g.db, espn_season, w)
            # Weeks are pulled oldest first so Elo is applied in the order
            # the games were played.
            _update_elo_for_completed(g.db, espn_season, w)
            snapshot_elo(g.db, espn_season, w)
            synced.append(w)
        # sync_week overwrites finished games too, so the poller's last
        # fingerprint no longer describes what is stored. Unconditional: a
        # week that raised part-way may still have rows the commit below keeps.
        from elogim.tasks import forget_last_write

        forget_last_write()

        # Goes through set_current_season_week, not set_setting, so that a
        # sync which carries us into a new season still applies the
        # between-season Elo reversion. Writing the setting directly is how
        # a year could previously roll over with no reversion at all.
        set_current_season_week(g.db, espn_season, internal_week)
        set_setting(g.db, "last_score_sync", datetime.now(timezone.utc).isoformat())
        # Data arriving is what "fresh" means, so any week coming back
        # restarts the clock and clears the counter -- even if others were
        # refused in the same request. Getting that backwards would fire the
        # alarm in the steady state the rate-limiting actually produces: this
        # asks for up to eight weeks at once, so the later asks are the ones
        # refused while the earlier ones succeed.
        if synced:
            if espn_unavailable:
                _note_espn_trouble(
                    g.db,
                    f"{espn_unavailable} week(s) unreachable, {len(synced)} synced",
                )
            _record_espn_ok(g.db)
        elif espn_unavailable:
            _record_espn_failure(g.db, f"{espn_unavailable} week(s) unreachable, none synced")
        g.db.commit()
        if synced and request.method == "GET":
            global _last_full_cron_sync
            _last_full_cron_sync = datetime.now(timezone.utc)

        return jsonify(
            {
                # False when every week we asked for was refused. The body is
                # the alarm here -- the status code stays 200 on purpose --
                # so "ok" has to mean "we reached ESPN", not "the handler ran
                # without raising". A run that fetched some weeks and was
                # refused others is still ok: the board is current, and
                # espn_unavailable carries the rest.
                "ok": not (espn_unavailable and not synced),
                "weeks": synced,
                "remaining": remaining,
                "espn_unavailable": espn_unavailable,
                **totals,
            }
        )
    except Exception:
        # Logged, not echoed: an exception's text can carry SQL or a
        # connection string, and the response goes to whoever clicked.
        log.exception("Sync failed")
        return jsonify({"error": "Sync failed; see the server log."}), 500


@app.route("/sync-week/<int(signed=True):week>", methods=["POST"])
def do_sync_week(week):
    """Sync one specific internal week's games from ESPN.

    No longer wired to a button — /sync now catches up past, current, and
    upcoming weeks by itself. This stays as an admin escape hatch for the
    one case /sync will not cover: pulling a week further out than the
    SYNC_AHEAD_WEEKS it looks ahead, or re-pulling a week whose games are
    all final and so is skipped as finished. `week` is our internal numbering; the ESPN week and season
    type are derived from it.
    """
    if not g.is_admin:
        return jsonify({"error": "Admin only"}), 403

    from elogim.espn import sync_week
    from elogim.weeks import MAX_WEEK, MIN_WEEK

    if not MIN_WEEK <= week <= MAX_WEEK or week == 0:
        return jsonify({"error": f"Week {week} is not an NFL week"}), 400

    season, _ = get_current_season_week(g.db)

    from elogim.tasks import forget_last_write

    try:
        try:
            result = sync_week(g.db, season, week)
        finally:
            forget_last_write()  # see do_sync
        # Same order as /sync: any registered custom models snapshot their
        # pick here, before the games kick off.
        _store_model_predictions(g.db, season, week)
        _update_elo_for_completed(g.db, season, week)
        snapshot_elo(g.db, season, week)
        return jsonify({"ok": True, "week": week, **result})
    except Exception:
        # Logged, not echoed: an exception's text can carry SQL or a
        # connection string, and the response goes to whoever clicked.
        log.exception("Sync failed")
        return jsonify({"error": "Sync failed; see the server log."}), 500


def _sync_upcoming_weeks(db, season: int, week: int) -> bool:
    """Pull the next SYNC_AHEAD_WEEKS schedules as well as the current one.

    ESPN names whichever week is in progress, which by kickoff day is often a
    slate that is already final. Syncing only that week means the games people
    still have to pick never arrive on their own, and an admin has to fetch
    each week by hand. Pulling a couple ahead also covers the family that sits
    down once a fortnight rather than every Sunday.

    Failures are swallowed per week, and one week's failure does not cost the
    weeks after it: a future schedule is worth less than this week's scores,
    and it will be retried on the next poll anyway.

    Returns False if any week failed, so the poller knows to retry.
    """
    from elogim.espn import EspnUnavailable, sync_week
    from elogim.weeks import upcoming_weeks

    ok = True
    for upcoming in upcoming_weeks(week, SYNC_AHEAD_WEEKS):
        try:
            sync_week(db, season, upcoming)
            _store_model_predictions(db, season, upcoming)
        except EspnUnavailable as e:
            ok = False
            log.warning("Upcoming week %s not synced -- ESPN unreachable: %s", upcoming, e)
        except Exception:
            ok = False
            log.exception("Could not sync upcoming week %s", upcoming)
    return ok


def _store_model_predictions(db, season: int, week: int) -> None:
    """Store predictions from all models for upcoming games in a week."""
    from elogim.models import store_predictions

    games = db.execute(
        "SELECT * FROM games WHERE season = ? AND week = ? AND completed = 0",
        (season, week),
    ).fetchall()

    for game in games:
        existing = db.execute(
            "SELECT COUNT(*) AS c FROM model_predictions WHERE game_id = ?",
            (game["id"],),
        ).fetchone()["c"]
        if existing > 0:
            continue

        game_dict = dict(game)
        game_dict["neutral"] = bool(game["neutral"])
        store_predictions(db, game["id"], game_dict)


def _update_elo_for_completed(db, season: int, week: int) -> None:
    """Update Elo ratings for completed games that haven't been processed yet."""
    from elogim.data import apply_completed_results

    apply_completed_results(db, season, week)


@app.route("/advance", methods=["POST"])
def do_advance():
    """Move the stored season/week pointer on by hand.

    No longer wired to a button, and deliberately so. The pointer belongs to
    ESPN: /sync and the background poller both set it to whatever week ESPN
    names, so a hand-made advance either gets overwritten within minutes or,
    if it were made to stick, would strand the landing page in a week that has
    not kicked off while live scores arrive elsewhere. As a *button* it was
    worse than useless -- for any week still being played it refused with a
    raw 400 that a form POST renders as a blank page of JSON, which is what
    "the Advance button doesn't work" meant.

    Looking at the next week is navigation, and the slate now carries
    prev/next links for it. What is left here is the escape hatch for the
    case ESPN cannot answer for: a season played from manually entered
    scores, where nothing else ever moves the pointer. It stays a JSON API,
    admin-only, with the same refusals -- an unplayed week and an unsynced
    one are both reasons not to move.
    """
    if not g.is_admin:
        return jsonify({"error": "Admin only"}), 403
    try:
        advance_week(g.db)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return redirect(url_for("index"))


@app.route("/add-game", methods=["POST"])
def do_add_game():
    if not g.is_admin:
        return jsonify({"error": "Admin only"}), 403
    season, week = get_current_season_week(g.db)
    home = request.form["home_team"]
    away = request.form["away_team"]
    target_week = int(request.form.get("week", week))
    add_game(g.db, season, target_week, home, away)
    return redirect(url_for("index"))


@app.route("/players/add", methods=["POST"])
def do_add_player():
    if not g.is_admin:
        return jsonify({"error": "Admin only"}), 403
    try:
        create_player(g.db, request.form.get("username", ""), request.form.get("code", ""))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return redirect(url_for("index"))


@app.route("/players/set-code", methods=["POST"])
def do_set_code():
    if not g.is_admin:
        return jsonify({"error": "Admin only"}), 403
    username = request.form.get("username", "").strip()
    row = g.db.execute(
        "SELECT id FROM users WHERE LOWER(username) = LOWER(?)", (username,)
    ).fetchone()
    if row is None:
        return jsonify({"error": "No such player"}), 404
    try:
        set_user_code(g.db, row["id"], request.form.get("code", ""))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return redirect(url_for("index"))


@app.route("/account/code", methods=["POST"])
def change_my_code():
    """Let a player change their own code.

    Codes are stored only as hashes, so whoever sets one is the last person
    who can ever read it. Without this route the admin who creates an account
    is permanently the keeper of that player's code; with it they hand out a
    throwaway at invite time and the player replaces it with one nobody else
    knows.

    The current code is required. A signed-in session left open on a shared
    or borrowed phone is already enough to make picks as its owner — that is
    the accepted trade for a family game — but it must not also be enough to
    change the code and take the account for good.
    """
    ip = _client_ip()
    try:
        if ratelimit.is_blocked(ip):
            raise ValueError("Too many wrong codes from this network. Try again in an hour.")
        # Deliberately the sign-in path, so a wrong code here counts toward
        # the same lockout rather than offering an unthrottled run at a
        # 4-digit code from behind an open session.
        try:
            authenticate(g.db, g.user["username"], request.form.get("current_code", ""))
        except ValueError as e:
            ratelimit.record_failure(ip)
            # The name is not in doubt here, so say plainly what was wrong.
            if str(e) == BAD_SIGNIN:
                raise ValueError("Wrong code.") from None
            raise
        set_user_code(g.db, g.user["id"], request.form.get("new_code", ""))
    except ValueError as e:
        flash(str(e), "code_error")
        return redirect(url_for("index"))

    # set_user_code bumps session_epoch to sign the player out everywhere,
    # which is the point when a code changes -- but it would otherwise sign
    # out the very session that asked for the change, so re-pin this one, and
    # its device cookie with it.
    user = get_user(g.db, g.user["id"])
    session["epoch"] = _col(user, "session_epoch", 0)
    flash("Code changed. Any other device you were signed in on is now signed out.", "code_ok")
    resp = redirect(url_for("index"))
    _set_device_cookie(resp, user)
    return resp


@app.route("/players/unlock", methods=["POST"])
def do_unlock_player():
    if not g.is_admin:
        return jsonify({"error": "Admin only"}), 403
    if not unlock_user(g.db, request.form.get("username", "")):
        return jsonify({"error": "No such player"}), 404
    return redirect(url_for("index"))


@app.route("/api/ratings")
def api_ratings():
    ratings = get_team_ratings(g.db)
    return jsonify(ratings)


def main():
    init_db()

    # Off unless asked for: the Werkzeug debugger runs code typed into the
    # browser, so it must never be one ELOGIM_HOST=0.0.0.0 away from a LAN.
    debug = os.environ.get("ELOGIM_DEBUG", "0") == "1"

    # One poller. With debug on, the reloader runs this twice: a parent that
    # only watches files and a child (WERKZEUG_RUN_MAIN=true) that serves.
    if not debug or os.environ.get("WERKZEUG_RUN_MAIN") == "true":
        from elogim import tasks

        tasks.start_scheduler()

    port = int(os.environ.get("PORT", 5050))
    app.run(debug=debug, host=os.environ.get("ELOGIM_HOST", "127.0.0.1"), port=port)


if __name__ == "__main__":
    main()
