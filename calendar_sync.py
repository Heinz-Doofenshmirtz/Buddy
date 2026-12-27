#!/usr/bin/env python3
"""Calendar: copy events from a private iCal link into the day files.

Google Calendar: Settings -> your calendar -> "Secret address in iCal format".
Put that link in config.json as ical_url. It is read-only and needs no sign-in.

    uv run python calendar_sync.py                 # sync today and tomorrow
    uv run python calendar_sync.py --file x.ics    # read a local .ics instead (for testing)
"""
import argparse
import datetime as dt
import urllib.request

import icalendar
import recurring_ical_events

import day as dayfile
import settings

MAX_BYTES = 50 * 1024 * 1024


def one_line(value):
    """Event text comes from whoever sent the invite: keep it to one plain line
    so it can never add headings or to-dos to the day file."""
    return " ".join(str(value).split()).lstrip("#-[ ").strip()[:200]


def fetch(url):
    request = urllib.request.Request(url.replace("webcal://", "https://"), headers={"User-Agent": "buddy"})
    with urllib.request.urlopen(request, timeout=30) as r:
        data = r.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("calendar feed is larger than 50 MB")
    return data


def lines_for(calendar, day):
    """One markdown line per event on `day`, timed events first in order."""
    rows = []
    for event in recurring_ical_events.of(calendar).at(day):
        start, end = event["DTSTART"].dt, event.get("DTEND")
        title = one_line(event.get("SUMMARY", "")) or "Untitled"
        place = one_line(event.get("LOCATION", ""))
        suffix = f" ({place})" if place else ""
        if isinstance(start, dt.datetime) and start.astimezone().date() < day:
            rows.append(("", f"- Continues today: {title}{suffix}"))   # started on an earlier day: no start time today
        elif isinstance(start, dt.datetime):
            start = start.astimezone()   # to this machine's time zone
            span = f"{start:%H:%M}"
            if end is not None and isinstance(end.dt, dt.datetime):
                span += f"–{end.dt.astimezone():%H:%M}"
            rows.append((span, f"- {span} {title}{suffix}"))
        else:
            rows.append(("", f"- All day: {title}{suffix}"))
    return [line for _, line in sorted(rows)]


def sync(config, days, data=None):
    calendar = icalendar.Calendar.from_ical(data or fetch(config["ical_url"]))
    for day in days:
        path = dayfile.ensure(day)
        body = "\n".join(lines_for(calendar, day)) or "- Nothing on the calendar."
        text = path.read_text()
        new = dayfile.set_section(text, "Calendar", body)
        if new != text:
            path.write_text(new)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--file")
    args = ap.parse_args()
    config = settings.load()
    today = dayfile.today()
    data = open(args.file, "rb").read() if args.file else None
    if not data and not config.get("ical_url"):
        raise SystemExit("Set ical_url in config.json first.")
    sync(config, [today, today + dt.timedelta(days=1)], data)
    print(dayfile.get_section(dayfile.day_path(today).read_text(), "Calendar"))


if __name__ == "__main__":
    main()
