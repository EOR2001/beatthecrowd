"""Turns pasted JSON into events. Everything is checked before anything is saved."""
import json, re
from datetime import datetime
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Dublin")
EXTRAS = ("red_tape", "blue_tape", "red_country", "blue_country", "red_photo", "blue_photo", "weight")

PROMPT = """Find upcoming fight cards on the official promotion websites and reply with only a JSON list, like this:

[{"promotion": "Oktagon", "name": "Oktagon 101", "starts_at": "2027-01-16T16:00", "watch": "oktagon.tv",
  "url": "https://official-event-page",
  "fights": [{"red": "Full Name", "blue": "Full Name", "section": "main", "weight": "Lightweight",
              "red_country": "", "blue_country": "",
              "red_tape": "record,age,height,reach,stance", "blue_tape": "",
              "red_photo": "", "blue_photo": ""}]}]

Rules:
- starts_at is Irish time.
- section is "main" or "prelim".
- weight is the weight class, like "Welterweight" or "Women's strawweight". For a catchweight, give the limit.
- Never guess. Leave anything you can't confirm as "".
- Photos: only https links from official UFC, ONE or Oktagon pages.

What I want: """

def parse(text):
    """Returns a list of events, or raises ValueError saying what is wrong."""
    text = re.sub(r"^\s*```\w*|```\s*$", "", text.strip())
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise ValueError(f"That isn't valid JSON (line {e.lineno}).")
    data = [data] if isinstance(data, dict) else data
    if not isinstance(data, list) or not data:
        raise ValueError("There are no events in that.")
    events = []
    for n, ev in enumerate(data, 1):
        clean = lambda d, k, size: str(d.get(k) or "").strip()[:size]
        try:
            promotion, name = clean(ev, "promotion", 40), clean(ev, "name", 100)
            start = datetime.fromisoformat(str(ev["starts_at"]))
            start = start if start.tzinfo else start.replace(tzinfo=TZ)
            fights = []
            for f in ev["fights"]:
                fight = {"red": clean(f, "red", 60), "blue": clean(f, "blue", 60),
                         "section": "prelim" if str(f.get("section", "")).lower().startswith("prelim") else "main"}
                if not fight["red"] or not fight["blue"]:
                    raise ValueError
                for k in EXTRAS:
                    fight[k] = clean(f, k, 500 if k.endswith("photo") else 100)
                    if k.endswith("photo") and not fight[k].startswith("https://"):
                        fight[k] = ""
                fights.append(fight)
            if not (promotion and name and fights):
                raise ValueError
        except (KeyError, TypeError, ValueError, AttributeError):
            raise ValueError(f"Event {n} needs a promotion, name, start time and fights with both names.")
        url = clean(ev, "url", 500)
        events.append({"promotion": promotion, "name": name, "start": start, "watch": clean(ev, "watch", 100),
                       "url": url if url.startswith("https://") else "", "fights": fights})
    return events

def fill_blanks(conn, event_id, fights):
    """Fill empty details on fights already saved, matched by both names. Returns how many were filled."""
    count = 0
    for f in fights:
        for k in EXTRAS:
            if f[k]:
                # A tape of only commas and dashes counts as empty
                count += conn.execute(f"UPDATE fights SET {k}=? WHERE event_id=? AND red=? AND blue=? AND trim({k}, ' ,-')=''",
                                      (f[k], event_id, f["red"], f["blue"])).rowcount
    return count

def save(conn, events, add_event):
    """Adds events that aren't there yet. Existing ones only get blank fight details filled in, so picks are safe."""
    added, filled, skipped = [], [], []
    for ev in events:
        old = conn.execute("SELECT id FROM events WHERE lower(promotion)=lower(?) AND lower(name)=lower(?)",
                           (ev["promotion"], ev["name"])).fetchone()
        if old:
            (filled if fill_blanks(conn, old[0], ev["fights"]) else skipped).append(ev["name"])
            continue
        event_id = add_event(ev["promotion"], ev["name"], ev["start"], ev["watch"],
                             [(f["red"], f["blue"], f["section"]) for f in ev["fights"]], ev["url"])
        ids = [r[0] for r in conn.execute("SELECT id FROM fights WHERE event_id=? ORDER BY id", (event_id,))]
        for fight_id, f in zip(ids, ev["fights"]):
            conn.execute(f"UPDATE fights SET {','.join(k + '=?' for k in EXTRAS)} WHERE id=?",
                         (*[f[k] for k in EXTRAS], fight_id))
        added.append(ev["name"])
    return added, filled, skipped
