# Beat the Crowd

## Run it on your Mac
    python3 -m venv .venv
    source .venv/bin/activate
    pip install -r requirements.txt
    ADMIN_PASSWORD=pick-something flask --app app run --port 5001

Open http://127.0.0.1:5001. Admin page: /admin

The database (fightpicks.db) is created on first run with one made-up card.
Delete the file to start fresh. Times are entered and shown as Irish time.

## Before putting it online
- Set ADMIN_PASSWORD and SECRET_KEY to long random values
- Set COOKIE_SECURE=1 and serve over HTTPS
- Run with a production server (pip install gunicorn; gunicorn app:app)
- Back up fightpicks.db daily
- Login and admin allow 10 wrong passwords per visitor every 15 minutes (TRIES and WINDOW in app.py)

## Results
Blank results are filled from Wikipedia every 30 minutes (results.py). Set AUTO_RESULTS=0 to turn it off.
