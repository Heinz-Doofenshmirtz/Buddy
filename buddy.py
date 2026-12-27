#!/usr/bin/env python3
"""Buddy: texts you about your day, and answers when you check in.

It never reads the whole record. It is handed the day files around today, and
for anything else it must call memory.py search. The only thing it can change
is a day file, through four day.py commands. It has no other tool.

    python3 buddy.py morning               # compose and deliver the morning text
    python3 buddy.py morning --dry-run     # print it, send nothing
    python3 buddy.py reply "what's on today?"   # answer a text
    python3 buddy.py headsup "14:00 Zoro call (event)"
    python3 buddy.py feedback good|bad     # rate the last message it sent
"""
import argparse
import datetime as dt
import json
import pathlib
import subprocess
import sys

import day as dayfile
import settings

HERE = pathlib.Path(__file__).resolve().parent
STATE = HERE / "state"
SENT = STATE / "sent.jsonl"      # messages delivered, with feedback
RUNS = STATE / "runs.jsonl"      # every run, including dry runs
SEARCH = f"python3 {HERE / 'memory.py'} search"
DAY = f"python3 {HERE / 'day.py'}"
WRITES = ["add-todo", "done", "update", "reflect"]   # everything the buddy may change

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
    STATE.mkdir(exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def build_trigger(mode, text, now, chat=()):
    today = dayfile.ensure(now.date())
    prev = dayfile.previous_day_file(now.date())
    tomorrow = dayfile.day_path(now.date() + dt.timedelta(days=1))
    lines = [f"Now: {now:%A %Y-%m-%d %H:%M}."]
    if mode == "morning":
        lines.append("Trigger: the morning text. Write it.")
    elif mode == "headsup":
        lines.append(f"Trigger: a heads-up. This is about to start: {json.dumps(text)}. Write it.")
    else:
        lines.append(f"Trigger: he texted you. His message: {json.dumps(text)}. Reply.")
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
        lines += ["", "Your recent texts to him (newest last), with his feedback:"]
        lines += [f"- {r['at']} [{r.get('feedback', 'no feedback')}] {r['message']}" for r in recent]
    return "\n".join(lines)


def compose(trigger, config):
    model = config.get("model")
    instructions = (HERE / "BUDDY.md").read_text().replace("{NAME}", config["name"]).replace("{SEARCH}", SEARCH).replace("{DAY}", DAY)
    allowed = [f"Bash({SEARCH}:*)"] + [f"Bash({DAY} {w}:*)" for w in WRITES]
    cmd = [
        "claude", "-p", trigger,
        "--append-system-prompt", instructions,
        "--tools", "Bash",              # the only tool it has...
        "--allowedTools", *allowed,     # ...and the only commands it may run
        "--output-format", "json",
        "--json-schema", json.dumps(SCHEMA),
        "--no-session-persistence",
        "--strict-mcp-config",                   # load no connectors: fewer tokens, nothing else to call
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
    if channel == "notify":
        script = f"display notification {json.dumps(message)} with title \"Buddy\""
        subprocess.run(["osascript", "-e", script], check=True)
    elif channel == "imessage":
        handle = config["imessage_handle"]
        script = (
            'tell application "Messages" to send '
            f"{json.dumps(message)} to buddy {json.dumps(handle)} "
            "of (1st account whose service type = iMessage)"
        )
        subprocess.run(["osascript", "-e", script], check=True)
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
