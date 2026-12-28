#!/usr/bin/env python3
"""Google Takeout: get the export ready, see what is in it, and read it.

    python3 takeout.py prepare ~/Downloads     # unpack takeout-*.zip into the notes folder's exports/google
    python3 takeout.py inventory               # what arrived, product by product, and what will be read
    python3 memory.py add takeout ~/Me/exports/google     # index it

Takeout is one folder per Google product, each in its own format. This file has
one reader per product; every reader yields documents in the shape adapters.py
describes, so memory.py indexes them like any other source.

    Mail          one mbox file           -> one document per conversation, one section per message
    Keep          one JSON file per note  -> one document per note
    Calendar      one .ics per calendar   -> one document per calendar per month
    My Activity   JSON or HTML per product-> one document per product per month, one section per day
    Chrome        History.json            -> one document per month, one section per day
    YouTube       watch and search history-> one document per month, one section per day
    Tasks         Tasks.json              -> one document per list
    Drive         your files              -> one document per file (adapters.files)

Small records (a search, a page visit, a calendar event) are grouped by month
because a single one is too short to be worth a search result of its own, and
a day of them read together says what I was doing.

Left out on purpose: photos and videos (nothing to search), contacts (other
people's details), and mail that Gmail filed as promotions, social, updates,
forums, spam or trash. `inventory` lists everything that is skipped.
"""
import argparse
import collections
import datetime as dt
import email
import email.policy
import email.utils
import html
import json
import mailbox
import os
import pathlib
import re
import tarfile
import zipfile

import adapters
import settings

MEDIA = {".jpg", ".jpeg", ".png", ".heic", ".gif", ".webp", ".mp4", ".mov", ".m4v", ".avi", ".mp3", ".wav", ".m4a"}
SKIP_MAIL_LABELS = {"spam", "trash", "category promotions", "category social", "category updates", "category forums"}
MAX_MESSAGE_CHARS = 8000      # one very long email should not crowd out the rest of its conversation
MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}


def default_folder():
    return settings.load()["record"] / "exports" / "google"


def takeout_root(folder):
    """The folder that holds the product folders: `folder/Takeout` if present, else `folder`."""
    folder = pathlib.Path(folder).expanduser()
    return folder / "Takeout" if (folder / "Takeout").is_dir() else folder


# ---------- prepare: unpack the archives ----------

def prepare(downloads, dest, keep_media=False):
    """Unpack every takeout-*.zip / .tgz found in `downloads` into `dest`.

    Google splits a large export into numbered archives that all start with a
    `Takeout/` folder, so unpacking them into one place puts it back together.
    Members are written only inside `dest` (a name with `..` or a leading slash
    is refused). Photos and videos are left in the archive unless keep_media.
    Unpacking again is safe: a file already there with the same size is skipped.
    Each file keeps the date it was last changed, which is the date search shows.
    """
    downloads, dest = pathlib.Path(downloads).expanduser(), pathlib.Path(dest).expanduser()
    archives = sorted(p for p in downloads.iterdir()
                      if re.match(r"takeout-.*\.(zip|tgz|tar\.gz)$", p.name, re.I))
    counts = collections.Counter(archives=len(archives))
    for archive in archives:
        if archive.suffix.lower() == ".zip":
            with zipfile.ZipFile(archive) as z:
                members = [(i.filename, i.file_size, i, dt.datetime(*i.date_time).timestamp())
                           for i in z.infolist() if not i.is_dir()]
                opener = z.open
                _unpack(members, opener, dest, keep_media, counts)
        else:
            with tarfile.open(archive) as t:
                members = [(m.name, m.size, m, m.mtime) for m in t if m.isfile()]
                _unpack(members, t.extractfile, dest, keep_media, counts)
    return dict(counts)


def _unpack(members, opener, dest, keep_media, counts):
    root = dest.resolve()
    for name, size, handle, modified in members:
        target = (dest / name).resolve()
        if root not in target.parents:
            counts["refused (outside the folder)"] += 1
            continue
        if not keep_media and pathlib.PurePosixPath(name).suffix.lower() in MEDIA:
            counts["media left in the archive"] += 1
            continue
        if target.exists() and target.stat().st_size == size:
            os.utime(target, (modified, modified))   # keep the date the file was last changed
            counts["already there"] += 1
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        with opener(handle) as source, open(target, "wb") as out:
            while block := source.read(1 << 20):
                out.write(block)
        os.utime(target, (modified, modified))
        counts["unpacked"] += 1


