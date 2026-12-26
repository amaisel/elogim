"""Tests for the offline forecaster backtest (forecaster/).

They use small hand-made games, so they run without the nflverse snapshot
and without the network.
"""

import json

import pytest

from forecaster import predict, probe, score
from forecaster.backends import Fake
from forecaster.context import fact_sheet, records_before
from forecaster.games import Game, market_prob, replay


def game(gid, week, away, home, away_score=None, home_score=None, **kw):
    base = dict(
        game_id=gid, season=2026, game_type="REG", week=week, gameday=f"2026-09-{10 + week:02d}",
        gametime="13:00", away=away, home=home, neutral=False, away_rest=7, home_rest=7,
        div_game=False, roof="outdoors", home_moneyline=-150, away_moneyline=130, spread_line=3.0,
        away_score=away_score, home_score=home_score,
    )
    base.update(kw)
    return Game(**base)


@pytest.fixture
def games():
    return [
        game("w1a", 1, "NE", "SEA", 10, 13),
        game("w1b", 1, "BUF", "NYJ", 31, 7),
        game("w2a", 2, "SEA", "BUF", 20, 24),
        game("w2b", 2, "NYJ", "NE", 17, 17),
        game("w3a", 3, "NE", "BUF"),  # not played yet
    ]


# ---------------------------------------------------------------- market

def test_market_prob_removes_the_bookmakers_margin():
    g = game("x", 1, "A", "B", home_moneyline=-150, away_moneyline=130)
    raw_home, raw_away = 150 / 250, 100 / 230
    assert raw_home + raw_away > 1
    assert market_prob(g) == pytest.approx(raw_home / (raw_home + raw_away))


def test_market_prob_is_none_without_both_lines():
    assert market_prob(game("x", 1, "A", "B", home_moneyline=None)) is None


# ---------------------------------------------------------------- leakage guards

def test_records_count_only_earlier_weeks(games):
    recs = records_before(games, 2026, 2)
    assert recs["SEA"] == (1, 0, 0)
    assert recs["BUF"] == (1, 0, 0)
    assert "w2a" not in str(recs)  # week 2 results stay out of week 2 sheets
    assert records_before(games, 2026, 3)["NE"] == (0, 1, 1)


def test_fact_sheet_has_no_score_line_or_elo(games):
    g = game("w2c", 2, "MIA", "DAL", 41, 37, elo_prob=0.731)
    sheet = fact_sheet(g, games + [g], injuries={("DAL", 2): [
        {"report_status": "Out", "full_name": "Test Player", "position": "QB",
         "report_primary_injury": "Knee"}]})
    assert "Out: Test Player (QB, Knee)" in sheet
    assert "41" not in sheet and "37" not in sheet  # this game's final score
    assert "73" not in sheet and "elo" not in sheet.lower()
    assert "moneyline" not in sheet.lower() and "spread" not in sheet.lower()
    assert "MIA, 0-0" in sheet  # its own result is not in its record


def test_replay_uses_only_earlier_results(games):
    replay(games)
    first, later = games[0], games[2]
    # SEA's week-2 rating reflects its week-1 win, so it differs from its week-1 rating
    assert later.elo_away != first.elo_home
    # Unplayed games still get a pregame probability
    assert 0 < games[4].elo_prob < 1


# ---------------------------------------------------------------- parsing

@pytest.mark.parametrize("text,expected", [
    ('{"home_win_prob": 0.62, "reason": "rest"}', 0.62),
    ('Sure! {"home_win_prob": "62%", "reason": "x"}', 0.62),
    ('{"home_win_prob": 62, "reason": "x"}', 0.62),
    ("<think>hmm 0.9</think>home_win_prob: 0.4", 0.4),
    ('{"home_win_prob": 1.0}', 0.99),
    ('{"home_win_prob": 0}', 0.01),
])
def test_parse_reads_common_shapes(text, expected):
    prob, _ = predict.parse(text)
    assert prob == pytest.approx(expected)


