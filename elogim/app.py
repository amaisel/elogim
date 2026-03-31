"""Flask application for the NFL Elo prediction game."""

import logging

from flask import Flask, g, jsonify, redirect, render_template, request, url_for

from elogim.data import (
    add_game,
    advance_week,
    enter_score,
    get_available_seasons,
    get_current_season_week,
    get_db,
    get_scoreboard,
    get_team_ratings,
    get_week_games,
    init_db,
    make_pick,
    snapshot_elo,
    NFL_TEAMS,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)

app = Flask(__name__)


@app.before_request
def before_request():
    g.db = get_db()
    from elogim.models import init_models
    init_models(g.db)


@app.teardown_appcontext
def close_db(exception):
    db = getattr(g, "db", None)
    if db is not None:
        db.close()


@app.route("/")
def index():
    from elogim.models import get_model_accuracy, get_models

    season, week = get_current_season_week(g.db)
    games = get_week_games(g.db, season, week)
    ratings = get_team_ratings(g.db)
    scoreboard = get_scoreboard(g.db, season)
    model_accuracy = get_model_accuracy(g.db, season)
    all_weeks = g.db.execute(
        "SELECT DISTINCT week FROM games WHERE season = ? ORDER BY week", (season,)
    ).fetchall()
    weeks = [r["week"] for r in all_weeks]
    seasons = get_available_seasons(g.db)
    return render_template(
        "index.html",
        season=season,
        week=week,
        games=games,
        ratings=ratings,
        scoreboard=scoreboard,
        model_accuracy=model_accuracy,
        model_names=[m.name for m in get_models()],
        weeks=weeks,
        seasons=seasons,
        teams=NFL_TEAMS,
    )


@app.route("/week/<int:week>")
def view_week(week):
    from elogim.models import get_model_accuracy, get_models

    season, current_week = get_current_season_week(g.db)
    games = get_week_games(g.db, season, week)
    ratings = get_team_ratings(g.db)
    scoreboard = get_scoreboard(g.db, season)
    model_accuracy = get_model_accuracy(g.db, season)
    all_weeks = g.db.execute(
        "SELECT DISTINCT week FROM games WHERE season = ? ORDER BY week", (season,)
    ).fetchall()
    weeks = [r["week"] for r in all_weeks]
    seasons = get_available_seasons(g.db)
    return render_template(
        "index.html",
        season=season,
        week=week,
        current_week=current_week,
        games=games,
        ratings=ratings,
        scoreboard=scoreboard,
        model_accuracy=model_accuracy,
        model_names=[m.name for m in get_models()],
        weeks=weeks,
        seasons=seasons,
        teams=NFL_TEAMS,
    )


@app.route("/season/<int:season_year>")
def view_season(season_year):
    """View a past season's data."""
    from elogim.models import get_model_accuracy, get_models

    all_weeks = g.db.execute(
        "SELECT DISTINCT week FROM games WHERE season = ? ORDER BY week", (season_year,)
    ).fetchall()
    weeks = [r["week"] for r in all_weeks]
    week = weeks[0] if weeks else 1

    games = get_week_games(g.db, season_year, week)
    ratings = get_team_ratings(g.db)
    scoreboard = get_scoreboard(g.db, season_year)
    model_accuracy = get_model_accuracy(g.db, season_year)
    seasons = get_available_seasons(g.db)

    _, current_week = get_current_season_week(g.db)
    return render_template(
        "index.html",
        season=season_year,
        week=week,
        current_week=current_week,
        games=games,
        ratings=ratings,
        scoreboard=scoreboard,
        model_accuracy=model_accuracy,
        model_names=[m.name for m in get_models()],
        weeks=weeks,
        seasons=seasons,
        teams=NFL_TEAMS,
    )


@app.route("/pick", methods=["POST"])
def submit_pick():
    game_id = int(request.form["game_id"])
    home_prob = float(request.form["home_prob"])
    try:
        make_pick(g.db, game_id, home_prob)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return redirect(url_for("index"))


@app.route("/api/pick", methods=["POST"])
def api_pick():
    data = request.get_json()
    try:
        make_pick(g.db, data["game_id"], float(data["home_prob"]))
        return jsonify({"ok": True})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400


@app.route("/score", methods=["POST"])
def submit_score():
    game_id = int(request.form["game_id"])
    home_score = int(request.form["home_score"])
    away_score = int(request.form["away_score"])
    try:
        enter_score(g.db, game_id, home_score, away_score)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return redirect(url_for("index"))


