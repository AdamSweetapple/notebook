#!/usr/bin/env python3
"""Morning and evening briefs from a Notebook notes folder, short enough for a phone notification.

Usage:  python3 notebook_brief.py <notes folder> morning|evening [--now "YYYY-MM-DD HH:MM"] [--save]

--save also writes the brief to _system/brief.json, which n8n sends to the ntfy app.

The morning brief is meant to run twice, early (around 05:00) and later (around 07:00).
It prints SKIP when the other run is the right one: the early run speaks only on days you
have to leave before about 07:15, the later run on every other day. The evening brief always speaks.
"""
import json, os, re, sys
from datetime import date, datetime, timedelta
try:
    from zoneinfo import ZoneInfo
    TZ = ZoneInfo("Europe/London")
except Exception:
    TZ = None

TASK_RE = re.compile(r"^(\s*)[-*+] \[( |x|X|/)\] (.*)$")
DUE_RE = re.compile(r"📅\s*(\d{4}-\d\d-\d\d)")
AT_RE = re.compile(r"⏰\s*(\d{1,2}:\d\d)")
TRAIN_RE = re.compile(r"(^|\s)#(run|gym|strength|training|workout|walk|bike|swim)(?![\w-])", re.I)
SESSION_RE = re.compile(r"^\s*[-*+]\s+(run|gym|strength|walk|bike|swim|other)\b", re.I)
DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def clean(raw):
    s = re.sub(r"\[\[([^\]|]+)(\|[^\]]*)?\]\]", r"\1", raw)
    s = re.sub(r"(📅|🛫|⏳|✅|➕)\s*\d{4}-\d\d-\d\d", "", s)
    s = re.sub(r"⏰\s*[\d:\-–]+", "", s)
    s = re.sub(r"🔁\s*every\s+(\d+\s+)?\w+", "", s, flags=re.I)
    s = re.sub(r"[🔺⏫🔼🔽⏬]\uFE0F?", "", s)
    s = re.sub(r"(^|\s)#[\w/-]+", r"\1", s)
    s = re.sub(r"(^|\s)@\w+", r"\1", s)
    return re.sub(r"\s{2,}", " ", s).strip()


def front(text):
    m = re.match(r"^---\n([\s\S]*?)\n---\n?", text)
    out = {}
    if m:
        for l in m.group(1).split("\n"):
            if ":" in l:
                k, v = l.split(":", 1)
                out[k.strip()] = v.strip().strip('"')
    return out


# ---------- shifts (mirrors the app's Work and leave) ----------
def parse_shift(v):
    m = re.match(r"^(\d{1,2})[:.]?(\d\d)\s*[-–]\s*(\d{1,2})[:.]?(\d\d)$", str(v or "").strip())
    if not m:
        return None
    a = int(m.group(1)) * 60 + int(m.group(2)); b0 = int(m.group(3)) * 60 + int(m.group(4))
    if a >= 1440 or b0 > 1440:
        return None
    return {"a": a, "b": b0 + 1440 if b0 <= a else b0, "text": f"{int(m.group(1)):02d}:{m.group(2)}–{int(m.group(3)):02d}:{m.group(4)}"}


def day_work(sh, d):
    k = d.isoformat(); o = (sh.get("overrides") or {}).get(k)
    if o:
        if o.get("type") == "shift":
            p = parse_shift(o.get("times"))
            return dict(p, kind="shift") if p else None
        return {"kind": o.get("type"), "text": {"leave": "Annual leave", "off": "Day off", "sick": "Off sick"}.get(o.get("type"), "Day off")}
    cyc = sh.get("cycle") or []; anchor = sh.get("anchor")
    if not cyc or not anchor or not any(cyc):
        return None
    i = (d - date.fromisoformat(anchor)).days % len(cyc)
    p = parse_shift(cyc[i])
    return dict(p, kind="shift") if p else None


def hm(m):
    m = int(m) % 1440
    return f"{m // 60:02d}:{m % 60:02d}"


def nice(d, today):
    if d == today:
        return "today"
    if d == today + timedelta(days=1):
        return "tomorrow"
    return f"{DAYS[d.weekday()]} {d.day} {MONTHS[d.month - 1]}"


def load(root):
    cfg = {}
    try:
        cfg = json.load(open(os.path.join(root, "_system", "notes-config.json"), encoding="utf-8"))
    except Exception:
        pass
    folders = {"daily": "Journal", "archive": "4 Archive", "inbox": "0 Inbox", **(cfg.get("folders") or {})}
    notes = []
    for dp, dn, fn in os.walk(root):
        rel = os.path.relpath(dp, root).replace("\\", "/")
        dn[:] = [d for d in dn if not d.startswith(".")]
        if rel.startswith("_system") or rel.startswith(folders["archive"]) or "/." in "/" + rel:
            continue
        for f in fn:
            if f.endswith(".md"):
                p = os.path.join(dp, f)
                try:
                    notes.append(((rel + "/" + f).lstrip("./"), open(p, encoding="utf-8").read().replace("\r\n", "\n")))
                except Exception:
                    pass
    return cfg, folders, notes