@pytest.mark.parametrize("text", ["I think the home team", '{"home_win_prob": "likely"}', "",
                                  '{"home_win_prob": 0. nine, "reason": "x"}'])
def test_parse_returns_none_when_no_number(text):
    assert predict.parse(text)[0] is None


def test_prompts_differ_only_by_the_elo_hint(games):
    g = games[0]
    g.elo_prob = 0.66
    alone = predict.build_prompt("alone", g, "FACTS")
    with_elo = predict.build_prompt("with_elo", g, "FACTS")
    assert "66%" in with_elo and "66%" not in alone


# ---------------------------------------------------------------- runs

def test_run_writes_header_and_resumes(tmp_path, games):
    played = [g for g in games if g.played]
    calls = []

    def reply(system, prompt):
        calls.append(prompt)
        return '{"home_win_prob": 0.7, "reason": "home"}'

    out = tmp_path / "run.jsonl"
    predict.run(Fake(reply), "alone", out, games=played[:2], all_games=games, injuries={}, log=lambda *_: None)
    predict.run(Fake(reply), "alone", out, games=played, all_games=games, injuries={}, log=lambda *_: None)

    lines = [json.loads(line) for line in out.read_text().splitlines()]
    assert lines[0]["condition"] == "alone"
    assert [row["game_id"] for row in lines[1:]] == [g.game_id for g in played]
    assert len(calls) == len(played)  # resumed games were not asked twice


def test_run_records_unparseable_answers(tmp_path, games):
    out = tmp_path / "run.jsonl"
    predict.run(Fake(lambda s, p: "no idea"), "alone", out, games=games[:1], all_games=games,
                injuries={}, retries=0, log=lambda *_: None)
    row = json.loads(out.read_text().splitlines()[1])
    assert row["prob"] is None and row["parse_ok"] is False


# ---------------------------------------------------------------- scoring

def test_metrics_match_the_leagues_points(games):
    picks = {"w1a": {"prob": 0.75}, "w1b": {"prob": 0.25}, "w2a": {"prob": None}}
    m = score.metrics(picks, games)
    # w2b is a tie and is not scored; w3a is unplayed
    assert m["games"] == 3
    assert m["unusable"] == 1
    # 25 - 100*(0.75-1)^2 = 18.75, twice; a missing pick counts as 50% (0 points)
    assert m["points_538"] == pytest.approx(37.5)


def test_bootstrap_is_zero_against_itself(games):
    picks = {"w1a": {"prob": 0.8}, "w1b": {"prob": 0.3}, "w2a": {"prob": 0.6}}
    result = score.bootstrap_vs(picks, picks, games, n=200)
    assert result["diff"] == 0 and result["ci95"] == (0, 0)


def test_calibration_folds_underdogs_onto_favourites(games):
    picks = {"w1a": {"prob": 0.85}, "w1b": {"prob": 0.15}, "w2a": {"prob": 0.55}}
    rows = {r["range"]: r for r in score.calibration(picks, games)}
    assert rows["80%-90%"]["n"] == 2 and rows["80%-90%"]["won"] == 1.0  # both favourites won
    assert rows["50%-60%"]["n"] == 1


def test_repeat_paths_name_each_pass(tmp_path):
    out = tmp_path / "llm_gpt-oss-120b-alone.jsonl"
    assert predict.repeat_paths(out, 1) == [out]
    assert [p.name for p in predict.repeat_paths(out, 3)] == [
        "llm_gpt-oss-120b-alone-r1.jsonl", "llm_gpt-oss-120b-alone-r2.jsonl", "llm_gpt-oss-120b-alone-r3.jsonl",
    ]
    with pytest.raises(ValueError):
        predict.repeat_paths(out, 0)


def test_run_rejects_zero_repeats_before_building_a_backend():
    from forecaster.__main__ import main

    with pytest.raises(SystemExit) as exc:
        main(["run", "--backend", "fake", "--model", "x", "--repeats", "0"])
    assert exc.value.code == 2