# ---------- shared: small timed records grouped by month ----------

def monthly(records, source, label, where):
    """Group (datetime, line) records into one document per month, one section per day."""
    months = collections.defaultdict(lambda: collections.defaultdict(list))
    for when, line in records:
        months[f"{when:%Y-%m}"][f"{when:%Y-%m-%d}"].append((when, line))
    for month, days in sorted(months.items()):
        sections = []
        for day, items in sorted(days.items()):
            lines, last = [], None
            for when, line in sorted(items, key=lambda item: item[0]):
                if line != last:   # reloading a page or repeating a search adds nothing
                    lines.append(f"{when:%H:%M} {line}")
                last = line
            sections.append((day, "\n".join(lines)))
        yield {"key": f"{label}/{month}", "source": source, "title": f"{label}, {month}",
               "date": sorted(days)[-1], "location": str(where), "sections": sections}


# ---------- Mail ----------

def _body(message):
    """The words of one email: the plain-text part, else the HTML part with tags removed."""
    try:
        part = message.get_body(preferencelist=("plain", "html"))
        text = part.get_content() if part else ""
    except Exception:   # a broken encoding or an attachment-only message
        return ""
    if part is not None and part.get_content_type() == "text/html":
        text = adapters.strip_html(text)
    return _own_words(text)


def _own_words(text):
    """Drop the quoted earlier messages under a reply, which the conversation already holds."""
    kept = []
    for line in text.splitlines():
        if re.match(r"^\s*(On .{5,120} wrote:|-{3,}\s*(Original|Forwarded) [Mm]essage\s*-{3,}|From: .+)$", line):
            break
        if not line.lstrip().startswith(">"):
            kept.append(line.rstrip())
    return re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()[:MAX_MESSAGE_CHARS]


def _when(message):
    try:
        when = email.utils.parsedate_to_datetime(message["Date"])
        return when.astimezone().replace(tzinfo=None) if when.tzinfo else when
    except Exception:
        return None


def mail(root, all_mail=False):
    """Gmail. One document per conversation, one section per message, oldest first.

    Gmail writes each message's labels in an X-Gmail-Labels header and its
    conversation in X-GM-THRID. A message is kept if I sent it, or if none of
    its labels is in SKIP_MAIL_LABELS.
    """
    for path in sorted(root.rglob("*.mbox")):
        threads = collections.defaultdict(list)
        box = mailbox.mbox(str(path), factory=lambda f: email.message_from_binary_file(f, policy=email.policy.default),
                           create=False)
        for message in box:
            labels = {label.strip().lower() for label in str(message.get("X-Gmail-Labels", "")).split(",")}
            if not all_mail and "sent" not in labels and labels & SKIP_MAIL_LABELS:
                continue
            body, when = _body(message), _when(message)
            if not body or when is None:
                continue
            thread = str(message.get("X-GM-THRID") or message.get("Message-ID") or f"{when}{message.get('Subject')}")
            threads[thread].append((when, str(message.get("From", "")), str(message.get("Subject", "")).strip(),
                                    str(message.get("Message-ID", "")).strip("<> \n"), body))
        box.close()
        for thread, messages in threads.items():
            messages.sort(key=lambda m: m[0])
            subject = re.sub(r"^((re|fwd?):\s*)+", "", messages[0][2], flags=re.I) or "(no subject)"
            first_id = messages[0][3]
            yield {
                "key": thread, "source": "google-mail", "title": subject, "date": f"{messages[-1][0]:%Y-%m-%d}",
                "location": f"https://mail.google.com/mail/u/0/#search/rfc822msgid%3A{first_id}" if first_id else str(path),
                "sections": [(f"{email.utils.parseaddr(sender)[0] or sender} · {when:%Y-%m-%d %H:%M}", body)
                             for when, sender, _, _, body in messages],
            }


# ---------- Keep ----------

