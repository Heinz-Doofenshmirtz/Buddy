#!/usr/bin/env python3
"""Ingest: turn a link into a searchable note in <notes folder>/saved.

    uv run python ingest.py https://example.com/some-article

Each kind of link has its own extractor, and every extractor returns the same
thing: a title and plain text. That one shape is what makes a new source cheap
to add: write one function and list it in `extract`.

    article    the readable text of a web page
    youtube    the video's transcript
    x          the text of a post
    pdf        the text of the document
    instagram  the caption, when the page exposes it (no video transcript yet)
"""
import datetime as dt
import html
import io
import json
import re
import sys
import urllib.parse
import urllib.request

import record
import settings

MAX_CHARS = 60_000             # keep one saved note to a readable size
MAX_BYTES = 30 * 1024 * 1024   # never download more than this from a link
AGENT = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15"}


def get(url, timeout=30):
    with urllib.request.urlopen(urllib.request.Request(url, headers=AGENT), timeout=timeout) as r:
        body = r.read(MAX_BYTES + 1)
        if len(body) > MAX_BYTES:
            raise ValueError("that link is larger than 30 MB; not saved")
        return body, r.headers.get("Content-Type", "")


def get_json(url):
    return json.loads(get(url)[0])


def kind_of(url):
    host = urllib.parse.urlparse(url).netloc.lower().removeprefix("www.")
    if host in ("youtube.com", "m.youtube.com", "youtu.be"):
        return "youtube"
    if host in ("x.com", "twitter.com", "mobile.twitter.com"):
        return "x"
    if host.endswith("instagram.com"):
        return "instagram"
    if urllib.parse.urlparse(url).path.lower().endswith(".pdf"):
        return "pdf"
    return "article"


# ---------- extractors: each returns (title, text) ----------

def from_article(url):
    import trafilatura
    raw, content_type = get(url)
    if "pdf" in content_type:
        return from_pdf(url, raw)
    page = raw.decode("utf-8", errors="replace")
    text = trafilatura.extract(page, url=url, include_comments=False) or ""
    meta = trafilatura.extract_metadata(page)
    title = (meta.title if meta and meta.title else "") or url
    if not text.strip():
        raise ValueError("no readable text found on that page")
    return title, text


def from_youtube(url):
    from youtube_transcript_api import YouTubeTranscriptApi
    parsed = urllib.parse.urlparse(url)
    video = parsed.path.strip("/").split("/")[-1] if "youtu.be" in parsed.netloc or "/shorts/" in parsed.path \
        else urllib.parse.parse_qs(parsed.query).get("v", [""])[0]
    if not video:
        raise ValueError("could not find the video id in that link")
    info = get_json("https://www.youtube.com/oembed?format=json&url=" + urllib.parse.quote(url, safe=""))
    transcript = YouTubeTranscriptApi().fetch(video)
    text = " ".join(snippet.text.replace("\n", " ") for snippet in transcript)
    return f"{info.get('title', video)} ({info.get('author_name', 'YouTube')})", text


def from_x(url):
    info = get_json("https://publish.twitter.com/oembed?omit_script=1&dnt=1&url=" + urllib.parse.quote(url, safe=""))
    body = re.sub(r"<br\s*/?>", "\n", info["html"])
    text = html.unescape(re.sub(r"<[^>]+>", "", body)).strip()
    return f"Post by {info.get('author_name', 'unknown')}", text


def from_pdf(url, raw=None):
    import pypdf
    raw = raw or get(url, timeout=60)[0]
    reader = pypdf.PdfReader(io.BytesIO(raw))
    text = "\n\n".join((page.extract_text() or "") for page in reader.pages)
    first_line = next((l.strip() for l in text.splitlines() if len(l.strip()) > 8), "")
    title = (reader.metadata.title if reader.metadata and reader.metadata.title else "") or first_line[:90] or url.rsplit("/", 1)[-1]
    if not text.strip():
        raise ValueError("that PDF has no extractable text (it may be scanned images)")
    return title, text


def from_instagram(url):
    page = get(url)[0].decode("utf-8", errors="replace")
    found = {}
    for prop in ("og:title", "og:description"):
        m = re.search(rf'<meta[^>]+property="{prop}"[^>]+content="([^"]*)"', page)
        if m:
            found[prop] = html.unescape(m.group(1))
    if not found:
        raise ValueError("Instagram did not show the caption without a login; link not saved")
    return found.get("og:title", "Instagram post"), found.get("og:description", found.get("og:title", ""))


extract = {"article": from_article, "youtube": from_youtube, "x": from_x, "pdf": from_pdf, "instagram": from_instagram}


# ---------- save ----------

def slug(title):
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:50] or "link"


def save(url):
    kind = kind_of(url)
    title, text = extract[kind](url)
    title, text = " ".join(title.split()), text.strip()[:MAX_CHARS]
    now = dt.datetime.now()
    folder = settings.load()["record"] / "saved"
    folder.mkdir(parents=True, exist_ok=True)
    path, n = folder / f"{now:%Y-%m-%d}-{slug(title)}.md", 2
    while path.exists():   # two saves with one title on one day: keep both
        path, n = folder / f"{now:%Y-%m-%d}-{slug(title)}-{n}.md", n + 1
    entry = record.next_id(now)
    path.write_text(
        f"# {title}\nDate: {now:%Y-%m-%d %H:%M}\nFolder: saved\nSource: {url}\nType: {kind}\n\n"
        f"## What this is\n- I sent this link to my buddy to keep. [{entry}]\n\n"
        f"## Content\nCopied from the source; written by its author, not by me.\n\n{text}\n"
    )
    record.log(entry, "file", f"saved/{path.name}", f"Saved {kind}: {title}", url, now)
    return {"title": title, "type": kind, "chars": len(text), "path": str(path)}


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    print(json.dumps(save(sys.argv[1]), indent=2))
