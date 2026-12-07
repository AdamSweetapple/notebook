#!/usr/bin/env python3
"""Merge Strava, Liftosaur and Calories Club data into Notebook daily notes.

Usage:  python3 notebook_sync.py <notes folder> <input.json> [--today YYYY-MM-DD] [--dry-run]

input.json (each key optional):
  {
    "strava":    [ activity objects from Strava list_activities in metric (SI) units,
                   optionally with "avg_hr" added from get_activity_performance ],
    "liftosaur": [ {"id": ..., "text": "..."} records from Liftosaur get_history ],
    "meals":     [ entries from Calories Club list_entries ],
    "weights":   [ {"date": "YYYY-MM-DD", "kg": 88.4} ]
  }

What it writes, in Journal/YYYY-MM/YYYY-MM-DD.md:
  - one line per workout under "## Training", in the format the app reads
      - run: 7.2 km · 53:59 · HR 162 · Lunch run
      - gym: 24 min · Thu — Lower + Core (Light)
  - kcal and protein (daily totals from Calories Club) and weight in the front matter
  - a "synced:" front matter list of the items already added, so a run is never added twice
    and a line you delete stays deleted
  - the time of each change in _system/mtimes.json, so "recently edited" stays right in the app.

It is safe to run as often as you like. It never creates today's note (the app does that,
so unfinished actions still carry over); today's data is picked up on the next run instead.
"""
import json, os, re, sys
from datetime import datetime, date, timedelta, timezone
try:
    from zoneinfo import ZoneInfo
    TZ = ZoneInfo("Europe/London")
except Exception:  # very old Python: fall back to UTC
    TZ = timezone.utc

DAILY_DIR = "Journal"
CONFIG = "_system/notes-config.json"

KIND = {
    "run": "run", "trailrun": "run", "virtualrun": "run", "treadmill": "run",
    "walk": "walk", "hike": "walk",
    "ride": "bike", "virtualride": "bike", "ebikeride": "bike", "mountainbikeride": "bike", "gravelride": "bike", "velomobile": "bike",
    "swim": "swim",
    "weighttraining": "gym", "workout": "gym", "crossfit": "gym", "hiit": "gym", "pilates": "gym", "yoga": "gym",
}


def fmt_km(km):
    r = round(km * 10) / 10
    return f"{r:.1f}" if r % 1 else str(int(r))


def fmt_clock(secs):
    secs = int(round(secs)); h, m, s = secs // 3600, secs % 3600 // 60, secs % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def fmt_mins(secs):
    m = int(round(secs / 60)); h, mm = divmod(m, 60)
    return f"{h} h {mm} min" if h and mm else f"{h} h" if h else f"{m} min"


def clean(s):
    return re.sub(r"\s+", " ", str(s or "").replace("·", "-").replace("\n", " ")).strip()


def local_day(iso):
    """'2026-12-03T12:05:35Z' / '2026-12-03 12:05:35 +00:00' / local '2026-12-03T12:05:35' -> 'YYYY-MM-DD' in UK time"""
    s = str(iso).strip().replace(" +", "+").replace(" -", "-")
    s = re.sub(r"^(\d{4}-\d\d-\d\d) (\d)", r"\1T\2", s).replace("Z", "+00:00")
    try:
        d = datetime.fromisoformat(s)
    except ValueError:
        return s[:10]
    if d.tzinfo is None:
        return d.date().isoformat()  # already local time
    return d.astimezone(TZ).date().isoformat()


