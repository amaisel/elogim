import csv
import hashlib
import io
import json

import pytest

from forecaster import __main__ as cli, frozen_report, snapshot


@pytest.fixture
def frozen_inputs(tmp_path, monkeypatch):
    source = tmp_path / "games.csv"
    report_games = [("a", 2024, 18), ("b", 2025, 18), ("c", 2026, 13), ("d", 2026, 14)]
    csv_text = io.StringIO(newline="")
    writer = csv.writer(csv_text)
    writer.writerow(snapshot.GAME_COLUMNS)
    for game_id, season, week in [*report_games, ("late", 2026, 15)]:
        writer.writerow([game_id, season, "REG", week, f"{season}-12-{week}", "Sunday", "13:00",
                         "BUF", 7, "NE", 14, "Home", 7, 7, 150, -150, 3, 1, "outdoors"])
    source.write_bytes(csv_text.getvalue().encode())
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    monkeypatch.setattr(frozen_report, "GAMES_SHA256", digest)
    monkeypatch.setattr(cli, "RESULTS", tmp_path)

    def write_run(path, picks):
        path.parent.mkdir(parents=True, exist_ok=True)
        rows = [{"kind": "run"}, *({"game_id": gid, "prob": prob} for gid, prob in picks.items())]
        path.write_text("".join(json.dumps(row) + "\n" for row in rows))

    for season in frozen_report.LAST_WEEKS:
        directory = tmp_path if season == 2026 else tmp_path / f"season-{season}"
        picks = {game_id: 0.5 for game_id, year, _ in report_games if year == season}
        frozen_directory = tmp_path / "frozen-baselines" / directory.relative_to(tmp_path)
        for name in ("baseline-elo", "baseline-market"):
            write_run(frozen_directory / f"{name}.jsonl", picks)
        write_run(directory / f"{frozen_report.MODEL}-alone.jsonl", picks)
        write_run(directory / f"{frozen_report.MODEL}-with_elo.jsonl",
                  picks | ({"d": 0.8} if season == 2026 else {}))
    for i, prob in enumerate((0.6, 0.7, 0.8, 0.9, None), start=1):
        write_run(tmp_path / f"{frozen_report.MODEL}-with_elo-r{i}.jsonl", {"c": prob, "d": 0.01})
    return source, digest


def test_frozen_report_pools_seasons_and_limits_repeat_replacement(frozen_inputs, capsys):
    source, digest = frozen_inputs
    assert cli.main(["frozen-report", "--games-source", str(source)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["games_sha256"] == digest
    assert report["elo"]["games"] == 4
    assert report["comparisons"]["with_elo"]["vs_elo"]["diff"] == 21
    averaged = report["comparisons"]["with_elo_five_pass_2026_weeks_1_13"]
    assert averaged["vs_elo_week"]["diff"] == 39.8
    assert averaged["vs_elo_week"]["resampling_units"] == 4


@pytest.mark.parametrize("name", ["baseline-elo", "llm_gpt-oss-120b-with_elo-r5"])
def test_frozen_report_rejects_a_missing_saved_game(frozen_inputs, name):
    source, _ = frozen_inputs
    directory = source.parent / "frozen-baselines" if name == "baseline-elo" else source.parent
    path = directory / f"{name}.jsonl"
    path.write_text(path.read_text().replace('{"game_id": "c", "prob":', '{"game_id": "other", "prob":'))
    with pytest.raises(ValueError, match=r"missing 1 game\(s\), starting with c"):
        frozen_report.run(source.parent, source)


def test_frozen_report_rejects_changed_outcomes(frozen_inputs):
    source, _ = frozen_inputs
    source.write_text(source.read_text().replace(",14,Home,", ",15,Home,"))
    with pytest.raises(ValueError, match="SHA-256.*does not match"):
        frozen_report.run(source.parent, source)


def test_frozen_report_ignores_refreshed_baselines(frozen_inputs):
    source, _ = frozen_inputs
    expected = frozen_report.run(source.parent, source)
    for name in ("baseline-elo", "baseline-market"):
        active = source.with_name(f"{name}.jsonl")
        active.write_text('{"kind": "baseline"}\n{"game_id": "c", "prob": 0.99}\n')
    assert frozen_report.run(source.parent, source) == expected
