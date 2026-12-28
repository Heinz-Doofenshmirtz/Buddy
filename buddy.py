#!/usr/bin/env python3
"""Buddy: texts you about your day, and answers when you check in.

It never reads the whole record. It is handed the day files around today, and
for anything else it must search. The only thing it can change is a day file.
The model gets five tools from tools_server.py and nothing else: no shell and
no file access.

    python3 buddy.py morning               # compose and deliver the morning text
    python3 buddy.py morning --dry-run     # print it, send nothing
    python3 buddy.py reply "what's on today?"   # answer a text
    python3 buddy.py headsup "14:00 Team call (event)"
    python3 buddy.py feedback good|bad     # rate the last message it sent
"""
import argparse
import datetime as dt
import json
import os
import pathlib
import subprocess
import sys

import day as dayfile
import settings

HERE = pathlib.Path(__file__).resolve().parent
STATE = settings.state_dir()
SENT = STATE / "sent.jsonl"      # messages delivered, with feedback
RUNS = STATE / "runs.jsonl"      # every run, including dry runs
TOOLS = ["search", "add_todo", "done", "update", "reflect",   # everything the model can do
         "search_mail", "read_mail", "draft_reply",            # mail: read and draft; sending is the daemon's /send
         "assign_task", "agent_status"]                        # its working agents: hand out work, see how it is going

SCHEMA = {
    "type": "object",
    "properties": {
        "message": {"type": "string"},
        "sources": {"type": "array", "items": {"type": "string"}, "description": "Note paths the message relied on."},
    },
    "required": ["message", "sources"],
}