def test_stability_reports_a_missing_file_instead_of_crashing(tmp_path, capsys):
    from forecaster.__main__ import main

    code = main(["stability", str(tmp_path / "run.jsonl"), "--against", str(tmp_path / "elo.jsonl")])
    assert code == 2
    err = capsys.readouterr().err
    assert "no such file" in err and "elo.jsonl" in err and "run.jsonl" in err


def test_average_runs_skips_blanks_but_keeps_all_blank_games_blank():
    runs = [
        {"w1a": {"prob": 0.6}, "w1b": {"prob": None}, "w2a": {"prob": None}},
        {"w1a": {"prob": 0.8}, "w1b": {"prob": 0.4}, "w2a": {"prob": None}},
    ]
    avg = score.average_runs(runs)
    assert avg["w1a"]["prob"] == pytest.approx(0.7)
    assert avg["w1b"]["prob"] == pytest.approx(0.4)  # one blank reply doesn't drag it to 50%
    assert avg["w2a"]["prob"] is None  # no usable reply in any run: still scored as a blank


def test_stability_reports_spread_and_the_averaged_pick(games):
    elo = {"w1a": {"prob": 0.5}, "w1b": {"prob": 0.5}, "w2a": {"prob": 0.5}}
    runs = [
        {"w1a": {"prob": 0.9}, "w1b": {"prob": 0.1}, "w2a": {"prob": 0.9}},
        {"w1a": {"prob": 0.7}, "w1b": {"prob": 0.3}, "w2a": {"prob": 0.7}},
    ]
    result = score.stability(runs, elo, games)
    points = [m["points_538"] for m in result["runs"]]
    assert result["points_mean"] == pytest.approx(sum(points) / 2, abs=0.1)
    assert result["points_sd"] > 0
    assert result["averaged"]["points_538"] == pytest.approx(3 * (25 - 100 * 0.2 ** 2))
    assert result["averaged_vs"]["diff"] == pytest.approx(result["averaged"]["points_538"])
    assert result["averaged_vs_week"]["diff"] == result["averaged_vs"]["diff"]
    assert result["averaged_vs_week"]["resampling_units"] == 2


# ---------------------------------------------------------------- probe

def test_probe_flags_a_model_that_knows_scores(games):
    played = [g for g in games if g.outcome is not None]

    def knows(system, prompt):
        g = next(g for g in played if f"{g.away} at {g.home}" in prompt)
        winner = g.home if g.home_score > g.away_score else g.away
        return json.dumps({"winner": winner, "away_score": g.away_score, "home_score": g.home_score})

    assert probe.run(Fake(knows), played, n=3)["looks_contaminated"]
    unknown = probe.run(Fake(lambda s, p: '{"winner": "UNKNOWN"}'), played, n=3)
    assert not unknown["looks_contaminated"] and unknown["claimed"] == 0


# ---------------------------------------------------------------- live picks

from datetime import datetime, timedelta, timezone  # noqa: E402

from forecaster import live  # noqa: E402


@pytest.fixture
def slate():
    # Week 3 kicks off 2026-09-13 13:00 Eastern = 17:00 UTC; one game is already over.
    return replay([
        game("w2a", 2, "SEA", "BUF", 20, 24),
        game("w3a", 3, "NE", "BUF", gameday="2026-09-13", gametime="13:00"),
        game("w3b", 3, "NYJ", "SEA", gameday="2026-09-13", gametime="16:25"),
        game("w3c", 3, "BUF", "NE", 10, 3, gameday="2026-09-11", gametime="20:15"),
    ])


def _inj(*teams, week=3):
    return {(t, week): [{"report_status": "Out", "full_name": f"{t} Player", "position": "QB",
                         "report_primary_injury": "Knee"}] for t in teams}


def _clock(when):
    return lambda: when


def test_kickoff_is_converted_from_eastern_time(slate):
    assert live.kickoff_utc(slate[1]) == datetime(2026, 9, 13, 17, 0, tzinfo=timezone.utc)