def tasks_of(notes):
    out = []
    for path, text in notes:
        for line in text.split("\n"):
            m = TASK_RE.match(line)
            if not m:
                continue
            raw = m.group(3); due = DUE_RE.search(raw); at = AT_RE.search(raw)
            out.append({"path": path, "raw": raw, "done": m.group(2) in "xX", "due": due.group(1) if due else "", "at": at.group(1) if at else "",
                        "text": clean(raw), "frog": bool(re.search(r"(^|\s)#frog(?![\w-])", raw, re.I)), "train": bool(TRAIN_RE.search(raw)),
                        "someday": bool(re.search(r"(^|\s)#someday(?![\w-])", raw, re.I)), "high": bool(re.search(r"[🔺⏫]", raw))})
    return out


def daily(notes, folders, d):
    p = f"{folders['daily']}/{d.isoformat()[:7]}/{d.isoformat()}.md"
    return next((t for n, t in notes if n == p), None)


def habit_done(h, d, notes, folders, cfg):
    t = daily(notes, folders, d); fm = front(t) if t else {}
    tr = cfg.get("training") or {}
    if h.get("auto") == "training":
        return bool(t) and any(SESSION_RE.match(l) for l in section(t, "Training"))
    if h.get("auto") == "protein":
        try: return float(fm.get("protein", 0)) >= float(tr.get("protein") or 1e9)
        except ValueError: return False
    if h.get("auto") == "kcal":
        try: return 0 < float(fm.get("kcal", 0)) <= float(tr.get("kcal") or 0)
        except ValueError: return False
    return h.get("id") in [x.strip() for x in fm.get("habits", "").split(",")]


def section(text, heading):
    ls = text.split("\n"); out = []; on = False
    for l in ls:
        if re.match(r"^#{1,6}\s", l):
            on = bool(re.match(r"^#{1,6}\s+" + re.escape(heading) + r"\s*$", l, re.I)); continue
        if on:
            out.append(l)
    return out


def habits_left(cfg, notes, folders, d):
    left = []
    for h in cfg.get("habits") or []:
        days = h.get("days")
        js_day = (d.weekday() + 1) % 7  # the app counts Sunday as 0
        if days and js_day not in days:
            continue
        if h.get("created") and d.isoformat() < h["created"]:
            continue
        if not habit_done(h, d, notes, folders, cfg):
            left.append(h.get("name", "habit"))
    return left


def countdown(cfg, today):
    items = [(c["date"], c["name"]) for c in cfg.get("countdowns") or [] if c.get("date", "") >= today.isoformat()]
    tr = cfg.get("training") or {}
    if re.match(r"^\d{4}-\d\d-\d\d$", tr.get("raceDate") or "") and tr["raceDate"] >= today.isoformat():
        items.append((tr["raceDate"], tr.get("race") or "Race day"))
    if not items:
        return ""
    d, name = sorted(items)[0]
    n = (date.fromisoformat(d) - today).days
    return f"{name} in {n} day{'s' if n != 1 else ''}." if n else f"{name} is today!"


