"""Turns pasted JSON into events. Everything is checked before anything is saved."""
import json, re
from datetime import datetime, timezone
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
            update, fights = ev.get("update") is True, []
            remove = [(clean(f, "red", 60), clean(f, "blue", 60)) for f in ev.get("remove", [])] if update else []
            for f in ev.get("fights", []) if remove else ev["fights"]:
                fight = {"red": clean(f, "red", 60), "blue": clean(f, "blue", 60),
                         "section": "prelim" if str(f.get("section", "")).lower().startswith("prelim") else "main"}
                if not fight["red"] or not fight["blue"]:
                    raise ValueError
                for k in EXTRAS:
                    fight[k] = clean(f, k, 500 if k.endswith("photo") else 100)
                    if k.endswith("photo") and not fight[k].startswith("https://"):
                        fight[k] = ""
                fights.append(fight)
            if not (promotion and name and (fights or remove)):
                raise ValueError
        except (KeyError, TypeError, ValueError, AttributeError):
            raise ValueError(f"Event {n} needs a promotion, name, start time and fights with both names.")
        url = clean(ev, "url", 500)
        events.append({"promotion": promotion, "name": name, "start": start, "watch": clean(ev, "watch", 100),
                       "url": url if url.startswith("https://") else "", "fights": fights, "update": update, "remove": remove})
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

def update_card(conn, event_id, ev):
    """Apply a card change marked "update": listed fights are removed, new ones added, and the start time and
    any watch text replaced. Fights the change doesn't mention keep their picks. Returns whether anything changed."""
    count, gone = 0, {}
    for names in ev["remove"]:
        for (fight_id,) in conn.execute("SELECT id FROM fights WHERE event_id=? AND red=? AND blue=?", (event_id, *names)).fetchall():
            conn.execute("DELETE FROM picks WHERE fight_id=?", (fight_id,))
            count += conn.execute("DELETE FROM fights WHERE id=?", (fight_id,)).rowcount
            gone[fight_id] = names
    booked = {n for r in conn.execute("SELECT red, blue FROM fights WHERE event_id=?", (event_id,)) for n in r}
    for f in ev["fights"]:
        if not booked & {f["red"], f["blue"]}:
            # A replacement opponent takes the old fight's place on the card. Others go last
            place = next((i for i, names in gone.items() if {f["red"], f["blue"]} & set(names)), None)
            gone.pop(place, None)
            count += conn.execute("INSERT INTO fights(id,event_id,red,blue,section) VALUES(?,?,?,?,?)",
                                  (place, event_id, f["red"], f["blue"], f["section"])).rowcount
    if not conn.execute("SELECT 1 FROM fights WHERE event_id=?", (event_id,)).fetchone():
        return conn.execute("DELETE FROM events WHERE id=?", (event_id,)).rowcount  # every fight was called off
    start = ev["start"].astimezone(timezone.utc).isoformat()
    count += conn.execute("UPDATE events SET starts_at=? WHERE id=? AND starts_at<>?", (start, event_id, start)).rowcount
    if ev["watch"]:
        count += conn.execute("UPDATE events SET watch=? WHERE id=? AND watch<>?", (ev["watch"], event_id, ev["watch"])).rowcount
    return count + fill_blanks(conn, event_id, ev["fights"])

def save(conn, events, add_event):
    """Adds events that aren't there yet. Existing ones only get blank fight details filled in, so picks are safe,
    unless the event says "update": true and hasn't started."""
    added, filled, skipped = [], [], []
    for ev in events:
        old = conn.execute("SELECT id, starts_at FROM events WHERE lower(promotion)=lower(?) AND lower(name)=lower(?)",
                           (ev["promotion"], ev["name"])).fetchone()
        if old:
            started = datetime.now(timezone.utc) >= datetime.fromisoformat(old[1])
            change = update_card(conn, old[0], ev) if ev["update"] and not started else fill_blanks(conn, old[0], ev["fights"])
            (filled if change else skipped).append(ev["name"])
            continue
        if not ev["fights"]:  # a removal for an event that isn't there
            skipped.append(ev["name"])
            continue
        event_id = add_event(ev["promotion"], ev["name"], ev["start"], ev["watch"],
                             [(f["red"], f["blue"], f["section"]) for f in ev["fights"]], ev["url"])
        ids = [r[0] for r in conn.execute("SELECT id FROM fights WHERE event_id=? ORDER BY id", (event_id,))]
        for fight_id, f in zip(ids, ev["fights"]):
            conn.execute(f"UPDATE fights SET {','.join(k + '=?' for k in EXTRAS)} WHERE id=?",
                         (*[f[k] for k in EXTRAS], fight_id))
        added.append(ev["name"])
    return added, filled, skipped
