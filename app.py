import hashlib, ipaddress, os, secrets, sqlite3, string, time
from datetime import datetime, timedelta, timezone
from functools import wraps
from pathlib import Path
from zoneinfo import ZoneInfo

from flask import Flask, abort, flash, g, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

import importer
import results

BASE = Path(__file__).parent
TZ = ZoneInfo("Europe/Dublin")

def secret_key():
    if os.environ.get("SECRET_KEY"):
        return os.environ["SECRET_KEY"]
    f = BASE / ".secret_key"
    if not f.exists():
        f.write_text(secrets.token_hex(32))
    return f.read_text()

app = Flask(__name__)
app.config.update(
    SECRET_KEY=secret_key(),
    DATABASE=os.environ.get("DATABASE", str(BASE / "fightpicks.db")),
    ADMIN_PASSWORD=os.environ.get("ADMIN_PASSWORD", ""),
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE") == "1",
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, username TEXT UNIQUE COLLATE NOCASE NOT NULL, password TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, promotion TEXT NOT NULL, name TEXT NOT NULL, starts_at TEXT NOT NULL, watch TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS fights(id INTEGER PRIMARY KEY, event_id INTEGER NOT NULL REFERENCES events(id), red TEXT NOT NULL, blue TEXT NOT NULL, result TEXT CHECK(result IN ('red','blue','void')));
CREATE TABLE IF NOT EXISTS picks(user_id INTEGER NOT NULL REFERENCES users(id), fight_id INTEGER NOT NULL REFERENCES fights(id), side TEXT NOT NULL CHECK(side IN ('red','blue')), PRIMARY KEY(user_id, fight_id));
CREATE TABLE IF NOT EXISTS leagues(id INTEGER PRIMARY KEY, name TEXT NOT NULL, code TEXT UNIQUE NOT NULL);
CREATE TABLE IF NOT EXISTS members(league_id INTEGER NOT NULL REFERENCES leagues(id), user_id INTEGER NOT NULL REFERENCES users(id), PRIMARY KEY(league_id, user_id));
"""

def db():
    if "db" not in g:
        g.db = sqlite3.connect(app.config["DATABASE"])
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db

@app.teardown_appcontext
def close_db(_):
    conn = g.pop("db", None)
    if conn:
        conn.close()

def now():
    return datetime.now(timezone.utc)

def parse_card(text):
    """One 'Name vs Name' per line. A line saying 'Prelims' or 'Main card' starts that section."""
    section, fights = "main", []
    for line in filter(None, (l.strip() for l in text.splitlines())):
        heading = line.lower().rstrip(":")
        if heading in ("prelims", "main card"):
            section = "prelim" if heading == "prelims" else "main"
            continue
        names = [x.strip() for x in line.split(" vs ")]
        if len(names) != 2 or not all(names):
            raise ValueError
        fights.append((names[0], names[1], section))
    if not fights:
        raise ValueError
    return fights

def clean_url(value):
    value = value.strip()
    if value and not value.startswith("https://"):
        flash("The event page link must start with https://, so it was left blank.")
        return ""
    return value

def add_event(promotion, name, starts_at, watch, fights, url=""):
    cur = db().execute("INSERT INTO events(promotion,name,starts_at,watch) VALUES(?,?,?,?)",
                       (promotion, name, starts_at.astimezone(timezone.utc).isoformat(), watch))
    db().execute("UPDATE events SET url=? WHERE id=?", (url, cur.lastrowid))
    db().executemany("INSERT INTO fights(event_id,red,blue,section) VALUES(?,?,?,?)",
                     [(cur.lastrowid, f[0], f[1], f[2] if len(f) > 2 else "main") for f in fights])
    return cur.lastrowid

SAMPLE_TAPE = {  # invented: record, age, height, reach, stance
    "Kane Dray": "18-2, 29, 180 cm, 185 cm, Orthodox", "Mateo Ruiz": "16-3, 31, 177 cm, 180 cm, Southpaw",
    "Jonas Vik": "21-1, 27, 188 cm, 196 cm, Orthodox", "Tunde Bello": "11-4, 25, 185 cm, 193 cm, Switch",
    "Aoife Byrne": "9-1, 24, 168 cm, 170 cm, Southpaw", "Lucia Serrat": "12-2, 28, 165 cm, 168 cm, Orthodox",
    "Ivan Koresh": "14-5, 33, 178 cm, 182 cm, Orthodox", "Sami Haddad": "10-2, 26, 182 cm, 188 cm, Southpaw",
    "Deshawn Cole": "13-0, 23, 173 cm, 180 cm, Switch", "Ren Takeda": "8-3, 30, 170 cm, 172 cm, Orthodox",
}
TAPE_LABELS = ["Record", "Age", "Height", "Reach", "Stance"]

def migrate():
    """Add newer columns to an existing database without losing picks."""
    have = {r["name"] for r in db().execute("PRAGMA table_info(fights)")}
    for col, spec in [("section", "TEXT NOT NULL DEFAULT 'main'"), ("red_tape", "TEXT NOT NULL DEFAULT ''"), ("blue_tape", "TEXT NOT NULL DEFAULT ''"),
                      ("red_photo", "TEXT NOT NULL DEFAULT ''"), ("blue_photo", "TEXT NOT NULL DEFAULT ''"), ("weight", "TEXT NOT NULL DEFAULT ''")]:
        if col not in have:
            db().execute(f"ALTER TABLE fights ADD COLUMN {col} {spec}")
    for side in ("red", "blue"):
        if f"{side}_country" not in have:
            db().execute(f"ALTER TABLE fights ADD COLUMN {side}_country TEXT NOT NULL DEFAULT ''")
            # Country used to be the sixth item in the tape text
            for row in db().execute(f"SELECT id, {side}_tape AS tape FROM fights").fetchall():
                parts = [x.strip() for x in row["tape"].split(",")]
                if len(parts) > 5:
                    tape = ", ".join(parts[:5]) if any(parts[:5]) else ""
                    db().execute(f"UPDATE fights SET {side}_country=?, {side}_tape=? WHERE id=?", (parts[5], tape, row["id"]))
    if "url" not in {r["name"] for r in db().execute("PRAGMA table_info(events)")}:
        db().execute("ALTER TABLE events ADD COLUMN url TEXT NOT NULL DEFAULT ''")
        db().execute("UPDATE events SET url='https://glorykickboxing.com/events/glory-rivals-7' WHERE name='Glory Rivals 7'")
    return "section" not in have

def add_sample_tape():
    ids = "SELECT id FROM events WHERE name='Ironside 12'"
    for name, tape in SAMPLE_TAPE.items():
        for side in ("red", "blue"):
            db().execute(f"UPDATE fights SET {side}_tape=? WHERE {side}=? AND event_id IN ({ids})", (tape, name))
    db().execute(f"UPDATE fights SET section='prelim' WHERE red IN ('Ivan Koresh','Deshawn Cole') AND event_id IN ({ids})")

@app.template_global()
def tape_rows(fight):
    red, blue = ([x.strip() for x in fight[k].split(",")] for k in ("red_tape", "blue_tape"))
    n = len(TAPE_LABELS)
    pad = lambda v: ["" if x == "-" else x for x in (v + [""] * n)[:n]]
    rows = [("Country", fight["red_country"], fight["blue_country"]), *zip(TAPE_LABELS, pad(red), pad(blue))]
    return [(label, r, b) for label, r, b in rows if r or b]

def init_db():
    with app.app_context():
        db().executescript(SCHEMA)
        upgraded = migrate()
        if not db().execute("SELECT 1 FROM events").fetchone():
            add_event("Ironside", "Ironside 12", now() + timedelta(days=14), "IronsideTV",
                      [("Kane Dray", "Mateo Ruiz"), ("Jonas Vik", "Tunde Bello"), ("Aoife Byrne", "Lucia Serrat"),
                       ("Ivan Koresh", "Sami Haddad"), ("Deshawn Cole", "Ren Takeda")])
        if upgraded:
            add_sample_tape()
        db().commit()

@app.template_filter("when")
def when(iso):
    return datetime.fromisoformat(iso).astimezone(TZ).strftime("%a %-d %b, %H:%M")

@app.template_filter("local_input")
def local_input(iso):
    return datetime.fromisoformat(iso).astimezone(TZ).strftime("%Y-%m-%dT%H:%M")

def edit_cards(form):
    """Apply start time, name, removal and new fight edits. Returns form fields that must not be saved."""
    skip = set()
    for key, value in form.items():
        if key.startswith("starts_at") and key[9:].isdigit():
            ev = db().execute("SELECT starts_at FROM events WHERE id=?", (int(key[9:]),)).fetchone()
            if ev and value and value != local_input(ev["starts_at"]):
                try:
                    start = datetime.fromisoformat(value).replace(tzinfo=TZ).astimezone(timezone.utc)
                except ValueError:
                    flash("That start time was not understood, so it was not changed.")
                    continue
                db().execute("UPDATE events SET starts_at=? WHERE id=?", (start.isoformat(), int(key[9:])))
        elif key.startswith("remove") and key[6:].isdigit():
            db().execute("DELETE FROM picks WHERE fight_id=?", (int(key[6:]),))
            db().execute("DELETE FROM fights WHERE id=?", (int(key[6:]),))
    for key, value in form.items():
        for side in ("red", "blue"):
            prefix = f"name_{side}"
            if not (key.startswith(prefix) and key[len(prefix):].isdigit()):
                continue
            fid, name = int(key[len(prefix):]), value.strip()[:60]
            fight = db().execute(f"SELECT {side} AS name FROM fights WHERE id=?", (fid,)).fetchone()
            if not fight or not name or name == fight["name"]:
                continue
            db().execute(f"UPDATE fights SET {side}=? WHERE id=?", (name, fid))
            if form.get(f"typo{fid}"):
                continue
            # A different fighter: old picks, result and fighter details no longer apply
            db().execute("DELETE FROM picks WHERE fight_id=?", (fid,))
            db().execute(f"UPDATE fights SET result=NULL, {side}_photo='', {side}_country='', {side}_tape='' WHERE id=?", (fid,))
            skip.update({f"result{fid}", f"{side}_photo{fid}", f"{side}_country{fid}", f"{side}_tape{fid}"})
    for key, value in form.items():
        if key.startswith("add_card") and key[8:].isdigit() and value.strip():
            try:
                db().executemany("INSERT INTO fights(event_id,red,blue,section) VALUES(?,?,?,?)",
                                 [(int(key[8:]), *f) for f in parse_card(value)])
            except ValueError:
                flash("New fights not added: use one 'Name vs Name' per line.")
    return skip

def locked(event):
    return now() >= datetime.fromisoformat(event["starts_at"])

@app.before_request
def load_user_and_check_csrf():
    g.user = None
    if "uid" in session:
        user = db().execute("SELECT * FROM users WHERE id=?", (session["uid"],)).fetchone()
        if user and session.get("key") == account_key(user["password"]):
            g.user = user
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    if request.method == "POST" and not secrets.compare_digest(request.form.get("csrf", "").encode(), session["csrf"].encode()):
        abort(400)

def next_page():
    """Where to go after logging in. Only paths on this site are followed."""
    target = request.args.get("next", "")
    safe = target.startswith("/") and not target.startswith("//") and "\\" not in target and target.isprintable()
    return target if safe else url_for("index")

def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not g.user:
            flash("Log in first.")
            return redirect(url_for("login"))
        return view(*args, **kwargs)
    return wrapped

TRIES, WINDOW = 10, 15 * 60  # wrong passwords allowed per visitor, and seconds until they expire
wrong = {}  # (page, visitor) -> times of wrong passwords. In memory, so a restart clears it

def visitor():
    """The visitor's address. Railway sets X-Real-IP; without it, use the connection's own address."""
    ip = request.headers.get("X-Real-IP") or request.remote_addr or ""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    # One home or phone gets a whole IPv6 /64, so count that as one visitor
    return str(ipaddress.ip_network((addr, 64), strict=False)) if addr.version == 6 else ip

def blocked(page):
    cutoff = time.monotonic() - WINDOW
    for key, times in list(wrong.items()):
        wrong[key] = [t for t in times if t > cutoff]
        if not wrong[key]:
            del wrong[key]
    if len(wrong.get((page, visitor()), [])) < TRIES:
        return False
    flash("Too many wrong passwords. Try again in 15 minutes.")
    return True

def count_wrong(page):
    wrong.setdefault((page, visitor()), []).append(time.monotonic())

def account_key(password_hash):
    """Ties a login to one account, so a reused id can't inherit an old session."""
    return hashlib.sha256(password_hash.encode()).hexdigest()[:16]

def sign_in(user_id):
    session.clear()
    session["uid"] = user_id
    session["key"] = account_key(db().execute("SELECT password FROM users WHERE id=?", (user_id,)).fetchone()[0])

def delete_event(event_id):
    db().execute("DELETE FROM picks WHERE fight_id IN (SELECT id FROM fights WHERE event_id=?)", (event_id,))
    db().execute("DELETE FROM fights WHERE event_id=?", (event_id,))
    db().execute("DELETE FROM events WHERE id=?", (event_id,))

def delete_user(user_id):
    db().execute("DELETE FROM picks WHERE user_id=?", (user_id,))
    db().execute("DELETE FROM members WHERE user_id=?", (user_id,))
    db().execute("DELETE FROM users WHERE id=?", (user_id,))

@app.route("/")
def index():
    promo = request.args.get("promotion", "")
    events = db().execute("SELECT * FROM events WHERE (?='' OR promotion=?) ORDER BY starts_at", (promo, promo)).fetchall()
    upcoming = [e for e in events if not locked(e)]
    past = [e for e in events if locked(e)][::-1]
    promos = [r[0] for r in db().execute("SELECT promotion FROM events GROUP BY promotion ORDER BY upper(promotion)<>'UFC', promotion")]
    return render_template("index.html", upcoming=upcoming, past=past, promos=promos, promo=promo)

@app.route("/signup", methods=["GET", "POST"])
def signup():
    if request.method == "POST":
        name, pw = request.form.get("username", "").strip(), request.form.get("password", "")
        if not (3 <= len(name) <= 20 and name.replace("_", "").isalnum()):
            flash("Username: 3 to 20 letters, numbers or underscores.")
        elif len(pw) < 8:
            flash("Password: at least 8 characters.")
        else:
            try:
                cur = db().execute("INSERT INTO users(username,password) VALUES(?,?)", (name, generate_password_hash(pw, method="pbkdf2:sha256")))
                db().commit()
                sign_in(cur.lastrowid)
                return redirect(next_page())
            except sqlite3.IntegrityError:
                flash("That username is taken.")
    return render_template("auth.html", title="Sign up")

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        if blocked("login"):
            return render_template("auth.html", title="Log in"), 429
        u = db().execute("SELECT * FROM users WHERE username=?", (request.form.get("username", "").strip(),)).fetchone()
        if u and check_password_hash(u["password"], request.form.get("password", "")):
            sign_in(u["id"])
            return redirect(next_page())
        count_wrong("login")
        flash("Wrong username or password.")
    return render_template("auth.html", title="Log in")

@app.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("index"))

