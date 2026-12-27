# buddy

An agent that texts you about your day, the way a friend who lives with you
would, and answers when you check in. It runs on a trigger, not on a prompt.

It never reads all of your notes. It is handed today's day file, and for
anything else it has to search. Search is its only tool, so it cannot open or
change files.

## Parts

- `memory.py`: retrieval. Splits a folder of markdown notes into chunks and
  ranks them by keyword match (SQLite FTS5, BM25). Vector search comes next.
- `day.py`: the day file. One markdown note per day with a calendar, a to-do
  list and a running update; unfinished to-dos carry over.
- `buddy.py`: runs the Claude Code CLI with `BUDDY.md` as its instructions and
  the search command as its only tool, then delivers the message.
- `BUDDY.md`: who the buddy is and how it talks. Edit this to change its voice.

## Setup

Needs Python 3.10+ and the [Claude Code](https://claude.com/claude-code) CLI. No other dependencies.

    cp config.example.json config.json    # then set your name, notes folder and channel
    python3 memory.py build
    python3 buddy.py morning --dry-run
    python3 buddy.py reply "what's on today?" --dry-run

Channels: `print` (default), `notify` (macOS notification), `imessage` (macOS
Messages; set `imessage_handle`).

Your `config.json` and everything under `state/` (the search index and the log
of messages) stay on your machine and are ignored by git.
