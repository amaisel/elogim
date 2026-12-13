"""N4L forecaster: an offline backtest of LLM win probabilities.

Scores language-model picks for 2026 NFL games against the app's own Elo
model and the betting market, with the same 538 Brier points the league
uses. Nothing here is imported by the web app, and nothing writes to its
database; see forecaster/README.md.
"""