def food_line(root, cfg, day):
    """'Food: 1,820 of 2,507 kcal, protein 195/126 g.' from _system/nutrition.json (Calories Club meals)"""
    try:
        nu = json.load(open(os.path.join(root, "_system", "nutrition.json"), encoding="utf-8"))
    except Exception:
        return ""
    d = (nu.get("days") or {}).get(day)
    if not d or not d.get("meals"):
        return "Food: nothing logged in Calories Club today."
    tr, cc = cfg.get("training") or {}, nu.get("targets") or {}
    def tgt(k):
        try:
            v = float(tr.get(k) or 0)
        except ValueError:
            v = 0
        return v or float(cc.get(k) or 0)
    kt, pt = tgt("kcal"), tgt("protein")
    k, p = round(float(d.get("kcal") or 0)), round(float(d.get("protein") or 0))
    line = f"Food: {k:,}" + (f" of {round(kt):,} kcal" if kt else " kcal") + f", protein {p}" + (f"/{round(pt)} g" if pt else " g")
    if pt and p < pt:
        line += f" ({round(pt - p)} g short)"
    return line + "."


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if len(args) < 2:
        print(__doc__); sys.exit(2)
    root, kind = args[0], args[1]
    now = datetime.now(TZ) if TZ else datetime.now()
    if "--now" in sys.argv:
        now = datetime.strptime(sys.argv[sys.argv.index("--now") + 1], "%Y-%m-%d %H:%M")
    today = now.date(); tk = today.isoformat()
    cfg, folders, notes = load(root)
    sh = cfg.get("shifts") or {}; commute = int(sh.get("commute") or 0)
    tasks = [t for t in tasks_of(notes) if not t["someday"]]
    open_ = [t for t in tasks if not t["done"]]
    w = day_work(sh, today); prev = day_work(sh, today - timedelta(days=1))
    out = []

    def work_line(d, w, prev_w=None):
        if w and w["kind"] == "shift":
            leave = hm(w["a"] - commute) if commute else ""
            return f"Shift {w['text']}" + (f", leave by {leave}" if leave else "")
        if w:
            return w["text"]
        return "Day off"

    if kind == "morning":
        early = bool(w and w["kind"] == "shift" and w["a"] - commute < 7 * 60 + 15)
        slot_early = now.hour < 6
        if early != slot_early:
            print("SKIP"); return
        head = f"{DAYS[today.weekday()]} {today.day} {MONTHS[today.month - 1]}: {work_line(today, w)}."
        if prev and prev["kind"] == "shift" and prev["b"] > 1440:
            head += f" (Home from last night's shift about {hm(prev['b'] - 1440 + commute)}.)"
        out.append(head)
        frog = next((t for t in open_ if t["frog"]), None)
        if frog:
            out.append(f"Hard thing first: {frog['text']}.")
        else:
            cand = sorted([t for t in open_ if t["due"] and t["due"] <= tk and not t["train"]], key=lambda t: (not t["high"], t["due"]))
            if cand:
                out.append(f"No hard thing picked. Maybe: {cand[0]['text']}.")
        sess = [t for t in open_ if t["train"] and t["due"] == tk]
        if sess:
            out.append("Training: " + ", ".join(t["text"] for t in sess) + ".")
        due = [t for t in open_ if t["due"] == tk and not t["train"] and not t["frog"]]
        over = [t for t in open_ if t["due"] and t["due"] < tk and not t["train"]]
        timed = sorted([t for t in due if t["at"]], key=lambda t: t["at"])
        if due or over:
            bits = []
            if timed:
                bits.append(", ".join(f"{t['at']} {t['text']}" for t in timed[:3]))
            rest = [t for t in due if not t["at"]]
            if rest:
                bits.append(f"{len(rest)} more due today" if timed else f"Due today: {', '.join(t['text'] for t in rest[:3])}" + (f" and {len(rest) - 3} more" if len(rest) > 3 else ""))
            if over:
                bits.append(f"{len(over)} overdue")
            out.append("; ".join(bits) + ".")
        hl = habits_left(cfg, notes, folders, today)
        if hl:
            out.append("Habits: " + ", ".join(hl) + ".")
        cd = countdown(cfg, today)
        if cd:
            out.append(cd)

    elif kind == "evening":
        t = daily(notes, folders, today) or ""
        done_today = [x for x in tasks if x["done"] and f"✅ {tk}" in x["raw"]]
        focus = [l for l in section(t, "Focus") if TASK_RE.match(l) and clean(TASK_RE.match(l).group(3))]
        focus_left = [clean(TASK_RE.match(l).group(3)) for l in focus if TASK_RE.match(l).group(2) not in "xX"]
        line = f"Today: {len(done_today)} action{'s' if len(done_today) != 1 else ''} done"
        if focus:
            line += f", focus {len(focus) - len(focus_left)}/{len(focus)}"
        out.append(line + ".")
        if focus_left:
            out.append("Still open: " + ", ".join(focus_left[:3]) + (" and more" if len(focus_left) > 3 else "") + ".")
        sess_done = [l for l in section(t, "Training") if SESSION_RE.match(l)]
        planned = [x for x in open_ if x["train"] and x["due"] == tk]
        if planned and not sess_done:
            out.append("Not logged yet: " + ", ".join(x["text"] for x in planned) + ". Log it, or move it in Training.")
        elif sess_done:
            out.append("Training done: " + "; ".join(re.sub(r"^\s*[-*+]\s+", "", l).strip() for l in sess_done[:2]) + ".")
        fl = food_line(root, cfg, tk)
        if fl:
            out.append(fl)
        hl = habits_left(cfg, notes, folders, today)
        if hl:
            out.append("Habits left: " + ", ".join(hl) + ".")
        tmr = today + timedelta(days=1); tw = day_work(sh, tmr)
        tsess = [x for x in open_ if x["train"] and x["due"] == tmr.isoformat()]
        tl = f"Tomorrow: {work_line(tmr, tw)}"
        if tsess:
            tl += " · " + ", ".join(x["text"] for x in tsess)
        out.append(tl + ".")
        journal = [l for l in section(t, "Journal") if l.strip() and l.strip() != "-"]
        if not journal:
            out.append("Nothing in today's journal yet: two lines on how it went?")
    print("\n".join(out) if out else "SKIP")
    if out and "--save" in sys.argv:
        # for the n8n workflow "Notebook reminders to ntfy", which sends each new brief once
        brief = {"id": f"{kind}-{tk}", "kind": kind, "date": tk, "at": now.isoformat(timespec="seconds"),
                 "title": "Good morning" if kind == "morning" else "Evening wrap-up", "text": "\n".join(out)}
        with open(os.path.join(root, "_system", "brief.json"), "w", encoding="utf-8") as f:
            json.dump(brief, f, ensure_ascii=False, indent=1); f.write("\n")


if __name__ == "__main__":
    main()