@app.route("/events/<int:event_id>", methods=["GET", "POST"])
def event(event_id):
    ev = db().execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone() or abort(404)
    fights = db().execute("SELECT * FROM fights WHERE event_id=? ORDER BY id", (event_id,)).fetchall()
    if request.method == "POST":
        if not g.user:
            flash("Log in to make picks.")
            return redirect(url_for("login", next=url_for("event", event_id=event_id)))
        if locked(ev):
            flash("Picks are locked.")
        else:
            for f in fights:
                side = request.form.get(f"fight{f['id']}")
                if side in ("red", "blue"):
                    db().execute("INSERT INTO picks(user_id,fight_id,side) VALUES(?,?,?) "
                                 "ON CONFLICT(user_id,fight_id) DO UPDATE SET side=excluded.side",
                                 (g.user["id"], f["id"], side))
            db().commit()
            flash("Picks saved.")
        return redirect(url_for("event", event_id=event_id))
    mine = {}
    if g.user:
        mine = dict(db().execute("SELECT fight_id, side FROM picks WHERE user_id=?", (g.user["id"],)).fetchall())
    crowd = {}
    for f in fights:
        # Crowd split stays hidden until you have picked that fight, or picks have locked
        if f["id"] in mine or locked(ev):
            total, red = db().execute("SELECT COUNT(*), COALESCE(SUM(side='red'),0) FROM picks WHERE fight_id=?", (f["id"],)).fetchone()
            if total:
                pct = round(100 * red / total)
                crowd[f["id"]] = {"red": pct, "blue": 100 - pct, "total": total}
    return render_template("event.html", event=ev, fights=fights, mine=mine, crowd=crowd, locked=locked(ev))

