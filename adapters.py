"""Adapters: one per kind of source. Each turns its source into the same thing.

An adapter is a function that yields documents:

    {"key":      a stable name for this document inside its source,
     "source":   where it came from: me, saved, chatgpt, google-drive, ...
     "title":    a human title,
     "date":     YYYY-MM-DD, or "" if unknown,
     "location": a path or link back to the original,
     "sections": [(heading, text), ...]}      # the document, already cut at its natural seams

memory.py does the rest (chunking, hashing, indexing) the same way for every
source. Adding a source means writing one function here and listing it in
ADAPTERS; nothing else changes.
"""
import datetime as dt
import html
import json
import pathlib
import re
import zipfile
from xml.etree import ElementTree

SKIP_NOTES = {"CLAUDE.md", "LOG.md", "INDEX.md"}   # rules and indexes, not memories
SKIP_FOLDERS = {"exports"}                         # raw exports live here; their own adapters read them


def note_paths(folder):
    """The markdown notes in the notes folder, leaving out rule files and raw exports."""
    folder = pathlib.Path(folder).expanduser()
    return sorted(p for p in folder.rglob("*.md")
                  if p.name not in SKIP_NOTES and p.relative_to(folder).parts[0] not in SKIP_FOLDERS)


# ---------- me: the notes folder ----------

def note_date(path, text):
    """A note's date: its 'Sent:', 'Date:' or 'Last updated:' line, else the date in its filename."""
    m = (re.search(r"^Sent:\s*(\d{4}-\d{2}-\d{2})", text[:600], re.M)      # a saved link: when it was sent
         or re.search(r"^(?:Date|Last updated):\s*(\d{4}-\d{2}-\d{2})", text, re.M))
    if m:
        return m.group(1)
    m = re.search(r"\d{4}-\d{2}-\d{2}", path.name)
    return m.group(0) if m else ""


def me(folder):
    """Markdown notes. One document per file, one section per '## heading'."""
    folder = pathlib.Path(folder).expanduser()
    for path in note_paths(folder):
        text = path.read_text(errors="replace")
        rel = str(path.relative_to(folder))
        title = re.search(r"^# (.+)$", text, re.M)
        parts = re.split(r"^## (.+)$", text, flags=re.M)
        yield {
            "key": rel,
            "source": "saved" if rel.startswith("saved/") else "me",   # saved/ holds other people's words
            "title": title.group(1).strip() if title else path.stem,
            "date": note_date(path, text),
            "location": rel,
            "sections": [("", parts[0])] + [(h.strip(), b) for h, b in zip(parts[1::2], parts[2::2])],
        }


# ---------- chatgpt: the data export ----------

def _message_text(message):
    """The readable text of one ChatGPT message, or '' for anything that is not prose."""
    content = message.get("content") or {}
    if content.get("content_type") not in ("text", "multimodal_text"):
        return ""   # code-interpreter runs, browsing results, system notes
    parts = [p if isinstance(p, str) else p.get("text", "") if isinstance(p, dict) else "" for p in content.get("parts") or []]
    return "\n".join(p for p in parts if p).strip()


def _thread(conversation):
    """A conversation is stored as a tree (every edit or regenerated answer adds a
    branch). Walk up from the final message to the root to get the one thread
    that was actually kept, oldest message first."""
    mapping, node, thread = conversation.get("mapping") or {}, conversation.get("current_node"), []
    if node not in mapping:   # no marker for the final message: take the last leaf instead
        parents = {n.get("parent") for n in mapping.values()}
        leaves = [k for k in mapping if k not in parents]
        node = leaves[-1] if leaves else None
    while node and node in mapping:
        message = mapping[node].get("message")
        if message:
            thread.append(message)
        node = mapping[node].get("parent")
    return thread[::-1]


def chatgpt(path):
    """ChatGPT export. One document per conversation, one section per exchange:
    what I asked, then what it answered. My question is the section's heading,
    so a search for my own words finds the exchange."""
    path = pathlib.Path(path).expanduser()
    files = [path] if path.is_file() else sorted(path.rglob("conversations*.json"))
    for file in files:
        data = json.loads(file.read_text())
        if isinstance(data, dict):   # some exports wrap the list
            data = data.get("conversations") or []
        for conversation in data:
            if not isinstance(conversation, dict):
                continue
            sections, question, answer = [], "", []
            for message in _thread(conversation):
                role, text = (message.get("author") or {}).get("role"), _message_text(message)
                if not text or role not in ("user", "assistant"):
                    continue
                if role == "user":
                    if question or answer:
                        sections.append((question, answer))
                    question, answer = text, []
                else:
                    answer.append(text)
            if question or answer:
                sections.append((question, answer))
            if not sections:
                continue
            created = conversation.get("create_time")
            cid = conversation.get("conversation_id") or conversation.get("id") or ""
            yield {
                "key": cid or f"{file.name}:{conversation.get('title')}:{created}",
                "source": "chatgpt",
                "title": conversation.get("title") or "Untitled chat",
                "date": f"{dt.datetime.fromtimestamp(created):%Y-%m-%d}" if created else "",
                "location": f"https://chatgpt.com/c/{cid}" if cid else str(file),
                "sections": [(" ".join(q.split())[:120], f"Me: {q}\n\nChatGPT: " + "\n\n".join(a)) for q, a in sections],
            }


