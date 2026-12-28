"""Approvals: nothing an agent writes leaves this computer until you type /approve.

An agent cannot send, post or submit. What it wants to go out arrives here as a
proposal: the exact text and where it would go. The daemon shows you each one
word for word, straight from this file, never from a model's description of
it. Then:

    /approve 14          it goes out, or you are handed what you need to send it yourself
    /reject 14 too long  it is dropped, and the reason is kept so the agent can learn from it
    /proposals           what is waiting

What "goes out" means depends on the type:

    email         sent from your Gmail by gmail.py, to the one address shown
    post          the final text is handed back for you to post (no posting API is connected)
    application   the link and the prepared answers are handed back; you submit the form
    other         handed back; you do it

A number is never reused and a proposal can be decided once.
"""
import datetime as dt
import json
import re

import settings

STATE = settings.state_dir()
FILE = STATE / "approvals.json"
EMAIL = re.compile(r"^[^@\s<>,;]+@[^@\s<>,;]+\.[^@\s<>,;]+$")
MAX_BODY = 6000


def _load():
    try:
        return json.loads(FILE.read_text())
    except (OSError, ValueError):
        return {"next": 1, "items": []}


def _save(data):
    scratch = FILE.with_suffix(".json.tmp")
    scratch.write_text(json.dumps(data, indent=1, ensure_ascii=False))
    scratch.replace(FILE)


def add(agent, task_id, proposal, now=None):
    now = now or dt.datetime.now()
    data = _load()
    entry = {"n": data["next"], "agent": agent, "task": task_id, "status": "waiting", "shown": False,
             "created": f"{now:%Y-%m-%d %H:%M}",
             "type": proposal.get("type") if proposal.get("type") in ("email", "post", "application") else "other",
             "target": " ".join(str(proposal.get("target", "")).split())[:300],
             "title": " ".join(str(proposal.get("title", "")).split())[:300],
             "body": str(proposal.get("body", ""))[:MAX_BODY],
             "link": str(proposal.get("link") or "")[:500]}
    data["next"] += 1
    data["items"].append(entry)
    _save(data)
    return entry


def mark_shown(n):
    data = _load()
    for entry in data["items"]:
        if entry["n"] == n:
            entry["shown"] = True
    _save(data)


def waiting():
    return [e for e in _load()["items"] if e["status"] == "waiting"]


def decided(agent=None):
    return [e for e in _load()["items"] if e["status"] != "waiting" and (agent is None or e["agent"] == agent)]


def describe(entry):
    """A proposal, word for word. Built from the stored fields only."""
    kind = {"email": "Email", "post": "Post", "application": "Job application"}.get(entry["type"], "Action")
    lines = [f"Proposal {entry['n']} from {entry['agent']}. {kind}", f"To: {entry['target']}", f"Title: {entry['title']}"]
    if entry["link"]:
        lines.append(f"Link: {entry['link']}")
    lines += ["", entry["body"], "", f"/approve {entry['n']}   or   /reject {entry['n']} why"]
    return "\n".join(lines)


def listing():
    items = waiting()
    if not items:
        return "Nothing is waiting for you."
    return "\n".join(f"{e['n']}. [{e['agent']}] {e['type']}: {e['title'][:80]} -> {e['target'][:60]}" for e in items) \
        + "\n\n/show N shows one in full."


def show(n):
    entry = next((e for e in _load()["items"] if e["n"] == n), None)
    return describe(entry) if entry else f"There is no proposal {n}."


def _send_email(entry):
    import gmail
    if not EMAIL.match(entry["target"]):
        raise ValueError(f"{entry['target']!r} is not one plain email address")
    gmail.send_new(entry["target"], entry["title"], entry["body"])
    return f"Sent to {entry['target']}."


def _hand_back(entry):
    what = {"post": "Approved. Here is the text to post:", "application": "Approved. Submit it here, with the prepared answers below:"}
    lines = [what.get(entry["type"], "Approved. This one is yours to carry out:")]
    if entry["link"]:
        lines.append(entry["link"])
    lines += ["", entry["body"]]
    return "\n".join(lines)


def decide(n, approve, reason="", now=None, send_email=_send_email):
    """Approve or reject proposal n. Returns the text to answer with."""
    now = now or dt.datetime.now()
    data = _load()
    entry = next((e for e in data["items"] if e["n"] == n), None)
    if not entry:
        return f"There is no proposal {n}."
    if entry["status"] != "waiting":
        return f"Proposal {n} was already {entry['status']} on {entry.get('decided', '?')}."
    if not approve:
        entry.update(status="rejected", decided=f"{now:%Y-%m-%d %H:%M}", reason=" ".join(reason.split())[:500])
        _save(data)
        return f"Rejected proposal {n}." + ("" if reason.strip() else " Tell me why next time (/reject N why) and the agent can learn from it.")
    # marked before anything is sent, so a crash or a second /approve can never send it twice
    entry.update(status="approved", decided=f"{now:%Y-%m-%d %H:%M}")
    _save(data)
    if entry["type"] != "email":
        return _hand_back(entry)
    try:
        return send_email(entry)
    except Exception as e:
        entry.update(status="failed", error=repr(e)[:300])
        _save(data)
        return f"Proposal {n} was approved but could not be sent: {str(e)[:200]}. Nothing went out. It is not waiting any more; ask the agent to propose it again."
