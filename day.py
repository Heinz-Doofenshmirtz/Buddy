#!/usr/bin/env python3
"""Day file: one note per day in <notes folder>/days, holding the calendar, the
to-do list and a running update of what you are doing.

    python3 day.py            # create today's file if missing, print its path
    python3 day.py --show     # print today's file

A new day starts with the to-dos left unchecked on the most recent earlier day.
"""
import argparse
import datetime as dt
import pathlib
import re

import settings

DAYS = settings.load()["record"] / "days"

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


def open_todos(path):
    """Unchecked '- [ ]' lines from a day's To-do section."""
    text = path.read_text()
    m = re.search(r"^## To-do\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    return [line for line in (m.group(1).splitlines() if m else []) if line.startswith("- [ ]")]


def ensure(day):
    path = day_path(day)
    if path.exists():
        return path
    DAYS.mkdir(exist_ok=True)
    prev = previous_day_file(day)
    carried = open_todos(prev) if prev else []
    path.write_text(TEMPLATE.format(
        weekday=f"{day:%A}",
        date=f"{day:%Y-%m-%d}",
        calendar="- Nothing recorded.",
        todo="\n".join(carried) if carried else "- Nothing recorded.",
    ))
    return path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--show", action="store_true")
    args = ap.parse_args()
    path = ensure(dt.date.today())
    print(path.read_text() if args.show else path)


if __name__ == "__main__":
    main()