# ---------- turn each source into (day, sync id, kind, line) ----------
def strava_items(acts, gym_days):
    out = []
    for a in acts or []:
        sport = str(a.get("sport_type") or a.get("type") or "").lower()
        kind = KIND.get(sport, "other")
        day = local_day(a.get("start_local") or a.get("start_date_local") or a.get("start_date"))
        if kind == "gym" and day in gym_days:
            continue  # Liftosaur already has this session in more detail
        sm = a.get("summary") or a
        dist = float(sm.get("distance") or 0)  # metres
        secs = float(sm.get("moving_time") or sm.get("elapsed_time") or 0)
        parts = []
        if dist >= 50 and kind in ("run", "walk", "bike", "swim", "other"):
            parts.append(f"{fmt_km(dist / 1000)} km")
            if secs:
                parts.append(fmt_clock(secs))
        elif secs:
            parts.append(fmt_mins(secs))
        hr = a.get("avg_hr") or a.get("average_heartrate") or sm.get("average_heartrate")
        if hr:
            parts.append(f"HR {int(round(float(hr)))}")
        name = clean(a.get("name"))
        if name:
            parts.append(name)
        out.append((day, f"strava:{a.get('id')}", kind, f"- {kind}: {' · '.join(parts)}"))
    return out


def liftosaur_items(recs):
    out = []
    for r in recs or []:
        text = r.get("text") if isinstance(r, dict) else str(r)
        m = re.match(r"^(\d{4}-\d\d-\d\d[ T]\d\d:\d\d(?::\d\d)?(?:\s*(?:Z|[+-]\d\d:?\d\d))?)", text or "")
        if not m:
            continue
        day = local_day(m.group(1))
        dur = re.search(r"duration:\s*(\d+)s", text)
        name = re.search(r'dayName:\s*"([^"]*)"', text)
        ex = re.search(r"exercises:\s*\{([\s\S]*)\}", text)
        n_ex = len([l for l in (ex.group(1).split("\n") if ex else []) if l.strip()])
        parts = []
        if dur:
            parts.append(fmt_mins(int(dur.group(1))))
        note = clean(name.group(1)) if name else "Gym"
        if n_ex:
            note += f" ({n_ex} exercise{'s' if n_ex != 1 else ''})"
        parts.append(note)
        out.append((day, f"liftosaur:{r.get('id') if isinstance(r, dict) else day}", "gym", f"- gym: {' · '.join(parts)}"))
    return out


def meal_totals(entries):
    tot = {}
    for e in entries or []:
        if e.get("template_id") not in (None, "calorie-tracker"):
            continue
        d = e.get("extracted_data") or {}
        day = local_day(e.get("event_datetime"))
        t = tot.setdefault(day, {"kcal": 0.0, "protein": 0.0})
        t["kcal"] += float(d.get("calories") or 0)
        t["protein"] += float(d.get("protein") or 0)
    return {k: {"kcal": int(round(v["kcal"])), "protein": int(round(v["protein"]))} for k, v in tot.items() if v["kcal"] or v["protein"]}


# ---------- note editing (mirrors the app's own helpers) ----------
FM_RE = re.compile(r"^---\n([\s\S]*?)\n---\n?")


def get_fm(text, key):
    m = FM_RE.match(text)
    if not m:
        return None
    for l in m.group(1).split("\n"):
        if l.startswith(key + ":"):
            return l[len(key) + 1:].strip()
    return None


def set_fm(text, key, val):
    line = f"{key}: {val}"
    m = FM_RE.match(text)
    if not m:
        return f"---\n{line}\n---\n" + text
    ls = m.group(1).split("\n")
    i = next((j for j, l in enumerate(ls) if l.startswith(key + ":")), -1)
    if i >= 0:
        ls[i] = line
    else:
        ls.append(line)
    return "---\n" + "\n".join(ls) + "\n---\n" + text[m.end():]


HEAD = lambda name: re.compile(r"^#{1,6}\s+" + re.escape(name) + r"\s*$", re.I)


def ensure_training(text):
    lines = text.split("\n")
    if any(HEAD("Training").match(l) for l in lines):
        return text
    after = next((i for name in ("Journal", "Focus") for i, l in enumerate(lines) if HEAD(name).match(l)), -1)
    if after < 0:
        return text.rstrip() + "\n\n## Training\n"
    end = after + 1
    while end < len(lines) and not re.match(r"^#{1,6}\s", lines[end]):
        end += 1
    ins = end
    while ins > after + 1 and not lines[ins - 1].strip():
        ins -= 1
    lines[ins:ins] = ["", "## Training"]
    return "\n".join(lines)


