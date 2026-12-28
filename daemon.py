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

import approvals
import buddy
import codemode
import orchestrator
import day as dayfile
import improve
import settings
import telegram

STATE = settings.state_dir()
FIRED = STATE / "fired.json"      # scheduled items already sent, so each fires once
OFFSET = STATE / "offset.json"    # the last Telegram update handled
TALK = STATE / "conversation.json"   # the conversation in progress, until it has been rated or dropped
URL = re.compile(r"https?://\S+")
LATE_WINDOW = dt.timedelta(hours=4)   # a morning or evening text still goes out this long after its time


def log(*parts):
    print(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S}", *parts, flush=True)


def load(path, default):
    return json.loads(path.read_text()) if path.exists() else default


def save(path, value):
    path.write_text(json.dumps(value))


def chat_path(now):
    return STATE / f"chat-{dayfile.today(now):%Y-%m-%d}.jsonl"   # a late-night reply stays in the evening's chat


def remember(who, text, now):
    buddy.append_jsonl(chat_path(now), {"at": f"{now:%H:%M}", "who": who, "text": text})


def say(text, config, now, kind="text"):
    telegram.send(text, config)
    remember("buddy", text, now)
    buddy.append_jsonl(buddy.SENT, {"at": f"{now:%Y-%m-%d %H:%M}", "kind": kind, "message": text})


def links_in(text):
    """URLs in a message, without sentence punctuation stuck to the end."""
    found = []
    for url in URL.findall(text):
        url = url.rstrip(".,;!?")
        if url.endswith(")") and url.count("(") < url.count(")"):
            url = url[:-1]   # "(see https://x.y/z)" but not ".../Go_(language)"
        found.append(url)
    return found


def ask_model(mode, text, config, now):
    """One model call, unless today's cap is reached. Always returns something to send."""
    if buddy.calls_today(now) >= config["max_calls_per_day"]:
        return f"I've hit today's limit of {config['max_calls_per_day']} model calls, so I can't answer until tomorrow."
    telegram.typing(config)
    chat = buddy.read_jsonl(chat_path(now))[-12:]
    try:
        message, _, cost, turns = buddy.run(mode, text, config, chat=chat, now=now)
    except Exception as e:
        # say so instead of going quiet: a scheduled text is marked as sent before
        # this call, so a silent failure would lose it for the day
        log(f"{mode} failed: {e!r}")
        return f"I couldn't write that ({mode}): the model call failed. The log on the computer has the details."
    log(f"{mode}: ${cost:.3f}, {turns} turns" if cost is not None else mode)
    return message


# ---------- ratings ----------

def rate(text, talk, config, now):
    """Handle an answer to "How did I do?". Returns True when the message was that answer."""
    if text.strip() == "/skip":
        TALK.unlink(missing_ok=True)
        telegram.send("Skipped.", config)
        return True
    rating = improve.parse_rating(text)
    if not rating:
        return False
    TALK.unlink(missing_ok=True)
    rows = buddy.read_jsonl(STATE / talk["chat"])[talk["from"]:talk["to"]]
    if buddy.calls_today(now) >= config["max_calls_per_day"]:
        telegram.send(f"Noted: {rating[0]}/5. I've hit today's model limit, so I couldn't learn from it.", config)
        return True
    telegram.typing(config)
    try:
        reply, cost = improve.learn(rows, rating[0], rating[1], config, now)
    except Exception as e:
        log(f"learn failed: {e!r}")
        telegram.send(f"Noted: {rating[0]}/5. I couldn't work out what to change; the log has the details.", config)
        return True
    buddy.append_jsonl(buddy.RUNS, {"at": f"{now:%Y-%m-%d %H:%M}", "mode": "learn", "dry_run": False, "cost_usd": cost})
    log(f"learn: ${cost:.3f}" if cost is not None else "learn")
    telegram.send(f"Noted: {rating[0]}/5. {reply}", config)
    return True


def ask_for_rating(config, now):
    """Once a conversation has gone quiet, ask how it went. Plain code: no model call."""
    minutes = config.get("feedback_after_minutes") or 0
    talk = load(TALK, None)
    if not minutes or not talk or talk.get("asked") or "last_reply" not in talk:
        return
    quiet_for = now - dt.datetime.fromisoformat(talk["last_reply"])
    if quiet_for > dt.timedelta(hours=3):
        TALK.unlink(missing_ok=True)   # too long ago to ask about
    elif quiet_for >= dt.timedelta(minutes=minutes) and not quiet(now, config):
        talk["to"] = len(buddy.read_jsonl(STATE / talk["chat"]))
        telegram.send(improve.ASK, config)
        talk["asked"] = True
        save(TALK, talk)


# ---------- incoming messages ----------

