"""Settings: read config.json (copy config.example.json to start)."""
import json
import os
import pathlib

HERE = pathlib.Path(__file__).resolve().parent
DEFAULTS = {
    "name": "you",              # who the buddy talks to
    "record": "~/Me",           # folder of markdown notes to search
    "channel": "print",         # print | notify | imessage | telegram
    "imessage_handle": None,    # phone number or Apple ID, for the imessage channel
    "telegram_token": None,     # bot token from @BotFather
    "telegram_chat_id": None,   # your chat with the bot; the only chat it answers
    "ical_url": None,           # Google Calendar "secret address in iCal format"
    "morning_time": "07:30",    # when the morning text goes out
    "evening_time": "21:30",    # when it asks to wrap up the day
    "headsup_minutes": 30,      # how long before a timed event or to-do it gives a heads-up
    "quiet_hours": ["22:30", "07:00"],   # no heads-ups between these times
    "max_calls_per_day": 40,    # cap on model calls, so a loop cannot run up a bill
    "model": None,              # model alias for the claude CLI; None uses its default
}


def load():
    path = HERE / "config.json"
    config = dict(DEFAULTS)
    if path.exists():
        config.update(json.loads(path.read_text()))
    # BUDDY_RECORD points everything at another folder, for trying things on a copy
    config["record"] = pathlib.Path(os.environ.get("BUDDY_RECORD") or config["record"]).expanduser()
    return config
