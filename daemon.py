#!/usr/bin/env python3
"""Daemon: the always-on part. One loop, kept alive by launchd.

    wait for a Telegram message (long poll)  ->  handle it
    look at the clock                         ->  fire anything that is due

While nothing is happening it makes no model calls at all: spotting a new
message or a due time is plain Python. The model runs only to write a text.

    uv run python daemon.py            # run in the foreground
    uv run python daemon.py --tick     # check the clock once and exit (for testing)
"""
import argparse
import datetime as dt
import hashlib
import json
import pathlib
import re
import time
import traceback

import buddy
import day as dayfile
import settings
import telegram

STATE = pathlib.Path(__file__).resolve().parent / "state"
FIRED = STATE / "fired.json"      # scheduled items already sent, so each fires once
OFFSET = STATE / "offset.json"    # the last Telegram update handled
URL = re.compile(r"https?://\S+")
LATE_WINDOW = dt.timedelta(hours=4)   # a morning or evening text still goes out this long after its time


def log(*parts):
    print(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S}", *parts, flush=True)


def load(path, default):
    return json.loads(path.read_text()) if path.exists() else default


def save(path, value):
    STATE.mkdir(exist_ok=True)
    path.write_text(json.dumps(value))


def chat_path(now):
    return STATE / f"chat-{now:%Y-%m-%d}.jsonl"


def remember(who, text, now):
    buddy.append_jsonl(chat_path(now), {"at": f"{now:%H:%M}", "who": who, "text": text})


def say(text, config, now):
    telegram.send(text, config)
    remember("buddy", text, now)
    buddy.append_jsonl(buddy.SENT, {"at": f"{now:%Y-%m-%d %H:%M}", "message": text})


def ask_model(mode, text, config, now):
    """One model call, unless today's cap is reached."""
    if buddy.calls_today(now) >= config["max_calls_per_day"]:
        return f"I've hit today's limit of {config['max_calls_per_day']} model calls, so I can't answer until tomorrow."
    telegram.typing(config)
    chat = buddy.read_jsonl(chat_path(now))[-12:]
    message, _, cost, turns = buddy.run(mode, text, config, chat=chat, now=now)
    log(f"{mode}: ${cost:.3f}, {turns} turns" if cost is not None else mode)
    return message


# ---------- incoming messages ----------

def handle(text, config):
    now = dt.datetime.now()
    remember("him", text, now)
    if text.strip() in ("/good", "/bad"):
        rows = buddy.read_jsonl(buddy.SENT)
        if rows:
            rows[-1]["feedback"] = text.strip()[1:]
            buddy.SENT.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
        telegram.send("Noted.", config)
        return
    urls = URL.findall(text)
    for url in urls:
        try:
            import ingest
            note = ingest.save(url.rstrip(").,"))
            say(f"Saved: {note['title']} ({note['type']}, {note['chars']:,} characters).", config, now)
        except Exception as e:
            log("ingest failed", url, repr(e))
            say(f"Couldn't save that link: {e}", config, now)
    rest = URL.sub("", text).strip()
    if urls and len(rest.split()) < 3:
        return   # just a link: saving it was the whole request
    say(ask_model("reply", text, config, now), config, now)


# ---------- the clock ----------

def at(now, hhmm):
    h, m = map(int, hhmm.split(":"))
    return now.replace(hour=h, minute=m, second=0, microsecond=0)


def quiet(now, config):
    start, end = (at(now, t).time() for t in config["quiet_hours"])
    t = now.time()
    return (start <= t or t < end) if start > end else (start <= t < end)


def sync_calendar(config, now):
    if not config.get("ical_url"):
        return
    try:
        import calendar_sync
        calendar_sync.sync(config, [now.date(), now.date() + dt.timedelta(days=1)])
    except Exception as e:
        log("calendar sync failed", repr(e))


def tick(config, now=None):
    now = now or dt.datetime.now()
    today = f"{now:%Y-%m-%d}"
    fired = {k: v for k, v in load(FIRED, {}).items() if v >= f"{now - dt.timedelta(days=3):%Y-%m-%d}"}

    def once(key):
        """True the first time a key is seen; remembers it."""
        if key in fired:
            return False
        fired[key] = today
        save(FIRED, fired)
        return True

    if once(f"rollover:{today}"):            # first look at a new day: carry over yesterday's open to-dos
        dayfile.rollover(now.date())

    if once(f"calendar:{today}:{now:%H}"):   # refresh the calendar hourly; no model involved
        sync_calendar(config, now)

    morning = at(now, config["morning_time"])
    if morning <= now < morning + LATE_WINDOW and once(f"morning:{today}"):
        sync_calendar(config, now)
        say(ask_model("morning", "", config, now), config, now)

    path = dayfile.ensure(now.date())
    lead = dt.timedelta(minutes=config["headsup_minutes"])
    for when, label, kind in dayfile.timed_items(path):
        start = dt.datetime.combine(now.date(), when)
        key = "headsup:" + today + ":" + hashlib.sha1(f"{when}{label}".encode()).hexdigest()[:10]
        if start - lead <= now < start and not quiet(now, config) and once(key):
            say(ask_model("headsup", f"{when:%H:%M} {label} ({kind})", config, now), config, now)

    evening = at(now, config["evening_time"])
    if evening <= now < evening + LATE_WINDOW and once(f"evening:{today}"):
        dayfile.ensure(now.date() + dt.timedelta(days=1))   # tomorrow's file, ready for the to-dos he is about to give
        say("Ready to wrap up the day? Tell me what you need to do tomorrow and how today went.", config, now)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tick", action="store_true", help="check the clock once and exit")
    args = ap.parse_args()
    config = settings.load()
    if not (config.get("telegram_token") and config.get("telegram_chat_id")):
        raise SystemExit("Set telegram_token and telegram_chat_id in config.json first.")
    if args.tick:
        tick(config)
        return

    log("buddy daemon started")
    offset = load(OFFSET, None)
    while True:
        try:
            messages, offset = telegram.poll(offset, config)
            save(OFFSET, offset)   # saved before handling, so a crash never replays a message
            for text in messages:
                log("message:", text[:60])
                handle(text, config)
            tick(settings.load())   # settings re-read each time, so config edits apply without a restart
            config = settings.load()
        except Exception:
            log("error\n" + traceback.format_exc())
            time.sleep(15)   # network down or Telegram unreachable: wait and try again


if __name__ == "__main__":
    main()
