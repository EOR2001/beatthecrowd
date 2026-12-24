# Beat the Crowd (fightpicks)

Fight predictions web app. Flask + SQLite, one app, server-rendered pages. iOS app comes later.
Keep it lean: no frameworks, services or tables beyond what a feature needs.

## Run
    source .venv/bin/activate
    ADMIN_PASSWORD=... flask --app app run --port 5001 --debug   # debug for local use only

## Layout
- app.py: schema, routes, scoring
- templates/, static/style.css
- fightpicks.db: created on first run (not committed)

## Rules to keep
- Picks lock on the server at event start
- Crowd split hidden until the user has picked that fight, or picks lock
- Draws and cancelled fights don't score
- Passwords hashed; CSRF token on every POST

## Before going online
See README.md.
