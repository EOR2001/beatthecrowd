"""Fill in fight results from Wikipedia. Only blank results are filled, so the admin always has the last word.

Check one bout by hand: python results.py Oktagon 2026-12-05 "Kasim Aras" "Ty Flores"
"""
import json, logging, re, sqlite3, sys, threading, time, unicodedata
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from urllib.parse import urlencode
from urllib.request import Request, urlopen

API = "https://en.wikipedia.org/w/api.php?"
AGENT = "BeatTheCrowd/1.0 (https://beatthecrowdko.com)"
EVERY = 30 * 60  # seconds between checks
DAYS = 7         # stop looking after this long
YEAR_PAGES = {"glory": "{} in Glory", "oktagon": "{} in Oktagon MMA", "one": "{} in ONE Championship",
              "ksw": "{} in Konfrontacja Sztuk Walki", "cage": "{} in Cage Warriors"}
log = logging.getLogger(__name__)

def api(**params):
    req = Request(API + urlencode({**params, "format": "json", "formatversion": 2}), headers={"User-Agent": AGENT})
    with urlopen(req, timeout=15) as res:
        return json.load(res)

class Page(HTMLParser):
    """Splits a page at its h2 headings, keeping each part's text and table rows."""
    def __init__(self, html):
        super().__init__()
        self.sections = [{"text": [], "rows": []}]
        self.row = self.cell = None
        self.skip = 0
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        if tag in ("style", "script", "sup"):
            self.skip += 1
        elif tag == "h2":
            self.sections.append({"text": [], "rows": []})
        elif tag == "tr":
            self.row = []
        elif tag in ("td", "th") and self.row is not None:
            self.cell = []

    def handle_endtag(self, tag):
        if tag in ("style", "script", "sup"):
            self.skip -= 1
        elif tag in ("td", "th") and self.cell is not None and self.row is not None:
            self.row.append(" ".join("".join(self.cell).split()))
            self.cell = None
        elif tag == "tr" and self.row is not None:
            self.sections[-1]["rows"].append(self.row)
            self.row = None

    def handle_data(self, data):
        if not self.skip:
            self.sections[-1]["text"].append(data)
            if self.cell is not None:
                self.cell.append(data)

def words(name):
    name = re.sub(r"\(.*?\)", " ", name).lower().translate(str.maketrans("łøđ", "lod"))
    name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return set(re.findall(r"[a-z]+", name))

def same(ours, theirs):
    """A surname on its own matches the full name."""
    a, b = words(ours), words(theirs)
    return bool(a and b) and (a <= b or b <= a)

def date_strings(day):
    # US cards run past midnight Irish time, so the day before counts too
    return [s for d in (day, day - timedelta(days=1))
            for s in (f"{d:%B} {d.day}, {d.year}", f"{d.day} {d:%B} {d.year}")]

def find_result(rows, red, blue):
    """'red', 'blue', 'void' or None for one bout."""
    for row in rows:
        for i in range(1, len(row) - 1):
            mark = row[i].lower().rstrip(".")
            if mark not in ("def", "vs"):
                continue
            left, right = row[i - 1], row[i + 1]
            if same(red, left) and same(blue, right):
                sides = ("red", "blue")
            elif same(blue, left) and same(red, right):
                sides = ("blue", "red")
            else:
                continue
            if mark == "def":
                return sides[0]
            method = " ".join(row[i + 2:]).lower()
            if "draw" in method or "no contest" in method:
                return "void"
    return None

def titles(promotion, name, day):
    """Wikipedia pages that might hold this card."""
    key = (promotion.split() or [""])[0].lower()
    if key in YEAR_PAGES:
        return [YEAR_PAGES[key].format(day.year)]
    if key == "ufc":
        found = api(action="query", list="search", srsearch=f"{name} {day.year}", srlimit=5)
        return [r["title"] for r in found["query"]["search"] if r["title"].startswith("UFC")]
    return []

def card_rows(title, day):
    """Table rows for the card held on that day, or nothing."""
    data = api(action="parse", page=title, prop="text", redirects=1)
    if "parse" not in data:
        return []
    sections = Page(data["parse"]["text"]).sections
    dated = lambda s: any(d in " ".join("".join(s["text"]).split()) for d in date_strings(day))
    if re.match(r"\d{4} in ", title):
        # A year page holds many cards, maybe a rematch too: use only the section with this date
        return [r for s in sections[1:] if dated(s) for r in s["rows"]]
    return [r for s in sections for r in s["rows"]] if any(map(dated, sections)) else []

def check(database, now=None):
    """Fill blank results for recent events. Returns how many were filled."""
    now = now or datetime.now(timezone.utc)
    conn = sqlite3.connect(database, timeout=10)
    conn.row_factory = sqlite3.Row
    filled = 0
    try:
        for ev in conn.execute("SELECT * FROM events").fetchall():
            start = datetime.fromisoformat(ev["starts_at"])
            if not start <= now <= start + timedelta(days=DAYS):
                continue
            blank = conn.execute("SELECT * FROM fights WHERE event_id=? AND result IS NULL", (ev["id"],)).fetchall()
            if not blank:
                continue
            try:
                day = start.date()
                rows = [r for t in titles(ev["promotion"], ev["name"], day) for r in card_rows(t, day)]
                for f in blank:
                    result = find_result(rows, f["red"], f["blue"])
                    if result:
                        filled += conn.execute("UPDATE fights SET result=? WHERE id=? AND result IS NULL",
                                               (result, f["id"])).rowcount
                conn.commit()
            except Exception:
                log.exception("Could not check %s", ev["name"])
    finally:
        conn.close()
    return filled

def start(database):
    def loop():
        while True:
            try:
                check(database)
            except Exception:
                log.exception("Result check failed")
            time.sleep(EVERY)
    threading.Thread(target=loop, daemon=True).start()

if __name__ == "__main__":
    promotion, when, red, blue = sys.argv[1:5]
    day = date.fromisoformat(when)
    rows = [r for t in titles(promotion, f"{red} vs {blue}", day) for r in card_rows(t, day)]
    print(len(rows), "rows;", "result:", find_result(rows, red, blue))