def test_live_asks_only_games_that_have_not_kicked_off(tmp_path, slate):
    asked = []

    def reply(system, prompt):
        asked.append(prompt)
        return '{"home_win_prob": 0.6, "reason": "r"}'

    # 12:50 Eastern: the 13:00 game is inside the 15-minute margin, the 16:25 game is open.
    now = datetime(2026, 9, 13, 16, 50, tzinfo=timezone.utc)
    out = live.run(Fake(reply), "with_elo", week=3, out_dir=tmp_path, clock=_clock(now),
                   all_games=slate, injuries=_inj("NE", "BUF", "NYJ", "SEA"), log=lambda *_: None)
    rows = [json.loads(line) for line in out.read_text().splitlines()]
    assert rows[0]["kind"] == "live"
    assert [r["game_id"] for r in rows[1:]] == ["w3b"]
    assert rows[1]["made_at"] == "2026-09-13T16:50:00+00:00"
    assert rows[1]["kickoff_utc"] == "2026-09-13T20:25:00+00:00"
    assert rows[1]["prompt"] == asked[0]  # the exact prompt is kept with the pick
    assert "Elo rating model" in rows[1]["prompt"]


@pytest.mark.parametrize("seconds", [0, 900, 901])
def test_live_discards_answer_at_margin_or_later(tmp_path, slate, seconds):
    start = datetime(2026, 9, 13, 16, 30, tzinfo=timezone.utc)
    cutoff = start + timedelta(minutes=15)
    times = iter([start, start, cutoff + timedelta(seconds=seconds)])
    out = live.run(Fake(), "alone", week=3, out_dir=tmp_path, clock=lambda: next(times),
                   all_games=slate, injuries=_inj("NE", "BUF"), log=lambda *_: None)
    assert not out.exists()
    assert not list(tmp_path.rglob("baseline*.jsonl"))


def test_live_records_answer_time_separately_from_request(tmp_path, slate):
    start = datetime(2026, 9, 13, 16, 30, tzinfo=timezone.utc)
    end = start + timedelta(seconds=20)
    times = iter([start, start, end])
    out = live.run(Fake(), "alone", week=3, out_dir=tmp_path, clock=lambda: next(times),
                   all_games=slate, injuries=_inj("NE", "BUF"), log=lambda *_: None)
    row = json.loads(out.read_text().splitlines()[1])
    assert row["made_at"] == end.isoformat()
    assert row["asked_at"] == start.isoformat()


def test_live_does_not_start_a_call_if_prompt_building_reaches_cutoff(tmp_path, slate, monkeypatch):
    start = datetime(2026, 9, 13, 16, 30, tzinfo=timezone.utc)
    now = start
    calls = []

    def slow_prompt(*args):
        nonlocal now
        now = start + timedelta(minutes=15)
        return "prompt"

    monkeypatch.setattr(live, "build_prompt", slow_prompt)
    out = live.run(Fake(lambda system, prompt: calls.append(prompt) or "no idea"), "alone",
                   week=3, out_dir=tmp_path, clock=lambda: now, all_games=slate,
                   injuries=_inj("NE", "BUF"), log=lambda *_: None)
    assert calls == []
    assert not out.exists()
    assert not list(tmp_path.rglob("baseline*.jsonl"))


@pytest.mark.parametrize("failed", [False, True])
@pytest.mark.parametrize("seconds_from_cutoff", [-1, 0, 1])
def test_live_rechecks_cutoff_before_retry(tmp_path, slate, failed, seconds_from_cutoff):
    start = datetime(2026, 9, 13, 16, 30, tzinfo=timezone.utc)
    cutoff = start + timedelta(minutes=15)
    now = start
    calls = []

    def reply(system, prompt):
        nonlocal now
        calls.append(now)
        if len(calls) == 1:
            now = cutoff + timedelta(seconds=seconds_from_cutoff)
            if failed:
                raise RuntimeError("timed out")
            return "no idea"
        return '{"home_win_prob": 0.6}'

    out = live.run(Fake(reply), "alone", week=3, out_dir=tmp_path, clock=lambda: now,
                   all_games=slate, injuries=_inj("NE", "BUF"), log=lambda *_: None)
    if seconds_from_cutoff < 0:
        assert calls == [start, cutoff - timedelta(seconds=1)]
        row = json.loads(out.read_text().splitlines()[1])
        assert row["prob"] == 0.6
        assert row["asked_at"] == start.isoformat()
        assert row["made_at"] == calls[-1].isoformat()
    else:
        assert calls == [start]
        assert not out.exists()
        assert not list(tmp_path.rglob("baseline*.jsonl"))