def hear(file_id, config):
    """A voice message -> its words, transcribed on this machine. Shows what was
    heard, since a wrong word could end up in a to-do. Returns '' if it had no words."""
    import tempfile
    import ingest
    telegram.typing(config)
    with tempfile.NamedTemporaryFile(suffix=".audio") as f:
        f.write(telegram.download(file_id, config))
        f.flush()
        text = ingest.speech(f.name, config)
    telegram.send(f"Heard: {text}" if text else "I couldn't make out any words in that.", config)
    return text


def mail_command(command, number):
    import gmail
    try:
        if command == "drafts":
            return "\n\n".join(gmail.describe(d) for d in gmail._pending()) or "No drafts waiting."
        if not number:
            return f"Which one? /{command} 2, for example. /drafts lists them."
        return gmail.send(number) if command == "send" else gmail.discard(number)
    except Exception as e:
        log("mail command failed", command, repr(e))
        return f"That did not work: {str(e)[:200]}"


def show_new_drafts(config, now):
    """Show any reply the model just drafted, word for word, straight from the file.
    I read the real recipients and text, not the model's account of them."""
    try:
        import gmail
        for draft in gmail.unshown():
            say(gmail.describe(draft), config, now, kind="receipt")
    except Exception as e:
        log("showing drafts failed", repr(e))


AGENT_COMMAND = re.compile(r"/(agents|proposals|show|approve|reject|task|stop)\b\s*(.*)", re.S)


def agent_command(text, config, now):
    """Commands about the working agents. Handled here in code: a model never approves anything.
    Returns the answer, or None if the text is not one of these commands."""
    found = AGENT_COMMAND.fullmatch(text.strip())
    if not found:
        return None
    word, rest = found.group(1), found.group(2).strip()
    if word == "agents":
        return orchestrator.status_text(config, now)
    if word == "proposals":
        return approvals.listing()
    if word in ("show", "approve", "reject"):
        number, _, why = rest.partition(" ")
        if not number.isdigit():
            return f"Which one? /{word} 3, for example. /proposals lists what is waiting."
        if word == "show":
            return approvals.show(int(number))
        answer = approvals.decide(int(number), word == "approve", why, now)
        if word == "reject" and answer.startswith("Rejected"):
            entry = next((e for e in approvals.decided() if e["n"] == int(number)), None)
            if entry and orchestrator.learn_rejection(entry, why, now):
                answer += f" {entry['agent']} will be told why on its next task."
        return answer
    if word == "stop":
        return orchestrator.stop(rest) if rest in orchestrator.agents() else f"Stop which agent? {', '.join(orchestrator.agents())}."
    agent, _, task = rest.partition(" ")
    kind, _, after = task.partition(":")
    kind, task = (kind.strip(), after.strip()) if agent in orchestrator.agents() and kind.strip() in orchestrator.spec(agent)["kinds"] else (None, task)
    queued, why = orchestrator.add_task(agent, task, kind, by="me", now=now)
    if not queued:
        return f"Not queued: {why}. Use /task <agent> <what to do>."
    return f"Queued for {agent} as task {queued['id']} ({queued['kind']})." + ("" if config.get("agents_enabled") else " Agents are off, so it will wait.")


def handle(text, config):
    now = dt.datetime.now()
    if codemode.command(text):   # a full session on this computer; nothing below (links, the buddy's model) sees it
        log("code:", codemode.command(text)[0])
        telegram.send(codemode.handle(text, config, lambda message: telegram.send(message, config), now), config)
        return
    answer = agent_command(text, config, now)
    if answer is not None:
        log("agents:", text.split()[0])
        telegram.send(answer, config)
        return
    talk = load(TALK, None)
    if talk and talk.get("asked"):
        if rate(text, talk, config, now):
            return
        TALK.unlink(missing_ok=True)   # they moved on without rating: this message starts a new conversation
        talk = None
    if text.strip() == "/lessons":
        telegram.send(improve.show() + "\n\nAgents\n" + orchestrator.lessons_text(), config)
        return
    mail = re.fullmatch(r"/(drafts|send|discard)(?:\s+(\d+))?", text.strip())
    if mail:   # mail leaves only here: a command I typed, handled without the model
        telegram.send(mail_command(mail.group(1), mail.group(2)), config)
        return
    forget = re.fullmatch(r"/forget\s+(\d+)", text.strip())
    if forget:
        telegram.send(improve.forget(int(forget.group(1))), config)
        return
    if not talk:
        talk = {"chat": chat_path(now).name, "from": len(buddy.read_jsonl(chat_path(now)))}
        save(TALK, talk)
    remember("me", text, now)
    if text.strip() in ("/good", "/bad"):
        rows = buddy.read_jsonl(buddy.SENT)
        rated = [r for r in rows if r.get("kind", "text") == "text"]   # rate what the model wrote, not a receipt
        if rated:
            rated[-1]["feedback"] = text.strip()[1:]
            buddy.SENT.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
        telegram.send("Noted.", config)
        return
    urls = links_in(text)
    for url in urls:
        try:
            import ingest
            if ingest.kind_of(url) in ("instagram", "youtube"):
                telegram.typing(config)   # a video without captions has to be listened to, which takes a while
            note = ingest.save(url)
            if note.get("already"):
                say(f"Already saved: {note['title'][:120]}.", config, now, kind="receipt")
            else:
                say(f"Saved: {note['title'][:120]} ({note['type']}, {note['chars']:,} characters).", config, now, kind="receipt")
        except Exception as e:
            log("ingest failed", url, repr(e))
            say(f"Couldn't save that link: {str(e)[:200]}", config, now, kind="receipt")
    rest = URL.sub("", text).strip()
    if urls and len(rest.split()) < 3:
        return   # just a link: saving it was the whole request
    say(ask_model("reply", text, config, now), config, now)
    show_new_drafts(config, now)
    talk["last_reply"] = dt.datetime.now().isoformat(timespec="seconds")   # the quiet period starts here
    save(TALK, talk)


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
        date = dayfile.today(now)
        calendar_sync.sync(config, [date, date + dt.timedelta(days=1)])
    except Exception as e:
        log("calendar sync failed", repr(e))