def table(league_id=None):
    """Correct picks per user. Void fights and unfinished fights don't count."""
    join = "JOIN members m ON m.user_id=u.id AND m.league_id=?" if league_id else ""
    return db().execute(f"""
        SELECT u.username,
               COALESCE(SUM(p.side=f.result),0) AS correct,
               COALESCE(SUM(f.result IN ('red','blue')),0) AS decided
        FROM users u {join}
        LEFT JOIN picks p ON p.user_id=u.id
        LEFT JOIN fights f ON f.id=p.fight_id
        GROUP BY u.id ORDER BY correct DESC, decided ASC, u.username
    """, (league_id,) if league_id else ()).fetchall()

@app.route("/leaderboard")
def leaderboard():
    return render_template("table.html", title="Everyone", rows=table(), code=None)

def new_code():
    return "".join(secrets.choice(string.ascii_uppercase + "23456789") for _ in range(6))

@app.route("/leagues", methods=["GET", "POST"])
@login_required
def leagues():
    if request.method == "POST":
        if request.form.get("action") == "create":
            name = request.form.get("name", "").strip()[:30]
            if name:
                cur = db().execute("INSERT INTO leagues(name,code) VALUES(?,?)", (name, new_code()))
                league_id = cur.lastrowid
            else:
                league_id = None
                flash("Give the league a name.")
        else:
            row = db().execute("SELECT id FROM leagues WHERE code=?", (request.form.get("code", "").strip().upper(),)).fetchone()
            league_id = row["id"] if row else None
            if not row:
                flash("No league with that code.")
        if league_id:
            db().execute("INSERT OR IGNORE INTO members VALUES(?,?)", (league_id, g.user["id"]))
            db().commit()
            return redirect(url_for("league", league_id=league_id))
        return redirect(url_for("leagues"))
    mine = db().execute("SELECT l.* FROM leagues l JOIN members m ON m.league_id=l.id WHERE m.user_id=?", (g.user["id"],)).fetchall()
    return render_template("leagues.html", leagues=mine)