# ---------- files: any folder of documents (a Google Drive export, for one) ----------

def _docx(path):
    """Word: the text lives in word/document.xml inside the zip, one <w:p> per paragraph."""
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    root = ElementTree.fromstring(zipfile.ZipFile(path).read("word/document.xml"))
    return "\n".join("".join(t.text or "" for t in p.iter(ns + "t")) for p in root.iter(ns + "p"))


def _pptx(path):
    """PowerPoint: one XML file per slide; the text is in <a:t> runs."""
    ns = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
    archive, slides = zipfile.ZipFile(path), []
    names = sorted((n for n in archive.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
                   key=lambda n: int(re.search(r"\d+", n.rsplit("/", 1)[1]).group()))
    for i, name in enumerate(names, 1):
        text = " ".join(t.text or "" for t in ElementTree.fromstring(archive.read(name)).iter(ns + "t"))
        slides.append(f"Slide {i}: {text}")
    return "\n".join(slides)


def _xlsx(path):
    """Excel: cell text is pooled in xl/sharedStrings.xml. Numbers are left out; the words are what search needs."""
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    archive = zipfile.ZipFile(path)
    if "xl/sharedStrings.xml" not in archive.namelist():
        return ""
    root = ElementTree.fromstring(archive.read("xl/sharedStrings.xml"))
    return "\n".join("".join(t.text or "" for t in si.iter(ns + "t")) for si in root.iter(ns + "si"))


def _pdf(path):
    import pypdf
    return "\n\n".join((page.extract_text() or "") for page in pypdf.PdfReader(str(path)).pages)


def strip_html(text):
    """HTML to readable text: scripts and styles dropped, tags removed, line breaks kept."""
    text = re.sub(r"(?is)<(script|style).*?</\1>", " ", text)
    text = re.sub(r"(?i)<(br|/p|/div|/tr|/li|/h\d)\b[^>]*>", "\n", text)
    text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    return re.sub(r"[ \t]+", " ", text)


def _html(path):
    return strip_html(path.read_text(errors="replace"))


def _plain(path):
    return path.read_text(errors="replace")


READERS = {".docx": _docx, ".pptx": _pptx, ".xlsx": _xlsx, ".pdf": _pdf, ".html": _html, ".htm": _html,
           ".txt": _plain, ".md": _plain, ".csv": _plain, ".json": _plain, ".tex": _plain, ".py": _plain}
MAX_FILE_BYTES = 40 * 1024 * 1024


def files(folder, source="files", report=None):
    """Any folder of documents. One document per file; unreadable or unknown
    types are counted in `report` instead of stopping the run."""
    folder = pathlib.Path(folder).expanduser()
    report = report if report is not None else {}
    for path in sorted(p for p in folder.rglob("*") if p.is_file() and not p.name.startswith(".")):
        reader = READERS.get(path.suffix.lower())
        if reader is None or path.stat().st_size > MAX_FILE_BYTES:
            kind = path.suffix.lower() or "(no extension)"
            report[f"skipped {kind}"] = report.get(f"skipped {kind}", 0) + 1
            continue
        try:
            text = reader(path)
        except Exception:
            report[f"failed {path.suffix.lower()}"] = report.get(f"failed {path.suffix.lower()}", 0) + 1
            continue
        if not text.strip():
            report["empty"] = report.get("empty", 0) + 1
            continue
        yield {
            "key": str(path.relative_to(folder)),
            "source": source,
            "title": path.stem,
            "date": f"{dt.datetime.fromtimestamp(path.stat().st_mtime):%Y-%m-%d}",
            "location": str(path),
            "sections": [("", text)],
        }


def takeout(folder):
    """A Google Takeout export. Its readers live in takeout.py, one per Google product."""
    import takeout as google_takeout   # imported here because takeout.py imports this module
    yield from google_takeout.documents(folder)


ADAPTERS = {"me": me, "chatgpt": chatgpt, "files": files, "takeout": takeout}
