# buddy

An assistant that lives on your phone and knows your notes. It texts you in the
morning with what your day looks like, gives you a heads-up before things with
a time, sits down with you at night to plan tomorrow, and keeps any link you
send it. It runs on triggers, not only on prompts.

It never reads all of your notes. It is handed the day files around today, and
for anything else it has to search. The only thing it can change is a day
file. The model has eight tools and nothing else: no shell, no file access.

```
07:30  buddy   Morning. Gym at 9, then the call with Dana at 2. You said last night the
               deck was the thing worrying you, so that's the one to finish before lunch.
               Good luck with the call.
13:30  buddy   Call with Dana in 30. Last time you two spoke you promised her the numbers.
21:30  buddy   Ready to wrap up the day? Tell me what you need to do tomorrow and how today went.
21:34  you     deck went fine. tomorrow: send dana the numbers, book flights. tired but good
21:34  buddy   Saved both for tomorrow and your note on today. Tomorrow is the numbers for
               Dana, then flights.
```

## How it works

One small process (`daemon.py`) waits for Telegram messages and watches the
clock. While nothing is happening it makes no model calls. When there is
something to say, it runs the Claude Code CLI with `BUDDY.md` as instructions,
every built-in tool switched off, and `tools_server.py` as the only source of
tools: `search`, and four day-file writes.

```
                          YOUR PHONE (Telegram)
                                   │
                                   ▼
 ┌────────────────────────── daemon.py ──────────────────────────┐
 │  always running, no model calls while idle                    │
 │                                                               │
 │  INCOMING TEXT                     THE CLOCK                  │
 │  ├─ a link ──────► ingest.py       ├─ morning text            │
 │  ├─ a rating ────► improve.py      ├─ heads-up before a time  │
 │  ├─ /lessons, /forget              ├─ evening sit-down        │
 │  └─ anything else ─┐               ├─ hourly calendar sync    │
 │                    │               └─ chat gone quiet:        │
 │                    │                  "How did I do?"         │
 └────────────────────┼──────────────────────────────────────────┘
                      ▼
                  buddy.py ── builds the prompt: today, yesterday,
                      │       tomorrow, recent chat, learned rules
                      ▼
              Claude (no shell, no file access)
                      │  eight tools only
                      ▼
               tools_server.py
          ┌───────────┴────────────┐
          ▼                        ▼
      memory.py                 day.py
   search the notes       add to-do · done · update · reflect
          │                        │
          ▼                        ▼
   state/memory.db          notes/days/YYYY-MM-DD.md
          ▲
   adapters.py ◄── notes · saved/ links · ChatGPT export · Google Takeout · document folders
```

The notes folder is plain markdown. `days/` holds one file per day (calendar,
to-do, running update, reflection) and is the only place the model can write.
`saved/` holds links turned into text, written by `ingest.py`. Everything else
is read through search, never whole.

### Features

| Feature | What it does | Where |
|---|---|---|
| Morning text | Your calendar and to-dos, written for you | `daemon.py`, `buddy.py` |
| Heads-ups | A nudge before anything with a time | `daemon.py` |
| Evening sit-down | Takes tomorrow's to-dos and a reflection | `day.py` |
| Answers | Replies from your notes, found by search | `memory.py` |
| Calendar | Reads a Google Calendar feed hourly | `calendar_sync.py` |
| Link saving | Articles, PDFs, X posts | `ingest.py` |
| Video transcripts | YouTube, Instagram reels, TikTok | `ingest.py` |
| Image posts | Reads the text printed inside an Instagram carousel | `ingest.py` |
| Resurfacing | The morning text can bring back something you saved long ago that matches today | `buddy.py` |
| Voice messages | Speak instead of typing; transcribed on your machine | `daemon.py`, `ingest.py` |
| Learning from ratings | Asks how it did, logs recurring tasks, keeps rules | `improve.py` |
| Working agents | The buddy manages agents that do longer jobs in the background (jobs, projects, twitter). Their work is graded by a second model, and anything outward waits for your `/approve`. Off by default | `orchestrator.py`, `agents/` |
| Code mode | `/code <task>` runs a full Claude Code session on your computer and texts back the result. Off by default | `codemode.py` |
| Mail | Searches and reads your Gmail, drafts replies, sends only when you type `/send` | `gmail.py` |
| Google Takeout | Unpacks the export and reads mail, Keep, calendar, activity, Chrome, YouTube, tasks and Drive | `takeout.py` |
| Search by meaning | Hybrid search: words (BM25) and vectors, merged by rank | `vectors.py`, `memory.py` |
| Measuring search | Scores each search mode on your own list of questions | `evaluate.py` |

