"""Record: log IDs and LOG.md lines, following the notes folder's own rules.

Every entry written into the notes gets an ID like S-20261227-2130-03 and one
line at the top of LOG.md saying when it was written and where it came from.
"""
import datetime as dt
import json
import pathlib
import re

import settings

HERE = pathlib.Path(__file__).resolve().parent
SESSIONS = HERE / "state" / "sessions.json"   # one session ID per day of buddy writes


def _log_path():
    return settings.load()["record"] / "LOG.md"


def next_id(now=None):
    """The next unused log ID. Buddy's writes on one day share one session ID."""
    now = now or dt.datetime.now()
    day = f"{now:%Y-%m-%d}"
    sessions = json.loads(SESSIONS.read_text()) if SESSIONS.exists() else {}
    log = _log_path().read_text() if _log_path().exists() else ""
    session = sessions.get(day)
    if not session:
        session = f"S-{now:%Y%m%d-%H%M}"
        while re.search(re.escape(session) + r"-\d+", log):   # never share another session's ID
            now += dt.timedelta(minutes=1)
            session = f"S-{now:%Y%m%d-%H%M}"
        sessions = {day: session}
        SESSIONS.parent.mkdir(exist_ok=True)
        SESSIONS.write_text(json.dumps(sessions))
    used = [int(n) for n in re.findall(re.escape(session) + r"-(\d+)", log)]
    return f"{session}-{max(used, default=0) + 1:02d}"


def log(entry_id, tag, note, sentence, source, now=None):
    """Add one line for this entry above the newest line in LOG.md."""
    now = now or dt.datetime.now()
    line = f"- {entry_id} · {now:%Y-%m-%d %H:%M} · {tag} · {note} · {sentence} · from: {source}\n"
    path = _log_path()
    text = path.read_text() if path.exists() else "# Log\n\n"
    m = re.search(r"^- S-", text, re.M)
    at = m.start() if m else len(text)
    path.write_text(text[:at] + line + text[at:])