def insert_under(text, heading, line):
    lines = text.split("\n")
    hi = next(i for i, l in enumerate(lines) if HEAD(heading).match(l))
    end = hi + 1
    while end < len(lines) and not re.match(r"^#{1,6}\s", lines[end]):
        end += 1
    ins = end
    while ins > hi + 1 and not lines[ins - 1].strip():
        ins -= 1
    lines.insert(ins, line)
    # keep a blank line before the next heading
    if ins + 1 < len(lines) and re.match(r"^#{1,6}\s", lines[ins + 1]):
        lines.insert(ins + 1, "")
    return "\n".join(lines)


LONG = lambda d: f"{d.strftime('%A')} {d.day} {d.strftime('%B')} {d.year}"


def new_daily(day):
    d = date.fromisoformat(day)
    return f"---\ntype: daily\ndate: {day}\n---\n# {LONG(d)}\n\n## Training\n"


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    flags = sys.argv[1:]
    if len(args) < 2:
        print(__doc__); sys.exit(2)
    root, src = args[0], args[1]
    today = date.today().isoformat() if TZ is timezone.utc else datetime.now(TZ).date().isoformat()
    if "--today" in flags:
        today = flags[flags.index("--today") + 1]
    dry = "--dry-run" in flags

    daily_dir = DAILY_DIR
    try:
        with open(os.path.join(root, CONFIG), encoding="utf-8") as f:
            daily_dir = (json.load(f).get("folders") or {}).get("daily") or DAILY_DIR
    except Exception:
        pass

    with open(src, encoding="utf-8") as f:
        data = json.load(f)

    lift = liftosaur_items(data.get("liftosaur"))
    gym_days = {d for d, *_ in lift}
    items = lift + strava_items(data.get("strava"), gym_days)
    meals = meal_totals(data.get("meals"))
    weights = {w["date"]: float(w["kg"]) for w in data.get("weights") or [] if w.get("date") and w.get("kg")}

    days = sorted({d for d, *_ in items} | set(meals) | set(weights))
    report = {"added": [], "updated_days": [], "waiting_for_today": [], "skipped_future": []}
    for day in days:
        if day > today:
            report["skipped_future"].append(day); continue
        path = os.path.join(root, daily_dir, day[:7], f"{day}.md")
        exists = os.path.exists(path)
        if not exists and day == today:
            report["waiting_for_today"].append(day); continue
        text = open(path, encoding="utf-8").read().replace("\r\n", "\n") if exists else new_daily(day)
        before = text
        synced = [s for s in (get_fm(text, "synced") or "").strip('"').split(",") if s]
        for d, sid, kind, line in sorted((i for i in items if i[0] == day), key=lambda i: i[1]):
            if sid in synced:
                continue
            text = insert_under(ensure_training(text), "Training", line)
            synced.append(sid)
            report["added"].append(f"{day} {line[2:]}")
        if synced:
            text = set_fm(text, "synced", json.dumps(",".join(synced)))
        if day in meals:
            text = set_fm(set_fm(text, "kcal", meals[day]["kcal"]), "protein", meals[day]["protein"])
        if day in weights:
            text = set_fm(text, "weight", fmt_km(weights[day]))
        if text != before:
            report["updated_days"].append(day)
            if not dry:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w", encoding="utf-8", newline="\n") as f:
                    f.write(text)
    # keep "recently edited" right in the app: it reads file times from _system/mtimes.json
    if report["updated_days"] and not dry:
        idx_path = os.path.join(root, "_system", "mtimes.json")
        try:
            with open(idx_path, encoding="utf-8") as f:
                idx = json.load(f)
        except Exception:
            idx = {}
        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        for day in report["updated_days"]:
            idx[f"{daily_dir}/{day[:7]}/{day}.md"] = now_ms
        os.makedirs(os.path.dirname(idx_path), exist_ok=True)
        with open(idx_path, "w", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(dict(sorted(idx.items())), indent=1, ensure_ascii=False) + "\n")
    report["meals"] = {d: meals[d] for d in sorted(meals)}
    print(json.dumps(report, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
