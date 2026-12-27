#!/usr/bin/env python3
"""Day file: one note per day in <notes folder>/days, holding the calendar, the
to-do list, a running update of what you are doing, and a reflection.

    python3 day.py                                   # create today's file if missing, print its path
    python3 day.py show [--date tomorrow]
    python3 day.py add-todo "call the bank" [--date tomorrow] [--time 14:00]
    python3 day.py done "bank"                       # tick the open to-do containing "bank"
    python3 day.py update "finished the problem set"
    python3 day.py reflect "good focus in the morning, lost the afternoon" [--date today]

A new day starts with the to-dos left unchecked on the most recent earlier day.
The four write commands are the only way the buddy changes anything.
"""
import argparse
import datetime as dt
import re

import record
import settings

CONFIG = settings.load()
DAYS = CONFIG["record"] / "days"
WRITER = "buddy (telegram)"   # where the buddy's entries are logged as coming from


def today(now=None):
    """The day it "is" for the day files. Until day_starts (04:00) it is still
    yesterday, so a reply at ten past midnight lands on the day it is about."""
    now = now or dt.datetime.now()
    h, m = map(int, CONFIG["day_starts"].split(":"))
    return (now - dt.timedelta(hours=h, minutes=m)).date()
EMPTY = "- Nothing recorded."

TEMPLATE = """# {weekday} {date}
Folder: days

## Calendar
{calendar}

## To-do
{todo}

## Running update
"""


def day_path(day):
    return DAYS / f"{day:%Y-%m-%d}.md"


def previous_day_file(day):
    earlier = sorted(p for p in DAYS.glob("????-??-??.md") if p.stem < f"{day:%Y-%m-%d}")
    return earlier[-1] if earlier else None


