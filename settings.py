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
    "day_starts": "04:00",      # before this time it still counts as the previous day (late nights)
    "feedback_after_minutes": 5,    # how long after its last reply buddy asks for a rating; 0 turns asking off
    "whisper_model": "small",   # speech-to-text model for videos: tiny, base, small, medium (bigger = slower, better)
    "cookies_from_browser": None,   # e.g. "chrome" or "safari": lets video downloads use your logged-in session
    "model": None,              # model alias for the claude CLI; None uses its default
    "agents_enabled": False,    # the buddy's working agents (see orchestrator.py); off until you turn them on
    "agents_daily_cap_usd": 2.5,    # all agents together stop for the day past this
    "agent_caps": {},           # per-agent daily caps in dollars, e.g. {"jobs": 0.8}; default is in each agent.json
    "agents_routines": True,    # each agent queues its own standing task every heartbeat (hours are in its agent.json)
    "agent_heartbeat_hours": {},    # per-agent override of how often that is, e.g. {"jobs": 12}
    "career_ops_dir": None,     # a career-ops checkout, for the jobs agent's careerops tasks
    "grader_model": "haiku",    # checks agents' work; a different model is used when the agent itself ran on this one
    "dashboard_port": 8377,     # the agents page on http://127.0.0.1:<port>; None turns it off
    "code_enabled": False,      # /code in Telegram runs a full Claude Code session on this computer
    "code_dir": None,           # folder that session works in; None means the notes folder
    "code_permission_mode": "auto",   # Claude Code permission mode for /code; auto checks risky actions first
    "code_model": None,         # model alias for /code; None uses the CLI's default
    "code_timeout_minutes": 30, # a /code task is stopped after this long
    "code_max_per_day": 20,     # cap on /code tasks a day
}


def state_dir():
    """Where the index, logs and bookkeeping live. BUDDY_STATE moves it, for trying things on a copy."""
    path = pathlib.Path(os.environ.get("BUDDY_STATE") or HERE / "state").expanduser()
    path.mkdir(parents=True, exist_ok=True)
    return path


def load():
    path = HERE / "config.json"
    config = dict(DEFAULTS)
    if path.exists():
        config.update(json.loads(path.read_text()))
    # BUDDY_RECORD points everything at another folder, for trying things on a copy
    config["record"] = pathlib.Path(os.environ.get("BUDDY_RECORD") or config["record"]).expanduser()
    return config
