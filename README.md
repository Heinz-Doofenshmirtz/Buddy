# buddy

An assistant that lives on your phone and knows your notes. It texts you in the
morning with what your day looks like, gives you a heads-up before things with
a time, sits down with you at night to plan tomorrow, and keeps any link you
send it. It runs on triggers, not only on prompts.

It never reads all of your notes. It is handed the day files around today, and
for anything else it has to search. The only thing it can change is a day
file, through four commands.

## How it works

One small process (`daemon.py`) waits for Telegram messages and watches the
clock. While nothing is happening it makes no model calls. When there is
something to say, it runs the Claude Code CLI with `BUDDY.md` as instructions
and an allow-list of exactly five commands: search, and four day-file writes.

```
phone (Telegram) <-> daemon.py
                       |- a text with a link    -> ingest.py -> saved/ note -> "Saved: <title>"
                       |- any other text        -> buddy.py  -> model, with search + 4 day-file writes
                       |- clock: morning        -> calendar_sync.py -> buddy.py (morning text)
                       |- clock: before a timed event or to-do      -> buddy.py (heads-up)
                       |- clock: evening        -> "Ready to wrap up the day?"

memory.db   <- adapters.py: notes, ChatGPT export, folders of documents (all searched the same way)

notes folder (markdown)
  days/YYYY-MM-DD.md   calendar, to-do, running update, reflection   <- the only files the buddy writes
  saved/               links turned into text                         <- written by ingest.py
  everything else      read through memory.py search, never whole
```

Three ideas hold it together:

1. **Triggers are code, text is the model.** Noticing a message or a due time
   costs nothing; the model is called only to write.
2. **Retrieval instead of reading.** The buddy sees the day files and whatever
   search returns for the question in front of it, not the whole folder.
3. **A narrow set of commands.** The model can run five commands and nothing
   else, so what it can read is bounded by search and what it can change is
   bounded by `day.py`.

| File | What it does |
|---|---|
| `memory.py` | Retrieval. One local SQLite database for every source: documents, chunks, and a full-text index ranked by BM25. Adding is incremental, so re-running on a large export only touches what changed. Vector search comes next. |
| `adapters.py` | One function per kind of source, each yielding documents in the same shape: markdown notes, a ChatGPT export, or any folder of files (Word, PowerPoint, Excel, PDF, text). |
| `ingest.py` | Turns a link into a searchable note: articles, YouTube transcripts, X posts, PDFs, Instagram captions. One extractor per source, all returning the same shape. |
| `day.py` | The day file: calendar, to-do, running update, reflection. Unfinished to-dos carry over. Holds the four write commands. |
| `calendar_sync.py` | Copies events from a private iCal link into the day files. |
| `buddy.py` | Builds the trigger, calls the model, returns the text. |
| `daemon.py` | The always-on loop: messages in, scheduled texts out. |
| `telegram.py` | Sending and long polling. No server or open port. |
| `record.py` | Log IDs and log lines for everything written into the notes. |
| `BUDDY.md` | Who the buddy is and how it talks. Edit this to change its voice. |

## Setup

Needs macOS or Linux, [uv](https://docs.astral.sh/uv/) and the
[Claude Code](https://claude.com/claude-code) CLI, signed in.

    cp config.example.json config.json
    uv sync

1. In Telegram, message @BotFather, send `/newbot`, and put the token it gives
   you in `config.json` as `telegram_token`.
2. Send your new bot any message, run `python3 telegram.py who`, and put your
   chat id in `config.json` as `telegram_chat_id`. The bot ignores every other chat.
3. Optional: Google Calendar -> Settings -> your calendar -> "Secret address in
   iCal format" -> `ical_url`.
4. Set `name`, `record` (your notes folder), `morning_time`, `evening_time`.

Try it without sending anything:

    python3 memory.py build
    python3 buddy.py morning --dry-run
    python3 buddy.py reply "what's on today?" --dry-run

Run it:

    uv run python daemon.py     # in the foreground
    ./install.sh                # macOS: as a service that starts at login and restarts itself

Add more sources to the same database:

    python3 memory.py add chatgpt ~/Me/exports/chatgpt        # folder holding conversations.json
    python3 memory.py add files ~/Me/exports/google/Takeout/Drive --source google-drive
    python3 memory.py stats
    python3 memory.py search "what did I think about X" --source chatgpt

Raw exports go in an `exports/` folder inside your notes folder. The notes
adapter skips that folder; each export is read by its own adapter instead.
To experiment on a copy, set `BUDDY_RECORD=/path/to/notes` and `BUDDY_DB=/path/to/test.db`.

## Talking to it

- Any text: it answers from your day files and notes.
- A link: it saves the page, video transcript, post or PDF into `saved/`.
- At night it asks how the day went; answer in your own words and it files
  tomorrow's to-dos and your reflection.
- `/good` or `/bad` rates its last message.

## Privacy

`config.json` (token, chat id, calendar link) and everything under `state/`
(search index, chat log, run log) stay on your machine and are ignored by git.
Text sent to the model goes through your own Claude Code login.

## Limits

- It runs only while the machine is awake. A morning text missed by up to four
  hours is sent when the machine wakes.
- Search matches words, not meaning.
- Instagram gives a caption at best; there is no video transcription yet.