def keep(root):
    """Google Keep. One JSON file per note; trashed notes are left out."""
    for path in sorted(root.rglob("*.json")):
        try:
            note = json.loads(path.read_text(errors="replace"))
        except ValueError:
            continue
        if not isinstance(note, dict) or note.get("isTrashed"):
            continue
        items = [f"[{'x' if item.get('isChecked') else ' '}] {item.get('text', '')}" for item in note.get("listContent") or []]
        text = "\n".join(filter(None, [note.get("textContent", ""), "\n".join(items)]))
        if not text.strip():
            continue
        edited = note.get("userEditedTimestampUsec") or note.get("createdTimestampUsec")
        labels = ", ".join(label.get("name", "") for label in note.get("labels") or [])
        yield {"key": path.name, "source": "google-keep", "title": note.get("title") or path.stem,
               "date": f"{dt.datetime.fromtimestamp(edited / 1e6):%Y-%m-%d}" if edited else "",
               "location": str(path), "sections": [(labels, text)]}


# ---------- Calendar ----------

def calendar(root):
    """Past and future events from each .ics file, grouped by month."""
    import icalendar
    for path in sorted(root.rglob("*.ics")):
        records = []
        for event in icalendar.Calendar.from_ical(path.read_bytes()).walk("VEVENT"):
            start = getattr(event.get("DTSTART"), "dt", None)
            if start is None:
                continue
            when = start if isinstance(start, dt.datetime) else dt.datetime.combine(start, dt.time())
            when = when.astimezone().replace(tzinfo=None) if when.tzinfo else when
            parts = [str(event.get("SUMMARY", "")).strip()]
            if event.get("LOCATION"):
                parts.append(f"at {event['LOCATION']}")
            if event.get("RRULE"):
                parts.append("(repeats)")
            if event.get("DESCRIPTION"):
                parts.append("— " + " ".join(adapters.strip_html(str(event["DESCRIPTION"])).split())[:300])
            records.append((when, " ".join(p for p in parts if p)))
        yield from monthly(records, "google-calendar", f"Calendar {path.stem}", path)


# ---------- My Activity, Chrome, YouTube: things I searched for, opened or watched ----------

def _activity_time(text):
    """Takeout writes times as 2026-12-27T17:02:11.000Z in JSON and 'Dec 27, 2026, 5:02:11 PM CST' in HTML."""
    try:
        return dt.datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone().replace(tzinfo=None)
    except ValueError:
        pass
    m = re.search(r"([A-Z][a-z]{2})[a-z]* (\d{1,2}), (\d{4}),? (\d{1,2}):(\d{2})(?::\d{2})?\s*([AP]M)?", text.replace("\u202f", " "))
    if not m or m.group(1).lower() not in MONTHS:
        return None
    hour = int(m.group(4)) % 12 + (12 if m.group(6) == "PM" else 0) if m.group(6) else int(m.group(4))
    return dt.datetime(int(m.group(3)), MONTHS[m.group(1).lower()], int(m.group(2)), hour, int(m.group(5)))


def _activity_json(path):
    data = json.loads(path.read_text(errors="replace"))
    for item in data if isinstance(data, list) else []:
        when = _activity_time(str(item.get("time", "")))
        title = " ".join(str(item.get("title", "")).split())
        if when is None or not title:
            continue
        extra = ", ".join(s.get("name", "") for s in item.get("subtitles") or [] if s.get("name"))
        link = item.get("titleUrl", "")
        yield when, " · ".join(p for p in (title, extra, link) if p)


def _activity_html(path):
    """The HTML version is one long page of cards. Each card's first text cell holds
    the action, a link, and the time on its last line."""
    page = path.read_text(errors="replace")
    for card in page.split('class="outer-cell')[1:]:
        cell = re.search(r'class="content-cell[^"]*mdl-typography--body-1"[^>]*>(.*?)</div>', card, re.S)
        if not cell:
            continue
        link = re.search(r'href="([^"]+)"', cell.group(1))
        lines = [" ".join(html.unescape(re.sub(r"<[^>]+>", " ", part)).split())
                 for part in re.split(r"<br\s*/?>", cell.group(1))]
        lines = [line for line in lines if line]
        when = _activity_time(lines[-1]) if lines else None
        if when is None or len(lines) < 2:
            continue
        yield when, " · ".join(lines[:-1] + ([html.unescape(link.group(1))] if link else []))


def activity(root, source="google-activity"):
    """Every MyActivity / *history* file under this folder, grouped by product and month."""
    for path in sorted(p for p in root.rglob("*") if p.suffix.lower() in (".json", ".html")
                       and re.search(r"activity|history", p.name, re.I)):
        reader = _activity_json if path.suffix.lower() == ".json" else _activity_html
        try:
            records = list(reader(path))
        except ValueError:
            continue
        product = path.parent.name if path.parent != root else path.stem
        label = f"{root.name}: {product}" if product != root.name else root.name
        yield from monthly(records, source, label, path)


