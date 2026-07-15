import os
import sys

# Ensure elogim is in PYTHONPATH
sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))

from elogim.data import (
    get_db,
    init_db,
    generate_sample_schedule,
    get_or_create_user,
    make_pick,
    enter_score,
    get_week_games,
)
from elogim.app import _store_model_predictions
from elogim.models import init_models

def seed():
    init_db()
    db = get_db()
    init_models(db)
    
    # Set current season to 2026 and week to 1
    db.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('current_season', '2026')")
    db.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('current_week', '1')")
    db.commit()
    
    user = get_or_create_user(db, "player1")
    uid = user["id"]

    # Generate schedule if it doesn't exist
    games_count = db.execute("SELECT count(*) FROM games WHERE season = 2026").fetchone()[0]
    if games_count == 0:
        generate_sample_schedule(db, 2026)
    
    # Store model predictions for week 1
    _store_model_predictions(db, 2026, 1)
    
    games = get_week_games(db, 2026, 1, uid)
    if len(games) < 6:
        print("Not enough games generated!")
        return
        
    # Game 1: User is highly confident in home team (90%), and home team wins -> Big positive points
    g1 = games[0]
    if not g1["completed"]:
        make_pick(db, uid, g1["id"], 0.90)
        enter_score(db, g1["id"], 28, 14)
        print(f"Game 1 scored: Home win. User predicted 90% home.")
        
    # Game 2: User is highly confident in home team (90%), but home team loses -> Big negative points
    g2 = games[1]
    if not g2["completed"]:
        make_pick(db, uid, g2["id"], 0.90)
        enter_score(db, g2["id"], 10, 24)
        print(f"Game 2 scored: Away win. User predicted 90% home.")
        
    # Game 3: User is confident in away team (home_prob=0.20), and away team wins -> Positive points
    g3 = games[2]
    if not g3["completed"]:
        make_pick(db, uid, g3["id"], 0.20)
        enter_score(db, g3["id"], 7, 21)
        print(f"Game 3 scored: Away win. User predicted 20% home (80% away).")
        
    # Game 4: User is 50/50 (home_prob=0.50), home wins -> Zero points
    g4 = games[3]
    if not g4["completed"]:
        make_pick(db, uid, g4["id"], 0.50)
        enter_score(db, g4["id"], 30, 27)
        print(f"Game 4 scored: Home win. User predicted 50% home.")
        
    # Make some future picks without scores
    g5 = games[4]
    if not g5["completed"]:
        make_pick(db, uid, g5["id"], 0.75)
        print("Game 5 uncompleted: User predicted 75% home.")
        
    g6 = games[5]
    if not g6["completed"]:
        make_pick(db, uid, g6["id"], 0.30)
        print("Game 6 uncompleted: User predicted 30% home.")

    db.close()
    print("Dummy data for 2026 generated successfully!")

if __name__ == "__main__":
    seed()