### Dependencies

| Library | Used for |
|---|---|
| [Claude Code](https://claude.com/claude-code) CLI | Writing every message |
| `icalendar`, `recurring-ical-events` | Reading the calendar, including repeating events |
| `trafilatura` | Pulling the readable text out of a web page |
| `youtube-transcript-api` | YouTube captions |
| `yt-dlp` | Downloading a video's audio |
| `faster-whisper` | Turning speech into text on your machine |
| `pypdf` | Reading PDFs |
| `ffmpeg` (system) | Decoding audio |
| `tesseract` (system, optional) | Reading text inside images |
| SQLite FTS5 (in Python) | The search index |
| `onnxruntime`, `tokenizers`, `huggingface-hub`, `numpy` | Running the embedding model (bge-small-en-v1.5) on your machine |

Telegram, the tool server and the search use nothing beyond Python's standard
library.

Three ideas hold it together:

1. **Triggers are code, text is the model.** Noticing a message or a due time
   costs nothing; the model is called only to write.
2. **Retrieval instead of reading.** The buddy sees the day files and whatever
   search returns for the question in front of it, not the whole folder.
3. **Eight tools, no shell.** The model reads web pages you saved, which
   strangers wrote, so it is given as little as possible: it cannot run
   commands or open files. What it can read is bounded by search, and what it
   can change is bounded by four functions in `day.py`.

| File | What it does |
|---|---|
| `memory.py` | Retrieval. One local SQLite database for every source: documents, chunks, a full-text index ranked by BM25, and a vector per chunk. Search is hybrid: both rankings merged by reciprocal rank fusion. Adding is incremental, so re-running on a large export only touches what changed. |
| `vectors.py` | Search by meaning. Embeds chunks with a small local model, scores a question against every vector, and holds the rank-fusion function. |
| `takeout.py` | Google Takeout. `prepare` unpacks the archives, `inventory` shows what arrived, and one reader per Google product turns it into documents. |
| `gmail.py` | Gmail over Google's API with the standard library only: sign-in, search, read, draft a reply, send. The model can search, read and draft; only a command you type sends. |
| `evaluate.py` | Runs a list of questions with known answers through each search mode and prints hit@1, recall@5 and MRR@10. |
| `adapters.py` | One function per kind of source, each yielding documents in the same shape: markdown notes, a ChatGPT export, or any folder of files (Word, PowerPoint, Excel, PDF, text). |
| `improve.py` | Learning from your ratings. After a conversation goes quiet buddy asks for a score out of 5 and what to do differently. One small model call with no tools turns that into two lists: the tasks you ask for repeatedly (with how to do each well) and short rules. Both are added to the instructions on later messages. |
| `orchestrator.py` | The manager layer: a task queue, one headless Claude Code session per agent at a time, a tool profile and model per kind of task, daily cost caps, heartbeats and standing tasks. |
| `agents/<name>/` | One folder per agent: `agent.json` (kinds of task, model, tools, time limit, cap, standing task) and `AGENT.md` (its role and the rubric its work is graded against). |
| `approvals.py` | The proposals queue. What an agent wants sent is shown to you word for word and goes out only on a typed `/approve`. |
| `grade.py` | A different model scores each piece of work against the agent's rubric before you see it. |
| `dashboard.py` | A read-only page on `127.0.0.1:8377`: what each agent is doing, the queue, heartbeats, costs, grades. |
| `runner.py` | Starts, times out and stops a headless session; shared by code mode and the orchestrator. |
| `evals/agents_eval.py` | An Inspect AI task that re-runs a fixed set of agent tasks, to tell whether a change to an agent helped. |
| `codemode.py` | Code mode: a text starting with `/code` goes to a Claude Code session that can change files, run commands and use the web. One task at a time on its own thread, with a time limit and a daily cap. |
| `ingest.py` | Turns a link into a searchable note: articles, YouTube videos, Instagram reels, X posts, PDFs. Videos become transcripts: captions when YouTube has them, otherwise the audio is downloaded (yt-dlp) and transcribed on your machine (Whisper). One extractor per source, all returning the same shape. |
| `day.py` | The day file: calendar, to-do, running update, reflection. Unfinished to-dos carry over. Holds the four write commands. |
| `calendar_sync.py` | Copies events from a private iCal link into the day files. |
| `buddy.py` | Builds the trigger, calls the model, returns the text. |
| `tools_server.py` | The model's eight tools, served over MCP. Arguments arrive as JSON and go straight to Python functions. |
| `daemon.py` | The always-on loop: messages in, scheduled texts out. |
| `telegram.py` | Sending and long polling. No server or open port. |
| `record.py` | Log IDs and log lines for everything written into the notes. |
| `BUDDY.md` | Who the buddy is and how it talks. Edit this to change its voice. |

## Setup

Needs macOS or Linux, [uv](https://docs.astral.sh/uv/) and the
[Claude Code](https://claude.com/claude-code) CLI, signed in. Video
transcription also needs `ffmpeg`.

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
    python3 memory.py add files ~/Documents/papers --source papers
    python3 memory.py stats
    python3 memory.py search "what did I think about X" --source chatgpt

A Google Takeout export (takeout.google.com) has its own three steps:

    python3 takeout.py prepare ~/Downloads             # unpack takeout-*.zip into <notes>/exports/google
    python3 takeout.py inventory                       # what arrived, and what will and will not be read
    python3 memory.py add takeout ~/Me/exports/google  # index it

Mail is read as one document per conversation, without quoted replies, and
without anything Gmail filed as promotions, social, updates, forums, spam or
trash. Photos, videos and contacts are not read.

Search by meaning is off until chunks have vectors. The first run downloads
the model (133 MB) and embeds about 20 chunks a second on a laptop; later runs
only embed what is new:

    python3 memory.py embed
    python3 memory.py search "what am I aiming for" --mode hybrid   # or bm25, vector
    python3 evaluate.py --show-misses                  # needs state/eval.jsonl; see eval.example.jsonl

Raw exports go in an `exports/` folder inside your notes folder. The notes
adapter skips that folder; each export is read by its own adapter instead.
To experiment without touching your real notes or index, point both at a
scratch location: `BUDDY_RECORD=/path/to/notes-copy BUDDY_STATE=/path/to/scratch-state`.

Tests (no model or network needed):

    python3 -m unittest discover tests

## Your notes folder

Any folder of markdown files works for search. The buddy itself adds three
things to it:

- `days/YYYY-MM-DD.md`: one file per day with `## Calendar`, `## To-do`,
  `## Running update` and `## Reflection` sections. Created as needed.
- `saved/`: one note per link you send.
- `LOG.md`: one line per thing the buddy wrote, newest first, with an ID like
  `S-20261227-2130-03`, the time, and where it came from. The same ID ends the
  line it refers to, so every entry can be traced. Created if missing.

A day runs until 04:00 (`day_starts`), so a reply after midnight still belongs
to the evening it answers.

## Talking to it

- Any text: it answers from your day files and notes.
- A voice message: it is transcribed on your machine, shown back to you as
  "Heard: ...", and then treated exactly like a text.
- A rating: a few minutes after its last reply buddy asks "How did I do?".
  Answer `4`, or `2 too long, lead with the answer`, or `/skip`. `/lessons`
  shows what it has learned and `/forget 3` drops a rule.
- A link: it saves the page, post or PDF into `saved/`. A YouTube video or
  Instagram reel is saved as its transcript, plus the caption for a reel.
- At night it asks how the day went; answer in your own words and it files
  tomorrow's to-dos and your reflection.
- `/good` or `/bad` rates its last message.
- Mail: ask it about your email, or to answer one. It shows you the draft word
  for word, with who it goes to. `/send 2` sends draft 2, `/discard 2` drops
  it, `/drafts` lists what is waiting.
- Code mode, once `"code_enabled": true` is in `config.json`: `/code fix the
  failing test in my project` hands the task to a full Claude Code session in
  your notes folder (or `code_dir`) and texts you the result. The next `/code`
  carries on the same session, `/code new ...` starts a fresh one, `/code stop`
  cancels, and `/code` alone says what is running. The buddy keeps answering
  ordinary texts while a task runs.

## Agents

```
 you ──► buddy (manager) ──► task queue ──► jobs / projects / twitter ──► work
  ▲                                                   │
  └── report + proposals ◄── grader (another model) ◄─┘
```

Turn them on with `"agents_enabled": true` in `config.json`.

- Ask the buddy in plain words ("find me internships like the ones on my list")
  and it queues a task for the right agent, or queue one yourself:
  `/task jobs check which roles on my tracker are still open`, or with a kind,
  `/task twitter draft: the post about the cache`.
- Each agent works on one task at a time. When it finishes you get a short
  report with the grade, the time and the cost, then each proposal in full.
- `/approve 3` or `/reject 3 too salesy`. A rejection's reason is given to that
  agent on its later tasks, in your words. `/proposals` lists what is waiting
  and `/show 3` shows one again.
- `/agents` is the scoreboard; `http://127.0.0.1:8377` on the computer is the
  same thing as a live page. `/stop jobs` cancels what an agent is doing.
- With `"agents_routines": true` each agent also queues its own standing task
  every heartbeat (hours are in its `agent.json`).
- What you want from each agent goes in `agents/<name>/goals.md` in your notes
  folder. It is added to that agent's instructions on every task.

What each kind of task can do is fixed in code by its profile: `none` (no
tools), `research` (files and the web) or `shell` (also commands, in Claude
Code's auto permission mode). No profile can send, post or submit. An approved
email is sent by `gmail.py`; an approved post or application is handed back to
you to post or submit yourself.

Costs: each agent has a daily cap and all agents share one
(`agents_daily_cap_usd`, default $2.50). On the first real runs here a scan on
Haiku cost $0.04 and a draft on Sonnet $0.13 to $0.20, grading included.

To add an agent, add a folder under `agents/` with those two files. To test a
change to one:

```
uv run --group eval inspect eval evals/agents_eval.py --model mockllm/model
```

## Privacy

`config.json` (token, chat id, calendar link) and everything under `state/`
(search index, chat log, run log, Google sign-in) stay on your machine and are ignored by git.
Text sent to the model goes through your own Claude Code login.

## Security notes

- The bot answers one chat id and ignores everyone else.
- Saved pages are untrusted text. The model is told to treat them as
  information, and, more to the point, has no tool that could do harm if it
  were talked into something: no shell, no file reads, no network.
- Mail is where a mistake would cost the most, because email is written by
  strangers and the model reads it. The model has no tool that sends. It can
  only draft a reply inside an existing conversation, and the code, not the
  model, decides who that reply goes to. Sending is a command you type, which
  the daemon carries out without consulting the model, after showing you the
  draft from its own records. Google is asked for permission to read mail and
  to write drafts and send; not to delete or change mail.
- Agents read the web, so assume one will be told to misbehave by a page it
  reads. What bounds the damage is not the instruction to ignore such text but
  what the session can do: it has no connectors and no tool that sends, and
  everything outward stops at the proposals queue, which only your typed
  `/approve` empties. The buddy itself can queue tasks but cannot approve.
- Code mode and `shell` tasks are the places a model can run commands. Code mode is separate from
  everything above and off until you turn it on. It starts only from a `/code`
  message in your own chat; nothing the buddy reads (a saved link, an email, a
  note) can reach it, and links in a `/code` message are not fetched by the
  buddy first. The session runs in Claude Code's `auto` permission mode, which
  checks risky actions before they run, and is told to stop and ask before
  anything that cannot be undone. Be clear about what this means: whoever
  controls your Telegram account can run commands on your computer while it is
  on. Protect the account with two-step verification, or leave code mode off.
- An earlier version gave the model a shell limited by an allow-list of
  command prefixes. That turned out to depend on the permission mode the CLI
  happened to be running in, so it was replaced with the tool server.

## Limits

- It runs only while the machine is awake. A morning text missed by up to four
  hours is sent when the machine wakes.
- Search matches words only, until `memory.py embed` has been run; chunks added
  after that are found by words until it is run again.
- The Takeout readers follow Google's documented formats and are tested on
  hand-built examples. Run `takeout.py inventory` on a real export to see what
  each product folder holds before indexing it.
- Transcribing a video needs `ffmpeg` installed, downloads a speech model on
  first use (about 500 MB for the default `small`), and takes roughly a tenth
  of the video's length. Videos over three hours are refused. Private or
  login-only reels need `cookies_from_browser` set in `config.json`.

## License

MIT. See `LICENSE`.