def read_jsonl(path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def append_jsonl(path, row):
    with path.open("a") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def resurface(day_text, date):
    """One thing they saved a while ago, chosen by what today holds. Plain code: a search, no model.

    Each note is brought back at most once (state/resurfaced.json), and nothing saved
    in the last two weeks is offered: they still remember that.
    """
    import memory
    import re
    seen_path = STATE / "resurfaced.json"
    seen = json.loads(seen_path.read_text()) if seen_path.exists() else []
    found = re.findall(r"[A-Za-z]{4,}", re.sub(r"\[S-[^\]]*\]|^#.*$", " ", day_text, flags=re.M))
    words = " ".join(list(dict.fromkeys(w.lower() for w in found))[:40])
    before = f"{date - dt.timedelta(days=14):%Y-%m-%d}"
    try:
        rows = memory.search(words, k=20, source="saved") if words.strip() else []
    except Exception:
        return ""
    wanted = {w for w in words.split() if len(w) >= 5}
    for _source, title, location, _heading, sent, text, _score in rows:
        shared = wanted & set(re.findall(r"[a-z]{5,}", f"{title} {text}".lower()))
        if location not in seen and sent and sent < before and len(shared) >= 2:   # one shared word is chance
            seen_path.write_text(json.dumps((seen + [location])[-500:]))
            return f"{title} (sent {sent}, {location})\n{text[:600]}"
    return ""


def build_trigger(mode, text, now, chat=()):
    date = dayfile.today(now)   # late at night this is still the day that is ending
    today = dayfile.ensure(date)
    prev = dayfile.previous_day_file(date)
    tomorrow = dayfile.day_path(date + dt.timedelta(days=1))
    lines = [f"Now: {now:%A %Y-%m-%d %H:%M}."]
    if mode == "morning":
        lines.append("Trigger: the morning text. Write it.")
        old = resurface(today.read_text(), date)
        if old:
            lines += ["", "<resurfaced>", old, "</resurfaced>"]
        config = settings.load()
        if config.get("agents_enabled"):
            import orchestrator
            lines += ["", "<agents>", orchestrator.status_text(config, now), "</agents>"]
    elif mode == "headsup":
        lines.append(f"Trigger: a heads-up. This is about to start: {json.dumps(text)}. Write it.")
    else:
        lines.append(f"Trigger: they texted you. Their message: {json.dumps(text)}. Reply.")
    lines += ["", "<today>", today.read_text().strip(), "</today>"]
    if prev:
        lines += ["", f"<previous-day file=\"{prev.name}\">", prev.read_text().strip(), "</previous-day>"]
    if tomorrow.exists():
        lines += ["", "<tomorrow>", tomorrow.read_text().strip(), "</tomorrow>"]
    if chat:
        lines += ["", "The chat so far today (oldest first):"]
        lines += [f"- {m['at']} {m['who']}: {m['text']}" for m in chat]
    recent = [] if chat else read_jsonl(SENT)[-8:]
    if recent:
        lines += ["", "Your recent texts to them (newest last), with their feedback:"]
        lines += [f"- {r['at']} [{r.get('feedback', 'no feedback')}] {r['message']}" for r in recent]
    return "\n".join(lines)


def compose(trigger, config):
    model = config.get("model")
    import improve
    instructions = (HERE / "BUDDY.md").read_text().replace("{NAME}", config["name"]) + improve.guidance()
    # The model's only tools come from tools_server.py. Environment variables are
    # passed through so a test run on a copy of the notes stays on that copy.
    env = {k: os.environ[k] for k in ("BUDDY_RECORD", "BUDDY_DB", "BUDDY_STATE") if k in os.environ}
    server = {"mcpServers": {"buddy": {"command": sys.executable, "args": [str(HERE / "tools_server.py")], "env": env}}}
    cmd = [
        "claude", "-p", trigger,
        "--append-system-prompt", instructions,
        "--tools", "",                                   # no built-in tools: no shell, no file access
        "--mcp-config", json.dumps(server),
        "--strict-mcp-config",                           # no other servers or connectors
        "--allowedTools", *[f"mcp__buddy__{t}" for t in TOOLS],
        "--permission-mode", "dontAsk",                  # anything not allowed above is refused, never asked
        "--output-format", "json",
        "--json-schema", json.dumps(SCHEMA),
        "--no-session-persistence",
    ]
    if model:
        cmd += ["--model", model]
    out = subprocess.run(cmd, cwd=HERE, capture_output=True, text=True, timeout=900)
    if out.returncode != 0:
        raise RuntimeError(f"claude exited {out.returncode}: {(out.stderr or out.stdout).strip()[:500]}")
    result = json.loads(out.stdout)
    decision = result.get("structured_output") or json.loads(result["result"])
    return decision, result.get("total_cost_usd"), result.get("num_turns")


def deliver(message, config):
    channel = config.get("channel", "print")
    # the text is handed to AppleScript as an argument, never pasted into the script
    if channel == "notify":
        script = 'on run argv\ndisplay notification (item 1 of argv) with title "Buddy"\nend run'
        subprocess.run(["osascript", "-e", script, message], check=True)
    elif channel == "imessage":
        script = ('on run argv\ntell application "Messages" to send (item 1 of argv) to buddy (item 2 of argv) '
                  'of (1st account whose service type = iMessage)\nend run')
        subprocess.run(["osascript", "-e", script, message, str(config["imessage_handle"])], check=True)
    elif channel == "telegram":
        import telegram
        telegram.send(message, config)
    else:
        print(message)


def calls_today(now):
    day = f"{now:%Y-%m-%d}"
    return sum(1 for r in read_jsonl(RUNS) if r["at"].startswith(day) and not r.get("dry_run"))


def run(mode, text, config, chat=(), dry_run=False, now=None):
    """Compose one message, log the run, and return the message. Delivery is the caller's job."""
    now = now or dt.datetime.now()
    decision, cost, turns = compose(build_trigger(mode, text, now, chat), config)
    message = decision["message"].strip()
    append_jsonl(RUNS, {"at": f"{now:%Y-%m-%d %H:%M}", "mode": mode, "text": text, "dry_run": dry_run,
                        "cost_usd": cost, "turns": turns, **decision})
    return message, decision, cost, turns


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["morning", "reply", "headsup", "feedback"])
    ap.add_argument("text", nargs="?", default="")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    config = settings.load()

    if args.mode == "feedback":
        rows = read_jsonl(SENT)
        if args.text not in ("good", "bad") or not rows:
            sys.exit("usage: buddy.py feedback good|bad (after at least one sent message)")
        rows[-1]["feedback"] = args.text
        SENT.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
        print(f"Marked as {args.text}: {rows[-1]['message']}")
        return
    if args.mode in ("reply", "headsup") and not args.text:
        sys.exit(f"usage: buddy.py {args.mode} \"<text>\"")

    now = dt.datetime.now()
    message, decision, cost, turns = run(args.mode, args.text, config, dry_run=args.dry_run, now=now)
    stamp = now.strftime("%Y-%m-%d %H:%M")

    if args.dry_run:
        print(message)
        print(f"\nsources: {', '.join(decision['sources']) or 'none'}\ncost_usd: {cost} · turns: {turns}")
        return
    deliver(message, config)
    append_jsonl(SENT, {"at": stamp, "mode": args.mode, "message": message})


if __name__ == "__main__":
    main()