def tick(config, now=None):
    now = now or dt.datetime.now()
    date = dayfile.today(now)   # the day this is "about": still yesterday until day_starts
    today = f"{date:%Y-%m-%d}"
    midnight = dt.datetime.combine(date, dt.time())
    fired = {k: v for k, v in load(FIRED, {}).items() if v >= f"{date - dt.timedelta(days=3):%Y-%m-%d}"}

    def due(key):
        return key not in fired

    def mark(key):
        """Remember that a key was handled. Called after the work succeeded, so a
        text that could not be sent (no network) is tried again on the next pass."""
        fired[key] = today
        save(FIRED, fired)

    if due(f"rollover:{today}"):            # first look at a new day: carry over yesterday's open to-dos
        dayfile.rollover(date)
        mark(f"rollover:{today}")

    if due(f"calendar:{today}:{now:%H}"):   # refresh the calendar hourly; no model involved
        sync_calendar(config, now)
        mark(f"calendar:{today}:{now:%H}")

    morning = at(midnight, config["morning_time"])
    if morning <= now < morning + LATE_WINDOW and due(f"morning:{today}"):
        sync_calendar(config, now)
        say(ask_model("morning", "", config, now), config, now)
        mark(f"morning:{today}")

    path = dayfile.ensure(date)
    lead = dt.timedelta(minutes=config["headsup_minutes"])
    for when, label, kind in dayfile.timed_items(path):
        start = dt.datetime.combine(date, when)
        key = "headsup:" + today + ":" + hashlib.sha1(f"{when}{label}".encode()).hexdigest()[:10]
        if start - lead <= now < start and not quiet(now, config) and due(key):
            say(ask_model("headsup", f"{when:%H:%M} {label} ({kind})", config, now), config, now)
            mark(key)

    ask_for_rating(config, now)

    evening = at(midnight, config["evening_time"])
    if evening <= now < evening + LATE_WINDOW and due(f"evening:{today}"):
        dayfile.ensure(date + dt.timedelta(days=1))   # tomorrow's file, ready for the to-dos about to be given
        report = ("\n\nYour agents today:\n" + orchestrator.status_text(config, now)) if config.get("agents_enabled") else ""
        say("Ready to wrap up the day? Tell me what you need to do tomorrow and how today went." + report, config, now, kind="receipt")
        mark(f"evening:{today}")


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
    orchestrator.recover()   # a task that was running when the daemon last stopped goes back in the queue
    if config.get("dashboard_port"):
        try:
            import dashboard
            dashboard.start_in_background(config["dashboard_port"])
        except OSError as e:
            log("dashboard not started:", repr(e))
    offset = load(OFFSET, None)
    while True:
        try:
            messages, offset = telegram.poll(offset, config)
            save(OFFSET, offset)   # saved before handling, so a crash never replays a message
            for text in messages:
                try:
                    if isinstance(text, dict):   # spoken: transcribe it first
                        text = hear(text["voice"], config)
                        if not text:
                            continue
                    log("message received,", len(text), "characters")
                    handle(text, config)
                except Exception:   # one bad message must not take the rest of the batch with it
                    log("error handling a message\n" + traceback.format_exc())
                    try:
                        telegram.send("Something went wrong handling that message. The log on the computer has the details.", config)
                    except Exception:
                        pass
            config = settings.load()   # re-read each pass, so config edits apply without a restart
            tick(config)
            orchestrator.pump(config, lambda message: say(message, config, dt.datetime.now(), kind="receipt"))
        except Exception:
            log("error\n" + traceback.format_exc())
            time.sleep(15)   # network down or Telegram unreachable: wait and try again


if __name__ == "__main__":
    main()