@app.route("/sync", methods=["POST"])
def do_sync():
    """Sync current week's games from ESPN and update Elo for completed games."""
    from elogim.espn import sync_week, get_current_nfl_week

    season, week = get_current_season_week(g.db)

    try:
        espn_season, espn_week, espn_st = get_current_nfl_week()

        # Map ESPN week to our internal numbering
        if espn_st == 2:
            internal_week = espn_week
        elif espn_st == 3:
            internal_week = espn_week + 18
        else:
            # Offseason / preseason: show week 1 of next season
            internal_week = 1
            espn_st = 2

        result = sync_week(g.db, espn_season, internal_week, espn_st)
        _store_model_predictions(g.db, espn_season, internal_week)
        _update_elo_for_completed(g.db, espn_season, internal_week)
        snapshot_elo(g.db, espn_season, internal_week)

        g.db.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES ('current_season', ?)",
            (str(espn_season),),
        )
        g.db.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES ('current_week', ?)",
            (str(internal_week),),
        )
        g.db.commit()

        return jsonify({"ok": True, **result})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/sync-week/<int:week>", methods=["POST"])
def do_sync_week(week):
    """Sync a specific week's games from ESPN."""
    from elogim.espn import sync_week

    season, _ = get_current_season_week(g.db)
    season_type = 2 if week <= 18 else 3
    espn_week = week if week <= 18 else week - 18

    try:
        result = sync_week(g.db, season, espn_week, season_type)
        _update_elo_for_completed(g.db, season, week)
        return jsonify({"ok": True, **result})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


def _store_model_predictions(db, season: int, week: int) -> None:
    """Store predictions from all models for upcoming games in a week."""
    from elogim.models import get_models, store_predictions

    games = db.execute(
        "SELECT * FROM games WHERE season = ? AND week = ? AND completed = 0",
        (season, week),
    ).fetchall()

    for game in games:
        existing = db.execute(
            "SELECT COUNT(*) FROM model_predictions WHERE game_id = ?",
            (game["id"],),
        ).fetchone()[0]
        if existing > 0:
            continue

        game_dict = dict(game)
        game_dict["neutral"] = bool(game["neutral"])
        store_predictions(db, game["id"], game_dict)


def _update_elo_for_completed(db, season: int, week: int) -> None:
    """Update Elo ratings for completed games that haven't been processed yet."""
    games = db.execute(
        """SELECT g.* FROM games g
           WHERE g.season = ? AND g.week = ? AND g.completed = 1
           AND g.home_score IS NOT NULL""",
        (season, week),
    ).fetchall()

    for game in games:
        home_elo = db.execute(
            "SELECT elo FROM teams WHERE abbr = ?", (game["home_team"],)
        ).fetchone()["elo"]
        away_elo = db.execute(
            "SELECT elo FROM teams WHERE abbr = ?", (game["away_team"],)
        ).fetchone()["elo"]

        from elogim.elo import update_ratings as elo_update

        is_neutral = bool(game["neutral"]) if "neutral" in game.keys() else False
        new_home, new_away = elo_update(
            home_elo, away_elo, game["home_score"], game["away_score"], is_neutral
        )

        db.execute("UPDATE teams SET elo = ? WHERE abbr = ?", (new_home, game["home_team"]))
        db.execute("UPDATE teams SET elo = ? WHERE abbr = ?", (new_away, game["away_team"]))

    db.commit()


@app.route("/advance", methods=["POST"])
def do_advance():
    try:
        advance_week(g.db)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return redirect(url_for("index"))


@app.route("/add-game", methods=["POST"])
def do_add_game():
    season, week = get_current_season_week(g.db)
    home = request.form["home_team"]
    away = request.form["away_team"]
    target_week = int(request.form.get("week", week))
    add_game(g.db, season, target_week, home, away)
    return redirect(url_for("index"))


@app.route("/api/ratings")
def api_ratings():
    ratings = get_team_ratings(g.db)
    return jsonify(ratings)


def main():
    import os
    init_db()

    # Start background scheduler (only in the main process, not the reloader)
    if os.environ.get("WERKZEUG_RUN_MAIN") == "true" or not app.debug:
        from elogim.tasks import start_scheduler
        start_scheduler()

    app.run(debug=True, port=5050)


if __name__ == "__main__":
    main()