def chrome(root):
    """Chrome keeps history as {"Browser History": [{title, url, time_usec}, ...]}."""
    for path in sorted(root.rglob("*History*.json")):
        data = json.loads(path.read_text(errors="replace"))
        records = [(dt.datetime.fromtimestamp(visit["time_usec"] / 1e6), f"{visit.get('title') or ''} · {visit.get('url', '')}".strip(" ·"))
                   for visit in (data.get("Browser History") or [] if isinstance(data, dict) else [])
                   if visit.get("time_usec")]
        yield from monthly(records, "google-chrome", "Chrome history", path)


def youtube(root):
    yield from activity(root, "google-youtube")


# ---------- Tasks ----------

def tasks(root):
    for path in sorted(root.rglob("*.json")):
        data = json.loads(path.read_text(errors="replace"))
        for task_list in (data.get("items") or [] if isinstance(data, dict) else []):
            lines, newest = [], ""
            for task in task_list.get("items") or []:
                done = "x" if task.get("status") == "completed" else " "
                due = f" (due {task['due'][:10]})" if task.get("due") else ""
                notes = f" — {task['notes']}" if task.get("notes") else ""
                lines.append(f"[{done}] {task.get('title', '')}{due}{notes}")
                newest = max(newest, str(task.get("updated", ""))[:10])
            if lines:
                yield {"key": f"{path.name}:{task_list.get('title')}", "source": "google-tasks",
                       "title": f"Tasks: {task_list.get('title') or 'list'}", "date": newest,
                       "location": str(path), "sections": [("", "\n".join(lines))]}


def drive(root):
    yield from adapters.files(root, "google-drive")


# ---------- which reader takes which product folder ----------

READERS = [   # (start of the folder's name, lower case) -> reader
    ("mail", mail), ("keep", keep), ("calendar", calendar), ("my activity", activity),
    ("chrome", chrome), ("youtube", youtube), ("tasks", tasks), ("drive", drive),
]


def reader_for(name):
    return next((reader for prefix, reader in READERS if name.lower().startswith(prefix)), None)


def documents(folder=None):
    """Every document in the export, product by product."""
    root = takeout_root(folder or default_folder())
    for product in sorted(p for p in root.iterdir() if p.is_dir()) if root.is_dir() else []:
        reader = reader_for(product.name)
        if reader:
            yield from reader(product)


def inventory(folder=None):
    """One row per product folder: files, size, and whether it will be read."""
    root = takeout_root(folder or default_folder())
    rows = []
    for product in sorted(p for p in root.iterdir() if p.is_dir()) if root.is_dir() else []:
        paths = [p for p in product.rglob("*") if p.is_file()]
        kinds = collections.Counter(p.suffix.lower() or "(none)" for p in paths)
        reader = reader_for(product.name)
        rows.append((product.name, len(paths), sum(p.stat().st_size for p in paths),
                     f"read as {reader.__name__}" if reader else "skipped: no reader",
                     ", ".join(f"{n} {k}" for k, n in kinds.most_common(4))))
    return rows


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("prepare", help="unpack takeout archives into the notes folder")
    p.add_argument("downloads", nargs="?", default="~/Downloads")
    p.add_argument("--to", default=None, help="where to unpack (default: <notes>/exports/google)")
    p.add_argument("--keep-media", action="store_true", help="also unpack photos and videos")
    i = sub.add_parser("inventory", help="what is in the export and what will be read")
    i.add_argument("folder", nargs="?", default=None)
    args = ap.parse_args()

    if args.cmd == "prepare":
        counts = prepare(args.downloads, args.to or default_folder(), args.keep_media)
        print(", ".join(f"{k}: {v}" for k, v in counts.items()) or "nothing to do")
        if not counts.get("archives"):
            print(f"no takeout-*.zip or .tgz found in {args.downloads}")
    else:
        rows = inventory(args.folder)
        if not rows:
            print(f"nothing in {takeout_root(args.folder or default_folder())} yet")
        for name, count, size, verdict, kinds in rows:
            print(f"{name:<32}{count:>7} files {size / 1e6:>9.1f} MB   {verdict:<22} {kinds}")


if __name__ == "__main__":
    main()