@app.route("/leagues/<int:league_id>")
@login_required
def league(league_id):
    lg = db().execute("SELECT l.* FROM leagues l JOIN members m ON m.league_id=l.id WHERE l.id=? AND m.user_id=?",
                      (league_id, g.user["id"])).fetchone() or abort(404)
    return render_template("table.html", title=lg["name"], rows=table(league_id), code=lg["code"])

@app.route("/admin", methods=["GET", "POST"])
def admin():
    if not session.get("admin"):
        if request.method == "POST":
            if blocked("admin"):
                return render_template("admin.html", authed=False), 429
            expected = app.config["ADMIN_PASSWORD"]
            if expected and secrets.compare_digest(request.form.get("password", "").encode(), expected.encode()):
                session["admin"] = True
                return redirect(url_for("admin"))
            count_wrong("admin")
            flash("Wrong admin password, or ADMIN_PASSWORD is not set.")
        return render_template("admin.html", authed=False)
    if request.method == "POST":
        if request.form.get("action") == "check_results":
            flash(f"Results filled in: {results.check(app.config['DATABASE'])}")
        elif request.form.get("action") == "import":
            try:
                added, filled, skipped = importer.save(db(), importer.parse(request.form.get("data", "")), add_event)
                db().commit()
                flash(f"Added: {', '.join(added) or 'nothing'}."
                      + (f" Filled in blanks: {', '.join(filled)}." if filled else "") + (f" Already there, left alone: {', '.join(skipped)}." if skipped else ""))
            except ValueError as e:
                flash(f"Nothing added. {e}")
        elif request.form.get("action") == "add":
            try:
                fights = parse_card(request.form["card"])
                start = datetime.fromisoformat(request.form["starts_at"]).replace(tzinfo=TZ)
                promo, name = request.form["promotion"].strip(), request.form["name"].strip()
                if not promo or not name:
                    raise ValueError
                add_event(promo, name, start, request.form.get("watch", "").strip(), fights,
                          clean_url(request.form.get("url", "")))
                db().commit()
                flash("Event added.")
            except (ValueError, KeyError):
                flash("Fill in every field, with one 'Name vs Name' per line.")
        elif request.form.get("action") in ("delete_event", "delete_user"):
            target = request.form.get("id", "")
            if request.form.get("confirm") and target.isdigit():
                (delete_event if request.form["action"] == "delete_event" else delete_user)(int(target))
                db().commit()
                flash("Deleted.")
        else:
            skip = edit_cards(request.form)
            for key, value in request.form.items():
                if key in skip:
                    continue
                if key.startswith("result") and key[6:].isdigit():
                    db().execute("UPDATE fights SET result=? WHERE id=?",
                                 (value if value in ("red", "blue", "void") else None, int(key[6:])))
                for col in ("red_photo", "blue_photo"):
                    if key.startswith(col) and key[len(col):].isdigit():
                        url = value.strip()
                        if url and not url.startswith(("https://", "/static/")):
                            flash("Photo links must start with https:// or /static/.")
                            continue
                        db().execute(f"UPDATE fights SET {col}=? WHERE id=?", (url, int(key[len(col):])))
                if key.startswith("event_url") and key[9:].isdigit():
                    db().execute("UPDATE events SET url=? WHERE id=?", (clean_url(value), int(key[9:])))
                for col in ("red_country", "blue_country", "weight"):
                    if key.startswith(col) and key[len(col):].isdigit():
                        db().execute(f"UPDATE fights SET {col}=? WHERE id=?", (value.strip()[:60], int(key[len(col):])))
                for col in ("red_tape", "blue_tape"):
                    if key.startswith(col) and key[len(col):].isdigit():
                        db().execute(f"UPDATE fights SET {col}=? WHERE id=?", (value.strip()[:100], int(key[len(col):])))
            db().commit()
            flash("Saved.")
        return redirect(url_for("admin", tab=request.args.get("tab")))
    events = db().execute("SELECT * FROM events ORDER BY starts_at").fetchall()
    fights = {e["id"]: db().execute("SELECT * FROM fights WHERE event_id=? ORDER BY id", (e["id"],)).fetchall() for e in events}
    users = db().execute("SELECT id, username FROM users ORDER BY username").fetchall()
    tab = request.args.get("tab")
    return render_template("admin.html", authed=True, events=events, fights=fights, users=users,
                           tab=tab if tab in ("events", "add", "import", "delete") else "events", prompt=importer.PROMPT)

init_db()
if os.environ.get("AUTO_RESULTS") != "0":
    results.start(app.config["DATABASE"])

if __name__ == "__main__":
    app.run(port=5001)