def get_section(text, name):
    m = re.search(rf"^## {re.escape(name)}\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    return m.group(1).strip("\n") if m else None


def set_section(text, name, body):
    """Replace a section's body, or add the section at the end if it is missing."""
    block = f"## {name}\n{body.strip()}\n\n" if body.strip() else f"## {name}\n\n"
    if get_section(text, name) is None:
        return text.rstrip("\n") + "\n\n" + block.rstrip("\n") + "\n"
    out = re.sub(rf"^## {re.escape(name)}\n.*?(?=^## |\Z)", lambda _: block, text, flags=re.M | re.S)
    return out.rstrip("\n") + "\n"


def add_line(path, section, line):
    text = path.read_text()
    lines = [l for l in (get_section(text, section) or "").splitlines() if l.strip() and l.strip() != EMPTY]
    path.write_text(set_section(text, section, "\n".join(lines + [line])))


def open_todos(path):
    """Unchecked '- [ ]' lines from a day's To-do section."""
    return [l for l in (get_section(path.read_text(), "To-do") or "").splitlines() if l.startswith("- [ ]")]


def timed_items(path):
    """(time, label, kind) for calendar events and open to-dos that start with HH:MM."""
    text = path.read_text()
    items = []
    for line in (get_section(text, "Calendar") or "").splitlines():
        m = re.match(r"- (\d{1,2}):(\d{2})\S*\s+(.+)", line)
        if m and valid_time(f"{m.group(1)}:{m.group(2)}"):
            items.append((dt.time(int(m.group(1)), int(m.group(2))), m.group(3).strip(), "event"))
    for line in open_todos(path):
        m = re.match(r"- \[ \] (\d{1,2}):(\d{2})\s+(.+)", line)
        if m and valid_time(f"{m.group(1)}:{m.group(2)}"):   # a line like "25:99 ..." is just a to-do without a time
            label = re.sub(r"\s*\[S-[\d-]+\]\s*$", "", m.group(3)).strip()
            items.append((dt.time(int(m.group(1)), int(m.group(2))), label, "to-do"))
    return sorted(items)


def ensure(day):
    path = day_path(day)
    if path.exists():
        return path
    DAYS.mkdir(parents=True, exist_ok=True)
    prev = previous_day_file(day)
    # a file made ahead of its day starts empty; rollover() fills it when the day comes
    carried = open_todos(prev) if prev and day <= today() else []
    path.write_text(TEMPLATE.format(
        weekday=f"{day:%A}",
        date=f"{day:%Y-%m-%d}",
        calendar=EMPTY,
        todo="\n".join(carried) if carried else EMPTY,
    ))
    return path


def rollover(day):
    """Bring forward open to-dos from the previous day that this day's file lacks.

    Needed because a day's file can exist before the day starts (a to-do set for
    next week, or tomorrow's file made during the evening sit-down).
    """
    path, prev = ensure(day), previous_day_file(day)
    if not prev:
        return 0
    have = (get_section(path.read_text(), "To-do") or "")
    missing = [line for line in open_todos(prev) if line[6:] not in have]
    for line in missing:
        add_line(path, "To-do", line)
    return len(missing)


def parse_date(word):
    if word in (None, "", "today"):
        return today()
    if word == "tomorrow":
        return today() + dt.timedelta(days=1)
    return dt.date.fromisoformat(word)


def valid_time(text):
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", text or "")
    return bool(m) and int(m.group(1)) < 24 and int(m.group(2)) < 60


def clean(text):
    return " ".join(text.split())


# ---------- the four writes ----------

def add_todo(text, day, time=None):
    path, entry = ensure(day), record.next_id()
    when = f"{time} " if time else ""
    add_line(path, "To-do", f"- [ ] {when}{clean(text)} [{entry}]")
    record.log(entry, "said", f"days/{path.name}", f"To-do added: {when}{clean(text)}", WRITER)
    return f"added to {path.stem}: {when}{clean(text)}"


def mark_done(match, day):
    path = ensure(day)
    hits = [l for l in open_todos(path) if match.lower() in l.lower()]
    if len(hits) != 1:
        listing = "\n".join(open_todos(path)) or "(no open to-dos)"
        return f"{len(hits)} open to-dos match '{match}'; nothing changed. Open to-dos:\n{listing}"
    entry = record.next_id()
    path.write_text(path.read_text().replace(hits[0], hits[0].replace("- [ ]", "- [x]", 1), 1))
    label = re.sub(r"\s*\[S-[\d-]+\]\s*$", "", hits[0][6:])
    record.log(entry, "said", f"days/{path.name}", f"To-do done: {label}", WRITER)
    return f"ticked: {label}"


def add_update(text, day):
    path, entry = ensure(day), record.next_id()
    add_line(path, "Running update", f"- {dt.datetime.now():%H:%M} {clean(text)} [{entry}]")
    record.log(entry, "said", f"days/{path.name}", clean(text), WRITER)
    return f"update added to {path.stem}"


def add_reflection(text, day):
    path, entry = ensure(day), record.next_id()
    add_line(path, "Reflection", f"- {clean(text)} [{entry}]")
    record.log(entry, "said", f"days/{path.name}", f"Reflection: {clean(text)}", WRITER)
    return f"reflection saved to {path.stem}"


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd")
    for name in ("show", "add-todo", "done", "update", "reflect"):
        p = sub.add_parser(name)
        if name != "show":
            p.add_argument("text")
        p.add_argument("--date", default="today", help="today, tomorrow or YYYY-MM-DD")
        if name == "add-todo":
            p.add_argument("--time", help="HH:MM, for a to-do tied to a time")
    ap.add_argument("--show", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args()

    if args.cmd is None:
        path = ensure(today())
        print(path.read_text() if args.show else path)
        return
    day = parse_date(args.date)
    if args.cmd == "show":
        print(ensure(day).read_text())
    elif args.cmd == "add-todo":
        if args.time and not valid_time(args.time):
            ap.error("--time must be HH:MM")
        print(add_todo(args.text, day, args.time))
    elif args.cmd == "done":
        print(mark_done(args.text, day))
    elif args.cmd == "update":
        print(add_update(args.text, day))
    elif args.cmd == "reflect":
        print(add_reflection(args.text, day))


if __name__ == "__main__":
    main()
