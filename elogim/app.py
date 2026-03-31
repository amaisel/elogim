"""Flask application for the NFL Elo prediction game."""

from flask import Flask, g, jsonify, redirect, render_template, request, url_for

from elogim.data import (
    add_game,
    advance_week,
    enter_score,
    generate_sample_schedule,
    get_current_season_week,
    get_db,
    get_scoreboard,
    get_team_ratings,
    get_week_games,
    init_db,
    make_pick,
    NFL_TEAMS,
)

app = Flask(__name__)


@app.before_request
def before_request():
    g.db = get_db()


@app.teardown_appcontext
def close_db(exception):
    db = getattr(g, "db", None)
    if db is not None:
        db.close()


@app.route("/")
def index():
    season, week = get_current_season_week(g.db)
    games = get_week_games(g.db, season, week)
    ratings = get_team_ratings(g.db)
    scoreboard = get_scoreboard(g.db, season)
    all_weeks = g.db.execute(
        "SELECT DISTINCT week FROM games WHERE season = ? ORDER BY week", (season,)
    ).fetchall()
    weeks = [r["week"] for r in all_weeks]
    return render_template(
        "index.html",
        season=season,
        week=week,
        games=games,
        ratings=ratings,
        scoreboard=scoreboard,
        weeks=weeks,
        teams=NFL_TEAMS,
    )


@app.route("/week/<int:week>")
def view_week(week):
    season, current_week = get_current_season_week(g.db)
    games = get_week_games(g.db, season, week)
    ratings = get_team_ratings(g.db)
    scoreboard = get_scoreboard(g.db, season)
    all_weeks = g.db.execute(
        "SELECT DISTINCT week FROM games WHERE season = ? ORDER BY week", (season,)
    ).fetchall()
    weeks = [r["week"] for r in all_weeks]
    return render_template(
        "index.html",
        season=season,
        week=week,
        current_week=current_week,
        games=games,
        ratings=ratings,
        scoreboard=scoreboard,
        weeks=weeks,
        teams=NFL_TEAMS,
    )


@app.route("/pick", methods=["POST"])
def submit_pick():
    game_id = int(request.form["game_id"])
    team = request.form["team"]
    try:
        make_pick(g.db, game_id, team)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return redirect(url_for("index"))


@app.route("/api/pick", methods=["POST"])
def api_pick():
    data = request.get_json()
    try:
        make_pick(g.db, data["game_id"], data["team"])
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


@app.route("/generate-schedule", methods=["POST"])
def do_generate_schedule():
    season, _ = get_current_season_week(g.db)
    existing = g.db.execute(
        "SELECT COUNT(*) FROM games WHERE season = ?", (season,)
    ).fetchone()[0]
    if existing == 0:
        generate_sample_schedule(g.db, season)
    return redirect(url_for("index"))


@app.route("/api/ratings")
def api_ratings():
    ratings = get_team_ratings(g.db)
    return jsonify(ratings)


def main():
    init_db()
    app.run(debug=True, port=5050)


if __name__ == "__main__":
    main()
