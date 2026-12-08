#!/usr/bin/env python3
"""Merge Strava, Liftosaur and Calories Club data into Notebook daily notes.

Usage:  python3 notebook_sync.py <notes folder> <input.json> [--today YYYY-MM-DD] [--dry-run]

input.json (each key optional):
  {
    "strava":    [ activity objects from Strava list_activities in metric (SI) units,
                   optionally with "avg_hr" added from get_activity_performance, and for runs
                   "performance": the whole get_activity_performance result and
                   "streams": get_activity_streams (time, distance, heart_rate, altitude) ],
    "liftosaur": [ {"id": ..., "text": "..."} records from Liftosaur get_history ],
    "meals":     [ entries from Calories Club list_entries ],
    "meals_since": "YYYY-MM-DD"  first day the meals list fully covers: those days are rebuilt,
                   so a meal deleted in Calories Club goes from the Notebook too,
    "nutrition_targets": { the "targets" object from Calories Club get_day_summary },
    "weights":   [ {"date": "YYYY-MM-DD", "kg": 88.4} ],
    "hr_zones":  [ the heart_rate_zones list from Strava get_athlete_zones ],
    "best_efforts": [ the "efforts" list from Strava get_athlete_best_efforts ]
  }

What it writes, in Journal/YYYY-MM/YYYY-MM-DD.md:
  - one line per workout under "## Training", in the format the app reads
      - run: 7.2 km · 53:59 · HR 162 · Lunch run
      - gym: 24 min · Thu — Lower + Core (Light)
  - kcal and protein (daily totals from Calories Club) and weight in the front matter
  - every meal with its calories and macros in _system/nutrition.json, which the app's
    Training > Nutrition tab reads (with Calories Club's daily targets)
  - a "synced:" front matter list of the items already added, so a run is never added twice
    and a line you delete stays deleted
  - the time of each change in _system/mtimes.json, so "recently edited" stays right in the app
  - detail the journal line has no room for in _system/training-data.json, which the app's
    Training > Progress tab reads: per run the splits, HR zones, best efforts, elevation and
    relative effort; per gym session each lift's sets, top weight and volume; your all-time
    bests, HR zones and weigh-ins. Entries are merged, so older detail is kept.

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
        perf = a.get("performance") or {}
        hr = a.get("avg_hr") or a.get("average_heartrate") or sm.get("average_heartrate") or (perf.get("average_heartrate") if perf.get("has_heartrate") else None)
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
        text = re.sub(r"^(\s*//[^\n]*\n)+", "", text or "")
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


def local_hm(iso):
    s = str(iso).strip().replace(" +", "+").replace(" -", "-")
    s = re.sub(r"^(\d{4}-\d\d-\d\d) (\d)", r"\1T\2", s).replace("Z", "+00:00")
    try:
        d = datetime.fromisoformat(s)
    except ValueError:
        return ""
    if d.tzinfo is not None:
        d = d.astimezone(TZ)
    return d.strftime("%H:%M")


def num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return 0
    return int(f) if f == int(f) else round(f, 1)


NUTRITION = "_system/nutrition.json"


def update_nutrition(root, data, dry):
    """Meals with their macros, one list per day, in _system/nutrition.json."""
    path = os.path.join(root, NUTRITION)
    try:
        with open(path, encoding="utf-8") as f:
            cur = json.load(f)
    except Exception:
        cur = {}
    before = json.dumps(cur, sort_keys=True)
    days = cur.setdefault("days", {})
    t = data.get("nutrition_targets") or {}
    if any(t.get(k) for k in ("calories", "protein", "fat", "carbs")):
        cur["targets"] = {"kcal": num(t.get("calories")), "protein": num(t.get("protein")), "fat": num(t.get("fat")), "carbs": num(t.get("carbs")), "source": "Calories Club"}
    entries = [e for e in data.get("meals") or [] if e.get("template_id") in (None, "calorie-tracker") and e.get("event_datetime")]
    since = str(data.get("meals_since") or "")[:10]
    if since and "meals" in data:
        for d in [d for d in days if d >= since]:
            days.pop(d)
    for e in entries:
        x = e.get("extracted_data") or {}
        day = local_day(e["event_datetime"])
        meal = {"id": str(e.get("id") or ""), "time": local_hm(e["event_datetime"]), "type": str(x.get("meal_type") or ""),
                "title": str(e.get("title") or x.get("food_item") or "Meal").strip(), "kcal": num(x.get("calories")),
                "protein": num(x.get("protein")), "fat": num(x.get("fat")), "carbs": num(x.get("carbs"))}
        if x.get("portion_size"):
            meal["portion"] = str(x["portion_size"])
        if x.get("food_item") and x.get("food_item") != meal["title"]:
            meal["food"] = str(x["food_item"])
        dd = days.setdefault(day, {"meals": []})
        dd["meals"] = [m for m in dd["meals"] if not meal["id"] or m.get("id") != meal["id"]] + [meal]
    for d, dd in days.items():
        dd["meals"].sort(key=lambda m: (m.get("time") or "", m.get("title") or ""))
        for k in ("kcal", "protein", "fat", "carbs"):
            dd[k] = num(sum(float(m.get(k) or 0) for m in dd["meals"]))
    cur["days"] = dict(sorted((d, v) for d, v in days.items() if v.get("meals")))
    if json.dumps(cur, sort_keys=True) == before:
        return False
    if not dry:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(cur, indent=1, ensure_ascii=False) + "\n")
    return True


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


# ---------- detail for _system/training-data.json ----------
DATA = "_system/training-data.json"
BEST_KEYS = {"Fastest400": "400m", "FastestHalfMile": "half mile", "Fastest1k": "1k", "FastestMile": "mile", "Fastest2Mile": "2 mile",
             "Fastest5k": "5k", "Fastest10k": "10k", "Fastest15k": "15k", "Fastest10Mile": "10 mile", "Fastest20k": "20k",
             "FastestHalfMarathon": "half", "Fastest30k": "30k", "FastestMarathon": "marathon"}


def zone_of(hr, zones):
    for i, z in enumerate(zones):
        if z.get("max") is None or hr <= z["max"]:
            return i
    return len(zones) - 1


def stream_detail(st, zones, moving=0):
    """splits per km ([moving secs, avg HR, elevation change], the last one also with its km if short)
    and seconds in each HR zone, from up-to-second streams. Stops (under 0.6 m/s) are left out."""
    t, d = st.get("time") or [], st.get("distance") or []
    hr, alt = st.get("heart_rate") or [], st.get("altitude") or []
    n = min(len(t), len(d))
    if n < 3 or not d[n - 1]:
        return {}
    mt = [0.0]  # moving time at each sample
    for i in range(1, n):
        dt, dd = t[i] - t[i - 1], d[i] - d[i - 1]
        mt.append(mt[-1] + (dt if dt > 0 and dd / dt >= 0.6 else 0))

    def at(arr, x):  # value of arr where distance == x (linear)
        for i in range(1, n):
            if d[i] >= x:
                f = (x - d[i - 1]) / ((d[i] - d[i - 1]) or 1)
                return arr[i - 1] + f * (arr[i] - arr[i - 1])
        return arr[n - 1]

    splits, k, total = [], 1000.0, d[n - 1]
    prev = 0.0
    while prev < total - 1:
        end = min(k, total)
        if end - prev < 150 and splits:
            break
        secs = at(mt, end) - at(mt, prev)
        hs = [hr[i] for i in range(min(n, len(hr))) if prev <= d[i] <= end and hr[i]]
        sp = [int(round(secs)), int(round(sum(hs) / len(hs))) if hs else None]
        sp.append(int(round(at(alt, end) - at(alt, prev))) if len(alt) >= n else None)
        if end < k:
            sp.append(round((end - prev) / 1000, 2))
        splits.append(sp)
        prev, k = end, k + 1000
    tot = sum(sp[0] for sp in splits)
    if moving and tot and abs(moving - tot) > 3:  # coarse streams: make the splits add up to Strava's moving time
        for sp in splits:
            sp[0] = int(round(sp[0] * moving / tot))
    out = {"splits": splits}
    if zones and len(hr) >= n:
        z = [0] * len(zones)
        for i in range(1, n):
            dt, dd = t[i] - t[i - 1], d[i] - d[i - 1]
            if dt > 0 and dd / dt >= 0.6 and hr[i - 1]:
                z[zone_of(hr[i - 1], zones)] += dt
        if sum(z):
            out["zones"] = [int(x) for x in z]
    return out


def run_detail(a, zones):
    sm = a.get("summary") or a
    perf = a.get("performance") or {}
    r = {"date": local_day(a.get("start_local") or a.get("start_date_local") or a.get("start_date")),
         "name": clean(a.get("name")), "sport": a.get("sport_type") or a.get("type") or "",
         "km": round(float(sm.get("distance") or 0) / 1000, 2), "secs": int(sm.get("moving_time") or 0)}
    for key, src in (("elapsed", "elapsed_time"), ("elev", "elevation_gain"), ("effort", "relative_effort"), ("cal", "total_calories"), ("cad", "avg_cadence")):
        if sm.get(src) is not None:
            r[key] = round(float(sm[src])) if key != "cad" else round(float(sm[src]))
    if a.get("description"):
        r["desc"] = clean(a["description"])[:400]
    if (a.get("weather") or {}).get("temperature") is not None:
        r["temp"] = round(float(a["weather"]["temperature"]))
    hr = a.get("avg_hr") or (perf.get("average_heartrate") if perf.get("has_heartrate") else None)
    if hr:
        r["hr"] = int(round(float(hr)))
        if a.get("hr_est"):
            r["hr_est"] = True  # averaged from a coarse heart-rate stream, not Strava's own figure
    if perf.get("has_heartrate") and perf.get("max_heartrate"):
        r["maxhr"] = int(perf["max_heartrate"])
    best = {BEST_KEYS[b.get("type_value") or b.get("name")]: int(b["value"]) for b in perf.get("best_efforts") or []
            if (b.get("type_value") or b.get("name")) in BEST_KEYS and b.get("value")}
    if best:
        r["best"] = best
    if a.get("streams"):
        r.update(stream_detail(a["streams"], zones, r["secs"]))
    return r


SET_RE = re.compile(r"(\d+)x(\d+)(?:\|(\d+))?(?:\s+([\d.]+)\s*(kg|lb))?")


def gym_detail(r):
    text = r.get("text") if isinstance(r, dict) else str(r)
    text = re.sub(r"^(\s*//[^\n]*\n)+", "", text or "")
    m = re.match(r"^(\d{4}-\d\d-\d\d[ T]\d\d:\d\d(?::\d\d)?(?:\s*(?:Z|[+-]\d\d:?\d\d))?)", text)
    if not m:
        return None
    name = re.search(r'dayName:\s*"([^"]*)"', text)
    dur = re.search(r"duration:\s*(\d+)s", text)
    ex = re.search(r"exercises:\s*\{([\s\S]*)\}", text)
    lifts = []
    for line in (ex.group(1).split("\n") if ex else []):
        parts = [p.strip() for p in line.split(" / ")]
        if not parts[0]:
            continue
        work = parts[1] if len(parts) > 1 and not re.match(r"^(warmup|target):", parts[1]) else ""
        sets, reps, top, vol, e1 = 0, 0, 0.0, 0.0, 0.0
        for g in SET_RE.finditer(work):
            n, rp = int(g.group(1)), int(g.group(2)) + int(g.group(3) or 0)
            kg = float(g.group(4) or 0) * (0.4536 if g.group(5) == "lb" else 1)
            sets += n; reps += n * rp; vol += n * rp * kg; top = max(top, kg)
            one = int(g.group(2))
            if kg and one <= 12:
                e1 = max(e1, kg * (1 + one / 30))
        lift = {"name": parts[0], "sets": sets, "reps": reps}
        if top:
            lift.update(top=round(top, 1), vol=int(round(vol)), e1rm=round(e1, 1))
        lifts.append(lift)
    return {"date": local_day(m.group(1)), "name": clean(name.group(1)) if name else "Gym",
            "mins": int(round(int(dur.group(1)) / 60)) if dur else 0, "lifts": lifts}


def dump_data(cur):
    """one entry per line, so git diffs stay readable"""
    j = lambda v: json.dumps(v, ensure_ascii=False, separators=(",", ":"))
    out = []
    for k, v in cur.items():
        if isinstance(v, dict) and k in ("runs", "gym", "weights", "bests", "bests_by_year"):
            inner = ",\n".join(f"  {j(kk)}:{j(vv)}" for kk, vv in v.items())
            out.append(f"{j(k)}:{{\n{inner}\n}}" if v else f"{j(k)}:{{}}")
        else:
            out.append(f"{j(k)}:{j(v)}")
    return "{\n" + ",\n".join(out) + "\n}\n"


def update_data(root, data, dry):
    path = os.path.join(root, DATA)
    try:
        with open(path, encoding="utf-8") as f:
            cur = json.load(f)
    except Exception:
        cur = {}
    before = json.dumps(cur, sort_keys=True)
    cur.setdefault("runs", {}); cur.setdefault("gym", {}); cur.setdefault("weights", {})
    if data.get("hr_zones"):
        cur["hr_zones"] = [{k: z[k] for k in ("min", "max") if z.get(k) is not None} for z in data["hr_zones"]]
    zones = cur.get("hr_zones") or []
    for a in data.get("strava") or []:
        sport = str(a.get("sport_type") or a.get("type") or "").lower()
        if KIND.get(sport) != "run" or not a.get("id"):
            continue
        new = run_detail(a, zones)
        old = cur["runs"].get(str(a["id"]), {})
        old.update({k: v for k, v in new.items() if v not in (None, "", [], {})})  # never lose detail fetched earlier
        if new.get("hr") and not new.get("hr_est"):
            old.pop("hr_est", None)
        cur["runs"][str(a["id"])] = old
    for r in data.get("liftosaur") or []:
        g = gym_detail(r)
        if g and isinstance(r, dict) and r.get("id"):
            cur["gym"][str(r["id"])] = g
    for w in data.get("weights") or []:
        if w.get("date") and w.get("kg"):
            cur["weights"][w["date"]] = round(float(w["kg"]), 1)
    if data.get("best_efforts"):
        bests = cur.get("bests") or {}
        for e in data["best_efforts"]:
            key = BEST_KEYS.get(e.get("best_effort_type"))
            if not key or not e.get("value") or e.get("sport", "Run") != "Run":
                continue
            row = {"secs": int(e["value"]), "date": e.get("date"), "id": str(e.get("activity_id") or "")}
            if key not in bests or row["secs"] <= bests[key]["secs"]:
                bests[key] = row
            if e.get("year"):  # bests per calendar year, for the progression
                yr = cur.setdefault("bests_by_year", {}).setdefault(str(e["year"]), {})
                if key not in yr or row["secs"] <= yr[key]["secs"]:
                    yr[key] = row
        cur["bests"] = bests
    for k in ("runs", "gym", "weights"):
        cur[k] = dict(sorted(cur[k].items(), key=lambda kv: (kv[1].get("date", "") if isinstance(kv[1], dict) else kv[0], kv[0])))
    changed = json.dumps(cur, sort_keys=True) != before
    if changed and not dry:
        cur["updated"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(dump_data(cur))
    return changed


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
    report["detail_updated"] = update_data(root, data, dry)
    if report["detail_updated"] and not dry:
        idx_path = os.path.join(root, "_system", "mtimes.json")
        try:
            with open(idx_path, encoding="utf-8") as f:
                idx = json.load(f)
        except Exception:
            idx = {}
        idx[DATA] = int(datetime.now(timezone.utc).timestamp() * 1000)
        with open(idx_path, "w", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(dict(sorted(idx.items())), indent=1, ensure_ascii=False) + "\n")
    report["nutrition_updated"] = update_nutrition(root, data, dry)
    if report["nutrition_updated"] and not dry:
        idx_path = os.path.join(root, "_system", "mtimes.json")
        try:
            with open(idx_path, encoding="utf-8") as f:
                idx = json.load(f)
        except Exception:
            idx = {}
        idx[NUTRITION] = int(datetime.now(timezone.utc).timestamp() * 1000)
        with open(idx_path, "w", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(dict(sorted(idx.items())), indent=1, ensure_ascii=False) + "\n")
    report["meals"] = {d: meals[d] for d in sorted(meals)}
    print(json.dumps(report, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
