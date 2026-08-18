"""
Pluggable prediction model framework.

Provides a BaseModel ABC that custom models can subclass, plus a
registry for managing active models. The built-in Elo538Model wraps
the existing Elo engine as the baseline.
"""

from abc import ABC, abstractmethod

from elogim.elo import (
    HOME_ADVANTAGE,
    INITIAL_ELO,
    K_FACTOR,
    margin_of_victory_multiplier,
    regress_to_mean,
    win_probability,
)


class BaseModel(ABC):
    """Abstract base for prediction models."""

    @property
    @abstractmethod
    def name(self) -> str:
        """Display name for this model (e.g. '538 Elo')."""
        ...

    @abstractmethod
    def predict(self, game: dict) -> float:
        """
        Predict home team win probability for a game.

        Args:
            game: dict with home_team, away_team, neutral, etc.

        Returns:
            Float between 0 and 1 (home team win probability).
        """
        ...

    @abstractmethod
    def update(self, game: dict, home_score: int, away_score: int) -> None:
        """Update internal state after a game completes."""
        ...

    @abstractmethod
    def season_reset(self) -> None:
        """Called at season boundary for mean reversion, etc."""
        ...

    def get_ratings(self) -> dict[str, float]:
        """Return current ratings dict (team_abbr -> rating). Optional."""
        return {}


class Elo538Model(BaseModel):
    """
    Faithful recreation of FiveThirtyEight's NFL Elo model.
    Wraps the existing elo.py engine.
    """

    def __init__(self, initial_ratings: dict[str, float] | None = None):
        self._ratings: dict[str, float] = {}
        if initial_ratings:
            self._ratings = dict(initial_ratings)

    @property
    def name(self) -> str:
        return "538 Elo"

    def predict(self, game: dict) -> float:
        home = game["home_team"]
        away = game["away_team"]
        neutral = game.get("neutral", False) or game.get("is_neutral", False)

        home_elo = self._ratings.get(home, INITIAL_ELO)
        away_elo = self._ratings.get(away, INITIAL_ELO)
        return win_probability(home_elo, away_elo, neutral)

    def update(self, game: dict, home_score: int, away_score: int) -> None:
        home = game["home_team"]
        away = game["away_team"]
        neutral = game.get("neutral", False) or game.get("is_neutral", False)

        home_elo = self._ratings.get(home, INITIAL_ELO)
        away_elo = self._ratings.get(away, INITIAL_ELO)

        hfa = 0 if neutral else HOME_ADVANTAGE
        prob = 1.0 / (1.0 + 10 ** (-(home_elo - away_elo + hfa) / 400))
        result = 1.0 if home_score > away_score else (0.0 if home_score < away_score else 0.5)

        elo_diff = abs(home_elo - away_elo + hfa)
        margin = abs(home_score - away_score)
        mov = margin_of_victory_multiplier(elo_diff, margin)

        shift = K_FACTOR * mov * (result - prob)
        self._ratings[home] = home_elo + shift
        self._ratings[away] = away_elo - shift

    def season_reset(self) -> None:
        for team in self._ratings:
            self._ratings[team] = regress_to_mean(self._ratings[team])

    def get_ratings(self) -> dict[str, float]:
        return dict(self._ratings)

    def load_ratings_from_db(self, db) -> None:
        """Load current Elo ratings from the database."""
        rows = db.execute("SELECT abbr, elo FROM teams").fetchall()
        for row in rows:
            self._ratings[row["abbr"]] = row["elo"]


# ---------------------------------------------------------------------------
# Model Registry
# ---------------------------------------------------------------------------

_registry: list[BaseModel] = []


def register_model(model: BaseModel) -> None:
    """Register a prediction model."""
    _registry.append(model)


def get_models() -> list[BaseModel]:
    """Get all registered models."""
    return list(_registry)


def get_model(name: str) -> BaseModel | None:
    """Look up a model by name."""
    for m in _registry:
        if m.name == name:
            return m
    return None


def init_models(db) -> None:
    """Initialize all models. Called at app startup."""
    if not _registry:
        elo_model = Elo538Model()
        elo_model.load_ratings_from_db(db)
        register_model(elo_model)


def store_predictions(db, game_id: int, game: dict) -> None:
    """Run all models and store their predictions for a game."""
    for model in _registry:
        prob = model.predict(game)
        spread = -(prob - 0.5) * 800 / 25  # approximate spread from probability
        db.execute(
            """INSERT INTO model_predictions
               (model_name, game_id, home_prob, spread)
               VALUES (?, ?, ?, ?)
               ON CONFLICT (model_name, game_id)
               DO UPDATE SET home_prob = excluded.home_prob,
                             spread = excluded.spread""",
            (model.name, game_id, prob, round(spread, 1)),
        )
    db.commit()


def get_predictions(db, game_id: int) -> dict[str, dict]:
    """Get all model predictions for a game."""
    rows = db.execute(
        "SELECT model_name, home_prob, spread FROM model_predictions WHERE game_id = ?",
        (game_id,),
    ).fetchall()
    return {
        row["model_name"]: {
            "home_prob": round(row["home_prob"] * 100, 1),
            "spread": row["spread"],
        }
        for row in rows
    }


def get_model_accuracy(db, season: int, phase: str | None = None) -> dict[str, dict]:
    """Get accuracy stats and 538-style Brier points for each model, scoped
    to one phase of the season (preseason scores separately)."""
    from elogim.data import brier_points, phase_clause
    from elogim.weeks import PHASE_REGULAR

    if phase is None:
        phase = PHASE_REGULAR

    results = {}
    for model in _registry:
        preds = db.execute(
            f"""SELECT mp.home_prob, g.home_team, g.away_team,
                      g.home_score, g.away_score
               FROM model_predictions mp
               JOIN games g ON mp.game_id = g.id
               WHERE mp.model_name = ? AND g.season = ? AND g.completed = 1
               AND g.home_score IS NOT NULL
               {phase_clause(phase)}""",
            (model.name, season),
        ).fetchall()

        correct = 0
        total = 0
        points = 0.0
        for p in preds:
            total += 1
            home_won = p["home_score"] > p["away_score"]
            outcome = 1.0 if home_won else 0.0
            if (p["home_prob"] > 0.5) == home_won:
                correct += 1
            points += brier_points(p["home_prob"], outcome)

        results[model.name] = {
            "correct": correct,
            "total": total,
            "pct": round(correct / total * 100, 1) if total > 0 else 0,
            "points": round(points, 1),
        }

    return results