def test_live_rejects_negative_margin(tmp_path, slate):
    with pytest.raises(ValueError, match="margin"):
        live.run(Fake(), "alone", week=3, out_dir=tmp_path, margin=timedelta(minutes=-1),
                 all_games=slate, injuries=_inj("NE", "BUF"))


def test_live_never_asks_a_game_twice(tmp_path, slate):
    calls = []

    def reply(system, prompt):
        calls.append(prompt)
        return '{"home_win_prob": 0.6, "reason": "r"}'

    now = datetime(2026, 9, 12, 12, 0, tzinfo=timezone.utc)
    kw = dict(week=3, out_dir=tmp_path, all_games=slate, injuries=_inj("NE", "BUF", "NYJ", "SEA"),
              log=lambda *_: None)
    out = live.run(Fake(reply), "alone", clock=_clock(now), **kw)
    live.run(Fake(reply), "alone", clock=_clock(now + timedelta(hours=2)), **kw)
    assert len(calls) == 2
    assert len(out.read_text().splitlines()) == 3


def test_live_retries_a_failed_call_next_run_but_keeps_an_unusable_answer(tmp_path, slate):
    now = datetime(2026, 9, 12, 12, 0, tzinfo=timezone.utc)
    kw = dict(week=3, out_dir=tmp_path, all_games=slate, injuries=_inj("NE", "BUF", "NYJ", "SEA"),
              clock=_clock(now), log=lambda *_: None)

    def down(system, prompt):
        raise RuntimeError("timed out")

    out = live.run(Fake(down), "alone", **kw)
    assert not out.exists()
    assert not (tmp_path / "2026" / "baseline-elo.jsonl").exists() or len(
        (tmp_path / "2026" / "baseline-elo.jsonl").read_text().splitlines()) == 1

    live.run(Fake(lambda s, p: "no idea"), "alone", **kw)
    live.run(Fake(lambda s, p: '{"home_win_prob": 0.6}'), "alone", **kw)
    rows = [json.loads(line) for line in out.read_text().splitlines()][1:]
    assert [r["prob"] for r in rows] == [None, None]


def test_live_skips_a_game_with_no_market_line(tmp_path, slate):
    now = datetime(2026, 9, 12, 12, 0, tzinfo=timezone.utc)
    slate[1].home_moneyline = None
    out = live.run(Fake(lambda s, p: '{"home_win_prob": 0.6}'), "with_market", week=3, out_dir=tmp_path,
                   clock=_clock(now), all_games=slate, injuries=_inj("NE", "BUF", "NYJ", "SEA"),
                   log=lambda *_: None)
    assert [json.loads(line)["game_id"] for line in out.read_text().splitlines()[1:]] == ["w3b"]


def test_live_waits_for_both_injury_reports(tmp_path, slate):
    now = datetime(2026, 9, 12, 12, 0, tzinfo=timezone.utc)
    out = live.run(Fake(), "alone", week=3, out_dir=tmp_path, clock=_clock(now), all_games=slate,
                   injuries=_inj("NE", "BUF"), log=lambda *_: None)
    rows = [json.loads(line) for line in out.read_text().splitlines()[1:]]
    assert [r["game_id"] for r in rows] == ["w3a"]  # NYJ at SEA has no reports yet


def test_live_records_baselines_at_pick_time_once(tmp_path, slate):
    now = datetime(2026, 9, 12, 12, 0, tzinfo=timezone.utc)
    kw = dict(week=3, out_dir=tmp_path, all_games=slate, injuries=_inj("NE", "BUF", "NYJ", "SEA"),
              log=lambda *_: None)
    live.run(Fake(), "alone", clock=_clock(now), **kw)
    live.run(Fake(), "with_elo", clock=_clock(now), **kw)
    meta, picks = score.load_run(tmp_path / "2026" / "baseline-market.jsonl")
    assert meta["model"] == "market"
    assert sorted(picks) == ["w3a", "w3b"]  # the second run didn't add duplicates
    assert picks["w3a"]["prob"] == pytest.approx(market_prob(slate[1]))


def _report_files(tmp_path, kind):
    def write(name, meta, ids):
        path = tmp_path / name
        path.write_text("\n".join(json.dumps(r) for r in [meta, *({"game_id": i, "prob": 0.75} for i in ids)]) + "\n")
        return str(path)

    elo = write("elo.jsonl", {"kind": kind, "model": "elo", "condition": "baseline"}, ["w1b", "w2a"])
    run = write("run.jsonl", {"kind": "live", "model": "m", "condition": "alone"}, ["w1b"])
    return ["report", "--weeks", "1-3", "--json", "--against", elo, run]


def test_live_report_leaves_out_games_nobody_was_asked_about(tmp_path, games, monkeypatch, capsys):
    from forecaster import __main__ as cli

    monkeypatch.setattr(cli, "_games", lambda *_: [g for g in games if g.played])
    assert cli.main(_report_files(tmp_path, "live-baseline")) == 0
    out, err = capsys.readouterr()
    entry = json.loads(out)[0]
    # w1a kicked off before live picks began; w2a was asked, so this model's blank still counts.
    assert entry["games"] == 2 and entry["unusable"] == 1
    assert "left out 2 finished game(s)" in err  # w1a, and the w2b tie, which is never scored


def test_backtest_report_still_counts_a_missing_game_as_a_blank(tmp_path, games, monkeypatch, capsys):
    from forecaster import __main__ as cli

    monkeypatch.setattr(cli, "_games", lambda *_: [g for g in games if g.played])
    assert cli.main(_report_files(tmp_path, "baseline")) == 0
    entry = json.loads(capsys.readouterr().out)[0]
    assert entry["games"] == 3 and entry["unusable"] == 2
    assert entry["decided_games"] == 1
    assert entry["decided_coverage"] == 0.333
    assert entry["vs_elo"]["resampling_unit"] == "game"
    assert entry["vs_elo_week"]["resampling_unit"] == "week"
    assert entry["vs_elo"]["diff"] == entry["vs_elo_week"]["diff"]


def test_current_week_is_the_next_one_with_a_game_to_play(slate):
    assert live.current_week(slate, 2026, datetime(2026, 9, 12, tzinfo=timezone.utc)) == 3
    assert live.current_week(slate, 2026, datetime(2026, 9, 14, tzinfo=timezone.utc)) is None


def test_live_within_limits_picks_to_games_kicking_off_soon(tmp_path, slate):
    # 09:00 Eastern on game day: only the 13:00 game is within 5 hours.
    now = datetime(2026, 9, 13, 13, 0, tzinfo=timezone.utc)
    out = live.run(Fake(), "alone", week=3, out_dir=tmp_path, clock=_clock(now), within=timedelta(hours=5),
                   all_games=slate, injuries=_inj("NE", "BUF", "NYJ", "SEA"), log=lambda *_: None)
    assert [json.loads(line)["game_id"] for line in out.read_text().splitlines()[1:]] == ["w3a"]


# ---------------------------------------------------------------- extra conditions

def test_original_prompts_are_unchanged(games):
    # The saved 2026 runs used these exact templates; new conditions must not alter them.
    g = games[0]
    g.elo_prob = 0.66
    assert predict.build_prompt("alone", g, "FACTS") == (
        "Facts:\nFACTS\n\nHome team: SEA. Probability that SEA wins?")
    assert predict.build_prompt("with_elo", g, "FACTS") == (
        "Facts:\nFACTS\n\nAn Elo rating model gives SEA a 66% chance to win. "
        "Adjust it only where the facts above justify it.\n\nHome team: SEA. Probability that SEA wins?")


def test_market_condition_shows_the_market_and_not_elo(games):
    g = game("m", 1, "A", "B", home_moneyline=-300, away_moneyline=250, elo_prob=0.41)
    prompt = predict.build_prompt("with_market", g, "FACTS")
    assert f"{market_prob(g):.0%}" in prompt and "41%" not in prompt and "Elo" not in prompt
    both = predict.build_prompt("with_elo_market", g, "FACTS")
    assert "41%" in both and f"{market_prob(g):.0%}" in both
    assert "market" not in predict.build_prompt("with_elo", g, "FACTS")


def test_market_condition_refuses_a_game_without_a_line(games):
    with pytest.raises(ValueError):
        predict.build_prompt("with_market", game("m", 1, "A", "B", home_moneyline=None), "FACTS")


def test_stats_sheet_uses_only_earlier_weeks(games):
    g = games[2]  # week 2, SEA at BUF
    plain = predict.facts_for("alone", g, games, {})
    stats = predict.facts_for("stats", g, games, {})
    assert "Season so far" not in plain
    assert "Season so far, SEA: 13.0 points scored and 10.0 allowed per game; last 1: W 13-10 vs NE." in stats
    assert "Season so far, BUF: 31.0 points scored and 7.0 allowed per game" in stats
    assert "20-24" not in stats and "24-20" not in stats  # this game's own score


@pytest.mark.parametrize("text,expected", [
    ('{"home_win_prob": "1%", "reason": "x"}', 0.01),
    ('{"home_win_prob": "0.5%"}', 0.01),
    ('{"home_win_prob": "0.9%"}', 0.01),
    ('home_win_prob: 1%', 0.01),
    ('home_win_prob: 1e-1', 0.1),
    ('home_win_prob: "1e-1"', 0.1),
])
def test_parse_respects_percent_units_and_complete_numeric_tokens(text, expected):
    assert predict.parse(text)[0] == pytest.approx(expected)


@pytest.mark.parametrize("text", [
    '{"home_win_prob": true}', '{"home_win_prob": false}',
    '{"home_win_prob": "62%%"}',
    '{"home_win_prob": "not a number", "reason": "home_win_prob: 0.7"}',
    'home_win_prob: 62%%', 'home_win_prob: 62e',
    'other_home_win_prob: 0.6',
])
def test_parse_rejects_invalid_probability_values(text):
    assert predict.parse(text)[0] is None


def test_accuracy_distinguishes_neutral_and_missing_from_directional_picks(games):
    picks = {"w1a": {"prob": 0.75}, "w1b": {"prob": 0.5}, "w2a": {"prob": None},
             "w2b": {"prob": 0.99}, "w3a": {"prob": 0.99}}
    m = score.metrics(picks, games)
    assert m["games"] == 3
    assert m["accuracy"] == 0.333  # legacy all-scored-game denominator
    assert m["unusable"] == 1
    assert m["neutral_picks"] == 1
    assert m["decided_games"] == 1
    assert m["decided_coverage"] == 0.333
    assert m["accuracy_when_decided"] == 1.0
    assert score.metrics({}, games)["accuracy_when_decided"] is None


def test_week_bootstrap_resamples_whole_paired_week_totals(games):
    picks = {"w1a": {"prob": 0.75}, "w1b": {"prob": 0.25}, "w2a": {"prob": 0.25}}
    result = score.bootstrap_vs(picks, {}, games, n=1000, unit="week")
    # Week 1 earns +37.5 and week 2 earns -31.25 against blank picks.
    assert result["diff"] == 6.2
    assert result["ci95"] == (-62.5, 75.0)
    assert result["resampling_units"] == 2
    assert result["resampling_unit"] == "week"
    same = score.bootstrap_vs(picks, picks, games, n=1000, unit="week")
    assert same["ci95"] == (0, 0)


def test_week_bootstrap_does_not_merge_week_numbers_across_seasons(games):
    other = game("other", 1, "SEA", "BUF", 10, 20, season=2025)
    result = score.bootstrap_vs({}, {}, [*games, other], unit="week", n=100)
    assert result["resampling_units"] == 3
